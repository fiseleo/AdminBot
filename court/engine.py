"""醫療糾紛模擬器核心引擎：AI 檢察官審查起訴、宣讀證據、庭上交互詰問、AI 法官宣判與懲罰執行。"""

from __future__ import annotations

import asyncio
import datetime
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from caibing import db as caibing_db
from caibing import llm
from . import db

IDLE_TIMEOUT_MINUTES = 30
MAX_STATEMENTS_PER_TRIAL = 16


@dataclass
class CourtSession:
    channel_id: int
    guild_id: int
    case_id: int
    starter_id: int
    starter_name: str
    case_record: Dict[str, Any]
    indictment: Dict[str, Any]
    started_at: datetime.datetime = field(default_factory=datetime.datetime.now)
    last_activity: datetime.datetime = field(default_factory=datetime.datetime.now)
    lawyers: Dict[int, str] = field(default_factory=dict)  # user_id -> display_name
    prosecutors: Dict[int, str] = field(default_factory=dict)  # user_id -> display_name
    witnesses: Dict[int, Dict[str, Any]] = field(default_factory=dict)  # user_id -> {name, side, is_eyewitness}
    statements: List[Dict[str, Any]] = field(default_factory=list)
    evidence_read_index: int = 0
    status: str = "in_session"  # "in_session" | "verdict" | "cancelled"
    verdict: Optional[Dict[str, Any]] = None
    sanction_result: Optional[Dict[str, Any]] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    panel_message_id: Optional[int] = None
    panel_view: Optional[object] = None

    @property
    def defendant_id(self) -> int:
        return int(self.case_record.get("doctor_id") or 0)

    @property
    def defendant_name(self) -> str:
        return str(self.case_record.get("doctor_name") or "主治醫師")

    @property
    def defendant_mention(self) -> str:
        did = self.defendant_id
        return f"<@{did}>" if did else f"**{self.defendant_name}**"

    @property
    def co_defendants(self) -> List[Dict[str, Any]]:
        raw = self.case_record.get("co_defendants")
        if isinstance(raw, list):
            return [
                c
                for c in raw
                if isinstance(c, dict)
                and int(c.get("user_id") or 0) != self.defendant_id
                and (c.get("display_name") or c.get("user_id"))
            ]
        return []

    @property
    def co_defendant_ids(self) -> set[int]:
        return {int(c.get("user_id") or 0) for c in self.co_defendants if int(c.get("user_id") or 0)}

    def is_defendant(self, user_id: int) -> bool:
        uid = int(user_id or 0)
        return uid == self.defendant_id or uid in self.co_defendant_ids

    @property
    def evidences(self) -> List[Dict[str, str]]:
        raw = self.indictment.get("evidences")
        if isinstance(raw, list):
            return [e for e in raw if isinstance(e, dict)]
        return []

    @property
    def is_expired(self) -> bool:
        return (datetime.datetime.now() - self.last_activity) > datetime.timedelta(
            minutes=IDLE_TIMEOUT_MINUTES
        )

    def touch(self) -> None:
        self.last_activity = datetime.datetime.now()

    def is_original_participant(self, user_id: int) -> bool:
        for p in self.case_record.get("participants") or []:
            if isinstance(p, dict) and int(p.get("user_id") or 0) == int(user_id):
                return True
        return False

    def role_of(self, user_id: int) -> str:
        if int(user_id) == self.defendant_id:
            return "defendant"
        if int(user_id) in self.co_defendant_ids:
            return "co_defendant"
        if int(user_id) in self.prosecutors:
            return "prosecutor"
        if int(user_id) in self.lawyers:
            return "lawyer"
        if int(user_id) in self.witnesses:
            return "witness"
        return "observer"


