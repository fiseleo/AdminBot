"""法醫驗屍／法醫海龜湯 Discord Embed、互動檢驗選單、結案視窗與跨科太平間移送按鈕。"""

from __future__ import annotations

from typing import Awaitable, Callable, Dict, List, Optional, Tuple

import discord

from caibing import llm
from caibing.progress import LocalLLMProgress
from . import cases, db, engine, exams

DISCLAIMER_TEXT = "⚖️ 本遊戲純屬法醫推理與科普娛樂，所有虛構案件與數值僅供教學推演。"


def _progress_bar(current: int, total: int, width: int = 8) -> str:
    if total <= 0:
        return "░" * width
    filled = max(0, min(width, round(current / total * width)))
    return "█" * filled + "░" * (width - filled)


def _format_team_roster(game: engine.ForensicGame) -> str:
    if not game.participants:
        return f"**{game.starter_name}**"
    ordered = sorted(
        game.participants.values(),
        key=lambda p: (-(p.questions + p.exams + p.chief_calls), p.display_name),
    )
    tags = [p.summary_tag() for p in ordered[:10]]
    suffix = f" 等共 {len(ordered)} 人" if len(ordered) > 10 else ""
    return "、".join(tags) + suffix


def build_case_embed(game: engine.ForensicGame) -> discord.Embed:
    case = game.case
    is_soup = game.game_mode == "soup"

    mode_badge = "🐢 法醫海龜湯" if is_soup else "🔪 硬核法醫驗屍"
    if case.source == "malpractice":
        source_tag = "🏥 猜病醫療事故移送"
    elif case.source == "ai":
        source_tag = "🤖 AI 即時出題"
    else:
        source_tag = "📁 法醫精選奇案庫"

    status_map = {
        "playing": ("🔎 鑑識偵辦中", discord.Color.dark_teal() if not is_soup else discord.Color.purple()),
        "won": ("✅ 破案結案", discord.Color.green()),
        "lost": ("❌ 次數耗盡", discord.Color.red()),
        "gave_up": ("🏳️ 已揭曉真相", discord.Color.dark_grey()),
    }
    status_label, color = status_map.get(game.status, ("🔎 鑑識偵辦中", discord.Color.dark_teal()))

    embed = discord.Embed(
        title=f"{mode_badge}｜案號 `{case.case_no}`《{case.title}》",
        description=(
            f"**死者**：{case.deceased_name}（{case.sex}，{case.age} 歲）｜"
            f"**類型**：{case.category}｜**難度**：{case.difficulty}\n"
            f"**來源**：{source_tag}｜**狀態**：{status_label}"
        ),
        color=color,
    )

    if is_soup:
        embed.add_field(
            name="🥣 海龜湯・湯面",
            value=f"「{case.soup_surface}」",
            inline=False,
        )
    else:
        embed.add_field(
            name="🚔 警方送驗簡報",
            value=f"「{case.discovery_scene}」",
            inline=False,
        )

    ordered_str = "、".join(f"`{e}`" for e in game.ordered_exams) if game.ordered_exams else "（尚未執行）"
    embed.add_field(
        name="📊 專案進度",
        value=(
            f"提問次數：**{game.questions_used}**（無上限）｜"
            f"結案機會：**{game.guesses_left} / {engine.MAX_GUESSES}**｜"
            f"主任提示：**{game.hints_left} / {engine.MAX_HINTS}**\n"
            f"已執行鑑識：{ordered_str}"
        ),
        inline=False,
    )

    embed.add_field(
        name=f"👥 專案鑑識團隊（{max(1, len(game.participants))} 人）",
        value=_format_team_roster(game),
        inline=False,
    )

    if game.wrong_guess_records:
        wrong_lines = [
            f"`{g}`" + (f"（{by}）" if by else "")
            for g, by in game.wrong_guess_records[-5:]
        ]
        embed.add_field(
            name="❌ 已排除的錯誤結論",
            value="、".join(wrong_lines),
            inline=False,
        )

    if game.status == "playing":
        if is_soup:
            embed.set_footer(
                text="💡 直接 @機器人 問是非題（例：@機器人 他是被人毒死的嗎？），也能點「🔬 執行鑑識／解剖」查證據，或按「🥣 還原海龜湯真相」破案！"
            )
        else:
            embed.set_footer(
                text="💡 直接 @機器人 詢問現場／法醫助理，或 @機器人 屍斑、開顱、血液毒物 快速開單；按「📝 提交驗屍結論」結案！"
            )
    else:
        embed.set_footer(text=DISCLAIMER_TEXT)
    return embed


