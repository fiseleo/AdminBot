"""醫療糾紛模擬器 Discord Embed、起訴書按鈕、宣讀證據面板、辯護／作證 Modal 與宣判介面。"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional

import discord

from caibing import engine as caibing_engine
from caibing import llm
from caibing.progress import LocalLLMProgress
from . import db, engine


def build_indictment_embed(
    case_id: int, case_record: Dict[str, Any], indictment: Dict[str, Any]
) -> discord.Embed:
    """建構台灣地檢署《起訴書》或《不起訴處分書》Embed。"""
    indicted = bool(indictment.get("indict", True))
    doc_id = int(case_record.get("doctor_id") or 0)
    doc_ref = f"<@{doc_id}>" if doc_id else f"**{case_record.get('doctor_name', '主治醫師')}**"
    co_defs = [
        c for c in (case_record.get("co_defendants") or [])
        if isinstance(c, dict) and int(c.get("user_id") or 0) != doc_id
    ]
    co_def_line = ""
    if co_defs:
        co_refs = "、".join(
            f"<@{int(c['user_id'])}>" if int(c.get("user_id") or 0) else f"**{c.get('display_name', '執刀醫師')}**"
            for c in co_defs
        )
        co_def_line = f"\n🩸 **共同被告（實際執刀）**：{co_refs}（連帶醫療責任）"
    patient = f"**{case_record.get('patient_name', '病患')}**（{case_record.get('sex', '')}，{case_record.get('age', '')} 歲）"

    if indicted:
        charges = "、".join(indictment.get("charges") or ["過失致死罪"])
        rec_map = {
            "fine": "💰 建議處以罰款",
            "revoked": "🚫 建議吊銷醫師執照",
            "jailed": "⛓️ 建議判處入獄（發監監獄診所）",
        }
        rec_label = rec_map.get(str(indictment.get("recommended_penalty") or "jailed"), "⚖️ 依法從重量刑")
        embed = discord.Embed(
            title=f"⚖️ 台灣地檢署起訴書｜案號 `C{case_id}`《{indictment.get('case_title', '醫療糾紛案')}》",
            description=(
                f"病患 {patient} 死亡後已移送地檢署偵查！\n"
                f"AI 檢察官調閱完整問診紀錄後認定罪嫌重大，依法**提起公訴**！\n\n"
                f"👤 **主責被告醫師**：{doc_ref}{co_def_line}\n"
                f"📌 **起訴罪名**：`{charges}`\n"
                f"⚖️ **檢方求刑方向**：{rec_label}"
            ),
            color=discord.Color.dark_red(),
        )
        embed.add_field(
            name="📋 檢察官偵查摘要",
            value=str(indictment.get("prosecutor_summary") or "罪證確鑿，提起公訴。")[:1000],
            inline=False,
        )
        evidences = indictment.get("evidences") or []
        if evidences:
            preview = "\n".join(
                f"• **{e.get('label', '證物')}**：`{str(e.get('quote', ''))[:70]}`"
                for e in evidences[:3]
                if isinstance(e, dict)
            )
            embed.add_field(
                name=f"🗂️ 已扣押關鍵證物（共 {len(evidences)} 項，開庭後將當庭逐條宣讀！）",
                value=preview[:1000],
                inline=False,
            )
        embed.set_footer(text=f"點擊下方「⚖️ 立即開庭審理」或輸入 /court case_id:{case_id} 開庭｜被告可自辯，其他人可當檢察官、律師或證人！")
    else:
        embed = discord.Embed(
            title=f"📜 台灣地檢署不起訴處分書｜案號 `C{case_id}`",
            description=(
                f"病患 {patient} 死亡後已自動移送地檢署偵查。\n"
                f"👤 **關係醫師**：{doc_ref}\n"
                f"✅ **偵結結果**：**不起訴處分**（免予起訴開庭）"
            ),
            color=discord.Color.green(),
        )
        reason = str(
            indictment.get("dismissal_reason")
            or indictment.get("prosecutor_summary")
            or "經查醫師已善盡合理臨床處置義務，難認有醫療過失。"
        )
        embed.add_field(name="📖 不起訴理由", value=reason[:1000], inline=False)
        embed.set_footer(text="AI 檢察官已調閱完整問診與檢查紀錄，認定本次死亡非可歸責於醫師之重大過失。")
    return embed


def build_evidence_reading_embed(
    session: engine.CourtSession, *, reveal_all: bool = True
) -> discord.Embed:
    """建構最精彩的【📜 檢察官當庭宣讀證據】Embed！"""
    evidences = session.evidences
    opening = str(session.indictment.get("prosecutor_opening") or "庭上！請聽本署當庭宣讀醫院問診原話與處置鐵證！")
    embed = discord.Embed(
        title=f"📜 檢察官當庭宣讀證據｜案號 `C{session.case_id}`",
        description=f"🎤 **AI 檢察官**：\n> 「{opening}」",
        color=discord.Color.dark_gold(),
    )

    items = evidences if reveal_all else evidences[: max(1, session.evidence_read_index)]
    if not items:
        embed.add_field(
            name="🗂️ 證物清單",
            value="（卷宗無額外逐字紀錄，請直接點「📂 完整問診筆錄」查閱。）",
            inline=False,
        )
    else:
        for ev in items[:5]:
            label = str(ev.get("label") or "關鍵證物")[:250]
            quote = str(ev.get("quote") or "")
            commentary = str(ev.get("commentary") or "")
            body = f"> 「{quote}」\n🔥 **檢方論告**：{commentary}"
            embed.add_field(name=f"📌 {label}", value=body[:1020], inline=False)

    embed.set_footer(
        text="鐵證當前！被告醫師請按「🗣️ 自行辯護」，其他玩家可按「⚖️ 擔任檢察官」、「👔 擔任律師」或「👀 證人作證」上場交鋒！"
    )
    return embed


def build_courtroom_embed(session: engine.CourtSession) -> discord.Embed:
    """建構醫療糾紛法庭主面板 Embed。"""
    rec = session.case_record
    charges = "、".join(session.indictment.get("charges") or ["過失致死罪"])
    status_map = {
        "in_session": ("⚖️ 開庭審理中（辯論＆作證階段）", discord.Color.dark_blue()),
        "verdict": ("🔨 已宣判結案", discord.Color.purple()),
        "cancelled": ("🏳️ 已休庭撤案", discord.Color.dark_grey()),
    }
    status_text, color = status_map.get(session.status, ("⚖️ 開庭審理中", discord.Color.dark_blue()))

    embed = discord.Embed(
        title=f"🏛️ 醫療糾紛刑事法庭｜案號 `C{session.case_id}`《{session.indictment.get('case_title', '醫療糾紛案')}》",
        description=(
            f"**審理狀態**：{status_text}\n"
            f"**被害病患**：{rec.get('patient_name')}（{rec.get('sex')}，{rec.get('age')} 歲）｜**真實病因**：`{rec.get('original_diagnosis')}`\n"
            f"**死亡原因**：{rec.get('death_reason')}\n"
            f"**起訴罪名**：`{charges}`"
        ),
        color=color,
    )

    prosecutors_str = (
        "、".join(f"**{name}**" for name in session.prosecutors.values())
        if session.prosecutors
        else "🤖 AI 檢察官暫代（點「⚖️ 擔任檢察官」親自接棒公訴論告！）"
    )
    lawyers_str = (
        "、".join(f"**{name}**" for name in session.lawyers.values())
        if session.lawyers
        else "（尚無律師接案，點「👔 擔任律師」挺身辯護！）"
    )
    if session.witnesses:
        w_parts = []
        side_icons = {"defense": "🛡️辯方", "prosecution": "⚔️檢方", "neutral": "📋中立"}
        for w in session.witnesses.values():
            eye = "🏥目擊" if w.get("is_eyewitness") else ""
            s_tag = side_icons.get(str(w.get("side") or "neutral"), "📋")
            w_parts.append(f"**{w.get('name')}**（{s_tag}{eye}）")
        witnesses_str = "、".join(w_parts)
    else:
        witnesses_str = "（尚無證人出庭，同場會診人員作證將標記為「🏥目擊證人」！）"

    co_def_line = ""
    if session.co_defendants:
        co_refs = "、".join(
            f"<@{int(c['user_id'])}>" if int(c.get("user_id") or 0) else f"**{c.get('display_name', '執刀醫師')}**"
            for c in session.co_defendants
        )
        co_def_line = f"\n🩸 **共同被告（實際執刀）**：{co_refs}（可點「🗣️ 自行辯護」）"

    embed.add_field(
        name="👥 出庭人員名冊",
        value=(
            f"⚖️ **公訴檢察官**：{prosecutors_str}\n"
            f"🩺 **被告（主責醫師）**：{session.defendant_mention}{co_def_line}\n"
            f"👔 **辯護律師團**：{lawyers_str}\n"
            f"👀 **出庭證人團**：{witnesses_str}"
        )[:1020],
        inline=False,
    )

    if session.statements:
        recent = []
        for s in session.statements[-5:]:
            snippet = str(s["content"]).replace("\n", " ")
            if len(snippet) > 65:
                snippet = snippet[:62] + "…"
            recent.append(f"`#{s['index']}` {s['role_label']} **{s['speaker_name']}**：{snippet}")
        embed.add_field(
            name=f"🎙️ 庭審發言紀錄（共 {len(session.statements)} 則）",
            value="\n".join(recent)[:1020],
            inline=False,
        )
    else:
        embed.add_field(
            name="🎙️ 庭審發言紀錄",
            value="（尚未有人辯護或作證；被告／律師／證人可直接點按鈕，或直接 `@機器人 辯詞內容` 發言！）",
            inline=False,
        )

    if session.status == "in_session":
        embed.set_footer(
            text="💡 點按鈕或直接 @機器人 發表辯詞／證詞｜辯論完成後按「🔨 請法官宣判」揭曉最終判決！"
        )
    else:
        embed.set_footer(text="本場醫療糾紛審理已結束。")
    return embed


def build_statement_embed(
    session: engine.CourtSession, entry: Dict[str, Any]
) -> discord.Embed:
    role = str(entry.get("role") or "")
    color = (
        discord.Color.dark_red()
        if role == "prosecutor"
        else discord.Color.red()
        if role == "witness_prosecution"
        else discord.Color.teal()
        if role in ("defendant", "co_defendant", "lawyer", "witness_defense")
        else discord.Color.blurple()
    )
    embed = discord.Embed(
        title=f"🎙️ 庭審紀錄 #{entry['index']}｜{entry['role_label']}",
        description=f"**{entry['speaker_name']}** 當庭陳述：\n> {entry['content']}",
        color=color,
    )
    if entry.get("prosecutor_rebuttal"):
        responder = str(entry.get("responder_title") or "⚖️ AI 檢察官即席回應")
        embed.add_field(
            name=responder,
            value=f"「{entry['prosecutor_rebuttal']}」",
            inline=False,
        )
    embed.set_footer(
        text=f"案號 C{session.case_id}｜已累計 {len(session.statements)} 則庭審紀錄｜隨時可按「🔨 請法官宣判」"
    )
    return embed


def build_transcript_embed(case_record: Dict[str, Any]) -> discord.Embed:
    """建構完整問診與處置筆錄 Embed（ephemeral 調閱用）。"""
    embed = discord.Embed(
        title=f"📂 醫院移送完整病歷與問診筆錄｜案號 `C{case_record.get('case_id', '?')}`",
        description=(
            f"**病患**：{case_record.get('patient_name')}（{case_record.get('sex')}，{case_record.get('age')} 歲）\n"
            f"**真實診斷**：`{case_record.get('original_diagnosis')}`｜**主責醫師**：{case_record.get('doctor_name')}\n"
            f"**死因**：{case_record.get('death_reason')}"
        ),
        color=discord.Color.dark_teal(),
    )
    ordered = case_record.get("ordered_exams") or []
    embed.add_field(
        name="🧪 已開立檢查",
        value=("、".join(str(x) for x in ordered) if ordered else "（全程未開立任何檢查！）")[:1000],
        inline=False,
    )
    ivs = case_record.get("interventions") or []
    if ivs:
        iv_lines = [
            f"• [{iv.get('by', '醫師')}] `{iv.get('action', '')}`（{iv.get('outcome_type', '')}）：{str(iv.get('report', ''))[:120]}"
            for iv in ivs[-8:]
            if isinstance(iv, dict)
        ]
        embed.add_field(name="🔪 手術／處置紀錄", value="\n".join(iv_lines)[:1000], inline=False)

    history = case_record.get("history") or []
    if history:
        h_lines = []
        icon_map = {
            "user": "🩺",
            "assistant": "🗣️",
            "exam": "🧪",
            "chief": "📞",
            "intervention": "🔪",
        }
        for item in history[-14:]:
            if isinstance(item, dict):
                ic = icon_map.get(str(item.get("role") or ""), "•")
                txt = str(item.get("content") or "").replace("\n", " ")[:95]
                h_lines.append(f"{ic} {txt}")
        embed.add_field(name="📝 問診逐字筆錄（最近 14 則）", value="\n".join(h_lines)[:1000], inline=False)
    return embed


def build_verdict_embed(
    session: engine.CourtSession,
    verdict: Dict[str, Any],
    sanction_result: Dict[str, Any],
) -> discord.Embed:
    """建構最終【🔨 台灣地方法院刑事判決書】Embed。"""
    vtype = str(verdict.get("verdict_type") or "fine")
    style_map = {
        "acquitted": ("🕊️ 無罪開釋", discord.Color.green()),
        "fine": ("💰 判處罰款", discord.Color.gold()),
        "revoked": ("🚫 吊銷醫師執照", discord.Color.orange()),
        "jailed": ("⛓️ 判處入獄服刑", discord.Color.dark_red()),
    }
    badge, color = style_map.get(vtype, ("⚖️ 宣判", discord.Color.purple()))

    embed = discord.Embed(
        title=f"🔨 台灣地方法院判決書｜案號 `C{session.case_id}` — {badge}",
        description=(
            f"**被告醫師**：{session.defendant_mention}｜**判決摘要**：**{verdict.get('verdict_title', badge)}**\n\n"
            f"📜 **主文**：\n> {verdict.get('judgment_main', '依法宣判如主文。')}"
        ),
        color=color,
    )
    embed.add_field(
        name="⚖️ 判決理由",
        value=str(verdict.get("reasoning") or "經本院審理全案事證與辯論終結，認定如主文。")[:1020],
        inline=False,
    )

    # 具體處分執行結果
    prosecutor_win_line = (
        f"\n⚖️ 勝訴公訴檢察官：{'、'.join(f'**{n}**' for n in session.prosecutors.values())}（定罪勝訴 +1！）"
        if vtype != "acquitted" and session.prosecutors
        else ""
    )
    co_pens = list(sanction_result.get("co_defendant_penalties") or [])
    co_exec_line = ""
    if vtype == "acquitted" and session.co_defendants:
        co_refs = "、".join(f"<@{int(c['user_id'])}>" for c in session.co_defendants if int(c.get("user_id") or 0))
        if co_refs:
            co_exec_line = f"\n🩸 共同被告（實際執刀）{co_refs} 一併無罪開釋！"
    elif vtype == "fine" and co_pens:
        parts = [
            f"{cp['mention']} 連帶罰款 `{cp['fine_points']}` 分（實扣 `{cp['actual_deducted']}`，剩 `{cp['new_score']}` 分）"
            for cp in co_pens
        ]
        co_exec_line = "\n🩸 **實際執刀連帶責任**：" + "、".join(parts)
    elif vtype == "revoked" and co_pens:
        parts = [f"{cp['mention']} 連帶吊銷執照 `{cp['remaining_minutes']}` 分鐘（可用 `/license_exam` 補考）" for cp in co_pens]
        co_exec_line = "\n🩸 **實際執刀連帶責任**：" + "、".join(parts)
    elif vtype == "jailed" and co_pens:
        parts = [f"{cp['mention']} 連帶發監入獄 `{cp['remaining_minutes']}` 分鐘（請前往 `/prison_clinic` 一起當獄友減刑！）" for cp in co_pens]
        co_exec_line = "\n🩸 **實際執刀連帶責任**：" + "、".join(parts)

    if vtype == "acquitted":
        exec_text = (
            f"🎉 {session.defendant_mention} 當庭**無罪開釋**，免除所有處罰，可繼續於本院執業！"
            f"{co_exec_line}"
            + (
                f"\n👔 勝訴辯護律師團：{'、'.join(f'**{n}**' for n in session.lawyers.values())}（勝訴 +1！）"
                if session.lawyers
                else ""
            )
        )
    elif vtype == "fine":
        deducted = int(sanction_result.get("actual_deducted") or 0)
        new_score = int(sanction_result.get("new_score") or 0)
        exec_text = (
            f"💸 已自 {session.defendant_mention} 猜病積分扣除 **{verdict.get('fine_points', 0)}** 分"
            f"（實扣 `{deducted}` 分，剩餘積分：**{new_score}** 分）。"
            f"{co_exec_line}{prosecutor_win_line}"
        )
    elif vtype == "revoked":
        rem = int(sanction_result.get("remaining_minutes") or verdict.get("penalty_minutes") or 30)
        exec_text = (
            f"🚫 {session.defendant_mention} 醫師執照已遭**吊銷 `{rem}` 分鐘**！\n"
            "• 吊銷期間禁止在一般門診（`/guess_disease`）執業看診。\n"
            "• 可等待期滿自動復照，或立即輸入 **`/license_exam`** 參加衛福部執照補考提前復照！"
            f"{co_exec_line}{prosecutor_win_line}"
        )
    else:
        rem = int(sanction_result.get("remaining_minutes") or verdict.get("penalty_minutes") or 60)
        exec_text = (
            f"⛓️ {session.defendant_mention} 已當庭收押入獄，刑期 **`{rem}` 分鐘**！\n"
            "• 入獄期間**禁止參與一般門診（`/guess_disease`）**，只能前往 **`/prison_clinic`（⛓️ 監獄診所）** 幫受刑人看病！\n"
            f"• 在監獄診所每成功救活 1 位受刑人（確診或對症治癒），可獲得減刑 **`{caibing_engine.PRISON_PAROLE_MINUTES_PER_SAVE}` 分鐘**，期滿或折抵完畢即可提早假釋出獄！"
            f"{co_exec_line}{prosecutor_win_line}"
        )

    embed.add_field(name="🏛️ 處分執行通知", value=exec_text[:1020], inline=False)
    if verdict.get("judge_remark"):
        embed.set_footer(text=f"👨‍⚖️ 法官評語：「{verdict['judge_remark']}」")
    return embed


class IndictmentActionView(discord.ui.View):
    """附掛在《地檢署起訴書》下方的「⚖️ 立即開庭審理」按鈕。"""

    def __init__(
        self,
        case_id: int,
        on_open_court: Callable[[discord.Interaction, int], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=1800)
        self.case_id = case_id
        self.on_open_court = on_open_court
        self.opened = False

    @discord.ui.button(
        label="立即開庭審理（醫療糾紛法庭）",
        emoji="⚖️",
        style=discord.ButtonStyle.danger,
    )
    async def open_court_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.opened:
            await interaction.response.send_message(
                f"案號 `C{self.case_id}` 已經開庭囉！", ephemeral=True
            )
            return
        self.opened = True
        button.disabled = True
        await self.on_open_court(interaction, self.case_id)
        try:
            if interaction.message is not None:
                await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass


class DefenseStatementModal(discord.ui.Modal):
    """被告自辯、辯護律師辯論或玩家公訴檢察官論告視窗。"""

    def __init__(
        self,
        session: engine.CourtSession,
        role: str,
        on_update_panel: Callable[[discord.Interaction, engine.CourtSession], Awaitable[None]],
    ) -> None:
        title_map = {
            "defendant": "🩺 主責醫師自行辯護",
            "co_defendant": "🩸 共同被告（執刀醫師）自行辯護",
            "lawyer": "👔 辯護律師發表辯詞",
            "prosecutor": "⚖️ 公訴檢察官論告／詰問／求刑",
        }
        label_map = {
            "defendant": "請向法官與檢察官陳述你的辯護理由",
            "co_defendant": "你是實際執刀的共同被告，請向法官陳述辯護理由",
            "lawyer": "請向法官陳述替被告辯護的理由",
            "prosecutor": "請引用病歷證據論告、詰問被告並具體求刑",
        }
        placeholder_map = {
            "defendant": "例如：當時病患已命危休克，時間緊迫才緊急處置，並非蓄意傷害…",
            "co_defendant": "例如：法官大人！是主治醫師硬逼我動刀的，我只是照醫囑執刀呀…",
            "lawyer": "例如：本案病症極為罕見，被告已盡力救治，檢方求刑過重，請求無罪開釋…",
            "prosecutor": "例如：被告連基本抽血都沒做就直接開刀！惡性重大，建請法官重判入獄服刑！",
        }
        super().__init__(title=title_map.get(role, "⚖️ 庭上陳述"))
        self.session = session
        self.role = role
        self.on_update_panel = on_update_panel
        self.add_item(
            discord.ui.InputText(
                label=label_map.get(role, "請輸入陳述內容"),
                placeholder=placeholder_map.get(role, "請輸入庭上陳述…"),
                max_length=350,
                required=True,
                style=discord.InputTextStyle.long,
            )
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        text = (self.children[0].value or "").strip()
        if self.session.status != "in_session":
            await interaction.response.send_message("這場庭審已經結束了。", ephemeral=True)
            return
        await interaction.response.defer()
        async with self.session.lock:
            if self.session.status != "in_session":
                await interaction.followup.send("這場庭審剛剛已經結束了。", ephemeral=True)
                return
            if self.role == "lawyer":
                self.session.lawyers[interaction.user.id] = interaction.user.display_name
            elif self.role == "prosecutor":
                self.session.prosecutors[interaction.user.id] = interaction.user.display_name
            prog_label = (
                "AI 法官聽審記錄中"
                if (self.role == "prosecutor" or self.session.prosecutors)
                else "AI 檢察官庭上聽審回應中"
            )
            try:
                async with LocalLLMProgress(channel=interaction.channel, label=prog_label):
                    entry = await engine.submit_statement(
                        self.session,
                        user_id=interaction.user.id,
                        display_name=interaction.user.display_name,
                        role=self.role,
                        content=text,
                    )
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ {err}", ephemeral=True)
                return
            await interaction.followup.send(embed=build_statement_embed(self.session, entry))
            await self.on_update_panel(interaction, self.session)


class WitnessTestimonyModal(discord.ui.Modal):
    """證人出庭作證視窗（可選替被告作證、指證被告或中立陳述）。"""

    def __init__(
        self,
        session: engine.CourtSession,
        side: str,  # "defense" | "prosecution" | "neutral"
        on_update_panel: Callable[[discord.Interaction, engine.CourtSession], Awaitable[None]],
    ) -> None:
        title_map = {
            "defense": "🛡️ 辯方證人作證（替醫師說話）",
            "prosecution": "⚔️ 檢方證人作證（當庭指證）",
            "neutral": "📋 現場目擊證人陳述",
        }
        super().__init__(title=title_map.get(side, "👀 證人作證"))
        self.session = session
        self.side = side
        self.on_update_panel = on_update_panel
        self.add_item(
            discord.ui.InputText(
                label="請宣誓並陳述你所見證的事實或專業意見",
                placeholder="例如：我當時就在診間旁邊，親眼看到主治醫師連檢查都沒做就拿電鋸過來…",
                max_length=350,
                required=True,
                style=discord.InputTextStyle.long,
            )
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        text = (self.children[0].value or "").strip()
        if self.session.status != "in_session":
            await interaction.response.send_message("這場庭審已經結束了。", ephemeral=True)
            return
        await interaction.response.defer()
        async with self.session.lock:
            if self.session.status != "in_session":
                await interaction.followup.send("這場庭審剛剛已經結束了。", ephemeral=True)
                return
            self.session.witnesses[interaction.user.id] = {
                "name": interaction.user.display_name,
                "side": self.side,
                "is_eyewitness": self.session.is_original_participant(interaction.user.id),
            }
            role_key = f"witness_{self.side}"
            prog_label = (
                "AI 法官聽審記錄證詞中"
                if self.session.prosecutors
                else "AI 檢察官記錄證詞回應中"
            )
            try:
                async with LocalLLMProgress(channel=interaction.channel, label=prog_label):
                    entry = await engine.submit_statement(
                        self.session,
                        user_id=interaction.user.id,
                        display_name=interaction.user.display_name,
                        role=role_key,
                        content=text,
                    )
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ {err}", ephemeral=True)
                return
            await interaction.followup.send(embed=build_statement_embed(self.session, entry))
            await self.on_update_panel(interaction, self.session)


class WitnessSideSelectView(discord.ui.View):
    """選擇證人立場（辯方證人／檢方證人／中立證人）。"""

    def __init__(
        self,
        session: engine.CourtSession,
        on_update_panel: Callable[[discord.Interaction, engine.CourtSession], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=120)
        self.session = session
        self.on_update_panel = on_update_panel

    @discord.ui.button(label="辯方證人（幫醫師說話）", emoji="🛡️", style=discord.ButtonStyle.success)
    async def def_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            WitnessTestimonyModal(self.session, "defense", self.on_update_panel)
        )

    @discord.ui.button(label="檢方證人（當庭補刀指證）", emoji="⚔️", style=discord.ButtonStyle.danger)
    async def pros_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            WitnessTestimonyModal(self.session, "prosecution", self.on_update_panel)
        )

    @discord.ui.button(label="中立現場證人", emoji="📋", style=discord.ButtonStyle.secondary)
    async def neut_btn(self, button: discord.ui.Button, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            WitnessTestimonyModal(self.session, "neutral", self.on_update_panel)
        )


class CourtroomView(discord.ui.View):
    """醫療糾紛法庭主操作面板。"""

    def __init__(
        self,
        session: engine.CourtSession,
        active_sessions: Dict[int, engine.CourtSession],
    ) -> None:
        super().__init__(timeout=engine.IDLE_TIMEOUT_MINUTES * 60 + 300)
        self.session = session
        self.active_sessions = active_sessions
        self.sync_button_states()

    def sync_button_states(self) -> None:
        over = self.session.status != "in_session"
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                if child.custom_id in ("court:dossier", "court:evidence"):
                    child.disabled = False
                else:
                    child.disabled = over

    async def refresh_panel(
        self, interaction: discord.Interaction, session: engine.CourtSession
    ) -> None:
        await refresh_court_message(interaction.channel, session)

    @discord.ui.button(
        label="自行辯護", emoji="🗣️", style=discord.ButtonStyle.primary, custom_id="court:defend", row=0
    )
    async def defend_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.session.status != "in_session":
            await interaction.response.send_message("本場庭審已結束。", ephemeral=True)
            return
        if self.session.defendant_id and not self.session.is_defendant(interaction.user.id):
            await interaction.response.send_message(
                f"「自行辯護」專屬於本案被告（{self.session.defendant_mention} 及實際執刀共同被告）喔！\n"
                "其他玩家請點「⚖️ 擔任檢察官」起訴論告、「👔 擔任律師」辯護，或點「👀 證人作證」上台作證！",
                ephemeral=True,
            )
            return
        role = "defendant" if interaction.user.id == self.session.defendant_id else "co_defendant"
        await interaction.response.send_modal(
            DefenseStatementModal(self.session, role, self.refresh_panel)
        )

    @discord.ui.button(
        label="擔任檢察官", emoji="⚖️", style=discord.ButtonStyle.danger, custom_id="court:prosecutor", row=0
    )
    async def prosecutor_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.session.status != "in_session":
            await interaction.response.send_message("本場庭審已結束。", ephemeral=True)
            return
        if self.session.defendant_id and self.session.is_defendant(interaction.user.id):
            await interaction.response.send_message(
                "你是本案被告（或執刀共同被告），不能當檢察官起訴自己喔！請按「🗣️ 自行辯護」。", ephemeral=True
            )
            return
        if interaction.user.id in self.session.lawyers:
            await interaction.response.send_message(
                "你已經是本案辯護律師了，不能同時倒戈當檢察官喔！😂", ephemeral=True
            )
            return
        if interaction.user.id in self.session.witnesses:
            await interaction.response.send_message(
                "你已經以證人身分出庭了，不可同時兼任公訴檢察官喔！", ephemeral=True
            )
            return
        await interaction.response.send_modal(
            DefenseStatementModal(self.session, "prosecutor", self.refresh_panel)
        )

    @discord.ui.button(
        label="擔任律師", emoji="👔", style=discord.ButtonStyle.success, custom_id="court:lawyer", row=0
    )
    async def lawyer_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.session.status != "in_session":
            await interaction.response.send_message("本場庭審已結束。", ephemeral=True)
            return
        if self.session.defendant_id and self.session.is_defendant(interaction.user.id):
            await interaction.response.send_message(
                "你是本案被告（或執刀共同被告），請按「🗣️ 自行辯護」喔！", ephemeral=True
            )
            return
        if interaction.user.id in self.session.prosecutors:
            await interaction.response.send_message(
                "你已經是本案公訴檢察官了，不能同時幫被告辯護喔！😂", ephemeral=True
            )
            return
        if interaction.user.id in self.session.witnesses:
            await interaction.response.send_message(
                "你已經以證人身分出庭了，不可同時兼任本案辯護律師喔！", ephemeral=True
            )
            return
        await interaction.response.send_modal(
            DefenseStatementModal(self.session, "lawyer", self.refresh_panel)
        )

    @discord.ui.button(
        label="證人作證", emoji="👀", style=discord.ButtonStyle.secondary, custom_id="court:witness", row=0
    )
    async def witness_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.session.status != "in_session":
            await interaction.response.send_message("本場庭審已結束。", ephemeral=True)
            return
        if self.session.defendant_id and self.session.is_defendant(interaction.user.id):
            await interaction.response.send_message(
                "被告（含執刀共同被告）不能當自己的證人喔！請按「🗣️ 自行辯護」。", ephemeral=True
            )
            return
        if interaction.user.id in self.session.prosecutors:
            await interaction.response.send_message(
                "你已經是本案公訴檢察官了，請按「⚖️ 擔任檢察官」繼續論告或詰問！", ephemeral=True
            )
            return
        if interaction.user.id in self.session.lawyers:
            await interaction.response.send_message(
                "你已經是本案辯護律師了，請按「👔 擔任律師」繼續發言！", ephemeral=True
            )
            return
        eye_note = (
            "（系統偵測到你曾參與本場會診，作證時將自動掛上「🏥 同場會診目擊者」身分！）"
            if self.session.is_original_participant(interaction.user.id)
            else ""
        )
        await interaction.response.send_message(
            f"請選擇你的證人立場，準備上證人席作證！{eye_note}",
            view=WitnessSideSelectView(self.session, self.refresh_panel),
            ephemeral=True,
        )

    @discord.ui.button(
        label="重聽宣讀證據", emoji="📜", style=discord.ButtonStyle.secondary, custom_id="court:evidence", row=1
    )
    async def evidence_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await interaction.response.send_message(
            embed=build_evidence_reading_embed(self.session, reveal_all=True),
            ephemeral=True,
        )

    @discord.ui.button(
        label="完整病歷筆錄", emoji="📂", style=discord.ButtonStyle.secondary, custom_id="court:dossier", row=1
    )
    async def dossier_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await interaction.response.send_message(
            embed=build_transcript_embed(self.session.case_record),
            ephemeral=True,
        )

    @discord.ui.button(
        label="辯論終結・請法官宣判", emoji="🔨", style=discord.ButtonStyle.danger, custom_id="court:verdict", row=1
    )
    async def verdict_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.session.status != "in_session":
            await interaction.response.send_message("本案已經宣判結案囉！", ephemeral=True)
            return
        await interaction.response.defer()
        async with self.session.lock:
            if self.session.status != "in_session":
                await interaction.followup.send("本案剛剛已經宣判結案囉！", ephemeral=True)
                return
            try:
                async with LocalLLMProgress(channel=interaction.channel, label="AI 法官退庭評議撰寫判決書中"):
                    verdict, sanction_res = await engine.deliver_verdict(self.session)
            except llm.LLMError as err:
                await interaction.followup.send(f"❌ 法官評議失敗：{err}", ephemeral=True)
                return
            self.active_sessions.pop(self.session.channel_id, None)
            await interaction.followup.send(
                embed=build_verdict_embed(self.session, verdict, sanction_res)
            )
            await self.refresh_panel(interaction, self.session)

    @discord.ui.button(
        label="休庭", emoji="🏳️", style=discord.ButtonStyle.secondary, custom_id="court:cancel", row=1
    )
    async def cancel_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.session.status != "in_session":
            await interaction.response.send_message("這場庭審已經結束了。", ephemeral=True)
            return
        self.session.status = "cancelled"
        self.active_sessions.pop(self.session.channel_id, None)
        db.mark_trial_status(self.session.case_id, "waiting")
        await interaction.response.send_message(
            f"🏳️ 案號 `C{self.session.case_id}` 已暫時休庭（案件仍保留於地檢署待審清單，隨時可用 `/court case_id:{self.session.case_id}` 重開法庭）。"
        )
        await self.refresh_panel(interaction, self.session)


async def refresh_court_message(
    channel: Optional[discord.abc.Messageable],
    session: engine.CourtSession,
) -> None:
    view = session.panel_view
    if isinstance(view, CourtroomView):
        view.sync_button_states()
    if not session.panel_message_id or channel is None or not hasattr(channel, "fetch_message"):
        return
    try:
        msg = await channel.fetch_message(session.panel_message_id)  # type: ignore[attr-defined]
        await msg.edit(
            embed=build_courtroom_embed(session),
            view=view if isinstance(view, discord.ui.View) else None,
        )
    except discord.HTTPException:
        pass