def format_medical_dossier(case_record: Dict[str, Any], *, max_history: int = 24) -> str:
    """將完整病歷、檢驗、處置與問診逐字紀錄整理成地檢署／法庭卷宗文字。"""
    co_defs = case_record.get("co_defendants") or []
    co_def_names = [
        str(c.get("display_name") or "")
        for c in co_defs
        if isinstance(c, dict) and str(c.get("display_name") or "").strip()
    ]
    lines: List[str] = []
    if str(case_record.get("hospital_case_no") or "").startswith("JUDGE-"):
        lines.append(
            "【⚠️ 法界震怒特大案件】本案被害病患竟是台灣地方法院刑事庭審判長（法官）本人！全院法官與檢察官震怒，請從嚴偵查審理！"
        )
    lines.extend([
        f"病患：{case_record.get('patient_name')}（{case_record.get('sex')}，{case_record.get('age')} 歲）｜科別：{case_record.get('department') or '門診'}",
        f"真實病因（事後揭曉）：{case_record.get('original_diagnosis')}",
        f"主責被告醫師（下令者）：{case_record.get('doctor_name')}",
    ])
    if co_def_names:
        lines.append(f"共同被告（實際執刀動刀醫師，須負連帶責任）：{'、'.join(co_def_names)}")
    lines.extend([
        f"宣告死亡原因：{case_record.get('death_reason')}",
        f"院方事故回報：{case_record.get('death_report')}",
        f"原始病史：{str(case_record.get('case_card') or '')[:400]}",
    ])

    ordered_exams = case_record.get("ordered_exams") or []
    lines.append(
        "已開立檢查：" + ("、".join(str(x) for x in ordered_exams) if ordered_exams else "【完全沒有開立任何檢查！】")
    )

    wrong_guesses = case_record.get("wrong_guesses") or []
    if wrong_guesses:
        wg_str = "、".join(
            f"{w[0]}({w[1]})" if isinstance(w, list) and len(w) >= 2 else str(w)
            for w in wrong_guesses[:8]
        )
        lines.append(f"錯誤診斷紀錄：{wg_str}")

    interventions = case_record.get("interventions") or []
    if interventions:
        lines.append("【手術／用藥／處置紀錄】")
        for idx, iv in enumerate(interventions[-10:], 1):
            if isinstance(iv, dict):
                s_list = iv.get("surgeons") or []
                s_names = "、".join(
                    str(s.get("display_name") or "") for s in s_list if isinstance(s, dict) and s.get("display_name")
                )
                s_part = f"｜執刀：{s_names}" if s_names else ""
                lines.append(
                    f"  {idx}. [{iv.get('by', '醫師')}{s_part}] 醫囑「{iv.get('action', '')}」→ 結果({iv.get('outcome_type', '')})：{iv.get('report', '')}"
                )

    history = case_record.get("history") or []
    if history:
        lines.append("【完整問診與互動筆錄（原話摘錄）】")
        for idx, item in enumerate(history[-max_history:], 1):
            if isinstance(item, dict):
                role = item.get("role", "")
                content = str(item.get("content") or "").replace("\n", " ")[:180]
                role_tag = {
                    "user": "醫師發言",
                    "assistant": "病患回應",
                    "exam": "檢查報告",
                    "chief": "劉主任建議",
                    "intervention": "手術室紀錄",
                }.get(role, role)
                lines.append(f"  {idx}. ({role_tag}) {content}")

    participants = case_record.get("participants") or []
    if participants:
        p_names = [str(p.get("display_name") or "") for p in participants if isinstance(p, dict)]
        lines.append("同場會診人員：" + "、".join(n for n in p_names if n))

    return "\n".join(lines)