def build_turn_reply_embed(
    game: engine.ForensicGame,
    speaker_name: str,
    question: str,
    turn: engine.ForensicTurnResult,
) -> discord.Embed:
    if game.game_mode == "soup":
        badge_map = {
            "yes": ("⭕ 是！", discord.Color.green()),
            "no": ("❌ 不是", discord.Color.red()),
            "irrelevant": ("➖ 無關", discord.Color.light_grey()),
            "both": ("⚖️ 是也不是", discord.Color.gold()),
            "close": ("🔥 非常接近！", discord.Color.orange()),
            "open": ("❓ 請改用是非題", discord.Color.blue()),
        }
        badge, color = badge_map.get(
            turn.soup_verdict or "irrelevant",
            ("➖ 無關", discord.Color.light_grey()),
        )
        embed = discord.Embed(
            title=f"🐢 海龜湯判定：{badge}",
            description=f"**{speaker_name} 提問**：{question}\n\n🎙️ **法醫主持人**：{turn.reply}",
            color=color,
        )
        embed.set_footer(text=f"第 {game.questions_used} 次提問｜覺得拼湊出真相了就按「🥣 還原海龜湯真相」！")
        return embed

    embed = discord.Embed(
        title=f"📋 專案助理回覆｜{game.case.deceased_name}（案號 {game.case.case_no}）",
        description=f"**{speaker_name} 法醫**：{question}\n\n🔎 **助理／刑警回報**：{turn.reply}",
        color=discord.Color.blue(),
    )
    embed.set_footer(text=f"第 {game.questions_used} 次詢問｜可按「🔬 執行鑑識／解剖」取得硬核數值與報告")
    return embed


def build_exam_report_embed(
    game: engine.ForensicGame,
    results: List[Tuple[str, str, bool]],
    ordered_by: str,
) -> discord.Embed:
    case = game.case
    blocks: List[str] = []
    total_abnormal = 0
    for exam_name, report_text, _ in results:
        total_abnormal += exams.count_key_findings(report_text)
        body = report_text.strip()
        if len(body) > 950:
            body = body[:940] + "…"
        blocks.append(f"**【{exam_name}】**\n```\n{body}\n```")

    color = discord.Color.orange() if total_abnormal > 0 else discord.Color.teal()
    embed = discord.Embed(
        title=f"🔬 法醫鑑識報告｜{case.deceased_name}（{case.sex}／{case.age} 歲）",
        description="\n".join(blocks),
        color=color,
    )
    abn_tag = f"⚠️ {total_abnormal} 處關鍵異常發現" if total_abnormal > 0 else "無顯著異常標記"
    embed.set_footer(
        text=f"執行法醫：{ordered_by}｜{abn_tag}｜↑偏高 ↓偏低 ＊關鍵異常（不扣結案次數）"
    )
    return embed


def build_chief_embed(
    game: engine.ForensicGame, hint_text: str, called_by: str
) -> discord.Embed:
    embed = discord.Embed(
        title="📞 主任法醫的指點",
        description=f"「{hint_text}」",
        color=discord.Color.gold(),
    )
    embed.set_footer(
        text=f"由 {called_by} 請示｜剩餘主任提示：{game.hints_left} / {engine.MAX_HINTS}"
    )
    return embed


