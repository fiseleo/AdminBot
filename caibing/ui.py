"""猜病 Discord 互動介面（Embeds、按鈕面板、檢查選單、指定部位視窗、下診斷視窗）。"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

import discord

from . import cases, db, engine, exams, images, llm
from .progress import LocalLLMProgress

DISCLAIMER_TEXT = "⚠️ 本遊戲純屬娛樂，AI 與病歷內容僅供遊戲參考，不能當作醫療建議。"

# 可選跨模組掛鉤：當猜病病患宣告不治時，回傳附掛在死亡卡片下的互動 View（移送法醫室驗屍按鈕）
_DEATH_VIEW_FACTORY: Optional[
    Callable[[engine.DiseaseGame, int, int, str], Optional[discord.ui.View]]
] = None

# 可選非同步跨模組掛鉤：病患死亡後自動移送地檢署並由 AI 檢察官審查起訴
_DEATH_NOTIFY_HOOK: Optional[
    Callable[[discord.abc.Messageable, engine.DiseaseGame, int, int, str], Awaitable[None]]
] = None


def register_death_view_factory(
    factory: Callable[[engine.DiseaseGame, int, int, str], Optional[discord.ui.View]],
) -> None:
    global _DEATH_VIEW_FACTORY
    _DEATH_VIEW_FACTORY = factory


def register_death_notify_hook(
    hook: Callable[[discord.abc.Messageable, engine.DiseaseGame, int, int, str], Awaitable[None]],
) -> None:
    global _DEATH_NOTIFY_HOOK
    _DEATH_NOTIFY_HOOK = hook


def build_death_transfer_view(
    game: engine.DiseaseGame, guild_id: int, doctor_id: int, doctor_name: str
) -> Optional[discord.ui.View]:
    if _DEATH_VIEW_FACTORY is None:
        return None
    try:
        return _DEATH_VIEW_FACTORY(game, guild_id, doctor_id, doctor_name)
    except Exception as err:
        print(f"建立死亡移送按鈕失敗: {err}")
        return None


def schedule_death_notify(
    channel: Optional[discord.abc.Messageable],
    game: engine.DiseaseGame,
    guild_id: int,
    doctor_id: int,
    doctor_name: str,
) -> None:
    """在背景排程執行病患死亡後的自動地檢署移送與 AI 檢察官審查。"""
    if _DEATH_NOTIFY_HOOK is None or channel is None:
        return

    async def _runner() -> None:
        try:
            await _DEATH_NOTIFY_HOOK(channel, game, guild_id, doctor_id, doctor_name)
        except Exception as err:
            print(f"自動移送地檢署審查失敗: {err}")

    asyncio.create_task(_runner())


def format_sanction_block_message(user_id: int, *, clinic_mode: str = "normal") -> Optional[str]:
    """檢查醫師是否正遭吊銷執照或入獄服刑；若遭限制則回傳提示訊息，否則回傳 None。"""
    sanction = db.get_doctor_sanction(user_id)
    if not sanction:
        return None
    status = str(sanction.get("status") or "")
    rem = int(sanction.get("remaining_minutes") or 1)
    if status == "jailed":
        if clinic_mode == "prison":
            return None
        saves = int(sanction.get("prison_saves") or 0)
        return (
            f"⛓️ 你目前因醫療糾紛判決**入獄服刑中**（剩餘約 **{rem}** 分鐘，獄中已救活 {saves} 人）！\n"
            f"入獄期間禁止參與一般門診，請前往 **`/prison_clinic`（監獄診所）** 幫受刑人看診，"
            f"每救活 1 位受刑人可減刑 **{engine.PRISON_PAROLE_MINUTES_PER_SAVE} 分鐘**並有機會提前假釋出獄！"
        )
    if status == "revoked":
        return (
            f"🚫 你的醫師執照目前遭法院**吊銷中**（剩餘約 **{rem}** 分鐘）！\n"
            "吊銷期間禁止於診間執業；請等待期滿自動復照，或立即輸入 **`/license_exam`** 參加衛福部復照補考！"
        )
    return None


def _progress_bar(used: int, total: int, width: int = 10) -> str:
    filled = max(0, min(width, round((used / total) * width))) if total > 0 else 0
    return "█" * filled + "░" * (width - filled)


def build_chart_embed(game: engine.DiseaseGame) -> discord.Embed:
    case = game.case
    is_prison = game.clinic_mode == "prison"
    is_judge = case.source == "judge"
    is_ems = case.is_ems
    if is_prison:
        title_prefix = "⛓️ 監獄診所"
        color = discord.Color.dark_orange()
    elif is_judge:
        title_prefix = "👨‍⚖️ 法官掛號看診"
        color = discord.Color.purple()
    elif is_ems:
        title_prefix = "🚑 急診猜病"
        color = discord.Color.red()
    else:
        title_prefix = "🏥 猜病診間"
        color = discord.Color.teal()
    if game.status == "won":
        color = discord.Color.green()
    elif game.status == "died":
        color = discord.Color.dark_red()
    elif game.status in ("lost", "gave_up"):
        color = discord.Color.dark_grey()

    source_tag = (
        "監獄衛生科移送"
        if is_prison
        else (
            "地方法院審判長親自求診（救活額外 +10 分！）"
            if is_judge
            else ("內建病歷庫" if case.source == "builtin" else "AI 動態病例")
        )
    )
    ems_badge = f"｜🚑 救護車（{case.ems_with}陪同）" if case.ems_with else ("｜🚑 救護車急診" if case.incident else "")
    state_badges = {
        "improved": "｜💚 處置有效緩解",
        "cured": "｜🌟 已對症治癒康復",
        "harmed": "｜🩹 處置後受損",
        "critical": "｜🚨 命危休克中",
        "dead": "｜💀 已宣告不治",
        "discharged": "｜🚪 已辦理出院返家",
    }
    state_badge = state_badges.get(game.condition_state, "")
    incident_block = f"🚨 **事故／送醫現場**：\n> {case.incident}\n\n" if case.incident else ""

    embed = discord.Embed(
        title=f"{title_prefix}｜病歷號 `{case.case_no}`",
        description=(
            f"**{case.name}**（{case.sex}，{case.age} 歲）{ems_badge}{state_badge}\n"
            f"科別：**{case.department}**｜難度：**{case.difficulty}**｜來源：{source_tag}\n\n"
            f"{incident_block}"
            f"💬 **主訴**：\n> {case.greet}"
        ),
        color=color,
    )

    oath_line = ""
    if not is_prison and game.guild_id:
        oath = db.get_hippocratic_streak(game.guild_id)
        oath_line = (
            f"\n🏛️ **希波克拉底誓言連勝**：全院連續存活 **{oath['current_streak']}** 人"
            f"（最高紀錄 {oath['best_streak']} 人）"
        )
    elif is_prison:
        oath_line = (
            f"\n⛓️ **監獄服刑診療**：成功確診或對症治癒受刑人，在監醫師可減刑 **{engine.PRISON_PAROLE_MINUTES_PER_SAVE} 分鐘**！"
        )

    embed.add_field(
        name="看診進度",
        value=(
            f"已問診：**{game.questions_used}** 次（無上限）\n"
            f"下診斷剩餘：**{game.guesses_left} / {engine.MAX_GUESSES}** 次｜"
            f"劉主任：**{game.hints_left} / {engine.MAX_HINTS}** 次"
            f"{oath_line}"
        ),
        inline=False,
    )

    if game.ordered_exams:
        ordered_display = "、".join(game.ordered_exams)
        if len(ordered_display) > 1000:
            ordered_display = ordered_display[:997] + "…"
        embed.add_field(
            name="🧪 已開檢查（不計問診次數）",
            value=ordered_display,
            inline=False,
        )

    if game.interventions:
        iv_lines = []
        icon_map = {
            "helpful": "✅",
            "cured": "💚",
            "harmless": "📋",
            "discharged": "🚪",
            "harmed": "⚠️",
            "critical": "🚨",
            "died": "💀",
        }
        for iv in game.interventions[-6:]:
            ic = icon_map.get(iv.get("outcome_type", ""), "🔪")
            iv_lines.append(f"{ic} {iv['action']}")
        embed.add_field(
            name="🔪 已執行處置／手術",
            value="、".join(iv_lines)[:1000],
            inline=False,
        )

    if game.participants:
        team_tags = [p.summary_tag() for p in game.participants.values()]
        embed.add_field(
            name=f"👥 會診醫療團隊（{len(game.participants)} 人）",
            value="、".join(team_tags)[:1000],
            inline=False,
        )

    if game.wrong_guesses:
        if game.wrong_guess_records:
            ruled = "　".join(
                f"~~`{g}`~~({who})" if who else f"~~`{g}`~~"
                for g, who in game.wrong_guess_records
            )
        else:
            ruled = "　".join(f"~~`{g}`~~" for g in game.wrong_guesses)
        embed.add_field(name="❌ 已排除診斷", value=ruled[:1000], inline=False)

    if game.status == "playing":
        embed.set_footer(
            text="@標記機器人（或直接回覆機器人訊息）即可問診、開檢查、手術或打出正確病名｜一般聊天不觸發"
        )
    elif game.status == "died":
        embed.set_footer(text=f"💀 病患已宣告不治｜原正確診斷：{case.diagnosis}")
    else:
        embed.set_footer(text=f"本場看診已結束｜正確診斷：{case.diagnosis}")

    return embed


def build_patient_reply_embed(
    game: engine.DiseaseGame,
    speaker: str,
    question: str,
    reply: object,
    *,
    is_intervention: bool = False,
) -> discord.Embed:
    case = game.case
    if isinstance(reply, engine.PatientTurnResult):
        reply_text = reply.patient_reply
        action_taken = reply.action_taken
        outcome_type = reply.outcome_type
        outcome_report = reply.outcome_report
        reply_surgeons = reply.surgeons
    else:
        reply_text = str(reply)
        action_taken = None
        outcome_type = "none"
        outcome_report = None
        reply_surgeons = []

    color_map = {
        "none": discord.Color.blurple(),
        "harmless": discord.Color.blurple(),
        "discharged": discord.Color.dark_grey(),
        "helpful": discord.Color.green(),
        "cured": discord.Color.brand_green(),
        "harmed": discord.Color.orange(),
        "critical": discord.Color.red(),
        "died": discord.Color.dark_red(),
    }
    prefix_icon = "🔪" if (is_intervention or action_taken) else "🩺"
    surgeon_line = ""
    if reply_surgeons:
        s_mentions = "、".join(
            str(s.get("mention") or f"**{s.get('display_name', '醫師')}**")
            for s in reply_surgeons
            if isinstance(s, dict)
        )
        if s_mentions:
            surgeon_line = f"\n🩸 **實際執刀醫師**：{s_mentions}（負連帶醫療責任）"
    embed = discord.Embed(
        description=f"{prefix_icon} **{speaker}**：{question}{surgeon_line}\n\n🗣️ **{case.name}**：{reply_text}",
        color=color_map.get(outcome_type, discord.Color.blurple()),
    )

    if action_taken or outcome_report:
        outcome_titles = {
            "helpful": "✅ 手術／處置回報（有效）",
            "cured": "💚 治療成功回報（主疾病已對症治癒！）",
            "harmless": "📋 處置執行回報",
            "discharged": "🚪 辦理出院／離院回報",
            "harmed": "⚠️ 醫療後果回報（病患受損）",
            "critical": "🚨 緊急病危回報（休克／危急）",
            "died": "💀 醫療事故回報（病患宣告不治）",
        }
        title_str = outcome_titles.get(outcome_type, "🏥 手術／處置回報")
        if action_taken:
            title_str = f"{title_str}｜{action_taken}"
        embed.add_field(
            name=title_str[:256],
            value=(outcome_report or "醫護團隊已依醫師指示執行完畢。")[:1000],
            inline=False,
        )

    if game.status == "died":
        footer = "💀 病患已宣告不治，本場看診結束！"
    elif game.status == "discharged":
        footer = "🚪 病患已依醫囑辦理出院離院，本場看診結束（趕回家不算得分）！"
    elif game.status == "won" and game.win_method == "cured":
        footer = "💚 病患主疾病已對症治癒，本場看診過關！"
    else:
        footer = f"已問診 {game.questions_used} 次（無上限）｜下診斷剩 {game.guesses_left} 次"
    embed.set_footer(text=footer)
    return embed


def build_exam_report_payload(
    game: engine.DiseaseGame,
    results: List[Tuple[str, str, bool]],
    ordered_by: str,
) -> Tuple[List[discord.Embed], List[discord.File]]:
    """組裝檢查報告 Embed（含對應醫學影像附件），回傳 (embeds, files)。"""
    case = game.case
    abnormal_total = sum(exams.count_abnormal_lines(body) for _, body, _ in results)
    blocks = [exams.format_exam_block(name, body) for name, body, _ in results]
    desc = "\n".join(blocks)
    if len(desc) > 3900:
        desc = desc[:3880] + "\n…（報告過長已截斷）"

    color = discord.Color.orange() if abnormal_total > 0 else discord.Color.blue()
    status_tag = f"⚠️ {abnormal_total} 項異常提示" if abnormal_total > 0 else "無顯著異常標記"

    main_embed = discord.Embed(
        title=f"🧪 檢查報告｜{case.name}（{case.sex}／{case.age} 歲）",
        description=desc,
        color=color,
    )

    # 收集可附加的醫學影像（使用中性檔名避免劇透病名）
    matched_images: List[Tuple[str, Dict[str, str]]] = []
    seen_paths: set[str] = set()
    for exam_name, body, _ in results:
        asset = images.resolve_exam_image(case, exam_name, body)
        if asset and asset["path"] not in seen_paths:
            seen_paths.add(asset["path"])
            matched_images.append((exam_name, asset))

    embeds: List[discord.Embed] = [main_embed]
    files: List[discord.File] = []

    if matched_images:
        first_exam, first_asset = matched_images[0]
        first_fname = "exam_img_1.webp"
        files.append(discord.File(first_asset["path"], filename=first_fname))
        main_embed.set_image(url=f"attachment://{first_fname}")
        img_note = f"｜🖼️ 附圖：{first_exam}"
        if len(matched_images) > 1:
            extra_names = "、".join(name for name, _ in matched_images[1:])
            img_note = f"｜🖼️ 附圖：{first_exam}（下附：{extra_names}）"
            for idx, (exam_name, asset) in enumerate(matched_images[1:], start=2):
                fname = f"exam_img_{idx}.webp"
                files.append(discord.File(asset["path"], filename=fname))
                sub_embed = discord.Embed(
                    title=f"🖼️ {exam_name} 影像",
                    color=color,
                )
                sub_embed.set_image(url=f"attachment://{fname}")
                sub_embed.set_footer(text="影像來源：公開授權醫學影像（詳見 /disease_credits）")
                embeds.append(sub_embed)
    else:
        img_note = ""

    main_embed.set_footer(
        text=(
            f"開單醫師：{ordered_by}｜{status_tag}{img_note}｜"
            "↑ 高於參考值 ↓ 低於參考值 ＊ 異常所見（不扣問診次數）"
        )
    )
    return embeds, files


def build_exam_report_embed(
    game: engine.DiseaseGame,
    results: List[Tuple[str, str, bool]],
    ordered_by: str,
) -> discord.Embed:
    """保留相容介面，回傳主報告 Embed。"""
    embeds, _ = build_exam_report_payload(game, results, ordered_by)
    return embeds[0]


def build_chief_embed(
    game: engine.DiseaseGame,
    hint_text: str,
    called_by: str,
) -> discord.Embed:
    embed = discord.Embed(
        title="📞 劉主任的建議",
        description=f"「{hint_text}」",
        color=discord.Color.gold(),
    )
    embed.set_footer(
        text=f"由 {called_by} 致電｜剩餘提示次數：{game.hints_left} / {engine.MAX_HINTS}"
    )
    return embed


def settle_game_records(
    game: engine.DiseaseGame,
    *,
    primary_user_id: int,
    primary_name: str,
    primary_mention: str,
) -> Dict[str, object]:
    """統一結算單人／多人會診戰績（確診加分、協作隊友助攻分、醫療事故主責紀錄）。"""
    case = game.case
    game.record_participant(primary_user_id, primary_name, primary_mention)

    points = 0
    bonuses: List[str] = []
    rank: Optional[int] = None
    total_score: Optional[int] = None
    assist_mentions: List[str] = []
    surgeon_assist_mentions: List[str] = []
    death_surgeon_mentions: List[str] = []
    hippocratic: Optional[Dict[str, object]] = None
    parole_updates: List[Dict[str, object]] = []

    if game.status == "won":
        points, bonuses = game.calculate_points()
        if game.win_method == "cured":
            bonuses.append("對症治癒通關")
        rank, total_score = db.record_game_result(
            primary_user_id,
            primary_name,
            case_no=case.case_no,
            won=True,
            points=points,
            diagnosis=case.diagnosis,
            questions_used=game.questions_used,
            guesses_used=len(game.guesses),
            cured=(game.win_method == "cured"),
        )
        cure_surgeon_ids = {
            int(s.get("user_id") or 0)
            for s in game.cure_surgeons
            if isinstance(s, dict) and int(s.get("user_id") or 0) != primary_user_id
        }
        # 同場有參與問診／開檢查／處置的隊友都拿協作助攻分並記通關；實際執刀治癒者加碼 +10 執刀分！
        for uid, p in game.participants.items():
            if uid == primary_user_id:
                continue
            if uid in cure_surgeon_ids:
                db.record_game_result(
                    uid,
                    p.display_name,
                    case_no=case.case_no,
                    won=False,
                    assisted=True,
                    points=engine.SURGEON_ASSIST_POINTS,
                    diagnosis=case.diagnosis,
                    questions_used=game.questions_used,
                    guesses_used=len(game.guesses),
                )
                surgeon_assist_mentions.append(p.mention)
            elif p.questions > 0 or p.exams > 0 or p.interventions > 0 or p.surgeries > 0 or p.chief_calls > 0:
                db.record_game_result(
                    uid,
                    p.display_name,
                    case_no=case.case_no,
                    won=False,
                    assisted=True,
                    points=engine.ASSIST_POINTS,
                    diagnosis=case.diagnosis,
                    questions_used=game.questions_used,
                    guesses_used=len(game.guesses),
                )
                assist_mentions.append(p.mention)

        # 全院「希波克拉底誓言挑戰」：必須正確診斷或對症治癒主疾病，且不可造成永久性傷害（如亂截肢／摘除健康器官）！
        if game.clinic_mode == "normal" and game.guild_id:
            if game.permanent_harm_reasons:
                harm_desc = "、".join(game.permanent_harm_reasons)
                hippocratic = db.reset_hippocratic_streak(
                    game.guild_id,
                    game.permanent_harm_by_id or primary_user_id,
                    game.permanent_harm_by or primary_name,
                    f"診療期間造成病患永久性傷害（{harm_desc}）",
                )
                hippocratic["event"] = "permanent_harm_reset"
                hippocratic["harm_desc"] = harm_desc
                hippocratic["harm_by"] = game.permanent_harm_by or primary_name
            else:
                hippocratic = db.increment_hippocratic_streak(
                    game.guild_id, primary_user_id, primary_name
                )
                hippocratic["event"] = "increment"

        # 監獄診所：服刑中的醫師成功救活受刑人可獲得減刑或提早假釋！
        if game.clinic_mode == "prison":
            eligible_ids = [primary_user_id] + [
                uid
                for uid, p in game.participants.items()
                if uid != primary_user_id
                and (p.questions > 0 or p.exams > 0 or p.interventions > 0 or p.chief_calls > 0)
            ]
            for uid in eligible_ids:
                res = db.reduce_prison_sentence(
                    uid, minutes_reduced=engine.PRISON_PAROLE_MINUTES_PER_SAVE
                )
                if res.get("was_jailed"):
                    p_obj = game.participants.get(uid)
                    res["mention"] = p_obj.mention if p_obj else f"<@{uid}>"
                    parole_updates.append(res)
    elif game.status == "died":
        db.record_game_result(
            primary_user_id,
            primary_name,
            case_no=case.case_no,
            won=False,
            points=0,
            diagnosis=case.diagnosis,
            questions_used=game.questions_used,
            guesses_used=len(game.guesses),
            killed_patient=True,
        )
        death_surgeon_ids = {
            int(s.get("user_id") or 0)
            for s in game.death_surgeons
            if isinstance(s, dict) and int(s.get("user_id") or 0) != primary_user_id
        }
        for s in game.death_surgeons:
            if isinstance(s, dict):
                sid = int(s.get("user_id") or 0)
                if sid and sid != primary_user_id:
                    s_men = str(s.get("mention") or f"<@{sid}>")
                    if s_men not in death_surgeon_mentions:
                        death_surgeon_mentions.append(s_men)
        for uid, p in game.participants.items():
            if uid == primary_user_id:
                continue
            participated = (
                uid in death_surgeon_ids
                or p.questions > 0
                or p.exams > 0
                or p.interventions > 0
                or p.surgeries > 0
                or p.chief_calls > 0
            )
            db.record_game_result(
                uid,
                p.display_name,
                case_no=case.case_no,
                won=False,
                points=0,
                diagnosis=case.diagnosis,
                questions_used=game.questions_used,
                guesses_used=len(game.guesses),
                kill_assisted=participated,
            )
        # 任何一位醫師把病人弄死，全院希波克拉底誓言進度立刻歸零！
        if game.clinic_mode == "normal" and game.guild_id:
            hippocratic = db.reset_hippocratic_streak(
                game.guild_id,
                primary_user_id,
                primary_name,
                game.death_reason or "醫療事故致死",
            )
            hippocratic["event"] = "reset"
    else:
        for uid, p in game.participants.items():
            db.record_game_result(
                uid,
                p.display_name,
                case_no=case.case_no,
                won=False,
                points=0,
                diagnosis=case.diagnosis,
                questions_used=game.questions_used,
                guesses_used=len(game.guesses),
            )

    return {
        "points": points,
        "bonuses": bonuses,
        "rank": rank,
        "total_score": total_score,
        "assist_mentions": assist_mentions,
        "surgeon_assist_mentions": surgeon_assist_mentions,
        "death_surgeon_mentions": death_surgeon_mentions,
        "hippocratic": hippocratic,
        "parole_updates": parole_updates,
    }


def build_result_embed(
    game: engine.DiseaseGame,
    *,
    actor_mention: Optional[str] = None,
    points: int = 0,
    bonuses: Optional[List[str]] = None,
    rank: Optional[int] = None,
    total_score: Optional[int] = None,
    assist_mentions: Optional[List[str]] = None,
    surgeon_assist_mentions: Optional[List[str]] = None,
    death_surgeon_mentions: Optional[List[str]] = None,
    hippocratic: Optional[Dict[str, object]] = None,
    parole_updates: Optional[List[Dict[str, object]]] = None,
) -> discord.Embed:
    case = game.case
    if game.status == "won":
        is_cured = game.win_method == "cured"
        is_judge = case.source == "judge"
        title = (
            (
                f"👨‍⚖️💚 審判長康復出院！對症治癒【{case.diagnosis}】"
                if is_judge
                else f"💚 對症治癒成功！病患康復出院【{case.diagnosis}】"
            )
            if is_cured
            else (
                f"👨‍⚖️🎉 成功救治審判長！答案是【{case.diagnosis}】"
                if is_judge
                else f"🎉 診斷正確！答案是【{case.diagnosis}】"
            )
        )
        color = discord.Color.brand_green() if is_cured else discord.Color.green()
        bonus_str = f"（{'、'.join(bonuses)}）" if bonuses else ""
        judge_note = (
            "\n👨‍⚖️ **審判長致謝**：「本席收回成見，這家醫院還是有仁心良醫的！」"
            if is_judge
            else ""
        )
        cure_line = (
            f"\n💊 **治癒判定**：{game.cure_summary}"
            if is_cured and game.cure_summary
            else ""
        )
        rank_line = (
            f"\n🏆 {actor_mention} 獲得 **{points}** 分{bonus_str}！"
            f"目前總分：**{total_score}** 分（排行榜第 **#{rank}** 名）"
            if actor_mention and rank is not None
            else ""
        )
        surgeon_win_line = (
            f"\n🩸 實際執刀治癒醫師（各 +{engine.SURGEON_ASSIST_POINTS} 分）：{'、'.join(surgeon_assist_mentions)}"
            if surgeon_assist_mentions
            else ""
        )
        assist_line = (
            f"\n🤝 協作助攻醫師（各 +{engine.ASSIST_POINTS} 分）：{'、'.join(assist_mentions)}"
            if assist_mentions
            else ""
        )
        oath_line = ""
        if hippocratic and hippocratic.get("event") == "increment":
            cur_s = int(hippocratic.get("current_streak") or 0)
            best_s = int(hippocratic.get("best_streak") or 0)
            rec_tag = " 🌟**刷新全院歷史新高！**" if hippocratic.get("is_new_record") else f"（全院最高：{best_s} 人）"
            oath_line = f"\n🏛️ **希波克拉底誓言挑戰**：全院連續存活 **`{cur_s}`** 人！{rec_tag}"
        elif hippocratic and hippocratic.get("event") == "permanent_harm_reset":
            prev_s = int(hippocratic.get("previous_streak") or 0)
            harm_desc = str(hippocratic.get("harm_desc") or "永久性傷害")
            harm_by = str(hippocratic.get("harm_by") or "醫師")
            oath_line = (
                f"\n💔 **希波克拉底誓言破功！** 雖事後確診，但 **{harm_by}** 造成病患永久性傷害（`{harm_desc}`），"
                f"違反「不傷害原則」，全院連續存活進度（原 `{prev_s}` 人）歸零！"
            )

        parole_line = ""
        if parole_updates:
            p_lines = []
            for pu in parole_updates:
                if pu.get("released"):
                    p_lines.append(
                        f"🕊️ {pu['mention']} 於監獄診所表現優異（累計救活 {pu['prison_saves']} 人），**提前假釋出獄，恢復一般門診執業！**"
                    )
                else:
                    p_lines.append(
                        f"⛓️ {pu['mention']} 獲得減刑 **-{pu['minutes_reduced']} 分鐘**（剩餘約 **{pu['remaining_minutes']}** 分鐘，已救活 {pu['prison_saves']} 人）"
                    )
            parole_line = "\n" + "\n".join(p_lines)

        header = (
            f"病歷號 `{case.case_no}`｜病人：**{case.name}**（{case.sex}，{case.age} 歲）\n"
            f"戰績：問診 **{game.questions_used}** 次、開立 **{len(game.ordered_exams)}** 項檢查、"
            f"診斷 **{len(game.guesses)}** 次、呼叫劉主任 **{game.hints_used}** 次"
            f"{judge_note}{cure_line}{rank_line}{surgeon_win_line}{assist_line}{oath_line}{parole_line}"
        )
    elif game.status == "died":
        is_judge = case.source == "judge"
        title = (
            f"⚖️💀 震驚法界！審判長命喪手術台｜原本正確診斷是【{case.diagnosis}】"
            if is_judge
            else f"💀 病患宣告不治｜原本正確診斷是【{case.diagnosis}】"
        )
        color = discord.Color.dark_red()
        responsible = actor_mention or game.death_by or "主治醫師"
        co_surg = list(death_surgeon_mentions or [])
        if not co_surg and game.death_surgeons:
            co_surg = [
                str(s.get("mention") or f"**{s.get('display_name')}**")
                for s in game.death_surgeons
                if isinstance(s, dict) and str(s.get("mention") or "") != responsible
            ]
        co_surg_line = (
            f"\n🩸 **實際執刀連帶責任醫師**：{'、'.join(co_surg)}（事故共犯 +1，移送地檢署將列為**共同被告**扛連帶責任！）"
            if co_surg
            else ""
        )
        witnesses = [
            p.mention
            for p in game.participants.values()
            if p.mention != responsible and p.mention not in co_surg
        ]
        witness_line = (
            f"\n👀 **同場會診目擊團隊**：{'、'.join(witnesses)}" if witnesses else ""
        )
        oath_reset_line = ""
        if hippocratic and hippocratic.get("event") == "reset":
            prev_s = int(hippocratic.get("previous_streak") or 0)
            if prev_s > 0:
                oath_reset_line = (
                    f"\n💔 **希波克拉底誓言破功！** 全院連續存活 **`{prev_s}`** 人紀錄遭 {responsible} 終結，進度歸零！"
                )
            else:
                oath_reset_line = "\n💔 **希波克拉底誓言挑戰**：目前全院連續存活進度維持 `0` 人。"
        header = (
            f"病歷號 `{case.case_no}`｜病人：**{case.name}**（{case.sex}，{case.age} 歲）\n"
            f"⚰️ **主責醫師**：{responsible}（醫療事故 +1）{co_surg_line}\n"
            f"🪦 **死亡原因**：{game.death_reason or '執行不當處置／手術併發致命後果'}\n"
            f"⚖️ **後果**：病人直到最後一刻依然無條件相信醫師的專業……本場看診以醫療事故失敗作收，可點擊下方按鈕移送**法醫室驗屍**或**地檢署起訴開庭**！"
            f"{witness_line}{oath_reset_line}"
        )
    elif game.status == "discharged":
        title = f"🚪 病患已出院離院｜正確答案是【{case.diagnosis}】"
        color = discord.Color.dark_grey()
        header = (
            f"病歷號 `{case.case_no}`｜病人：**{case.name}**（{case.sex}，{case.age} 歲）\n"
            f"病患已依醫囑辦理出院／返家，本場未確診或治癒（**趕回家不算得分，希波克拉底誓言不加分**）。"
        )
    elif game.status == "lost":
        title = f"😔 診斷次數用盡｜正確答案是【{case.diagnosis}】"
        color = discord.Color.red()
        header = (
            f"病歷號 `{case.case_no}`｜病人：**{case.name}**（{case.sex}，{case.age} 歲）\n"
            f"5 次診斷機會都用完了，下次再接再厲！"
        )
    else:
        title = f"🏳️ 已結束看診｜正確答案是【{case.diagnosis}】"
        color = discord.Color.dark_grey()
        header = (
            f"病歷號 `{case.case_no}`｜病人：**{case.name}**（{case.sex}，{case.age} 歲）\n"
            f"已揭曉本病例答案與臨床重點。"
        )

    embed = discord.Embed(title=title, description=header, color=color)
    if len(game.participants) >= 2:
        team_lines = [f"• {p.summary_tag()}" for p in game.participants.values()]
        embed.add_field(
            name=f"👥 本場會診團隊貢獻（{len(game.participants)} 位醫師）",
            value="\n".join(team_lines)[:1000],
            inline=False,
        )
    embed.add_field(name="📖 臨床解析", value=case.explanation or "無", inline=False)
    embed.add_field(name="🗂️ 完整病史回顧", value=case.case_card[:1000], inline=False)

    if case.aliases:
        alias_display = "、".join(case.aliases[:8])
        embed.add_field(name="🏷️ 可接受病名／俗稱", value=alias_display, inline=False)

    share_tip = (
        f"輸入 `/guess_disease case_no:{int(case.case_no)}` 可再看同一位病人！"
        if case.source == "builtin"
        else "輸入 `/guess_disease` 迎接下一位病人！"
    )
    embed.set_footer(text=f"{share_tip}｜{DISCLAIMER_TEXT}")
    return embed


def _kda_title(mode: str, k: int, d: int, a: int, kda: float) -> str:
    if mode == "reaper":
        if k >= 5 and kda >= 3.0:
            return "☠️ 急診死神"
        if k >= 3:
            return "🔥 火化場 VIP"
        if k >= 1:
            return "🔪 手術室劊子手"
        return "⚠️ 醫療糾紛共犯"
    if k >= 5 and d == 0:
        return "🏥 杏林聖手"
    if kda >= 3.0 and (k + a) >= 3:
        return "🩺 主治名醫"
    if (k + a) >= 1:
        return "💊 住院醫師"
    return "🩹 實習菜鳥"


def build_kda_embed(
    mode: str,
    rows: List[Dict[str, object]],
    my_stats: Optional[Dict[str, object]] = None,
) -> discord.Embed:
    """建構猜病 KDA 排行榜（支援「名醫 KDA」與「死神醫死 KDA」雙模式）。"""
    is_reaper = mode == "reaper"
    if is_reaper:
        title = "💀 猜病死神 KDA 榜（醫療事故殺人魔榜）"
        subtitle = "**K** = 親手醫死病人 💀｜**D** = 失手救活 🩺｜**A** = 事故共犯助攻 🔪｜公式：`(K + A) / max(1, D)`"
        color = discord.Color.dark_red()
        empty_msg = "目前還沒有醫師成功醫死過病人！大家都太溫柔了嗎 😂"
    else:
        title = "🩺 猜病名醫 KDA 榜"
        subtitle = "**K** = 確診救活 🩺｜**D** = 醫死病人 💀｜**A** = 會診助攻 🤝｜公式：`(K + A) / max(1, D)`"
        color = discord.Color.teal()
        empty_msg = "目前還沒有醫師有看診戰績喔！快用 `/guess_disease` 開始看診吧！"

    embed = discord.Embed(title=title, description=subtitle, color=color)

    if not rows:
        embed.add_field(name="排行列表", value=empty_msg, inline=False)
    else:
        lines = []
        for i, row in enumerate(rows, 1):
            medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"`{i}.`"
            k, d, a = int(row["k"]), int(row["d"]), int(row["a"])
            kda = float(row["kda"])
            played = int(row["played"])
            perfect_tag = (
                " ☠️零生還" if (row["perfect"] and is_reaper)
                else (" ✨Perfect" if row["perfect"] else "")
            )
            tag = _kda_title(mode, k, d, a, kda)
            lines.append(
                f"{medal} **{row['username']}** — KDA **`{kda:.2f}`**{perfect_tag}｜`{k} / {d} / {a}`（{tag}，共 {played} 局）"
            )
        embed.add_field(name="TOP 10", value="\n".join(lines)[:1020], inline=False)

    if my_stats:
        mk, md, ma = int(my_stats["k"]), int(my_stats["d"]), int(my_stats["a"])
        mkda = float(my_stats["kda"])
        embed.set_footer(
            text=(
                f"你的排名：#{my_stats['rank']}｜KDA {mkda:.2f}（{mk}/{md}/{ma}）｜"
                f"共參與 {my_stats['played']} 局｜點下方按鈕可切換名醫／死神榜"
            )
        )
    else:
        footer_hint = (
            "你目前還沒沾過血，保持清白或去門診試試手氣 😂"
            if is_reaper
            else "你還沒有看診紀錄，快用 /guess_disease 開始看診！"
        )
        embed.set_footer(text=footer_hint)
    return embed


class KdaBoardView(discord.ui.View):
    """KDA 排行榜互動切換按鈕列（🩺 名醫 KDA ⇄ 💀 死神醫死 KDA）。"""

    def __init__(self, current_mode: str = "doctor") -> None:
        super().__init__(timeout=180)
        self.current_mode = current_mode
        self._sync_styles()

    def _sync_styles(self) -> None:
        self.doctor_btn.style = (
            discord.ButtonStyle.success if self.current_mode == "doctor" else discord.ButtonStyle.secondary
        )
        self.reaper_btn.style = (
            discord.ButtonStyle.danger if self.current_mode == "reaper" else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="名醫 KDA 榜", emoji="🩺", style=discord.ButtonStyle.success)
    async def doctor_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        self.current_mode = "doctor"
        self._sync_styles()
        rows = db.get_kda_leaderboard("doctor", limit=10)
        me = db.get_user_kda_stats(interaction.user.id, "doctor")
        await interaction.response.edit_message(embed=build_kda_embed("doctor", rows, me), view=self)

    @discord.ui.button(label="死神醫死 KDA 榜", emoji="💀", style=discord.ButtonStyle.secondary)
    async def reaper_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        self.current_mode = "reaper"
        self._sync_styles()
        rows = db.get_kda_leaderboard("reaper", limit=10)
        me = db.get_user_kda_stats(interaction.user.id, "reaper")
        await interaction.response.edit_message(embed=build_kda_embed("reaper", rows, me), view=self)


def build_help_embed() -> discord.Embed:
    embed = discord.Embed(
        title="🏥 猜病玩法說明",
        description=(
            "扮演門診／急診醫師，透過**問診**與**開立檢查**（附真實公開授權醫學影像！）推理出病人得了什麼病！\n\n"
            "**基本規則**\n"
            "• 問診次數**無上限**，可以自由追問細節與開立檢查報告！\n"
            f"• 最多下診斷 **{engine.MAX_GUESSES}** 次，支援中文正式病名、俗稱與英文縮寫；**在頻道直接打出正確病名也會立即確診過關**（免按「下診斷」按鈕）。\n"
            f"• 卡關時可按「📞 打給劉主任」求救（最多 **{engine.MAX_HINTS}** 次）。\n"
            "• 遊戲進行中 **@標記機器人**（或直接回覆機器人訊息）即可問診、開檢查（如 `@機器人 血液常規、胸部X光`、`@機器人 肝臟病理切片`）或打出正確病名通關。\n"
            "• **對症治癒也算過關**：除了下診斷猜對病名外，若針對本次真實主疾病下達正確的根治手術、特效藥或決定性治療方案成功治癒病患，也會直接過關！⚠️ 僅限對症治癒本次主疾病，單純止痛退燒或「趕回家」絕不算過關。\n"
            "• **無條件信任＆醫療糾紛模擬器**：病人會無條件相信你的每一句醫囑！把病人治死會立刻結案，死亡卡片下方可直接點擊「⚖️ 移送地檢署（醫療糾紛）」（或輸入 `/court`），由 AI 檢察官調閱完整問診紀錄審查起訴並開庭宣讀證據；主治醫師可自辯，其他玩家可親自擔任**檢察官**、**辯護律師**或**證人**交鋒，最後由 AI 法官判決無罪、罰款、吊銷執照（可用 `/license_exam` 補考復照）或入獄（入獄期間僅能參與 `/prison_clinic` 監獄診所減刑出獄）！\n"
            "• **🩸 揪人動刀＆連帶責任**：除了自己開刀外，可直接 `@機器人 @某人 幫他切盲腸` 或點「🩸 揪人動刀」按鈕邀請 1–4 位隊友擔任實際執刀醫師（**需被 tag 醫師按下「✅ 同意接刀」才會動刀！**）。治癒成功執刀醫師可獲 **+10 執刀分**；但若把病人治死，**同意動刀的人也會列為醫療糾紛共同被告，在法庭上連帶分攤 50% 罰款／吊照／刑期！**\n"
            "• **🏛️ 希波克拉底誓言挑戰（`/hippocratic`）**：全院共同累積連續存活人數，必須正確診斷或對症治癒主疾病才能 +1（趕回家不算），任何一位醫師弄死病人或造成永久性傷害就全院歸零！\n"
            "• 頻道內未 @機器人的一般聊天討論不會觸發病人，不用再加 `//`！\n"
            "• **多人會診協作**：全頻道成員可共同問診、開檢查、手術、發起「🗳️ 會診投票」討論下一步！病人會認得不同醫師的名字；確診過關時，所有參與的協作隊友都可獲得 **+5 助攻分**並同步解鎖該病歷通關；把病人治死的醫師則會被記上一筆 💀 醫療事故！"
        ),
        color=discord.Color.teal(),
    )
    for cat, items in exams.EXAM_CATEGORIES.items():
        if cat == exams.IMAGING_CATEGORY:
            mods = "、".join(exams.IMAGING_MODALITIES)
            regs = "、".join(exams.IMAGING_REGIONS)
            val = f"{mods}（部位：{regs}，亦可自訂部位）"
        else:
            val = "、".join(items)
        embed.add_field(name=f"🧪 {cat}", value=val, inline=False)

    embed.add_field(
        name="📋 相關指令",
        value=(
            "`/guess_disease` 開始一般門診／急診看診\n"
            "`/prison_clinic` 進入監獄診所（入獄醫師專屬服刑減刑診間，一般醫師亦可支援）\n"
            "`/court` / `/court_cases` 開啟醫療糾紛法庭、宣讀證據與查看卷宗\n"
            "`/hippocratic` 查看全院「希波克拉底誓言挑戰」連勝紀錄與服刑／吊照名單\n"
            "`/license_exam` 醫師執照遭吊銷時參加衛福部復照補考\n"
            "`/disease_rank` / `/kda_rank` 查看名醫排行與死神 KDA 榜\n"
            "`/cancel_disease` 結束當前頻道的看診並公布答案"
        ),
        inline=False,
    )
    embed.add_field(name="📚 來源與授權", value=images.CREDITS_SUMMARY, inline=False)
    embed.set_footer(text=DISCLAIMER_TEXT)
    return embed


def build_credits_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📚 猜病影像來源與授權",
        description=images.CREDITS_SUMMARY,
        color=discord.Color.blue(),
    )
    bundled = images.list_bundled_credits()
    if bundled:
        by_kind: Dict[str, List[str]] = {}
        for item in bundled:
            kind = item["kind"] or "其他"
            by_kind.setdefault(kind, []).append(
                f"• [{item['title']}]({item['source_url']})（{item['author']}｜{item['license']}）"
            )
        for kind, lines in by_kind.items():
            text = "\n".join(lines)
            if len(text) > 550:
                text = text[:540] + "\n…"
            embed.add_field(name=f"🖼️ 本機收錄：{kind}", value=text, inline=False)
    embed.set_footer(text="所有 CC BY-SA 修改或壓縮版本均依原授權條款釋出。")
    return embed


# =====================================================================
# Discord UI Components (Pycord)
# =====================================================================
class DiagnosisModal(discord.ui.Modal):
    def __init__(
        self,
        game: engine.DiseaseGame,
        active_games: Dict[int, engine.DiseaseGame],
        on_update_panel: Callable[[discord.Interaction, engine.DiseaseGame], object],
    ) -> None:
        super().__init__(title=f"下診斷（剩餘 {game.guesses_left} 次）")
        self.game = game
        self.active_games = active_games
        self.on_update_panel = on_update_panel
        self.add_item(
            discord.ui.InputText(
                label="你認為病人得了什麼病？（俗稱、英文皆可）",
                placeholder="例如：急性闌尾炎、流感、主動脈剝離、SLE…",
                max_length=40,
                required=True,
                style=discord.InputTextStyle.short,
            )
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guess_text = (self.children[0].value or "").strip()
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return

        await interaction.response.defer()
        async with self.game.lock:
            if self.game.status != "playing":
                await interaction.followup.send("這場看診剛剛已經結束了。", ephemeral=True)
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="判定診斷結果中"):
                    res = await engine.submit_diagnosis(
                        self.game, guess_text, speaker_name=interaction.user.display_name
                    )
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ {err}", ephemeral=True)
                return

            verdict = str(res["verdict"])
            feedback = str(res["feedback"])
            game_over = bool(res["game_over"])

            if verdict == "duplicate":
                await interaction.followup.send(f"ℹ️ {feedback}", ephemeral=True)
                return

            self.game.record_participant(
                interaction.user.id,
                interaction.user.display_name,
                interaction.user.mention,
                wrong_guesses=0 if verdict == "correct" else 1,
            )

            if game_over:
                self.active_games.pop(self.game.channel_id, None)
                settled = settle_game_records(
                    self.game,
                    primary_user_id=interaction.user.id,
                    primary_name=interaction.user.display_name,
                    primary_mention=interaction.user.mention,
                )
                result_embed = build_result_embed(
                    self.game,
                    actor_mention=interaction.user.mention,
                    points=int(settled["points"]),
                    bonuses=list(settled["bonuses"]),
                    rank=settled["rank"],  # type: ignore[arg-type]
                    total_score=settled["total_score"],  # type: ignore[arg-type]
                    assist_mentions=list(settled["assist_mentions"]),
                    hippocratic=settled.get("hippocratic"),  # type: ignore[arg-type]
                    parole_updates=settled.get("parole_updates"),  # type: ignore[arg-type]
                )
                await interaction.followup.send(embed=result_embed)
            else:
                icon = "🟡" if verdict == "close" else "❌"
                embed = discord.Embed(
                    description=(
                        f"{icon} {interaction.user.mention} 下診斷：**{guess_text}**\n"
                        f"{feedback}"
                    ),
                    color=discord.Color.gold() if verdict == "close" else discord.Color.red(),
                )
                embed.set_footer(text=f"剩餘診斷次數：{self.game.guesses_left} / {engine.MAX_GUESSES}")
                await interaction.followup.send(embed=embed)

            await self.on_update_panel(interaction, self.game)


class ExamSiteModal(discord.ui.Modal):
    """需要指定檢查部位（如病理切片、自訂部位內視鏡／影像）時彈出的輸入視窗。"""

    def __init__(
        self,
        view: ExamOrderView,
        fixed_exams: List[str],
        prompts: List[Tuple[str, str, str, str]],
        # prompts: [(mode: "wrap"|"prefix", base_name, field_label, placeholder), ...]
    ) -> None:
        super().__init__(title="指定檢查部位")
        self.order_view = view
        self.fixed_exams = list(fixed_exams)
        self.prompts = prompts[:5]
        for _, _, label, placeholder in self.prompts:
            self.add_item(
                discord.ui.InputText(
                    label=label[:45],
                    placeholder=placeholder[:100],
                    max_length=30,
                    required=True,
                    style=discord.InputTextStyle.short,
                )
            )

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.order_view.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return

        chosen: List[str] = list(self.fixed_exams)
        for child, (mode, base_name, _, _) in zip(self.children, self.prompts):
            site = (child.value or "").strip()
            if not site:
                await interaction.response.send_message("⚠️ 請填寫檢查部位。", ephemeral=True)
                return
            if mode == "prefix":
                # 影像類：如「右膝」+「X光」-> 「右膝X光」
                chosen.append(site if site.endswith(base_name) else f"{site}{base_name}")
            else:
                # 病理切片 / 內視鏡：如「病理切片（肝臟）」
                chosen.append(f"{base_name}（{site}）")

        await self.order_view.execute_order_from_modal(interaction, chosen)


class _ExamItemSelect(discord.ui.Select):
    def __init__(self, category: str) -> None:
        items = exams.EXAM_CATEGORIES[category]
        options = [
            discord.SelectOption(
                label=item,
                value=item,
                description=exams.EXAM_DESCRIPTIONS.get(item),
            )
            for item in items[:25]
        ]
        super().__init__(
            placeholder=f"選擇「{category}」檢查項目（可複選 1–{exams.MAX_EXAMS_PER_ORDER} 項）",
            min_values=1,
            max_values=min(exams.MAX_EXAMS_PER_ORDER, len(options)),
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ExamOrderView = self.view  # type: ignore[assignment]
        selected = list(self.values)
        fixed: List[str] = []
        prompts: List[Tuple[str, str, str, str]] = []
        for item in selected:
            if item in exams.SITE_REQUIRED_EXAMS:
                base_name, label, placeholder = exams.SITE_REQUIRED_EXAMS[item]
                prompts.append(("wrap", base_name, label, placeholder))
            else:
                fixed.append(item)

        if prompts:
            modal = ExamSiteModal(view, fixed, prompts)
            await interaction.response.send_modal(modal)
            return

        await view.execute_order(interaction, selected)


class _ImagingModalitySelect(discord.ui.Select):
    def __init__(self, selected_modality: str) -> None:
        options = [
            discord.SelectOption(label=mod, value=mod, default=(mod == selected_modality))
            for mod in exams.IMAGING_MODALITIES
        ]
        super().__init__(
            placeholder="選擇影像模式（X光、超音波、電腦斷層、磁振造影）…",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ExamOrderView = self.view  # type: ignore[assignment]
        new_mod = self.values[0]
        view.switch_imaging_modality(new_mod)
        await interaction.response.edit_message(
            content=(
                f"🩻 **{new_mod}照哪裡？**請於下方挑選 1–{exams.MAX_EXAMS_PER_ORDER} 個部位"
                "（不扣問診次數）："
            ),
            view=view,
        )


class _ImagingRegionSelect(discord.ui.Select):
    def __init__(self, modality: str) -> None:
        options = [
            discord.SelectOption(
                label=region,
                value=f"{region}{modality}",
                description=f"{region}{modality}",
            )
            for region in exams.IMAGING_REGIONS
        ]
        options.append(
            discord.SelectOption(
                label="其他部位（自行輸入）",
                value=exams.CUSTOM_IMAGING_REGION,
                description=f"自行輸入「{modality}」的檢查部位",
            )
        )
        super().__init__(
            placeholder=f"{modality}照哪裡？（可複選 1–{exams.MAX_EXAMS_PER_ORDER} 個部位）",
            min_values=1,
            max_values=min(exams.MAX_EXAMS_PER_ORDER, len(options)),
            options=options,
            row=2,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ExamOrderView = self.view  # type: ignore[assignment]
        selected = list(self.values)
        if exams.CUSTOM_IMAGING_REGION in selected:
            fixed = [v for v in selected if v != exams.CUSTOM_IMAGING_REGION]
            mod = view.imaging_modality
            modal = ExamSiteModal(
                view,
                fixed,
                [
                    (
                        "prefix",
                        mod,
                        f"{mod}要照哪個部位？（必填）",
                        "例如：右膝、左手腕、腰椎、甲狀腺、乳房…",
                    )
                ],
            )
            await interaction.response.send_modal(modal)
            return

        await view.execute_order(interaction, selected)


class _ExamCategorySelect(discord.ui.Select):
    def __init__(self, selected_category: str) -> None:
        options = [
            discord.SelectOption(label=cat, value=cat, default=(cat == selected_category))
            for cat in exams.EXAM_CATEGORIES.keys()
        ]
        super().__init__(
            placeholder="先選擇檢查分類…",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ExamOrderView = self.view  # type: ignore[assignment]
        new_cat = self.values[0]
        view.switch_category(new_cat)
        if new_cat == exams.IMAGING_CATEGORY:
            msg = (
                f"🩻 **{view.imaging_modality}照哪裡？**"
                f"先選擇影像模式，再挑選 1–{exams.MAX_EXAMS_PER_ORDER} 個部位（不扣問診次數）："
            )
        else:
            msg = (
                f"🧪 請從「**{new_cat}**」挑選最多 {exams.MAX_EXAMS_PER_ORDER} 項檢查"
                "（不扣問診次數）："
            )
        await interaction.response.edit_message(content=msg, view=view)


class ExamOrderView(discord.ui.View):
    def __init__(
        self,
        game: engine.DiseaseGame,
        on_update_panel: Callable[[discord.Interaction, engine.DiseaseGame], object],
        initial_category: Optional[str] = None,
    ) -> None:
        super().__init__(timeout=180)
        self.game = game
        self.on_update_panel = on_update_panel
        self.category = initial_category or next(iter(exams.EXAM_CATEGORIES.keys()))
        self.imaging_modality = exams.IMAGING_MODALITIES[0]
        self._rebuild()

    def _rebuild(self) -> None:
        self.clear_items()
        self.add_item(_ExamCategorySelect(self.category))
        if self.category == exams.IMAGING_CATEGORY:
            self.add_item(_ImagingModalitySelect(self.imaging_modality))
            self.add_item(_ImagingRegionSelect(self.imaging_modality))
        else:
            self.add_item(_ExamItemSelect(self.category))

    def switch_category(self, category: str) -> None:
        self.category = category
        self._rebuild()

    def switch_imaging_modality(self, modality: str) -> None:
        self.imaging_modality = modality
        self._rebuild()

    async def _run_order_and_send(
        self, interaction: discord.Interaction, chosen: List[str]
    ) -> None:
        async with self.game.lock:
            if self.game.status != "playing":
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="開立檢查報告中"):
                    results = await engine.order_exams(self.game, chosen)
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ 開檢查失敗：{err}", ephemeral=True)
                return

            self.game.record_participant(
                interaction.user.id,
                interaction.user.display_name,
                interaction.user.mention,
                exams_count=len(results),
            )
            embeds, files = build_exam_report_payload(
                self.game, results, interaction.user.display_name
            )
            if interaction.channel is not None:
                await interaction.channel.send(embeds=embeds, files=files)
            await self.on_update_panel(interaction, self.game)

    async def execute_order(self, interaction: discord.Interaction, chosen: List[str]) -> None:
        if self.game.status != "playing":
            await interaction.response.edit_message(content="這場看診已經結束了。", view=None)
            return

        await interaction.response.edit_message(
            content=f"⏳ 正在開立檢查：**{'、'.join(chosen)}**…",
            view=None,
        )
        await self._run_order_and_send(interaction, chosen)

    async def execute_order_from_modal(
        self, interaction: discord.Interaction, chosen: List[str]
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return

        await interaction.response.send_message(
            f"⏳ 正在開立檢查：**{'、'.join(chosen)}**…",
            ephemeral=True,
        )
        await self._run_order_and_send(interaction, chosen)


async def execute_intervention_turn(
    channel: Optional[discord.abc.Messageable],
    game: engine.DiseaseGame,
    active_games: Dict[int, engine.DiseaseGame],
    *,
    guild_id: int,
    orderer_id: int,
    orderer_name: str,
    orderer_mention: str,
    order_text: str,
    surgeons: List[Dict[str, object]],
    send_fn: Callable[..., Awaitable[object]],
) -> None:
    """統一執行手術／處置醫囑並結算死亡、治癒、出院或繼續看診。"""
    async with game.lock:
        if game.status != "playing":
            return
        try:
            async with LocalLLMProgress(channel=channel, label="手術室執行醫囑評估中"):
                turn = await engine.perform_intervention(
                    game,
                    order_text,
                    orderer_name,
                    surgeons=surgeons,
                )
        except llm.LLMError as err:
            if channel is not None:
                await channel.send(f"❌ 執行手術失敗：{err}")
            return

        game.record_participant(
            orderer_id,
            orderer_name,
            orderer_mention,
            interventions=1,
        )
        for s in turn.surgeons:
            sid = int(s.get("user_id") or 0)
            if sid and sid != orderer_id:
                game.record_participant(
                    sid,
                    str(s.get("display_name") or "執刀醫師"),
                    str(s.get("mention") or f"<@{sid}>"),
                    surgeries=1,
                )

        reply_embed = build_patient_reply_embed(
            game,
            orderer_name,
            order_text,
            turn,
            is_intervention=True,
        )

        if turn.died:
            active_games.pop(game.channel_id, None)
            settled = settle_game_records(
                game,
                primary_user_id=orderer_id,
                primary_name=orderer_name,
                primary_mention=orderer_mention,
            )
            death_embed = build_result_embed(
                game,
                actor_mention=orderer_mention,
                death_surgeon_mentions=list(settled["death_surgeon_mentions"]),
                hippocratic=settled.get("hippocratic"),  # type: ignore[arg-type]
            )
            eff_guild = guild_id or game.guild_id or 0
            transfer_view = build_death_transfer_view(
                game,
                eff_guild,
                orderer_id,
                orderer_name,
            )
            if transfer_view is not None:
                await send_fn(embeds=[reply_embed, death_embed], view=transfer_view)
            else:
                await send_fn(embeds=[reply_embed, death_embed])
            schedule_death_notify(channel, game, eff_guild, orderer_id, orderer_name)
        elif turn.cured:
            active_games.pop(game.channel_id, None)
            settled = settle_game_records(
                game,
                primary_user_id=orderer_id,
                primary_name=orderer_name,
                primary_mention=orderer_mention,
            )
            result_embed = build_result_embed(
                game,
                actor_mention=orderer_mention,
                points=int(settled["points"]),
                bonuses=list(settled["bonuses"]),
                rank=settled["rank"],  # type: ignore[arg-type]
                total_score=settled["total_score"],  # type: ignore[arg-type]
                assist_mentions=list(settled["assist_mentions"]),
                surgeon_assist_mentions=list(settled["surgeon_assist_mentions"]),
                hippocratic=settled.get("hippocratic"),  # type: ignore[arg-type]
                parole_updates=settled.get("parole_updates"),  # type: ignore[arg-type]
            )
            await send_fn(embeds=[reply_embed, result_embed])
        elif turn.discharged:
            active_games.pop(game.channel_id, None)
            settle_game_records(
                game,
                primary_user_id=orderer_id,
                primary_name=orderer_name,
                primary_mention=orderer_mention,
            )
            result_embed = build_result_embed(game, actor_mention=orderer_mention)
            await send_fn(embeds=[reply_embed, result_embed])
        else:
            if game.permanent_harm_reasons and not game.permanent_harm_by_id:
                game.permanent_harm_by_id = orderer_id
            await send_fn(embed=reply_embed)

        await refresh_chart_message(channel, game)


class SurgeryConsentView(discord.ui.View):
    """被 tag 執刀同意書：被點名的醫師必須按「✅ 同意接刀」才會進手術室並分擔責任！"""

    def __init__(
        self,
        game: engine.DiseaseGame,
        active_games: Dict[int, engine.DiseaseGame],
        *,
        guild_id: int,
        orderer_id: int,
        orderer_name: str,
        orderer_mention: str,
        order_text: str,
        surgeons: List[Dict[str, object]],
    ) -> None:
        super().__init__(timeout=120)
        self.game = game
        self.active_games = active_games
        self.guild_id = guild_id
        self.orderer_id = orderer_id
        self.orderer_name = orderer_name
        self.orderer_mention = orderer_mention
        self.order_text = order_text
        self.surgeons = [dict(s) for s in surgeons]
        # user_id -> "pending" | "accepted" | "declined"
        self.responses: Dict[int, str] = {int(s["user_id"]): "pending" for s in self.surgeons}
        self.resolved = False
        self._sync_buttons()

    def _accepted_surgeons(self) -> List[Dict[str, object]]:
        return [s for s in self.surgeons if self.responses.get(int(s["user_id"])) == "accepted"]

    def _pending_ids(self) -> List[int]:
        return [uid for uid, st in self.responses.items() if st == "pending"]

    def _sync_buttons(self) -> None:
        has_accepted = bool(self._accepted_surgeons())
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                if self.resolved:
                    child.disabled = True
                elif child.custom_id == "surgery:start_now":
                    child.disabled = not has_accepted

    def build_embed(self, status_note: str = "") -> discord.Embed:
        status_icons = {"pending": "⏳ 等待同意", "accepted": "✅ 已同意接刀", "declined": "❌ 拒絕背鍋"}
        lines = [
            f"• {s['mention']} — {status_icons.get(self.responses.get(int(s['user_id']), 'pending'), '⏳')}"
            for s in self.surgeons
        ]
        if self.resolved:
            color = discord.Color.green() if self._accepted_surgeons() else discord.Color.dark_grey()
        else:
            color = discord.Color.orange()
        embed = discord.Embed(
            title="🩸 手術執刀同意書（需被點名醫師同意！）",
            description=(
                f"👨‍⚕️ **主責下令醫師**：{self.orderer_mention}\n"
                f"🔪 **擬執行手術／處置**：**「{self.order_text}」**\n"
                f"🏥 **對象病患**：{self.game.case.name}（病歷 `{self.game.case.case_no}`）\n\n"
                "**被點名執刀醫師簽署狀態**：\n" + "\n".join(lines)
            ),
            color=color,
        )
        embed.add_field(
            name="⚖️ 執刀權利與連帶責任告知",
            value=(
                f"• 成功對症治癒：執刀醫師獲 **+{engine.SURGEON_ASSIST_POINTS} 執刀分**！\n"
                "• 醫死病患／出事：執刀醫師列為**醫療糾紛共同被告**，連帶分攤 **50% 罰款／吊照／刑期**！"
            ),
            inline=False,
        )
        embed.set_footer(
            text=status_note or "請被點名醫師於 2 分鐘內點擊「✅ 同意接刀」或「❌ 拒絕背鍋」！"
        )
        return embed

    async def _execute_with_accepted(self, interaction: discord.Interaction, note: str) -> None:
        self.resolved = True
        self._sync_buttons()
        accepted = self._accepted_surgeons()
        await interaction.response.edit_message(embed=self.build_embed(note), view=self)
        if interaction.channel is None or self.game.status != "playing":
            return
        await execute_intervention_turn(
            interaction.channel,
            self.game,
            self.active_games,
            guild_id=self.guild_id,
            orderer_id=self.orderer_id,
            orderer_name=self.orderer_name,
            orderer_mention=self.orderer_mention,
            order_text=self.order_text,
            surgeons=accepted,
            send_fn=interaction.channel.send,
        )

    @discord.ui.button(label="同意接刀", emoji="✅", style=discord.ButtonStyle.success, custom_id="surgery:accept", row=0)
    async def accept_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.resolved:
            await interaction.response.send_message("這份執刀同意書已經處理完畢囉！", ephemeral=True)
            return
        if self.game.status != "playing":
            self.resolved = True
            self._sync_buttons()
            await interaction.response.edit_message(embed=self.build_embed("本場看診已經結束。"), view=self)
            return
        uid = interaction.user.id
        if uid not in self.responses:
            await interaction.response.send_message("你不是這場手術被點名的執刀醫師喔！", ephemeral=True)
            return
        blocked = format_sanction_block_message(uid, clinic_mode=self.game.clinic_mode)
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return

        self.responses[uid] = "accepted"
        if not self._pending_ids():
            await self._execute_with_accepted(interaction, "✅ 執刀醫師皆已簽署同意，立刻推進手術室開刀！")
        else:
            self._sync_buttons()
            await interaction.response.edit_message(
                embed=self.build_embed(f"✅ {interaction.user.display_name} 已同意接刀！等待其他醫師或由下令者點「立即開刀」。"),
                view=self,
            )

    @discord.ui.button(label="拒絕背鍋", emoji="❌", style=discord.ButtonStyle.danger, custom_id="surgery:decline", row=0)
    async def decline_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.resolved:
            await interaction.response.send_message("這份執刀同意書已經處理完畢囉！", ephemeral=True)
            return
        uid = interaction.user.id
        if uid not in self.responses:
            await interaction.response.send_message("你不是這場手術被點名的執刀醫師喔！", ephemeral=True)
            return

        self.responses[uid] = "declined"
        if not self._pending_ids():
            if self._accepted_surgeons():
                await self._execute_with_accepted(
                    interaction,
                    f"🩸 部分醫師拒絕，改由已同意的執刀醫師執行手術！",
                )
            else:
                self.resolved = True
                self._sync_buttons()
                await interaction.response.edit_message(
                    embed=self.build_embed("❌ 所有被點名醫師皆拒絕背鍋！本次揪人動刀已取消。"),
                    view=self,
                )
        else:
            self._sync_buttons()
            await interaction.response.edit_message(
                embed=self.build_embed(f"❌ {interaction.user.display_name} 拒絕接刀！等待其餘醫師回應…"),
                view=self,
            )

    @discord.ui.button(label="立即開刀（由已同意者執刀）", emoji="🔪", style=discord.ButtonStyle.primary, custom_id="surgery:start_now", row=0)
    async def start_now_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.resolved:
            await interaction.response.send_message("這份執刀同意書已經處理完畢囉！", ephemeral=True)
            return
        if interaction.user.id != self.orderer_id:
            await interaction.response.send_message("只有發起手術的主責醫師可以提前開刀喔！", ephemeral=True)
            return
        if not self._accepted_surgeons():
            await interaction.response.send_message("目前還沒有任何被點名醫師同意接刀喔！", ephemeral=True)
            return
        await self._execute_with_accepted(interaction, "🔪 主責醫師決定不再等待，由已同意執刀者立刻動刀！")

    @discord.ui.button(label="取消手術", emoji="🚫", style=discord.ButtonStyle.secondary, custom_id="surgery:cancel", row=0)
    async def cancel_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.resolved:
            await interaction.response.send_message("這份執刀同意書已經處理完畢囉！", ephemeral=True)
            return
        if interaction.user.id != self.orderer_id:
            await interaction.response.send_message("只有發起手術的主責醫師可以取消喔！", ephemeral=True)
            return
        self.resolved = True
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.build_embed(f"🚫 {self.orderer_name} 已自行取消本次揪人動刀。"),
            view=self,
        )


class InterventionModal(discord.ui.Modal):
    """直接對病人下達手術、用藥或其他處置醫囑（有指定執刀醫師時先送出同意書，需被點名者同意才開刀）。"""

    def __init__(
        self,
        game: engine.DiseaseGame,
        active_games: Dict[int, engine.DiseaseGame],
        on_update_panel: Callable[[discord.Interaction, engine.DiseaseGame], object],
        *,
        surgeons: Optional[List[Dict[str, object]]] = None,
    ) -> None:
        self.surgeons = list(surgeons or [])
        if self.surgeons:
            s_names = "、".join(str(s["display_name"]) for s in self.surgeons)
            title = f"揪人動刀（邀請：{s_names}）"[:45]
        else:
            title = "執行手術／處置醫囑"
        super().__init__(title=title)
        self.game = game
        self.active_games = active_games
        self.on_update_panel = on_update_panel
        self.add_item(
            discord.ui.InputText(
                label="要執行什麼手術、用藥或處置？（病人會無條件照做）",
                placeholder="例如：緊急開腹切闌尾、右腿截肢手術、開顱手術、靜脈注射抗生素…",
                max_length=120,
                required=True,
                style=discord.InputTextStyle.short,
            )
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        order_text = (self.children[0].value or "").strip()
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return

        # 若有指定其他執刀醫師，先在頻道發送「執刀同意書」，需對方按「✅ 同意接刀」才開刀！
        if self.surgeons:
            consent_view = SurgeryConsentView(
                self.game,
                self.active_games,
                guild_id=interaction.guild_id or self.game.guild_id or 0,
                orderer_id=interaction.user.id,
                orderer_name=interaction.user.display_name,
                orderer_mention=interaction.user.mention,
                order_text=order_text,
                surgeons=self.surgeons,
            )
            ping_str = " ".join(str(s["mention"]) for s in self.surgeons)
            await interaction.response.send_message(
                content=f"🩸 {ping_str}，{interaction.user.mention} 邀請你幫忙執刀「**{order_text}**」！要接刀嗎？",
                embed=consent_view.build_embed(),
                view=consent_view,
            )
            return

        await interaction.response.defer()
        await execute_intervention_turn(
            interaction.channel,
            self.game,
            self.active_games,
            guild_id=interaction.guild_id or self.game.guild_id or 0,
            orderer_id=interaction.user.id,
            orderer_name=interaction.user.display_name,
            orderer_mention=interaction.user.mention,
            order_text=order_text,
            surgeons=[],
            send_fn=interaction.followup.send,
        )


class SurgeryTeamView(discord.ui.View):
    """挑選 1–4 位要一起動刀／指派執刀的醫師，選完立刻彈出手術醫囑視窗！"""

    def __init__(
        self,
        game: engine.DiseaseGame,
        active_games: Dict[int, engine.DiseaseGame],
        on_update_panel: Callable[[discord.Interaction, engine.DiseaseGame], object],
    ) -> None:
        super().__init__(timeout=120)
        self.game = game
        self.active_games = active_games
        self.on_update_panel = on_update_panel

    @discord.ui.user_select(
        placeholder="選擇 1–4 位要指派執刀／協同動刀的醫師（機器人會自動忽略）…",
        min_values=1,
        max_values=4,
    )
    async def pick_surgeons(
        self, select: discord.ui.Select, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        picked: List[Dict[str, object]] = []
        skipped_sanctioned: List[str] = []
        for member in select.values:
            if getattr(member, "bot", False):
                continue
            if member.id == interaction.user.id:
                continue
            if format_sanction_block_message(member.id, clinic_mode=self.game.clinic_mode):
                skipped_sanctioned.append(member.display_name)
                continue
            picked.append(
                {
                    "user_id": member.id,
                    "display_name": member.display_name,
                    "mention": member.mention,
                }
            )
        if not picked:
            extra = (
                f"（{'、'.join(skipped_sanctioned)} 目前入獄服刑或遭吊銷執照中，無法在此診間動刀！）"
                if skipped_sanctioned
                else "（請選擇至少一位非機器人且非本人的隊友，或直接按「🔪 手術／處置」獨自操刀！）"
            )
            await interaction.response.send_message(f"⚠️ 沒有可指派的執刀醫師！{extra}", ephemeral=True)
            return

        modal = InterventionModal(
            self.game,
            self.active_games,
            self.on_update_panel,
            surgeons=picked,
        )
        await interaction.response.send_modal(modal)


class GiveUpConfirmView(discord.ui.View):
    def __init__(
        self,
        game: engine.DiseaseGame,
        active_games: Dict[int, engine.DiseaseGame],
        on_update_panel: Callable[[discord.Interaction, engine.DiseaseGame], object],
    ) -> None:
        super().__init__(timeout=60)
        self.game = game
        self.active_games = active_games
        self.on_update_panel = on_update_panel

    @discord.ui.button(label="確定放棄並公布答案", style=discord.ButtonStyle.danger)
    async def confirm_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.edit_message(content="這場看診已經結束了。", view=None)
            return

        await interaction.response.edit_message(content="已放棄本場看診。", view=None)
        async with self.game.lock:
            if self.game.status != "playing":
                return
            self.game.status = "gave_up"
            self.active_games.pop(self.game.channel_id, None)
            settle_game_records(
                self.game,
                primary_user_id=interaction.user.id,
                primary_name=interaction.user.display_name,
                primary_mention=interaction.user.mention,
            )
            if interaction.channel is not None:
                await interaction.channel.send(embed=build_result_embed(self.game))
            await self.on_update_panel(interaction, self.game)

    @discord.ui.button(label="取消", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content="已取消，繼續看診！", view=None)


class _VoteOptionButton(discord.ui.Button):
    def __init__(self, idx: int, label_text: str) -> None:
        emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
        super().__init__(
            label=label_text[:70],
            emoji=emojis[idx] if idx < len(emojis) else "🔹",
            style=discord.ButtonStyle.primary,
            row=0 if idx < 2 else 1,
        )
        self.option_idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ConsultationVoteView = self.view  # type: ignore[assignment]
        await view.cast_vote(interaction, self.option_idx)


class ConsultationVoteView(discord.ui.View):
    """多人會診即時投票面板（最多 4 個選項，支援即時改票與結束投票）。"""

    def __init__(
        self,
        game: engine.DiseaseGame,
        topic: str,
        options: List[str],
        starter_name: str,
    ) -> None:
        super().__init__(timeout=600)
        self.game = game
        self.topic = topic
        self.options = options[:4]
        self.starter_name = starter_name
        # user_id -> (option_idx, display_name)
        self.votes: Dict[int, Tuple[int, str]] = {}
        self.closed = False

        for idx, opt in enumerate(self.options):
            self.add_item(_VoteOptionButton(idx, opt))

        close_btn = discord.ui.Button(
            label="結束投票",
            emoji="🔒",
            style=discord.ButtonStyle.secondary,
            row=2,
        )
        close_btn.callback = self._close_callback  # type: ignore[assignment]
        self.add_item(close_btn)

    def build_embed(self) -> discord.Embed:
        total = len(self.votes)
        emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
        lines: List[str] = []
        for idx, opt in enumerate(self.options):
            voters = [name for oidx, name in self.votes.values() if oidx == idx]
            cnt = len(voters)
            pct = round(cnt / total * 100) if total > 0 else 0
            bar = _progress_bar(cnt, total, width=8) if total > 0 else "░" * 8
            voter_str = f"（{'、'.join(voters[:8])}）" if voters else ""
            lines.append(f"{emojis[idx]} **{opt}**\n`{bar}` **{cnt}** 票（{pct}%）{voter_str}")

        status_str = "🔒 投票已結束" if self.closed else "點下方按鈕即可投票或改票！"
        embed = discord.Embed(
            title=f"🗳️ 會診投票｜{self.topic}",
            description="\n\n".join(lines),
            color=discord.Color.dark_grey() if self.closed else discord.Color.blurple(),
        )
        embed.set_footer(
            text=f"發起醫師：{self.starter_name}｜目前共 {total} 人投票｜{status_str}"
        )
        return embed

    async def cast_vote(self, interaction: discord.Interaction, option_idx: int) -> None:
        if self.closed:
            await interaction.response.send_message("這場會診投票已經結束囉！", ephemeral=True)
            return
        self.votes[interaction.user.id] = (option_idx, interaction.user.display_name)
        self.game.record_participant(
            interaction.user.id,
            interaction.user.display_name,
            interaction.user.mention,
        )
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _close_callback(self, interaction: discord.Interaction) -> None:
        if self.closed:
            await interaction.response.send_message("投票已經結束了。", ephemeral=True)
            return
        self.closed = True
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class ConsultationVoteModal(discord.ui.Modal):
    """發起多人會診投票視窗。"""

    def __init__(self, game: engine.DiseaseGame) -> None:
        super().__init__(title="發起團隊會診投票")
        self.game = game
        self.add_item(
            discord.ui.InputText(
                label="投票主題（例如：最可能的診斷／下一步做什麼？）",
                placeholder="例如：大家覺得是哪個病？／要不要直接開刀？",
                value="下一步會診決議",
                max_length=60,
                required=True,
                style=discord.InputTextStyle.short,
            )
        )
        self.add_item(
            discord.ui.InputText(
                label="選項（每行一個，2 至 4 個）",
                placeholder="急性心肌梗塞\n主動脈剝離\n先照胸部電腦斷層\n直接送手術室開刀",
                max_length=250,
                required=True,
                style=discord.InputTextStyle.long,
            )
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        topic = (self.children[0].value or "").strip() or "會診決議"
        raw_opts = [ln.strip() for ln in (self.children[1].value or "").splitlines() if ln.strip()]
        options: List[str] = []
        for opt in raw_opts:
            if opt not in options:
                options.append(opt)
        if len(options) < 2:
            await interaction.response.send_message(
                "⚠️ 請至少輸入 2 個選項（每行一個）！", ephemeral=True
            )
            return

        self.game.record_participant(
            interaction.user.id,
            interaction.user.display_name,
            interaction.user.mention,
        )
        vote_view = ConsultationVoteView(
            self.game, topic, options[:4], interaction.user.display_name
        )
        await interaction.response.send_message(
            content=f"📢 {interaction.user.mention} 發起了團隊會診投票，大家快來表決！",
            embed=vote_view.build_embed(),
            view=vote_view,
        )


class ClinicControlView(discord.ui.View):
    """附掛在病歷卡片上的主要操作按鈕列。"""

    def __init__(
        self,
        game: engine.DiseaseGame,
        active_games: Dict[int, engine.DiseaseGame],
    ) -> None:
        super().__init__(timeout=engine.IDLE_TIMEOUT_MINUTES * 60 + 300)
        self.game = game
        self.active_games = active_games
        self.sync_button_states()

    def sync_button_states(self) -> None:
        over = self.game.status != "playing"
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                if child.custom_id == "caibing:summary":
                    child.disabled = False
                elif child.custom_id == "caibing:chief":
                    child.disabled = over or self.game.hints_left <= 0
                    child.label = (
                        "主任也沒招了" if self.game.hints_left <= 0 else f"打給劉主任（{self.game.hints_left}）"
                    )
                elif child.custom_id == "caibing:diagnose":
                    child.disabled = over
                    child.label = f"下診斷（剩 {self.game.guesses_left} 次）"
                else:
                    child.disabled = over

    async def refresh_panel(self, interaction: discord.Interaction, game: engine.DiseaseGame) -> None:
        await refresh_chart_message(interaction.channel, game)

    @discord.ui.button(label="開檢查", emoji="🩺", style=discord.ButtonStyle.primary, custom_id="caibing:exam", row=0)
    async def exam_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        view = ExamOrderView(self.game, self.refresh_panel)
        await interaction.response.send_message(
            f"🧪 請選擇分類並挑選最多 {exams.MAX_EXAMS_PER_ORDER} 項檢查（開檢查不扣問診次數）：",
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(label="下診斷", emoji="📝", style=discord.ButtonStyle.success, custom_id="caibing:diagnose", row=0)
    async def diagnose_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        modal = DiagnosisModal(self.game, self.active_games, self.refresh_panel)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="打給劉主任", emoji="📞", style=discord.ButtonStyle.secondary, custom_id="caibing:chief", row=0)
    async def chief_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        if self.game.hints_left <= 0:
            await interaction.response.send_message("劉主任已經把能給的提示都說完囉！", ephemeral=True)
            return

        await interaction.response.defer()
        async with self.game.lock:
            if self.game.status != "playing":
                await interaction.followup.send("這場看診已經結束了。", ephemeral=True)
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="聯繫劉主任會診中"):
                    hint = await engine.ask_chief_liu(
                        self.game, caller_name=interaction.user.display_name
                    )
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ {err}", ephemeral=True)
                return

            self.game.record_participant(
                interaction.user.id,
                interaction.user.display_name,
                interaction.user.mention,
                chief_calls=1,
            )
            await interaction.followup.send(
                embed=build_chief_embed(self.game, hint, interaction.user.display_name)
            )
            await self.refresh_panel(interaction, self.game)

    @discord.ui.button(label="病歷摘要", emoji="📋", style=discord.ButtonStyle.secondary, custom_id="caibing:summary", row=0)
    async def summary_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        embed = build_chart_embed(self.game)
        if self.game.history:
            recent_lines: List[str] = []
            for item in self.game.history[-8:]:
                role = item["role"]
                content = item["content"].replace("\n", " ")
                if len(content) > 100:
                    content = content[:97] + "…"
                prefix = {
                    "user": "🩺",
                    "assistant": "🗣️",
                    "chief": "📞",
                    "exam": "🧪",
                    "intervention": "🔪",
                }.get(role, "•")
                recent_lines.append(f"{prefix} {content}")
            embed.add_field(name="最近紀錄", value="\n".join(recent_lines)[:1000], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="放棄", emoji="🏳️", style=discord.ButtonStyle.danger, custom_id="caibing:giveup", row=0)
    async def giveup_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        confirm_view = GiveUpConfirmView(self.game, self.active_games, self.refresh_panel)
        await interaction.response.send_message(
            "確定要放棄這位病人並直接公布答案嗎？",
            view=confirm_view,
            ephemeral=True,
        )

    @discord.ui.button(label="手術／處置", emoji="🔪", style=discord.ButtonStyle.secondary, custom_id="caibing:intervene", row=1)
    async def intervene_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        modal = InterventionModal(self.game, self.active_games, self.refresh_panel)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="揪人動刀", emoji="🩸", style=discord.ButtonStyle.danger, custom_id="caibing:team_surgery", row=1)
    async def team_surgery_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        blocked = format_sanction_block_message(
            interaction.user.id, clinic_mode=self.game.clinic_mode
        )
        if blocked:
            await interaction.response.send_message(blocked, ephemeral=True)
            return
        view = SurgeryTeamView(self.game, self.active_games, self.refresh_panel)
        await interaction.response.send_message(
            "🩸 請挑選要指派執刀或一起動刀的醫師（也可直接 `@機器人 @人名 切盲腸`）：\n"
            "⚠️ 提醒：治癒成功執刀者拿 **+10 分**；但若把病人治死，**動刀的人也會列為醫療糾紛共同被告扛連帶責任！**",
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(label="會診投票", emoji="🗳️", style=discord.ButtonStyle.secondary, custom_id="caibing:vote", row=1)
    async def vote_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這場看診已經結束了。", ephemeral=True)
            return
        modal = ConsultationVoteModal(self.game)
        await interaction.response.send_modal(modal)


async def refresh_chart_message(
    channel: Optional[discord.abc.Messageable],
    game: engine.DiseaseGame,
) -> None:
    """更新病歷主卡片 Embed 與按鈕狀態。"""
    view = game.panel_view
    if isinstance(view, ClinicControlView):
        view.sync_button_states()
    if not game.panel_message_id or channel is None or not hasattr(channel, "fetch_message"):
        return
    try:
        msg = await channel.fetch_message(game.panel_message_id)
        await msg.edit(
            embed=build_chart_embed(game),
            view=view if isinstance(view, discord.ui.View) else None,
        )
    except discord.HTTPException:
        pass


def build_hippocratic_embed(guild_id: int, guild_name: str = "本院") -> discord.Embed:
    """建構全院「🏛️ 希波克拉底誓言挑戰」與醫師處分現況 Embed。"""
    oath = db.get_hippocratic_streak(guild_id)
    cur = int(oath.get("current_streak") or 0)
    best = int(oath.get("best_streak") or 0)
    last_doc = str(oath.get("last_doctor_name") or "")
    breaker = str(oath.get("last_breaker_name") or "")
    broken_streak = int(oath.get("last_broken_streak") or 0)
    broken_reason = str(oath.get("last_broken_reason") or "")

    color = discord.Color.gold() if cur >= 5 else (discord.Color.teal() if cur > 0 else discord.Color.dark_grey())
    embed = discord.Embed(
        title=f"🏛️ 希波克拉底誓言挑戰｜{guild_name}",
        description=(
            "全院共同累積連續存活人數！\n"
            "• **+1 條件**：於一般門診正確診斷或對症治癒本次主疾病（趕回家不算、放棄／猜錯用盡不加分）。\n"
            "• **歸零條件**：只要院內**任何一位醫師把病人弄死**，全院連續存活進度立刻歸零！"
        ),
        color=color,
    )
    embed.add_field(
        name="📈 當前全院連續存活",
        value=f"**`{cur}` 人**" + (f"（最新守護者：**{last_doc}**）" if cur > 0 and last_doc else ""),
        inline=True,
    )
    embed.add_field(
        name="🏆 全院歷史最高紀錄",
        value=f"**`{best}` 人**",
        inline=True,
    )

    if breaker:
        shame = (
            f"💀 **{breaker}** 終結了全院 `{broken_streak}` 連勝紀錄\n"
            f"🪦 死因：{broken_reason or '醫療事故致死'}"
            if broken_streak > 0
            else f"💀 **{breaker}**（近期醫療事故：{broken_reason or '病患不治'}）"
        )
        embed.add_field(name="🚨 誓言破功警示板", value=shame[:1000], inline=False)

    sanctions = db.list_active_sanctions(limit=10)
    if sanctions:
        s_lines = []
        for s in sanctions:
            icon = "⛓️ 服刑中（限監獄診所）" if s["status"] == "jailed" else "🚫 吊銷執照中"
            s_lines.append(
                f"• **{s['username']}** — {icon}｜剩餘約 `{s['remaining_minutes']}` 分鐘（案號 `C{s['case_id']}`）"
            )
        embed.add_field(
            name="⚖️ 目前受處分醫師名單",
            value="\n".join(s_lines)[:1000],
            inline=False,
        )
    else:
        embed.add_field(
            name="⚖️ 目前受處分醫師名單",
            value="✨ 本院目前無醫師入獄或遭吊銷執照，醫德一片祥和！",
            inline=False,
        )
    embed.set_footer(text="輸入 /guess_disease 守護連勝｜入獄醫師請前往 /prison_clinic｜吊照請用 /license_exam")
    return embed


class _LicenseOptionButton(discord.ui.Button):
    def __init__(self, idx: int, label_text: str) -> None:
        letters = ["🇦", "🇧", "🇨", "🇩"]
        super().__init__(
            label=f"{chr(65 + idx)}. {label_text[:72]}",
            emoji=letters[idx],
            style=discord.ButtonStyle.primary,
            row=idx // 2,
        )
        self.opt_idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        view: LicenseExamView = self.view  # type: ignore[assignment]
        await view.answer(interaction, self.opt_idx)


class LicenseExamView(discord.ui.View):
    """衛福部醫師執照復照補考（4 選 1 互動測驗）。"""

    def __init__(self, target_user_id: int, question_data: Dict[str, object]) -> None:
        super().__init__(timeout=180)
        self.target_user_id = int(target_user_id)
        self.question_data = question_data
        self.answered = False
        options = list(question_data.get("options") or [])
        for idx, opt in enumerate(options[:4]):
            self.add_item(_LicenseOptionButton(idx, str(opt)))

    def build_embed(self) -> discord.Embed:
        options = list(self.question_data.get("options") or [])
        opt_lines = [f"**{chr(65 + i)}.** {opt}" for i, opt in enumerate(options[:4])]
        embed = discord.Embed(
            title="📋 衛福部醫師執照復照補考",
            description=f"**考題**：\n{self.question_data.get('question', '')}\n\n" + "\n".join(opt_lines),
            color=discord.Color.blue(),
        )
        embed.set_footer(text="答對即可立即恢復醫師執照！答錯須冷卻 2 分鐘後重考。")
        return embed

    async def answer(self, interaction: discord.Interaction, chosen_idx: int) -> None:
        if interaction.user.id != self.target_user_id:
            await interaction.response.send_message("這份考卷不是你的喔！請自己輸入 `/license_exam`。", ephemeral=True)
            return
        if self.answered:
            await interaction.response.send_message("這份考卷已經交卷囉！", ephemeral=True)
            return
        self.answered = True
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

        ans_idx = int(self.question_data.get("answer_idx", 0))
        explanation = str(self.question_data.get("explanation") or "")
        options = list(self.question_data.get("options") or [])
        correct_str = f"{chr(65 + ans_idx)}. {options[ans_idx]}" if 0 <= ans_idx < len(options) else ""

        if chosen_idx == ans_idx:
            db.restore_doctor_license(interaction.user.id)
            embed = discord.Embed(
                title="🎉 復照補考及格！醫師執照已立即恢復！",
                description=(
                    f"✅ 你的答案 `{chr(65 + chosen_idx)}` 完全正確！\n"
                    f"📖 **解析**：{explanation}\n\n"
                    "🩺 你現在可以重新使用 `/guess_disease` 執業看診了，這次千萬別再亂開刀囉！"
                ),
                color=discord.Color.green(),
            )
        else:
            db.record_license_exam_fail(interaction.user.id)
            embed = discord.Embed(
                title="❌ 補考不及格！請重新研讀醫學倫理！",
                description=(
                    f"你選了 `{chr(65 + chosen_idx)}`，正確答案是：**{correct_str}**\n"
                    f"📖 **解析**：{explanation}\n\n"
                    "⏳ 請冷卻 **2 分鐘** 後再次輸入 `/license_exam` 重考，或等待吊銷期滿自動復照。"
                ),
                color=discord.Color.red(),
            )
        await interaction.response.edit_message(embed=embed, view=self)