def _fallback_indictment(case_record: Dict[str, Any]) -> Dict[str, Any]:
    """AI 暫時無法連線時的預設起訴書（依原始病歷與處置自動擷取證物）。"""
    evidences: List[Dict[str, str]] = []
    ordered_exams = case_record.get("ordered_exams") or []
    if not ordered_exams:
        evidences.append(
            {
                "label": "證物甲｜空白檢驗紀錄",
                "quote": "本案診療全程未開立任何一項檢驗或影像檢查。",
                "commentary": "連基礎生命徵象與檢查都沒做就動手，這不是草菅人命什麼才是？",
            }
        )
    interventions = case_record.get("interventions") or []
    for idx, iv in enumerate(interventions[-3:], len(evidences) + 1):
        if isinstance(iv, dict):
            ch = "甲乙丙丁戊"[min(idx - 1, 4)]
            evidences.append(
                {
                    "label": f"證物{ch}｜處置紀錄（{iv.get('action', '醫囑')}）",
                    "quote": f"{iv.get('by', '被告醫師')}下令「{iv.get('action', '')}」→ {iv.get('report', '')}",
                    "commentary": f"此項處置結果為「{iv.get('outcome_type', '異常')}」，直接導致病況急轉直下。",
                }
            )
    if not evidences:
        evidences.append(
            {
                "label": "證物甲｜死亡證明摘要",
                "quote": str(case_record.get("death_report") or case_record.get("death_reason") or "病患不治身亡"),
                "commentary": "病患無條件信任醫師卻命喪診間，被告顯難辭其咎。",
            }
        )

    return {
        "indict": True,
        "case_title": f"{case_record.get('patient_name', '病患')}醫療致死案",
        "charges": ["過失致死罪", "違反醫師法未盡診療注意義務"],
        "prosecutor_summary": (
            f"被告 {case_record.get('doctor_name')} 於診治 {case_record.get('patient_name')} "
            f"（真實病因：{case_record.get('original_diagnosis')}）期間，處置失當導致病患不治身亡，罪嫌重大，依法提起公訴。"
        ),
        "dismissal_reason": None,
        "evidences": evidences,
        "prosecutor_opening": "庭上！本署調閱完整問診筆錄與手術室紀錄，鐵證如山，請被告當庭交代為何把信任他的病患治到斷氣！",
        "recommended_penalty": "jailed",
    }