def settle_forensic_records(
    game: engine.ForensicGame,
    *,
    primary_user_id: int,
    primary_name: str,
    primary_mention: str,
) -> Dict[str, object]:
    case = game.case
    game.record_participant(primary_user_id, primary_name, primary_mention)

    points = 0
    bonuses: List[str] = []
    rank: Optional[int] = None
    total_score: Optional[int] = None
    assist_mentions: List[str] = []
    is_soup = game.game_mode == "soup"
    is_mal = case.source == "malpractice"

    if is_mal and case.malpractice_meta and case.malpractice_meta.get("morgue_id"):
        db.mark_morgue_autopsied(int(case.malpractice_meta["morgue_id"]))

    if game.status == "won":
        points, bonuses = game.calculate_points()
        rank, total_score = db.record_game_result(
            primary_user_id,
            primary_name,
            case_no=case.case_no,
            won=True,
            points=points,
            cause_of_death=case.cause_of_death,
            is_soup=is_soup,
            is_malpractice=is_mal,
        )
        for uid, p in game.participants.items():
            if uid == primary_user_id:
                continue
            if p.questions > 0 or p.exams > 0 or p.chief_calls > 0:
                db.record_game_result(
                    uid,
                    p.display_name,
                    case_no=case.case_no,
                    won=False,
                    assisted=True,
                    points=engine.ASSIST_POINTS,
                    cause_of_death=case.cause_of_death,
                    is_soup=is_soup,
                    is_malpractice=is_mal,
                )
                assist_mentions.append(p.mention)
    else:
        for uid, p in game.participants.items():
            db.record_game_result(
                uid,
                p.display_name,
                case_no=case.case_no,
                won=False,
                points=0,
                cause_of_death=case.cause_of_death,
                is_soup=is_soup,
                is_malpractice=is_mal,
            )

    return {
        "points": points,
        "bonuses": bonuses,
        "rank": rank,
        "total_score": total_score,
        "assist_mentions": assist_mentions,
    }


def build_result_embed(
    game: engine.ForensicGame,
    *,
    actor_mention: Optional[str] = None,
    points: int = 0,
    bonuses: Optional[List[str]] = None,
    rank: Optional[int] = None,
    total_score: Optional[int] = None,
    assist_mentions: Optional[List[str]] = None,
) -> discord.Embed:
    case = game.case
    if game.status == "won":
        icon = "🥣" if game.game_mode == "soup" else "⚖️"
        title = f"{icon} 破案結案！死亡方式【{case.manner_of_death}】— {case.cause_of_death}"
        color = discord.Color.green()
        bonus_str = f"（{'、'.join(bonuses)}）" if bonuses else ""
        rank_line = (
            f"\n🏆 {actor_mention} 獲得 **{points}** 分{bonus_str}！"
            f"目前法醫總分：**{total_score}** 分（第 **#{rank}** 名）"
            if actor_mention and rank is not None
            else ""
        )
        assist_line = (
            f"\n🤝 協作鑑識隊友（各 +{engine.ASSIST_POINTS} 分）：{'、'.join(assist_mentions)}"
            if assist_mentions
            else ""
        )
        header = (
            f"案號 `{case.case_no}`《{case.title}》｜死者：**{case.deceased_name}**（{case.sex}，{case.age} 歲）\n"
            f"紀錄：提問 **{game.questions_used}** 次、鑑識 **{len(game.ordered_exams)}** 項、"
            f"結案提交 **{len(game.guesses)}** 次、主任提示 **{game.hints_used}** 次"
            f"{rank_line}{assist_line}"
        )
    elif game.status == "lost":
        title = f"📁 結案次數耗盡｜真相：【{case.manner_of_death}】{case.cause_of_death}"
        color = discord.Color.red()
        header = f"案號 `{case.case_no}`《{case.title}》｜死者：**{case.deceased_name}**（{case.sex}，{case.age} 歲）"
    else:
        title = f"🏳️ 專案封存揭曉｜真相：【{case.manner_of_death}】{case.cause_of_death}"
        color = discord.Color.dark_grey()
        header = f"案號 `{case.case_no}`《{case.title}》｜死者：**{case.deceased_name}**（{case.sex}，{case.age} 歲）"

    embed = discord.Embed(title=title, description=header, color=color)
    embed.add_field(
        name="🧩 完整案情還原（湯底與證據鏈）",
        value=case.truth_summary[:1000],
        inline=False,
    )
    if case.key_elements:
        embed.add_field(
            name="🔑 關鍵破案要素",
            value="\n".join(f"• {e}" for e in case.key_elements[:5]),
            inline=False,
        )
    if case.source == "malpractice" and case.malpractice_meta:
        meta = case.malpractice_meta
        embed.add_field(
            name="🏥 原始猜病門診醫療事故紀錄",
            value=(
                f"原本正確疾病：**{meta.get('original_diagnosis', '未知')}**\n"
                f"主責主治醫師：**{meta.get('doctor_name', '未知')}**\n"
                f"門診死亡宣告：{meta.get('death_reason', '未知')}"
            ),
            inline=False,
        )
    embed.set_footer(text=DISCLAIMER_TEXT)
    return embed