async def review_malpractice_case(case_record: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    """Stage 1：病患死亡後，AI 檢察官調閱完整問診紀錄，決定是否起訴並整理『宣讀證據』清單。"""
    dossier = format_medical_dossier(case_record)
    if not llm.is_configured():
        ind = _fallback_indictment(case_record)
        return True, ind

    system_prompt = (
        "你是台灣地方法院檢察署（地檢署）的資深 AI 檢察官，專辦『醫療糾紛模擬器』案件。\n"
        "你剛收到醫院自動移送的病患死亡卷宗，必須根據【完整問診紀錄、開立檢查、處置／手術與死因】決定是否起訴，並挑出最精彩、最具戲劇張力的『當庭宣讀證據』清單！\n\n"
        "審查標準：\n"
        "1. 若醫師有明顯荒謬／危險處置（未做檢查就亂開刀、切健康器官、給劇毒或禁忌藥、把危急重症趕回家、明知命危還亂搞），一律 indict=true（起訴）！\n"
        "2. 只有當醫師確實做了完整問診與合理檢查、處置符合臨床急救邏輯卻仍因罕見或不可抗力併發症死亡時，才可 indict=false（不起訴處分）。\n"
        "3. 【最精彩的宣讀證據環節】evidences 必須包含 3 至 4 項具體證物（標記證物甲、證物乙、證物丙、證物丁）：\n"
        "   - quote 必須直接摘錄卷宗中『實際發生過的醫師原話、病人盲信回應、空白檢查或致命處置』，絕不可憑空捏造沒發生過的事！\n"
        "   - commentary 用台灣檢察官當庭拍桌砲轟、帶點黑色幽默與犀利吐槽的語氣評論（1–2 句）。\n"
        "4. 全程使用台灣繁體中文，只輸出合法 JSON：\n"
        '{"indict":true或false,"case_title":"簡短聳動案名(8-18字)","charges":["罪名1","罪名2"],'
        '"prosecutor_summary":"檢察官偵結摘要(2-3句)","dismissal_reason":null或"僅不起訴時填寫理由",'
        '"evidences":[{"label":"證物甲｜短標題","quote":"原話或真實處置摘錄","commentary":"檢察官犀利點評"}],'
        '"prosecutor_opening":"檢察官起訴論告開場(2-3句)","recommended_penalty":"fine|revoked|jailed"}'
    )

    try:
        raw = await llm.chat_completion(
            [{"role": "user", "content": f"請審查以下醫院移送之病患死亡卷宗：\n\n{dossier}"}],
            system_prompt=system_prompt,
            temperature=0.65,
            max_tokens=950,
            json_mode=True,
            thinking_level="MINIMAL",
            timeout=28.0,
        )
        data = llm.extract_json_object(raw)
        indict = bool(data.get("indict", True))
        charges_raw = data.get("charges")
        charges = (
            [str(c).strip() for c in charges_raw if str(c).strip()][:4]
            if isinstance(charges_raw, list)
            else ["過失致死罪"]
        )
        if not charges and indict:
            charges = ["過失致死罪"]

        evidences: List[Dict[str, str]] = []
        raw_evs = data.get("evidences")
        if isinstance(raw_evs, list):
            for idx, item in enumerate(raw_evs[:5], 1):
                if isinstance(item, dict):
                    ch = "甲乙丙丁戊"[min(idx - 1, 4)]
                    label = str(item.get("label") or f"證物{ch}").strip()
                    quote = str(item.get("quote") or "").strip()
                    comm = str(item.get("commentary") or "").strip()
                    if quote:
                        evidences.append(
                            {
                                "label": label[:60],
                                "quote": quote[:260],
                                "commentary": comm[:200] or "此證據足以證明被告醫療處置顯有疏失！",
                            }
                        )
        if not evidences:
            evidences = _fallback_indictment(case_record)["evidences"]

        rec_pen = str(data.get("recommended_penalty") or "jailed").strip().lower()
        if rec_pen not in ("fine", "revoked", "jailed"):
            rec_pen = "jailed"

        indictment = {
            "indict": indict,
            "case_title": str(data.get("case_title") or f"{case_record.get('patient_name', '病患')}醫療糾紛案").strip()[:40],
            "charges": charges,
            "prosecutor_summary": str(data.get("prosecutor_summary") or "經本署調閱完整問診紀錄偵查終結。").strip()[:360],
            "dismissal_reason": str(data.get("dismissal_reason") or "").strip()[:300] or None,
            "evidences": evidences,
            "prosecutor_opening": str(data.get("prosecutor_opening") or "庭上，本署現當庭提示關鍵病歷與問診原話！").strip()[:320],
            "recommended_penalty": rec_pen,
        }
        return indict, indictment
    except llm.LLMError:
        ind = _fallback_indictment(case_record)
        return True, ind


async def submit_statement(
    session: CourtSession,
    *,
    user_id: int,
    display_name: str,
    role: str,  # "defendant" | "lawyer" | "prosecutor" | "witness_defense" | "witness_prosecution" | "witness_neutral"
    content: str,
) -> Dict[str, Any]:
    """記錄被告自辯、辯護律師辯詞、玩家公訴檢察官論告或證人證詞，並由法庭（AI 法官或 AI 檢察官）即席回應。"""
    if session.status != "in_session":
        raise llm.LLMError("這場醫療糾紛庭審已經結束囉。")
    if len(session.statements) >= MAX_STATEMENTS_PER_TRIAL:
        raise llm.LLMError("本庭辯論發言已達上限，請點「🔨 請法官宣判」由 AI 法官做出最終判決！")

    cleaned = (content or "").strip()
    if not cleaned:
        raise llm.LLMError("請輸入要向法庭陳述的內容！")

    session.touch()
    role_labels = {
        "defendant": "🩺 被告（主責醫師）自行辯護",
        "co_defendant": "🩸 共同被告（實際執刀醫師）自行辯護",
        "lawyer": "👔 辯護律師辯論",
        "prosecutor": "⚖️ 公訴檢察官論告（玩家）",
        "witness_defense": "👀 辯方證人作證",
        "witness_prosecution": "👉 檢方證人指證",
        "witness_neutral": "📋 現場證人陳述",
    }
    role_label = role_labels.get(role, "📋 庭上陳述")
    is_eye = session.is_original_participant(user_id)
    if role.startswith("witness") and is_eye:
        role_label += "（🏥 同場會診目擊者）"

    has_player_prosecutor = bool(session.prosecutors)
    is_prosecutor_speaking = role == "prosecutor"
    # 當玩家檢察官發言時由 AI 法官主持聽審回應；若場上已有玩家檢察官則由 AI 法官維持庭審節奏並點名控辯雙方交鋒，否則由 AI 檢察官親自反駁
    responder_title = (
        "👨‍⚖️ AI 法官庭上回應"
        if (is_prosecutor_speaking or has_player_prosecutor)
        else "⚖️ AI 檢察官即席回應"
    )

    rebuttal = ""
    if llm.is_configured():
        dossier = format_medical_dossier(session.case_record, max_history=14)
        recent_stmts = "\n".join(
            f"- {s['role_label']} {s['speaker_name']}：{s['content']}"
            for s in session.statements[-6:]
        )
        if is_prosecutor_speaking:
            system_prompt = (
                "你是醫療糾紛法庭上的台灣 AI 審判長（法官），正在聽取【玩家擔任的公訴檢察官】當庭論告、舉證或求刑。\n"
                "請根據卷宗真實紀錄給予簡短、莊嚴又不失幽默的庭上回應（1–2 句，35–95 字，繁體中文）：\n"
                "- 肯定有憑有據的指控並點名被告或辯護律師答辯；若檢察官指控超出卷宗事實，溫和提醒本院將依病歷卷宗實事求是審理。\n"
                "只輸出法官回應純文字，不加 JSON 或多餘標題。"
            )
        elif has_player_prosecutor:
            p_names = "、".join(session.prosecutors.values())
            system_prompt = (
                f"你是醫療糾紛法庭上的台灣 AI 審判長（法官），目前由玩家「{p_names}」擔任本案公訴檢察官。\n"
                "剛剛被告、辯護律師或證人發表了陳述，請簡短記明筆錄並點評關鍵爭點（1–2 句，35–95 字，繁體中文），"
                "順勢詢問公訴檢察官是否要針對此點補充詰問或反駁。\n"
                "只輸出法官回應純文字，不加 JSON 或多餘標題。"
            )
        else:
            system_prompt = (
                "你是醫療糾紛法庭上犀利、講證據又帶點《逆轉裁判》張力的台灣 AI 檢察官。\n"
                "剛剛庭上有人發表了辯詞或證詞，請你根據卷宗真實紀錄即席回應（1–2 句，35–95 字，繁體中文）：\n"
                "- 若是被告或辯護律師詭辯、甩鍋或無視卷宗事實，立刻引用實際紀錄打臉反駁（例如喊出『異議！卷宗裡明明寫著……』）。\n"
                "- 若是辯方提出真的有道理的醫學抗辯，可表現出微微動搖但仍堅持追問。\n"
                "- 若是檢方證人補刀指證，順勢見縫插針要求法官從重量刑！\n"
                "只輸出檢察官回應純文字，不加 JSON 或多餘標題。"
            )
        user_prompt = (
            f"【卷宗摘要】\n{dossier[:1400]}\n\n"
            f"【先前庭審發言】\n{recent_stmts or '（無）'}\n\n"
            f"【最新發言】\n{role_label}｜{display_name}：「{cleaned}」"
        )
        try:
            rebuttal = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.7,
                max_tokens=180,
                thinking_level="MINIMAL",
                timeout=18.0,
            )
            rebuttal = rebuttal.strip()[:260]
        except llm.LLMError:
            rebuttal = ""

    if not rebuttal:
        if is_prosecutor_speaking:
            rebuttal = "檢察官論告已載明筆錄！請被告與辯護律師針對公訴人指控提出答辯。"
        elif has_player_prosecutor:
            rebuttal = "本院已記錄上述陳述。公訴檢察官是否要針對此點提出反駁或聲請進一步詰問？"
        elif role == "witness_prosecution":
            rebuttal = "檢方感謝證人據實作證！庭上請看，連旁人都看不下去被告的離譜行徑！"
        else:
            rebuttal = "異議！這套說詞與病歷卷宗上的實際處置紀錄明顯兜不攏，檢方堅持起訴立場！"

    entry = {
        "index": len(session.statements) + 1,
        "role": role,
        "role_label": role_label,
        "speaker_id": int(user_id),
        "speaker_name": display_name,
        "is_eyewitness": is_eye,
        "content": cleaned[:400],
        "responder_title": responder_title,
        "prosecutor_rebuttal": rebuttal,
    }
    session.statements.append(entry)
    return entry