def build_help_embed() -> discord.Embed:
    embed = discord.Embed(
        title="🔪 法醫驗屍 × 🐢 法醫海龜湯 玩法說明",
        description=(
            "接手離奇命案與醫療事故遺體，透過硬核法醫鑑識數據或海龜湯是非提問，抽絲剝繭還原真相！\n"
            "• **🔪 硬核法醫驗屍模式**：開立體表相驗、系統解剖、毒物與玻璃體生化等報告，並 `@機器人` 詢問現場／助理，最後提交 **死亡方式（他殺／意外／自殺／自然死）＋直接死因**。\n"
            "• **🐢 法醫海龜湯模式**：給出詭異「湯面」，大家直接 `@機器人` 問是非題（主持人回 ⭕是 / ❌否 / ➖無關 / 🔥接近），同時也能開法醫檢驗查實證，最後按「🥣 還原海龜湯真相」喝湯破案！\n"
            "• **🏥 跨科彩蛋（太平間移送）**：在 `/guess_disease` 猜病裡被醫師亂開刀醫死的病人，會自動建檔送進太平間！點死亡卡片上的 `⚰️ 送往法醫室驗屍` 或用 `/forensic source:🏥 醫療事故移送` 就能直接解剖這具遺體、揭穿醫師黑幕！"
        ),
        color=discord.Color.dark_teal(),
    )
    for cat, items in exams.EXAM_CATEGORIES.items():
        embed.add_field(name=f"🔬 {cat}", value="、".join(items), inline=False)
    embed.add_field(
        name="📋 相關指令",
        value=(
            "`/forensic` 開始辦案（可選驗屍或海龜湯模式、內建奇案庫／AI 新案件／猜病醫療事故遺體）\n"
            "`/forensic_cases` 查看內建法醫奇案進度與太平間待驗醫療事故遺體清單\n"
            "`/forensic_rank` 查看法醫鑑識排行榜\n"
            "`/cancel_forensic` 結束目前案件並公布真相"
        ),
        inline=False,
    )
    embed.set_footer(text=DISCLAIMER_TEXT)
    return embed


# =====================================================================
# Discord UI Components
# =====================================================================
class ConclusionModal(discord.ui.Modal):
    def __init__(
        self,
        game: engine.ForensicGame,
        active_games: Dict[int, engine.ForensicGame],
        on_update_panel: Callable[[discord.Interaction, engine.ForensicGame], Awaitable[None]],
    ) -> None:
        is_soup = game.game_mode == "soup"
        title = (
            f"還原海龜湯真相（剩 {game.guesses_left} 次）"
            if is_soup
            else f"提交驗屍結論（剩 {game.guesses_left} 次）"
        )
        super().__init__(title=title)
        self.game = game
        self.active_games = active_games
        self.on_update_panel = on_update_panel

        if is_soup:
            self.add_item(
                discord.ui.InputText(
                    label="完整真相還原（怎麼死的？發生了什麼事？）",
                    placeholder="請寫出核心死因、手法或案件反差真相…",
                    max_length=300,
                    required=True,
                    style=discord.InputTextStyle.long,
                )
            )
            self.add_item(
                discord.ui.InputText(
                    label="死亡方式（選填：他殺／意外／自殺／自然死）",
                    placeholder="例如：他殺、意外、自殺、自然死",
                    max_length=20,
                    required=False,
                    style=discord.InputTextStyle.short,
                )
            )
        else:
            self.add_item(
                discord.ui.InputText(
                    label="死亡方式（請填：他殺／意外／自殺／自然死）",
                    placeholder="他殺 / 意外 / 自殺 / 自然死",
                    max_length=20,
                    required=True,
                    style=discord.InputTextStyle.short,
                )
            )
            self.add_item(
                discord.ui.InputText(
                    label="直接死因（例如：一氧化碳中毒、勒斃窒息、甲醇中毒…）",
                    placeholder="請填寫精確法醫直接死因",
                    max_length=60,
                    required=True,
                    style=discord.InputTextStyle.short,
                )
            )
            self.add_item(
                discord.ui.InputText(
                    label="關鍵證據或犯案／致死機制（選填，有助精準判定）",
                    placeholder="例如：先下安眠藥再導廢氣偽裝自殺／矽藻陰性死後棄屍…",
                    max_length=200,
                    required=False,
                    style=discord.InputTextStyle.long,
                )
            )

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return

        if self.game.game_mode == "soup":
            cause_or_truth = (self.children[0].value or "").strip()
            manner = (self.children[1].value or "").strip()
            mechanism = ""
        else:
            manner = (self.children[0].value or "").strip()
            cause_or_truth = (self.children[1].value or "").strip()
            mechanism = (self.children[2].value or "").strip()

        await interaction.response.defer()
        async with self.game.lock:
            if self.game.status != "playing":
                await interaction.followup.send("這起案件剛剛已經結案了。", ephemeral=True)
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="審核驗屍結論中"):
                    res = await engine.submit_conclusion(
                        self.game,
                        manner=manner,
                        cause_or_truth=cause_or_truth,
                        mechanism=mechanism,
                        speaker_name=interaction.user.display_name,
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
                settled = settle_forensic_records(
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
                )
                await interaction.followup.send(embed=result_embed)
            else:
                icon = "🟡" if verdict == "close" else "❌"
                label = "海龜湯還原" if self.game.game_mode == "soup" else f"驗屍結論（{manner or '未填'}）"
                breakdown = list(res.get("breakdown") or [])
                detail_block = ("\n" + "\n".join(breakdown)) if breakdown else ""
                embed = discord.Embed(
                    description=(
                        f"{icon} {interaction.user.mention} 提交{label}：**{cause_or_truth}**"
                        f"{detail_block}\n\n💬 {feedback}"
                    ),
                    color=discord.Color.gold() if verdict == "close" else discord.Color.red(),
                )
                embed.set_footer(text=f"剩餘結案次數：{self.game.guesses_left} / {engine.MAX_GUESSES}")
                await interaction.followup.send(embed=embed)

            await self.on_update_panel(interaction, self.game)


class _ForensicCategorySelect(discord.ui.Select):
    def __init__(self, current_cat: str) -> None:
        options = [
            discord.SelectOption(label=cat, value=cat, default=(cat == current_cat))
            for cat in exams.EXAM_CATEGORIES.keys()
        ]
        super().__init__(
            placeholder="切換法醫鑑識分類…",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ForensicExamView = self.view  # type: ignore[assignment]
        view.switch_category(self.values[0])
        await interaction.response.edit_message(
            content=f"🔬 請挑選「**{self.values[0]}**」鑑識項目（可複選 1–{exams.MAX_EXAMS_PER_ORDER} 項，不扣結案次數）：",
            view=view,
        )


class _ForensicItemSelect(discord.ui.Select):
    def __init__(self, category: str) -> None:
        items = exams.EXAM_CATEGORIES[category]
        options = [
            discord.SelectOption(
                label=item,
                value=item,
                description=exams.EXAM_DESCRIPTIONS.get(item, "")[:95] or None,
            )
            for item in items[:25]
        ]
        super().__init__(
            placeholder=f"選擇「{category}」項目（可複選 1–{exams.MAX_EXAMS_PER_ORDER} 項）",
            min_values=1,
            max_values=min(exams.MAX_EXAMS_PER_ORDER, len(options)),
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: ForensicExamView = self.view  # type: ignore[assignment]
        await view.execute_order(interaction, list(self.values))


class ForensicExamView(discord.ui.View):
    def __init__(
        self,
        game: engine.ForensicGame,
        on_update_panel: Callable[[discord.Interaction, engine.ForensicGame], Awaitable[None]],
        category: str = "體表相驗",
    ) -> None:
        super().__init__(timeout=180)
        self.game = game
        self.on_update_panel = on_update_panel
        self.category = category
        self._rebuild()

    def _rebuild(self) -> None:
        self.clear_items()
        self.add_item(_ForensicCategorySelect(self.category))
        self.add_item(_ForensicItemSelect(self.category))

    def switch_category(self, category: str) -> None:
        self.category = category
        self._rebuild()

    async def execute_order(
        self, interaction: discord.Interaction, selected: List[str]
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.edit_message(content="這起案件已經結案了。", view=None)
            return

        await interaction.response.edit_message(
            content=f"⏳ 正在進行鑑識化驗：{'、'.join(selected)}…", view=None
        )
        async with self.game.lock:
            if self.game.status != "playing":
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="法醫鑑識化驗中"):
                    results = await engine.order_exams(self.game, selected)
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ 執行鑑識失敗：{err}", ephemeral=True)
                return

            self.game.record_participant(
                interaction.user.id,
                interaction.user.display_name,
                interaction.user.mention,
                exams_count=len(results),
            )
            embed = build_exam_report_embed(self.game, results, interaction.user.display_name)
            if interaction.channel is not None:
                await interaction.channel.send(embed=embed)
            await self.on_update_panel(interaction, self.game)


class ForensicGiveUpView(discord.ui.View):
    def __init__(
        self,
        game: engine.ForensicGame,
        active_games: Dict[int, engine.ForensicGame],
        on_update_panel: Callable[[discord.Interaction, engine.ForensicGame], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=60)
        self.game = game
        self.active_games = active_games
        self.on_update_panel = on_update_panel

    @discord.ui.button(label="確定結案並公布真相", style=discord.ButtonStyle.danger)
    async def confirm_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.edit_message(content="這起案件已經結案了。", view=None)
            return
        await interaction.response.edit_message(content="已封存本案並揭曉真相。", view=None)
        async with self.game.lock:
            if self.game.status != "playing":
                return
            self.game.status = "gave_up"
            self.active_games.pop(self.game.channel_id, None)
            settle_forensic_records(
                self.game,
                primary_user_id=interaction.user.id,
                primary_name=interaction.user.display_name,
                primary_mention=interaction.user.mention,
            )
            if interaction.channel is not None:
                await interaction.channel.send(embed=build_result_embed(self.game))
            await self.on_update_panel(interaction, self.game)

    @discord.ui.button(label="取消", style=discord.ButtonStyle.secondary)
    async def cancel_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await interaction.response.edit_message(content="已取消，繼續辦案！", view=None)


class _ForensicVoteBtn(discord.ui.Button):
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
        view: ForensicVoteView = self.view  # type: ignore[assignment]
        await view.cast_vote(interaction, self.option_idx)


class ForensicVoteView(discord.ui.View):
    def __init__(
        self,
        game: engine.ForensicGame,
        topic: str,
        options: List[str],
        starter_name: str,
    ) -> None:
        super().__init__(timeout=600)
        self.game = game
        self.topic = topic
        self.options = options[:4]
        self.starter_name = starter_name
        self.votes: Dict[int, Tuple[int, str]] = {}
        self.closed = False
        for idx, opt in enumerate(self.options):
            self.add_item(_ForensicVoteBtn(idx, opt))
        close_btn = discord.ui.Button(
            label="結束投票", emoji="🔒", style=discord.ButtonStyle.secondary, row=2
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
            bar = _progress_bar(cnt, total) if total > 0 else "░" * 8
            voter_str = f"（{'、'.join(voters[:8])}）" if voters else ""
            lines.append(f"{emojis[idx]} **{opt}**\n`{bar}` **{cnt}** 票（{pct}%）{voter_str}")
        embed = discord.Embed(
            title=f"🗳️ 專案表決｜{self.topic}",
            description="\n\n".join(lines),
            color=discord.Color.dark_grey() if self.closed else discord.Color.blurple(),
        )
        embed.set_footer(
            text=f"發起人：{self.starter_name}｜共 {total} 人投票｜{'🔒 已結束' if self.closed else '點按鈕投票或改票'}"
        )
        return embed

    async def cast_vote(self, interaction: discord.Interaction, option_idx: int) -> None:
        if self.closed:
            await interaction.response.send_message("投票已經結束囉！", ephemeral=True)
            return
        self.votes[interaction.user.id] = (option_idx, interaction.user.display_name)
        self.game.record_participant(
            interaction.user.id, interaction.user.display_name, interaction.user.mention
        )
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _close_callback(self, interaction: discord.Interaction) -> None:
        if self.closed:
            await interaction.response.send_message("投票已結束。", ephemeral=True)
            return
        self.closed = True
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class ForensicVoteModal(discord.ui.Modal):
    def __init__(self, game: engine.ForensicGame) -> None:
        super().__init__(title="發起專案表決投票")
        self.game = game
        self.add_item(
            discord.ui.InputText(
                label="投票主題",
                value="大家覺得死因／死亡方式是什麼？",
                max_length=60,
                required=True,
                style=discord.InputTextStyle.short,
            )
        )
        self.add_item(
            discord.ui.InputText(
                label="選項（每行一個，2 至 4 個）",
                placeholder="他殺（偽裝自殺）\n意外\n自殺\n自然死",
                max_length=250,
                required=True,
                style=discord.InputTextStyle.long,
            )
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return
        topic = (self.children[0].value or "").strip() or "專案討論"
        opts: List[str] = []
        for ln in (self.children[1].value or "").splitlines():
            s = ln.strip()
            if s and s not in opts:
                opts.append(s)
        if len(opts) < 2:
            await interaction.response.send_message("⚠️ 請至少輸入 2 個選項！", ephemeral=True)
            return
        self.game.record_participant(
            interaction.user.id, interaction.user.display_name, interaction.user.mention
        )
        v = ForensicVoteView(self.game, topic, opts[:4], interaction.user.display_name)
        await interaction.response.send_message(
            content=f"📢 {interaction.user.mention} 發起專案表決！",
            embed=v.build_embed(),
            view=v,
        )


class ForensicControlView(discord.ui.View):
    """附掛在法醫案件主卡片上的控制面板。"""

    def __init__(
        self,
        game: engine.ForensicGame,
        active_games: Dict[int, engine.ForensicGame],
    ) -> None:
        super().__init__(timeout=engine.IDLE_TIMEOUT_MINUTES * 60 + 300)
        self.game = game
        self.active_games = active_games

        if game.game_mode == "soup":
            self.conclude_btn.label = "還原海龜湯真相"
            self.conclude_btn.emoji = "🥣"

    def sync_button_states(self) -> None:
        ended = self.game.status != "playing"
        self.exam_btn.disabled = ended
        self.conclude_btn.disabled = ended
        self.chief_btn.disabled = ended or self.game.hints_left <= 0
        self.vote_btn.disabled = ended
        self.giveup_btn.disabled = ended

    async def update_panel(
        self, interaction: discord.Interaction, game: engine.ForensicGame
    ) -> None:
        self.sync_button_states()
        if game.panel_message_id and interaction.channel is not None:
            try:
                msg = await interaction.channel.fetch_message(game.panel_message_id)
                await msg.edit(embed=build_case_embed(game), view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="執行鑑識／解剖", emoji="🔬", style=discord.ButtonStyle.primary, row=0)
    async def exam_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return
        view = ForensicExamView(self.game, self.update_panel)
        await interaction.response.send_message(
            f"🔬 請挑選鑑識分類與項目（可複選 1–{exams.MAX_EXAMS_PER_ORDER} 項，不扣結案次數）：",
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(label="提交驗屍結論", emoji="📝", style=discord.ButtonStyle.success, row=0)
    async def conclude_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return
        await interaction.response.send_modal(
            ConclusionModal(self.game, self.active_games, self.update_panel)
        )

    @discord.ui.button(label="請示主任法醫", emoji="📞", style=discord.ButtonStyle.secondary, row=0)
    async def chief_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return
        await interaction.response.defer()
        async with self.game.lock:
            if self.game.status != "playing":
                await interaction.followup.send("這起案件剛剛已經結案了。", ephemeral=True)
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="請示主任法醫中"):
                    hint = await engine.ask_chief_forensic(self.game, interaction.user.display_name)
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
            await self.update_panel(interaction, self.game)

    @discord.ui.button(label="專案投票", emoji="🗳️", style=discord.ButtonStyle.secondary, row=1)
    async def vote_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return
        await interaction.response.send_modal(ForensicVoteModal(self.game))

    @discord.ui.button(label="結案公佈真相", emoji="🏳️", style=discord.ButtonStyle.danger, row=1)
    async def giveup_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.game.status != "playing":
            await interaction.response.send_message("這起案件已經結案了。", ephemeral=True)
            return
        await interaction.response.send_message(
            "確定要提前結案並公布完整真相（湯底）嗎？",
            view=ForensicGiveUpView(self.game, self.active_games, self.update_panel),
            ephemeral=True,
        )


async def refresh_case_message(
    channel: discord.abc.Messageable, game: engine.ForensicGame
) -> None:
    if not game.panel_message_id:
        return
    try:
        msg = await channel.fetch_message(game.panel_message_id)  # type: ignore[attr-defined]
        view = game.panel_view
        if isinstance(view, ForensicControlView):
            view.sync_button_states()
            await msg.edit(embed=build_case_embed(game), view=view)
        else:
            await msg.edit(embed=build_case_embed(game))
    except discord.HTTPException:
        pass


class MorgueTransferView(discord.ui.View):
    """跨科彩蛋按鈕：掛在猜病病患死亡卡片下方，一鍵將醫療事故遺體移送法醫室驗屍！"""

    def __init__(
        self,
        morgue_id: int,
        on_transfer: Callable[[discord.Interaction, int, str], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=1800)
        self.morgue_id = morgue_id
        self.on_transfer = on_transfer
        self.transferred = False

    async def _trigger(self, interaction: discord.Interaction, mode: str) -> None:
        if self.transferred:
            await interaction.response.send_message(
                "這具遺體已經推進法醫解剖室囉！（也可以用 `/forensic source:🏥 醫療事故移送` 再次調檔）",
                ephemeral=True,
            )
            return
        self.transferred = True
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await self.on_transfer(interaction, self.morgue_id, mode)
        try:
            if interaction.message is not None:
                await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass

    @discord.ui.button(
        label="送往法醫室（硬核驗屍）",
        emoji="⚰️",
        style=discord.ButtonStyle.danger,
    )
    async def autopsy_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await self._trigger(interaction, "autopsy")

    @discord.ui.button(
        label="送往法醫室（海龜湯）",
        emoji="🐢",
        style=discord.ButtonStyle.primary,
    )
    async def soup_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await self._trigger(interaction, "soup")