async def deliver_verdict(session: CourtSession) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Stage 4：AI 法官綜合完整病歷、處置合理性與庭上所有辯詞／證詞做出最終判決並執行懲罰！"""
    if session.status != "in_session":
        raise llm.LLMError("本案已經宣判結案囉。")

    session.touch()
    dossier = format_medical_dossier(session.case_record, max_history=20)
    evidences_text = "\n".join(
        f"- {e.get('label', '證物')}：「{e.get('quote', '')}」（檢方：{e.get('commentary', '')}）"
        for e in session.evidences
    )
    stmts_text = (
        "\n".join(
            f"{s['index']}. [{s['role_label']}] {s['speaker_name']}：「{s['content']}」\n   → 庭上回應：{s['prosecutor_rebuttal']}"
            for s in session.statements
        )
        if session.statements
        else "（控辯雙方均未發表額外陳述，由本院逕依卷宗證據裁判。）"
    )

    verdict: Dict[str, Any] = {}
    if llm.is_configured():
        system_prompt = (
            "你是台灣地方法院刑事庭的資深 AI 法官，正在審理『醫療糾紛模擬器』案件。\n"
            "你必須公正、專業又富戲劇感地綜合評估：\n"
            "1. 病歷與真實病因（疾病是否兇險難判）\n"
            "2. 醫師問診、開立檢查與處置的合理性（究竟是盡力急救不幸失敗，還是沒檢查就亂開刀／給毒藥／草菅人命）\n"
            "3. 庭上控辯雙方攻防：包含玩家公訴檢察官的論告與求刑、被告自辯、辯護律師的辯詞以及證人的證詞說服力（如果律師或被告辯得極具醫學邏輯，真的可以減刑甚至改判無罪；如果玩家檢察官引經據典論告犀利、證人紛紛補刀或被告胡言亂語，就從重判處吊銷執照或入獄！）\n\n"
            "四種判決類型 verdict_type（必選其一）：\n"
            "- acquitted（無罪）：合理醫療行為或辯護極具說服力，罪證不足，當庭無罪開釋（fine_points=0, penalty_minutes=0）。\n"
            "- fine（罰款）：輕度過失、疏未檢查但非蓄意惡搞，處猜病積分罰鍰（fine_points 填 10 到 50 整數，penalty_minutes=0）。\n"
            "- revoked（吊銷執照）：重大過失、嚴重誤判或荒謬醫療行為，吊銷醫師執照（penalty_minutes 填 15 到 60 整數，期間不可看診，需期滿或通過補考復照；fine_points=0）。\n"
            "- jailed（入獄）：極端離譜／蓄意惡搞害命（如亂切心腦、餵漂白水、命危趕回家、無檢查亂截肢致死），判處入獄服刑並發監『監獄診所』勞役（penalty_minutes 填 30 到 90 整數；fine_points=0）。\n\n"
            "全程使用台灣繁體中文與擬真台灣法院判決書風格，只輸出合法 JSON：\n"
            '{"verdict_type":"acquitted|fine|revoked|jailed","verdict_title":"簡短宣判標題(8-20字)",'
            '"fine_points":0到50整數,"penalty_minutes":0到90整數,'
            '"judgment_main":"判決主文(1-2句，例：被告ＯＯＯ犯業務過失致死罪，處有期徒刑……)",'
            '"reasoning":"判決理由(3-5句，務必具體評析病歷處置合理性與庭上各方的辯詞／證詞)",'
            '"judge_remark":"法官退庭金句評語(1句)"}'
        )
        user_prompt = (
            f"【起訴罪名】{'、'.join(session.indictment.get('charges') or ['過失致死罪'])}\n"
            f"【醫院卷宗與處置紀錄】\n{dossier}\n\n"
            f"【檢方當庭宣讀之證據】\n{evidences_text}\n\n"
            f"【庭上辯論與證人證詞】\n{stmts_text}"
        )
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.55,
                max_tokens=750,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=30.0,
            )
            parsed = llm.extract_json_object(raw)
            vtype = str(parsed.get("verdict_type") or "fine").strip().lower()
            if vtype not in ("acquitted", "fine", "revoked", "jailed"):
                vtype = "fine"
            fine_pts = max(10, min(50, int(parsed.get("fine_points") or 20))) if vtype == "fine" else 0
            if vtype == "revoked":
                pen_mins = max(15, min(60, int(parsed.get("penalty_minutes") or 30)))
            elif vtype == "jailed":
                pen_mins = max(30, min(90, int(parsed.get("penalty_minutes") or 60)))
            else:
                pen_mins = 0
            verdict = {
                "verdict_type": vtype,
                "verdict_title": str(parsed.get("verdict_title") or "宣判結果").strip()[:40],
                "fine_points": fine_pts,
                "penalty_minutes": pen_mins,
                "judgment_main": str(parsed.get("judgment_main") or "依法宣判如主文。").strip()[:280],
                "reasoning": str(parsed.get("reasoning") or "本院綜觀卷宗證據與庭上辯論，認事用法如下。").strip()[:700],
                "judge_remark": str(parsed.get("judge_remark") or "醫者仁心，下刀前請三思。").strip()[:160],
            }
        except (llm.LLMError, ValueError, TypeError):
            verdict = {}

    if not verdict:
        rec_pen = str(session.indictment.get("recommended_penalty") or "fine")
        vtype = rec_pen if rec_pen in ("fine", "revoked", "jailed") else "fine"
        fine_pts = 25 if vtype == "fine" else 0
        pen_mins = 30 if vtype == "revoked" else (50 if vtype == "jailed" else 0)
        verdict = {
            "verdict_type": vtype,
            "verdict_title": {
                "fine": "判處醫療過失罰鍰",
                "revoked": "吊銷醫師執照處分",
                "jailed": "判處入獄並發監監獄診所",
            }[vtype],
            "fine_points": fine_pts,
            "penalty_minutes": pen_mins,
            "judgment_main": f"被告 {session.defendant_name} 醫療處置顯有疏失致病患不治，依法處分如主文。",
            "reasoning": f"被告於診治 {session.case_record.get('patient_name')} 期間未能審慎評估即執行致命處置（{session.case_record.get('death_reason')}），本院審酌庭上辯詞後裁定如主文。",
            "judge_remark": "下次記得先開檢查再拿手術刀！",
        }

    # 執行實際系統處分（主責被告全額承擔；被 tag 實際執刀之共同被告連帶承擔 50% 責任！）
    vtype = str(verdict["verdict_type"])
    sanction_result: Dict[str, Any] = {"verdict_type": vtype, "co_defendant_penalties": []}
    co_fine_pts = max(5, int(verdict["fine_points"]) // 2) if vtype == "fine" else 0
    co_pen_mins = (
        max(10, int(verdict["penalty_minutes"]) // 2)
        if vtype == "revoked"
        else (max(20, int(verdict["penalty_minutes"]) // 2) if vtype == "jailed" else 0)
    )

    if vtype == "fine" and session.defendant_id:
        actual_delta, new_score = caibing_db.adjust_user_score(
            session.defendant_id, session.defendant_name, -int(verdict["fine_points"])
        )
        sanction_result["actual_deducted"] = abs(actual_delta)
        sanction_result["new_score"] = new_score
    elif vtype == "revoked" and session.defendant_id:
        sanc = caibing_db.apply_doctor_sanction(
            session.defendant_id,
            session.defendant_name,
            status="revoked",
            minutes=int(verdict["penalty_minutes"]),
            reason=str(verdict["judgment_main"]),
            case_id=session.case_id,
        )
        sanction_result.update(sanc)
    elif vtype == "jailed" and session.defendant_id:
        sanc = caibing_db.apply_doctor_sanction(
            session.defendant_id,
            session.defendant_name,
            status="jailed",
            minutes=int(verdict["penalty_minutes"]),
            reason=str(verdict["judgment_main"]),
            case_id=session.case_id,
        )
        sanction_result.update(sanc)

    # 實際執刀共同被告連帶責任
    for cd in session.co_defendants:
        cd_id = int(cd.get("user_id") or 0)
        cd_name = str(cd.get("display_name") or "執刀醫師")
        if not cd_id:
            continue
        cd_mention = f"<@{cd_id}>"
        if vtype == "fine":
            d_delta, d_new = caibing_db.adjust_user_score(cd_id, cd_name, -co_fine_pts)
            sanction_result["co_defendant_penalties"].append(
                {
                    "user_id": cd_id,
                    "display_name": cd_name,
                    "mention": cd_mention,
                    "fine_points": co_fine_pts,
                    "actual_deducted": abs(d_delta),
                    "new_score": d_new,
                }
            )
        elif vtype == "revoked":
            csanc = caibing_db.apply_doctor_sanction(
                cd_id,
                cd_name,
                status="revoked",
                minutes=co_pen_mins,
                reason=f"實際執刀連帶責任：{verdict['judgment_main']}",
                case_id=session.case_id,
            )
            sanction_result["co_defendant_penalties"].append(
                {
                    "user_id": cd_id,
                    "display_name": cd_name,
                    "mention": cd_mention,
                    "remaining_minutes": csanc["remaining_minutes"],
                }
            )
        elif vtype == "jailed":
            csanc = caibing_db.apply_doctor_sanction(
                cd_id,
                cd_name,
                status="jailed",
                minutes=co_pen_mins,
                reason=f"實際執刀連帶責任：{verdict['judgment_main']}",
                case_id=session.case_id,
            )
            sanction_result["co_defendant_penalties"].append(
                {
                    "user_id": cd_id,
                    "display_name": cd_name,
                    "mention": cd_mention,
                    "remaining_minutes": csanc["remaining_minutes"],
                }
            )

    session.verdict = verdict
    session.sanction_result = sanction_result
    session.status = "verdict"

    db.save_verdict(session.case_id, verdict_type=vtype, verdict=verdict)
    db.record_trial_stats(
        defendant_id=session.defendant_id,
        defendant_name=session.defendant_name,
        co_defendants=session.co_defendants,
        co_fine_points=co_fine_pts,
        verdict_type=vtype,
        fine_points=int(verdict.get("fine_points") or 0),
        lawyers=session.lawyers,
        prosecutors=session.prosecutors,
        witnesses=session.witnesses,
    )
    return verdict, sanction_result
