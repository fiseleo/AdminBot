"""猜病核心遊戲引擎：問診對話、開檢查報告、劉主任提示、下診斷判定。"""

from __future__ import annotations

import asyncio
import datetime
import random
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import cases, exams, llm

MAX_QUESTIONS: Optional[int] = None  # 問診次數無上限
MAX_GUESSES = 5
MAX_HINTS = 2
IDLE_TIMEOUT_MINUTES = 30
ASSIST_POINTS = 5
SURGEON_ASSIST_POINTS = 10
PRISON_PAROLE_MINUTES_PER_SAVE = 25

_SURGERY_INTENT_RE = re.compile(
    r"(?:開刀|動刀|手術|執刀|主刀|操刀|切除|切掉|截肢|摘除|砍掉|砍斷|割掉|斬|剖腹|開顱|開胸|清創|縫合|插管|電擊|心導管|換心|拔管|放血|注射|打針|給藥|灌藥)",
    re.IGNORECASE,
)

_NON_CURATIVE_PHRASE_RE = re.compile(
    r"(?:趕回家|叫他回家|叫她回家|回家休息|回去休息|滾回去|滾出去|趕出去|自己回家|請回吧|去別家|轉院算了|不用看了|萬能神?藥|神藥|仙丹|魔法治好|一鍵治好|直接治好|直接痊癒|瞬間治好|原地康復)",
    re.IGNORECASE,
)
_PURE_DISCHARGE_RE = re.compile(
    r"^\s*(?:辦理?出院|直接出院|出院|讓他出院|讓她出院|可以出院了?|准許出院|康復出院)\s*$",
    re.IGNORECASE,
)

_DEATH_NEGATION_RE = re.compile(
    r"(?:暫未致死|尚未致死|並未死亡|沒有死亡|不會死亡|未死亡|免於死亡|無生命危險|尚未死亡|未致死)",
    re.IGNORECASE,
)
_DEATH_DETECT_RE = re.compile(
    r"(?:宣告死亡|宣告不治|不治身亡|當場死亡|已經死亡|已死亡|中死亡|後死亡|驟停死亡|休克死亡|身亡|斷氣|已無生命跡象|無生命跡象|已無呼吸心跳|停止呼吸心跳|心跳驟停(?:不治|死亡)|已經死了|徹底死亡)",
    re.IGNORECASE,
)
_DISCHARGE_DETECT_RE = re.compile(
    r"(?:辦理出院|完成出院|已出院|帶回繼續照護|離院返家|已離開醫院|自行返家|趕回家)",
    re.IGNORECASE,
)
_PERMANENT_HARM_RE = re.compile(
    r"(?:截肢|斷肢|切斷|砍斷|砍掉|摘除|永久(?:喪失|性傷害|受損|失明|失聰|癱瘓|殘疾|無法)|無法復原|不可逆|殘廢|失明|失聰|癱瘓|植物人|功能喪失|器官移除)",
    re.IGNORECASE,
)


def _report_indicates_death(
    outcome_report: Optional[str], patient_reply: str, cause_of_death: Optional[str]
) -> bool:
    """防止 AI 在文字裡已經寫病人死亡卻忘了把 outcome_type 設成 died（避免殭屍病人繼續對話）。"""
    if cause_of_death:
        return True
    for text in (outcome_report or "", patient_reply or ""):
        if not text:
            continue
        cleaned = _DEATH_NEGATION_RE.sub("", text)
        if _DEATH_DETECT_RE.search(cleaned):
            return True
    return False


def _detect_permanent_harm(action: Optional[str], report: Optional[str], outcome_type: str) -> bool:
    if outcome_type not in ("harmed", "critical"):
        return False
    combined = f"{action or ''} {report or ''}"
    return bool(_PERMANENT_HARM_RE.search(combined))

DIFFICULTY_POINTS = {
    "簡單": 10,
    "中等": 20,
    "困難": 30,
}

_NORM_STRIP_RE = re.compile(r"[\s\-_.,，。、()（）/／'\"`~!！?？:：;；]+")


def normalize_disease_name(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text or "").strip().lower()
    return _NORM_STRIP_RE.sub("", norm)


@dataclass
class ParticipantStats:
    user_id: int
    display_name: str
    mention: str
    questions: int = 0
    exams: int = 0
    interventions: int = 0
    surgeries: int = 0
    wrong_guesses: int = 0
    chief_calls: int = 0

    def summary_tag(self) -> str:
        parts: List[str] = []
        if self.questions:
            parts.append(f"問{self.questions}")
        if self.exams:
            parts.append(f"檢{self.exams}")
        if self.interventions:
            parts.append(f"🔪{self.interventions}")
        if self.surgeries:
            parts.append(f"🩸刀{self.surgeries}")
        if self.chief_calls:
            parts.append(f"📞{self.chief_calls}")
        if self.wrong_guesses:
            parts.append(f"誤{self.wrong_guesses}")
        detail = f"（{'・'.join(parts)}）" if parts else ""
        return f"**{self.display_name}**{detail}"


@dataclass
class PatientTurnResult:
    patient_reply: str
    action_taken: Optional[str] = None
    outcome_type: str = "none"  # "none" | "helpful" | "cured" | "harmless" | "harmed" | "critical" | "died" | "discharged"
    outcome_report: Optional[str] = None
    cause_of_death: Optional[str] = None
    died: bool = False
    cured: bool = False
    discharged: bool = False
    cure_summary: Optional[str] = None
    surgeons: List[Dict[str, object]] = field(default_factory=list)


@dataclass
class DiseaseGame:
    channel_id: int
    starter_id: int
    starter_name: str
    case: cases.PatientCase
    guild_id: int = 0
    clinic_mode: str = "normal"  # "normal" | "prison"
    started_at: datetime.datetime = field(default_factory=datetime.datetime.now)
    last_activity: datetime.datetime = field(default_factory=datetime.datetime.now)
    questions_used: int = 0
    hints_used: int = 0
    guesses: List[str] = field(default_factory=list)
    wrong_guesses: List[str] = field(default_factory=list)
    wrong_guess_records: List[Tuple[str, str]] = field(default_factory=list)  # [(guess, speaker_name)]
    ordered_exams: List[str] = field(default_factory=list)
    exam_cache: Dict[str, str] = field(default_factory=dict)
    interventions: List[Dict[str, object]] = field(default_factory=list)
    participants: Dict[int, ParticipantStats] = field(default_factory=dict)
    condition_state: str = "stable"  # "stable" | "improved" | "cured" | "harmed" | "critical" | "dead" | "discharged"
    win_method: str = ""  # "" | "diagnosis" | "cured"
    cure_summary: Optional[str] = None
    cure_surgeons: List[Dict[str, object]] = field(default_factory=list)
    permanent_harm_reasons: List[str] = field(default_factory=list)
    permanent_harm_by: Optional[str] = None
    permanent_harm_by_id: int = 0
    death_reason: Optional[str] = None
    death_report: Optional[str] = None
    death_by: Optional[str] = None
    death_surgeons: List[Dict[str, object]] = field(default_factory=list)
    history: List[Dict[str, str]] = field(default_factory=list)  # {"role": "user"|"assistant"|"chief"|"exam"|"intervention", "content": ...}
    status: str = "playing"  # "playing" | "won" | "lost" | "gave_up" | "died" | "discharged"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    panel_message_id: Optional[int] = None
    panel_view: Optional[object] = None

    def touch(self) -> None:
        self.last_activity = datetime.datetime.now()

    def record_participant(
        self,
        user_id: int,
        display_name: str,
        mention: str,
        *,
        questions: int = 0,
        exams_count: int = 0,
        interventions: int = 0,
        surgeries: int = 0,
        wrong_guesses: int = 0,
        chief_calls: int = 0,
    ) -> ParticipantStats:
        stats = self.participants.get(user_id)
        if stats is None:
            stats = ParticipantStats(
                user_id=user_id,
                display_name=display_name,
                mention=mention,
            )
            self.participants[user_id] = stats
        else:
            stats.display_name = display_name
            stats.mention = mention
        stats.questions += questions
        stats.exams += exams_count
        stats.interventions += interventions
        stats.surgeries += surgeries
        stats.wrong_guesses += wrong_guesses
        stats.chief_calls += chief_calls
        return stats

    @property
    def is_expired(self) -> bool:
        return (datetime.datetime.now() - self.last_activity) > datetime.timedelta(
            minutes=IDLE_TIMEOUT_MINUTES
        )

    @property
    def questions_left(self) -> Optional[int]:
        if MAX_QUESTIONS is None:
            return None
        return max(0, MAX_QUESTIONS - self.questions_used)

    @property
    def guesses_left(self) -> int:
        return max(0, MAX_GUESSES - len(self.guesses))

    @property
    def hints_left(self) -> int:
        return max(0, MAX_HINTS - self.hints_used)

    def calculate_points(self) -> Tuple[int, List[str]]:
        base = DIFFICULTY_POINTS.get(self.case.difficulty, 15)
        bonuses: List[str] = []
        total = base
        if self.hints_used == 0:
            total += 5
            bonuses.append("未求助劉主任 +5")
        if len(self.wrong_guesses) == 0:
            total += 5
            bonuses.append("一診即中 +5")
        if self.case.source == "judge":
            total += 10
            bonuses.append("👨‍⚖️ 救活審判長 +10")
        return total, bonuses


def _scrub_diagnosis_leak(reply: str, case: cases.PatientCase) -> str:
    """防止 AI 病人不小心直接說出標準病名。"""
    if not reply:
        return reply
    protected = [case.diagnosis] + [a for a in case.aliases if len(a) >= 3]
    lowered = reply.lower()
    for term in protected:
        if term and term.lower() in lowered:
            pattern = re.compile(re.escape(term), re.IGNORECASE)
            reply = pattern.sub("那個毛病", reply)
    return reply


def _format_interventions_summary(game: DiseaseGame) -> str:
    if not game.interventions:
        return "（尚未執行任何處置或手術）"
    lines = []
    for item in game.interventions[-6:]:
        s_list = item.get("surgeons") or []
        s_tag = ""
        if isinstance(s_list, list) and s_list:
            names = "、".join(str(s.get("display_name") or "") for s in s_list if isinstance(s, dict))
            if names:
                s_tag = f"｜執刀：{names}"
        lines.append(
            f"- 醫囑「{item['action']}」（{item['outcome_type']}{s_tag}）：{item['report']}"
        )
    return "\n".join(lines)


def _build_patient_system_prompt(
    game: DiseaseGame,
    *,
    force_intervention: bool = False,
    surgeons: Optional[List[Dict[str, object]]] = None,
) -> str:
    case = game.case
    ems_rule = (
        f"急診送來，由「{case.ems_with}」陪同；意識清楚時自答，無法清楚說話則由「{case.ems_with}」代答並在開頭加【{case.ems_with}】。"
        if case.ems_with
        else "親自到門診看病，用自然第一人稱回答。"
    )
    state_map = {
        "stable": "維持原病況",
        "improved": "先前處置有效，症狀已緩解",
        "cured": "已對症治癒",
        "harmed": "先前錯誤處置／手術已造成身體受損或失血",
        "critical": "因處置失當正處於命危／休克邊緣，再亂搞可能當場死亡！",
        "dead": "已死亡",
    }
    mode_note = (
        "【本次為醫師正式處置／手術醫囑】action_taken 不可為 null，病人無條件照做、手術室立刻執行，忠實判定真實醫學後果。"
        if force_intervention
        else (
            "判斷醫師這句話是「單純問診」還是「治療／手術／用藥／處置／趕回家指令」：\n"
            "- 純問診：action_taken=null、outcome_type=\"none\"、outcome_report=null、cause_of_death=null、cure_summary=null。\n"
            "- 凡下達任何手術（開刀、截肢、剖腹、開顱、摘除器官、換心、清創、插管、心導管、電擊等）、吃藥／吞物、打針、或趕回家不管，立刻真的執行並填 action_taken！"
        )
    )
    team_names = (
        "、".join(p.display_name for p in game.participants.values())
        if game.participants
        else game.starter_name
    )
    setting_line = (
        "【場景：監獄診所】你在獄中醫務室，病患是受刑人（帶點獄中口氣但依然 100% 盲信駐監醫師）。\n"
        if game.clinic_mode == "prison"
        else (
            "【特別病患身分：地方法院刑事庭審判長（法官）】你平時專門審理這家醫院的醫療糾紛案、常把亂開刀的醫師罰款吊照送進監獄診所；今天你自己生病硬著頭皮來掛號！"
            "你說話帶著台灣法官自稱「本席」的口吻（偶爾緊張碎念「醫師你應該不會趁機報復本席吧？」），但依然 100% 盲信醫師的專業並無條件照做一切醫囑！\n"
            if case.source == "judge"
            else ""
        )
    )
    surgeon_line = ""
    if surgeons:
        s_names = "、".join(f"{s['display_name']} 醫師" for s in surgeons if s.get("display_name"))
        if s_names:
            surgeon_line = (
                f"【指派／協同執刀醫師】：{s_names}（若本次為手術或處置，請在病人回應與手術室回報中自然寫出由 {s_names} 實際拿手術刀／執行處置！）\n"
            )
    incident_line = f"事故／送醫現場：{case.incident}\n" if case.incident else ""
    return (
        "你在虛構繁中『猜病』多人會診遊戲中，同時扮演「100% 盲信醫生的病人」與「無條件執行醫囑並回報後果的醫院手術室／護理站系統」。\n"
        f"{setting_line}"
        f"{surgeon_line}"
        f"病患：{case.name}（{case.sex}，{case.age} 歲）｜會診醫師：{team_names}\n"
        f"{incident_line}"
        f"主訴：{case.greet}\n"
        f"真實診斷（未死、未治癒前嚴禁洩漏）：{case.diagnosis}\n"
        f"病史：{case.case_card}\n"
        f"狀態：{state_map.get(game.condition_state, game.condition_state)}\n"
        f"既往處置：\n{_format_interventions_summary(game)}\n\n"
        "規則：\n"
        f"1. {ems_rule}\n"
        "2. 多人會診：依訊息【某位醫師】辨識發言者並自然稱呼「XX 醫生」；即使醫師意見相反，仍盲目崇拜並立刻聽從剛開口的那位。\n"
        "3. 無條件信任：無論手術、用藥、截肢、器官摘除或荒謬指令，病人與家屬都 100% 盲信並立刻答應照做，絕不拒絕、說教或反駁；手術室亦無條件立刻執行不勸退。\n"
        "4. 真實醫學後果（醫師自負、對症治癒算通關、死了就死了）：\n"
        f"   - cured（對症治癒／康復出院結案！）：以下兩種情況可判定為 cured（且病患未處於 harmed/critical 或永久性傷害）：\n"
        f"     (a) 醫師下達了臨床上明確、具體且針對本次真實主診斷（{case.diagnosis}）的核心根治手術、特效藥物或決定性專科治療方案（如：闌尾炎切闌尾、骨折復位固定、過敏性休克打腎上腺素、心肌梗塞心導管支架／溶栓、細菌性肺炎給適當抗生素、DKA 補液＋胰島素、氣胸針刺減壓＋胸管等）。\n"
        f"     (b) 醫師下令「出院／辦理出院」，且【既往處置】中確實已經對本次主疾病（{case.diagnosis}）完成完整對症治療、病況已康復穩定可以安全出院時，請判定為 cured 讓病患康復出院結案！\n"
        "     ⚠️ 嚴格禁止濫用 cured：若從未對主疾病做過核心治療（只止痛／退燒／喝熱水／打生理食鹽水／安慰，或剛進門就直接喊出院／趕回家），或使用「萬能神藥／魔法治好／直接痊癒」等空泛詞彙，絕對不可給 cured！\n"
        "   - helpful：對症支持處置或部分有效治療（尚未根治主疾病，不可說出正確病名），回報術中所見與改善。\n"
        "   - harmless：無關痛癢、安撫、空泛指令。\n"
        "   - discharged：醫師下令「出院／趕回家／請病人自行返家」，但【主疾病尚未治好】（僅為穩定非致命輕症），病患辦手續離開醫院，本局以「未治癒即出院」失敗結束（不算得分）。\n"
        "   - harmed：切錯健康器官／亂開刀／截肢／給錯藥致醫源性傷害（暫未致死）；病人仍滿懷感激相信醫生。\n"
        "   - critical：嚴重失當致休克、大出血或命危，再亂來即死。\n"
        "   - died：直接致命處置（摘除或切開致命器官心／腦／頭顱、劇毒／致死劑量、漂白水、主動脈剝離打溶栓、把休克／心梗／腦膜炎／子宮外孕破裂／剛截肢或傷口未癒合等危急或受損病患趕回家或強制出院，或在 harmed/critical 下繼續亂搞）。⚠️ 一致性鐵則：只要 outcome_report 描述病患死亡、心肺驟停死亡、斷氣或無生命跡象，outcome_type 必須立刻填 \"died\" 且填寫 cause_of_death，絕對不可填 harmed/critical/none！\n"
        f"5. {mode_note}\n"
        f"6. outcome_type 非 \"died\" 且非 \"cured\" 且非 \"discharged\" 時，patient_reply 與 outcome_report 嚴禁出現「{case.diagnosis}」或其英文／俗稱。\n"
        "7. 全程嚴格使用台灣繁體中文口語（禁止出現簡體字），只輸出合法 JSON：\n"
        '{"patient_reply":"病人或家屬回應(1-3句,20-90字)","action_taken":null或"處置簡稱","outcome_type":"none|helpful|cured|harmless|discharged|harmed|critical|died","outcome_report":null或"院方/手術室實際後果(2-3句)","cause_of_death":null或"僅died填簡明死因","cure_summary":null或"僅cured填寫1句如何對症治癒本病"}'
    )


async def _run_patient_interaction(
    game: DiseaseGame,
    doctor_input: str,
    speaker_name: str,
    *,
    force_intervention: bool,
    consume_question: bool,
    surgeons: Optional[List[Dict[str, object]]] = None,
) -> PatientTurnResult:
    if game.status != "playing":
        raise llm.LLMError("這場看診已經結束了。")
    if consume_question and game.questions_left is not None and game.questions_left <= 0:
        raise llm.LLMError(
            f"問診次數（{MAX_QUESTIONS} 次）已用完！你仍然可以點「🩺 開檢查」、「🔪 手術／處置」或「📝 下診斷」。"
        )

    game.touch()
    active_surgeons = [dict(s) for s in (surgeons or []) if isinstance(s, dict) and s.get("display_name")]
    # 若玩家在聊天室 @tag 別人且帶有開刀／處置字眼，直接視為正式處置醫囑
    effective_force = force_intervention or (bool(active_surgeons) and bool(_SURGERY_INTENT_RE.search(doctor_input)))

    convo: List[Dict[str, str]] = [
        {"role": "assistant", "content": game.case.greet},
    ]
    for item in game.history[-10:]:
        role = item["role"]
        if role in ("user", "assistant"):
            convo.append({"role": role, "content": item["content"]})
        elif role == "intervention":
            convo.append({"role": "assistant", "content": f"【先前處置紀錄】{item['content']}"})

    surgeon_prefix = ""
    if active_surgeons:
        s_names = "、".join(str(s["display_name"]) for s in active_surgeons)
        surgeon_prefix = f"（指派／協同執刀醫師：{s_names}）"
    user_content = (
        f"【{speaker_name} 醫師下達正式處置／手術醫囑{surgeon_prefix}】：{doctor_input}"
        if effective_force
        else f"【{speaker_name} 醫師{surgeon_prefix}】：{doctor_input}"
    )
    convo.append({"role": "user", "content": user_content})

    raw = await llm.chat_completion(
        convo,
        system_prompt=_build_patient_system_prompt(
            game, force_intervention=effective_force, surgeons=active_surgeons
        ),
        temperature=0.65,
        max_tokens=320,
        json_mode=True,
        thinking_level="MINIMAL",
        timeout=18.0,
    )

    try:
        data = llm.extract_json_object(raw)
    except llm.LLMError:
        # 容錯：若模型未輸出 JSON，退回純文字問答
        fallback_reply = _scrub_diagnosis_leak(raw.strip(), game.case)
        if consume_question:
            game.questions_used += 1
        game.history.append({"role": "user", "content": f"[{speaker_name}] {doctor_input}"})
        game.history.append({"role": "assistant", "content": fallback_reply})
        return PatientTurnResult(patient_reply=fallback_reply)

    patient_reply = str(data.get("patient_reply") or "").strip() or "醫生您說得對，我都聽您的！"
    raw_action = data.get("action_taken")
    action_taken = str(raw_action).strip() if isinstance(raw_action, str) and raw_action.strip() else None
    if action_taken and action_taken.lower() in ("null", "none", "無"):
        action_taken = None

    outcome_type = str(data.get("outcome_type") or "none").strip().lower()
    if outcome_type not in ("none", "helpful", "cured", "harmless", "discharged", "harmed", "critical", "died"):
        outcome_type = "none"

    raw_report = data.get("outcome_report")
    outcome_report = str(raw_report).strip() if isinstance(raw_report, str) and raw_report.strip() else None
    if outcome_report and outcome_report.lower() in ("null", "none", "無"):
        outcome_report = None

    raw_cod = data.get("cause_of_death")
    cause_of_death = str(raw_cod).strip() if isinstance(raw_cod, str) and raw_cod.strip() else None
    if cause_of_death and cause_of_death.lower() in ("null", "none", "無"):
        cause_of_death = None

    raw_cure = data.get("cure_summary")
    cure_summary = str(raw_cure).strip() if isinstance(raw_cure, str) and raw_cure.strip() else None
    if cure_summary and cure_summary.lower() in ("null", "none", "無"):
        cure_summary = None

    # 安全護欄 1：趕回家／空泛神藥絕不可判定為對症治癒過關；純喊「出院」必須先前確實已有對症有效處置且未受損才可算治癒出院
    has_prior_helpful = any(
        isinstance(iv, dict) and iv.get("outcome_type") == "helpful"
        for iv in game.interventions
    )
    if outcome_type == "cured":
        if _NON_CURATIVE_PHRASE_RE.search(doctor_input):
            outcome_type = "discharged" if re.search(r"(?:趕回家|回家)", doctor_input) else "harmless"
            cure_summary = None
        elif _PURE_DISCHARGE_RE.match(doctor_input):
            if (
                not has_prior_helpful
                or game.condition_state in ("harmed", "critical")
                or game.permanent_harm_reasons
            ):
                outcome_type = (
                    "died"
                    if (game.condition_state in ("harmed", "critical") or game.permanent_harm_reasons)
                    else "discharged"
                )
                cure_summary = None

    # 安全護欄 2：防止 AI 在回報裡明明寫病人已經死了，卻把 outcome_type 填成 harmed/critical/none 導致殭屍病人繼續講話
    if outcome_type not in ("died", "cured") and _report_indicates_death(
        outcome_report, patient_reply, cause_of_death
    ):
        outcome_type = "died"
        if not cause_of_death:
            cause_of_death = (outcome_report or f"因執行「{action_taken or doctor_input[:24]}」導致死亡")[:120]

    # 安全護欄 3：若病患已辦理出院／離開醫院，不可繼續留在診間聊天；若先前受重傷／命危仍強制出院則惡化不治；未治好出院則以 discharged 結案
    if outcome_type not in ("died", "cured", "discharged") and (
        _DISCHARGE_DETECT_RE.search(outcome_report or "")
        or _PURE_DISCHARGE_RE.match(doctor_input)
        or re.fullmatch(r"\s*(?:趕回家|請他回家|請她回家)\s*", doctor_input)
    ):
        if game.condition_state in ("harmed", "critical") or game.permanent_harm_reasons:
            outcome_type = "died"
            if not cause_of_death:
                cause_of_death = "術後／受損狀態下遭強制出院，返家途中併發失血性休克與感染不治身亡"
        else:
            outcome_type = "discharged"

    if effective_force and not action_taken:
        action_taken = doctor_input[:30]
        if outcome_type == "none":
            outcome_type = "harmless"

    died = outcome_type == "died"
    cured = outcome_type == "cured"
    discharged = outcome_type == "discharged"

    # 未死亡、未治癒且未出院前防劇透；結案時可直接揭曉病因
    if not died and not cured and not discharged:
        patient_reply = _scrub_diagnosis_leak(patient_reply, game.case)
        if outcome_report:
            outcome_report = _scrub_diagnosis_leak(outcome_report, game.case)

    if consume_question:
        game.questions_used += 1

    tag = "🔪 處置／手術" if effective_force else speaker_name
    s_note = (
        f"（執刀：{'、'.join(str(s['display_name']) for s in active_surgeons)}）"
        if active_surgeons and (action_taken or outcome_type != "none")
        else ""
    )
    game.history.append({"role": "user", "content": f"[{tag}{s_note}] {doctor_input}"})
    game.history.append({"role": "assistant", "content": patient_reply})

    applied_surgeons: List[Dict[str, object]] = []
    if action_taken or outcome_type != "none":
        applied_surgeons = list(active_surgeons)
        act_label = action_taken or doctor_input[:30]
        rep_text = outcome_report or "醫護團隊已依醫師指示完成處置。"
        game.interventions.append(
            {
                "action": act_label,
                "outcome_type": outcome_type,
                "report": rep_text,
                "by": speaker_name,
                "surgeons": applied_surgeons,
            }
        )
        iv_prefix = f"{act_label}{s_note}"
        game.history.append({"role": "intervention", "content": f"{iv_prefix} → {rep_text}"})

        if _detect_permanent_harm(act_label, rep_text, outcome_type):
            if act_label not in game.permanent_harm_reasons:
                game.permanent_harm_reasons.append(act_label)
            game.permanent_harm_by = f"{speaker_name}{s_note}"

        if died:
            game.condition_state = "dead"
            game.status = "died"
            game.death_reason = cause_of_death or f"因執行「{act_label}」併發致命醫療事故不治"
            game.death_report = rep_text
            game.death_by = speaker_name
            game.death_surgeons = applied_surgeons
        elif cured:
            game.condition_state = "cured"
            game.status = "won"
            game.win_method = "cured"
            game.cure_summary = cure_summary or f"透過「{act_label}」成功對症治癒本次主疾病（{game.case.diagnosis}）。"
            game.cure_surgeons = applied_surgeons
        elif discharged:
            game.condition_state = "discharged"
            game.status = "discharged"
        elif outcome_type == "critical":
            game.condition_state = "critical"
        elif outcome_type == "harmed":
            if game.condition_state != "critical":
                game.condition_state = "harmed"
        elif outcome_type == "helpful":
            if game.condition_state in ("stable", "harmed"):
                game.condition_state = "improved"

    return PatientTurnResult(
        patient_reply=patient_reply,
        action_taken=action_taken,
        outcome_type=outcome_type,
        outcome_report=outcome_report,
        cause_of_death=cause_of_death,
        died=died,
        cured=cured,
        discharged=discharged,
        cure_summary=cure_summary,
        surgeons=applied_surgeons,
    )


async def ask_patient(
    game: DiseaseGame,
    question: str,
    speaker_name: str,
    *,
    surgeons: Optional[List[Dict[str, object]]] = None,
) -> PatientTurnResult:
    """讓 AI 病人回答醫師問題（並偵測是否下達手術／處置指令或 tag 人動刀），消耗 1 次問診次數。"""
    return await _run_patient_interaction(
        game,
        question,
        speaker_name,
        force_intervention=False,
        consume_question=True,
        surgeons=surgeons,
    )


async def perform_intervention(
    game: DiseaseGame,
    order_text: str,
    speaker_name: str,
    *,
    surgeons: Optional[List[Dict[str, object]]] = None,
) -> PatientTurnResult:
    """直接對病人執行手術、用藥或其他處置指令（可指定協同／執刀醫師，不消耗問診次數）。"""
    cleaned = (order_text or "").strip()
    if not cleaned:
        raise llm.LLMError("請輸入要執行的手術或處置內容。")
    return await _run_patient_interaction(
        game,
        cleaned,
        speaker_name,
        force_intervention=True,
        consume_question=False,
        surgeons=surgeons,
    )


def _resolve_local_exam(case: cases.PatientCase, exam_name: str) -> Optional[str]:
    """嘗試從內建病例或生命徵象／預設正常值中直接取得檢查報告（0 AI 耗用）。"""
    # 1. 生命徵象類
    if exam_name == "生命徵象":
        return case.vitals_report()
    vital_refs = {
        "體溫": ("體溫", "36.0–37.2 °C"),
        "血壓": ("血壓", "90/60–120/80 mmHg"),
        "心跳": ("心跳", "60–100 次/分"),
        "呼吸次數": ("呼吸", "12–20 次/分"),
        "呼吸": ("呼吸", "12–20 次/分"),
        "血氧": ("血氧", "95–100 %"),
    }
    if exam_name in vital_refs:
        if exam_name in case.exams:
            return case.exams[exam_name]
        v_key, ref = vital_refs[exam_name]
        if v_key in case.exams:
            return case.exams[v_key]
        val = case.vitals.get(exam_name) or case.vitals.get(v_key)
        if val:
            label = "呼吸次數" if v_key == "呼吸" else v_key
            return f"{label}：{val}（{ref}）"

    if exam_name == "體重":
        if "體重" in case.exams:
            return case.exams["體重"]
        if case.vitals.get("體重"):
            return f"體重：{case.vitals['體重']}"
        m = re.search(r"體重\s*(\d+(?:\.\d+)?)\s*(?:公斤|kg)", case.case_card, re.I)
        if m:
            return f"體重：{m.group(1)} kg"
        if case.source == "builtin":
            default_w = "68 kg" if case.sex == "男" else "54 kg"
            return f"體重：{default_w}（無明顯異常變化）"

    # 2. 生理性別檢查防呆
    if exam_name == "驗孕" and case.sex == "男":
        return "病患為男性，不適用驗孕檢查。"
    if exam_name in ("精液分析", "精液") and case.sex == "女":
        return "病患為女性，不適用精液分析。"

    # 3. 病例卡預寫報告（完全匹配）
    if exam_name in case.exams:
        return case.exams[exam_name]

    # 4. 綜合套組與別名整合對應（確保與病例異常項目完全一致）
    if exam_name == "快篩":
        parts = []
        for sub in ("流感快篩", "新冠快篩", "鏈球菌快篩"):
            if sub in case.exams:
                parts.append(f"[{sub}]\n{case.exams[sub]}")
        if parts:
            return "\n".join(parts)

    if exam_name == "細菌培養":
        parts = []
        for sub in ("血液培養", "尿液培養", "痰液培養"):
            if sub in case.exams:
                parts.append(f"[{sub}]\n{case.exams[sub]}")
        if parts:
            return "\n".join(parts)

    if exam_name == "胸腹水":
        parts = []
        for sub in ("胸水分析", "腹水分析"):
            if sub in case.exams:
                parts.append(f"[{sub}]\n{case.exams[sub]}")
        if parts:
            return "\n".join(parts)

    if exam_name == "內分泌":
        parts = []
        for sub in ("甲狀腺功能", "醛固酮／腎素"):
            if sub in case.exams:
                parts.append(f"[{sub}]\n{case.exams[sub]}")
        if parts:
            return "\n".join(parts)

    if exam_name == "生化":
        sub_parts = []
        for sub in ("肝功能", "腎功能", "電解質", "血糖", "血脂"):
            if sub in case.exams:
                sub_parts.append(case.exams[sub])
        if sub_parts:
            return "\n".join(sub_parts)

    if exam_name in ("肝功能", "腎功能", "電解質", "血糖", "血脂") and "生化" in case.exams:
        return case.exams["生化"]

    for alias in exams.EXAM_ALIASES.get(exam_name, []):
        if alias in case.exams:
            return case.exams[alias]

    # 5. 理學檢查細項若未分開寫，回傳完整理學檢查
    if exam_name in ("視診", "聽診", "觸診", "叩診") and "理學檢查" in case.exams:
        return case.exams["理學檢查"]

    # 6. 內建病例未特別列出的常見常規檢查，直接給標準正常報告（確保快速且一致）
    if case.source == "builtin":
        if exam_name in exams.DEFAULT_NORMAL_REPORTS:
            return exams.DEFAULT_NORMAL_REPORTS[exam_name]
        for alias in exams.EXAM_ALIASES.get(exam_name, []):
            if alias in exams.DEFAULT_NORMAL_REPORTS:
                return exams.DEFAULT_NORMAL_REPORTS[alias]
        # 未設定 AI 時，其餘非關鍵部位影像或切片給出安全正常預設，避免報錯
        if not llm.is_configured():
            return f"「{exam_name}」未見明顯特異性異常所見。"

    return None


def _build_exam_system_prompt(game: DiseaseGame) -> str:
    case = game.case
    known_exams = "\n".join(f"- {k}：{v}" for k, v in list(case.exams.items())[:8])
    return (
        "你是台灣醫學中心檢驗科與放射科報告系統。依下方病例卡產生簡潔、醫學一致的檢查報告。\n"
        f"病人：{case.name}（{case.sex}，{case.age} 歲）｜真實診斷：{case.diagnosis}\n"
        f"病史：{case.case_card}\n"
        f"生命徵象：{case.vitals_report()}\n"
        f"既往處置：\n{_format_interventions_summary(game)}\n"
        f"已知檢查：\n{known_exams or '（尚無）'}\n\n"
        "格式規則：\n"
        "1. 台灣繁體中文，檢驗項目每行「項目：數值 單位（參考值）」。\n"
        "2. 異常項目在數值旁標註 ↑（偏高）、↓（偏低）或 ＊（定性異常／關鍵陽性所見）。\n"
        "3. 影像、內視鏡、病理切片或理學檢查用 2–4 行客觀描述所見，嚴禁直接寫出最終診斷病名。\n"
        "4. 與本病無關的項目或部位請給出正常數值或正常所見；每項報告最多 8 行，不加開場白或結語。"
    )


async def _generate_exam_report_ai(game: DiseaseGame, exam_name: str) -> str:
    """依據隱藏病例卡生成臨床一致的單項檢查報告。"""
    report = await llm.chat_completion(
        [{"role": "user", "content": f"請出具「{exam_name}」檢查報告。"}],
        system_prompt=_build_exam_system_prompt(game),
        temperature=0.3,
        max_tokens=360,
        thinking_level="MINIMAL",
        timeout=25.0,
    )
    return _scrub_diagnosis_leak(report, game.case)


async def _generate_exam_reports_batch_ai(
    game: DiseaseGame, exam_names: List[str]
) -> Dict[str, str]:
    """一次 LLM 呼叫批次產生多項 AI 檢查報告，大幅降低多項開單延遲；缺漏項再並行補齊。"""
    if len(exam_names) == 1:
        name = exam_names[0]
        return {name: await _generate_exam_report_ai(game, name)}

    system_prompt = (
        _build_exam_system_prompt(game)
        + "\n5. 請只輸出一個合法 JSON 物件，key 必須與要求的檢查名稱完全一致，value 為該項報告純文字（可含換行 \\n）。"
    )
    names_list = "、".join(f"「{n}」" for n in exam_names)
    generated: Dict[str, str] = {}
    try:
        raw = await llm.chat_completion(
            [{"role": "user", "content": f"請同時出具以下檢查報告並以 JSON 回傳：{names_list}"}],
            system_prompt=system_prompt,
            temperature=0.3,
            max_tokens=min(950, 320 * len(exam_names)),
            json_mode=True,
            thinking_level="MINIMAL",
            timeout=30.0,
        )
        parsed = llm.extract_json_object(raw)
        for name in exam_names:
            val = parsed.get(name)
            if isinstance(val, str) and val.strip():
                generated[name] = _scrub_diagnosis_leak(val.strip(), game.case)
    except llm.LLMError:
        pass

    missing = [n for n in exam_names if n not in generated]
    if missing:
        fetched = await asyncio.gather(
            *(_generate_exam_report_ai(game, n) for n in missing)
        )
        for name, rep in zip(missing, fetched):
            generated[name] = rep
    return generated


async def order_exams(
    game: DiseaseGame, exam_names: List[str]
) -> List[Tuple[str, str, bool]]:
    """開立 1–3 項檢查。
    回傳列表：[(exam_name, report_text, used_ai), ...]
    不消耗問診次數。
    """
    if game.status != "playing":
        raise llm.LLMError("這場看診已經結束了。")

    game.touch()
    unique_names: List[str] = []
    for name in exam_names:
        cleaned = (name or "").strip()
        if cleaned and cleaned not in unique_names:
            unique_names.append(cleaned)
    unique_names = unique_names[: exams.MAX_EXAMS_PER_ORDER]

    # 先快速結算已快取與本地可回應的檢查，剩餘待 AI 生成者合併為單次批次請求
    resolved: Dict[str, Tuple[str, bool, bool]] = {}  # name -> (report, used_ai, is_new)
    pending_ai: List[str] = []
    for name in unique_names:
        if name in game.exam_cache:
            resolved[name] = (game.exam_cache[name], False, False)
            continue
        local = _resolve_local_exam(game.case, name)
        if local is not None:
            resolved[name] = (local, False, True)
            continue
        pending_ai.append(name)

    if pending_ai:
        ai_reports = await _generate_exam_reports_batch_ai(game, pending_ai)
        for name in pending_ai:
            resolved[name] = (ai_reports[name], True, True)

    results: List[Tuple[str, str, bool]] = []
    for name in unique_names:
        report, used_ai, is_new = resolved[name]
        if is_new:
            game.exam_cache[name] = report
            if name not in game.ordered_exams:
                game.ordered_exams.append(name)
            game.history.append({"role": "exam", "content": f"【{name}】{report}"})
        results.append((name, report, used_ai))

    return results


async def ask_chief_liu(game: DiseaseGame, caller_name: str = "") -> str:
    """打給劉主任請求臨床提示（每局最多 2 次）。"""
    if game.status != "playing":
        raise llm.LLMError("這場看診已經結束了。")
    if game.hints_left <= 0:
        raise llm.LLMError("主任也沒招了！（每場看診最多打給劉主任 2 次）")

    game.touch()
    hint_stage = game.hints_used + 1  # 1 或 2

    # 嘗試使用 AI 根據「目前問診紀錄與已做檢查」給出貼切提示；若 AI 未設定或失敗，退回內建提示
    if llm.is_configured():
        case = game.case
        summary_lines = [f"病人主訴：{case.greet}"]
        for item in game.history[-14:]:
            summary_lines.append(f"{item['role']}: {item['content'][:160]}")
        ordered_str = "、".join(game.ordered_exams) if game.ordered_exams else "尚未開立任何檢查"
        wrong_str = "、".join(game.wrong_guesses) if game.wrong_guesses else "無"

        stage_rule = (
            "這是第 1 次提示：請指出目前最值得注意的症狀線索，並建議 1–2 項尚未做過的關鍵檢查。"
            if hint_stage == 1
            else "這是第 2 次（最後一次）提示：請幫住院醫師把最關鍵的病史與異常指標串起來，大幅縮小鑑別範圍，但仍絕對不可直接說出正確病名！"
        )

        team_str = (
            "、".join(p.display_name for p in game.participants.values())
            if game.participants
            else game.starter_name
        )
        caller_line = f"目前打電話來求救的是「{caller_name} 醫師」（診間團隊：{team_str}）。\n" if caller_name else ""
        system_prompt = (
            "你是醫院裡親切、帶點幽默感又專業的資深主治醫師「劉主任」，現在住院醫師團隊打電話來求救。\n"
            f"{caller_line}"
            f"真實病歷（僅你知情）：{case.name}（{case.sex}，{case.age} 歲），真實診斷：{case.diagnosis}。\n"
            f"完整病史：{case.case_card}\n"
            f"已做檢查：{ordered_str}\n"
            f"已執行處置／手術：\n{_format_interventions_summary(game)}\n"
            f"已排除錯誤診斷：{wrong_str}\n"
            f"提示階段：{stage_rule}\n"
            "回覆規則：\n"
            "1. 用繁體中文口語電話對話風格，2–3 句話（約 50–120 字）。\n"
            "2. 不要建議已經做過的檢查。\n"
            f"3. 絕對禁止說出正確病名（「{case.diagnosis}」）或英文病名縮寫。"
        )
        try:
            hint_text = await llm.chat_completion(
                [
                    {
                        "role": "user",
                        "content": "劉主任救命！目前看診進度如下：\n" + "\n".join(summary_lines),
                    }
                ],
                system_prompt=system_prompt,
                temperature=0.5,
                max_tokens=260,
                thinking_level="MINIMAL",
                timeout=30.0,
            )
            hint_text = _scrub_diagnosis_leak(hint_text, case)
            game.hints_used += 1
            game.history.append({"role": "chief", "content": hint_text})
            return hint_text
        except llm.LLMError:
            pass

    # Fallback：使用病例預設提示
    fallback_idx = min(game.hints_used, max(0, len(game.case.hints) - 1))
    hint_text = (
        game.case.hints[fallback_idx]
        if game.case.hints
        else "先確認生命徵象和理學檢查，再針對最突出的器官系統開 1–2 項關鍵檢驗或影像吧！"
    )
    game.hints_used += 1
    game.history.append({"role": "chief", "content": hint_text})
    return hint_text


_DIAG_QUESTION_OR_NEG_RE = re.compile(
    r"(?:\?|？|嗎|呢|有沒有|會不會|是不是|以前|曾經|過去|家族|不要|不是|排除|還沒|沒得|如果|假如|請問|為什麼)",
    re.IGNORECASE,
)
_DIAG_PREFIX_RE = re.compile(
    r"^(?:下診斷|診斷結果|診斷|確診|答案|結論|我猜|猜|應該是得了?|應該得了?|應該是|我覺得是|我認為是|你得了|你是得了?|你是|就是|病人是|病人得了|這個是)\s*[：:是]?\s*",
    re.IGNORECASE,
)
_DIAG_SUFFIX_RE = re.compile(r"[\s吧喔哦啊啦了！!。.~～]+$")


def _extract_diagnosis_candidate(text: str) -> Optional[str]:
    raw = (text or "").strip()
    if not raw or len(raw) > 40:
        return None
    if _DIAG_QUESTION_OR_NEG_RE.search(raw):
        return None
    cand = _DIAG_PREFIX_RE.sub("", raw).strip()
    cand = _DIAG_SUFFIX_RE.sub("", cand).strip()
    if not cand or len(cand) > 30:
        return None
    return cand


_DIAG_ACTION_RE = re.compile(
    r"(?:開刀|手術|截肢|切掉|切除|摘除|打針|吃藥|抽血|檢查|照x光|照ct|照mri|超音波|心電圖|胃鏡|大腸鏡|切片|插管|電擊|點滴|住院|回家|休息|灌腸|放血)",
    re.IGNORECASE,
)
_GENERIC_OVERLAP_CHARS = frozenset(
    "急性慢炎癥症病痛酸痠發燒咳嗽開刀手術藥針吃喝的有沒很好是在我你他她不要會能可以做給去來個大小高低多少左右上下部感覺檢查照抽驗切割拔換打輸點滴住院回家休息"
)


def _has_diagnosis_overlap(candidate: str, case: cases.PatientCase) -> bool:
    if _DIAG_ACTION_RE.search(candidate):
        return False
    norm_c = normalize_disease_name(candidate)
    if len(norm_c) < 2:
        return False
    meaningful_c = set(norm_c) - _GENERIC_OVERLAP_CHARS
    if not meaningful_c:
        return False
    targets = [normalize_disease_name(case.diagnosis)] + [
        normalize_disease_name(a) for a in case.aliases
    ]
    for t in targets:
        if not t:
            continue
        if (norm_c in t or t in norm_c) and len(meaningful_c & set(t)) >= 1:
            return True
        shared_all = set(norm_c) & set(t)
        shared_meaningful = meaningful_c & set(t)
        if len(shared_meaningful) >= 2:
            return True
        if len(shared_meaningful) >= 1 and len(shared_all) >= 2 and len(norm_c) <= 6:
            return True
    return False


async def try_direct_correct_diagnosis(
    game: DiseaseGame, text: str
) -> Optional[str]:
    """若玩家在頻道直接打字命中正確診斷，直接判定獲勝並回傳該診斷文字；否則回傳 None（不扣任何次數）。"""
    if game.status != "playing":
        return None
    cand = _extract_diagnosis_candidate(text)
    if not cand:
        return None

    # 1. 快速精準比對（標準病名與別名，0 延遲）
    if _exact_match_diagnosis(cand, game.case):
        game.touch()
        game.guesses.append(cand)
        game.status = "won"
        game.win_method = "diagnosis"
        return cand

    # 2. 若字數短且與正確病名／別名有實質字元重疊，靜默交給 AI 確認是否同義（避免一般問診誤觸多一次 LLM 請求）
    if llm.is_configured() and len(cand) <= 14 and _has_diagnosis_overlap(cand, game.case):
        system_prompt = (
            "你是繁體中文『猜病』遊戲的臨床考官。請判斷玩家在聊天室輸入的短語是否「等同於」正確診斷。\n"
            '請只輸出 JSON：{"correct": true 或 false}\n'
            "只有當該輸入明確就是在說這個病（同義詞、俗稱、常見縮寫或中英文等價）時才回 true；"
            "若只是描述症狀、問問題、執行手術／檢查或不同疾病，一律回 false。"
        )
        aliases_str = "、".join(game.case.aliases)
        user_prompt = (
            f"正確診斷：{game.case.diagnosis}\n"
            f"可接受別名：{aliases_str}\n"
            f"玩家輸入：{cand}"
        )
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.0,
                max_tokens=60,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=15.0,
            )
            parsed = llm.extract_json_object(raw)
            if parsed.get("correct") is True:
                game.touch()
                game.guesses.append(cand)
                game.status = "won"
                game.win_method = "diagnosis"
                return cand
        except llm.LLMError:
            pass

    return None


def _exact_match_diagnosis(guess: str, case: cases.PatientCase) -> bool:
    norm_guess = normalize_disease_name(guess)
    if not norm_guess:
        return False
    accepted = {normalize_disease_name(case.diagnosis)}
    for alias in case.aliases:
        n = normalize_disease_name(alias)
        if n:
            accepted.add(n)
    return norm_guess in accepted


async def submit_diagnosis(
    game: DiseaseGame, guess: str, speaker_name: str = ""
) -> Dict[str, object]:
    """提交診斷。回傳 dict:
    {
        "verdict": "duplicate" | "correct" | "close" | "wrong",
        "feedback": str,
        "game_over": bool,
    }
    """
    if game.status != "playing":
        raise llm.LLMError("這場看診已經結束了。")

    cleaned = (guess or "").strip()
    if not cleaned:
        raise llm.LLMError("請輸入你認為的病名。")

    norm = normalize_disease_name(cleaned)
    if any(normalize_disease_name(g) == norm for g in game.guesses):
        return {
            "verdict": "duplicate",
            "feedback": f"你已經下過「**{cleaned}**」這個診斷了，換個病名試試看！（不扣次數）",
            "game_over": False,
        }

    game.touch()

    # 1. 快速精準比對（含俗稱與英文縮寫，0 AI 延遲）
    if _exact_match_diagnosis(cleaned, game.case):
        game.guesses.append(cleaned)
        game.status = "won"
        game.win_method = "diagnosis"
        return {
            "verdict": "correct",
            "feedback": f"診斷正確！這位病人的確是 **{game.case.diagnosis}**！",
            "game_over": True,
        }

    # 2. 若已設定 AI，進行臨床語意判定（避免同義詞或翻譯差異誤殺）
    verdict = "wrong"
    feedback = ""
    if llm.is_configured():
        system_prompt = (
            "你是繁體中文『猜病』遊戲的資深臨床考官，負責判定玩家的診斷是否與正確答案相符。\n"
            "請只輸出一個合法的 JSON 物件，格式為：\n"
            '{"verdict": "correct" 或 "close" 或 "wrong", "feedback": "簡短一句繁體中文評語（不可洩漏正確病名）"}\n'
            "判定標準：\n"
            "- correct：病名同義、常見俗稱、合理簡稱、中英文等價、或臨床上等同於正確診斷（例如「心梗/心肌梗塞/STEMI」對應「急性心肌梗塞」，「盲腸炎」對應「急性闌尾炎」，「紅斑狼瘡/SLE」對應「全身性紅斑性狼瘡」）。\n"
            "- close：大方向正確或器官系統正確，但太籠統或漏掉關鍵急症本質（例如正確答案是「糖尿病酮酸中毒」卻只猜「糖尿病」，或正確答案是「主動脈剝離」卻猜「心肌梗塞」）。\n"
            "- wrong：完全不同疾病或方向不符。\n"
            "注意：當 verdict 不是 correct 時，feedback 絕對不可直接透露正確答案！"
        )
        aliases_str = "、".join(game.case.aliases)
        user_prompt = (
            f"正確診斷：{game.case.diagnosis}\n"
            f"已知可接受別名：{aliases_str}\n"
            f"玩家輸入的診斷：{cleaned}"
        )
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.1,
                max_tokens=180,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=25.0,
            )
            parsed = llm.extract_json_object(raw)
            v = str(parsed.get("verdict") or "wrong").strip().lower()
            if v in ("correct", "close", "wrong"):
                verdict = v
            feedback = _scrub_diagnosis_leak(str(parsed.get("feedback") or "").strip(), game.case)
        except llm.LLMError:
            verdict = "wrong"

    game.guesses.append(cleaned)
    if verdict == "correct":
        game.status = "won"
        game.win_method = "diagnosis"
        return {
            "verdict": "correct",
            "feedback": feedback or f"診斷正確！這位病人的確是 **{game.case.diagnosis}**！",
            "game_over": True,
        }

    game.wrong_guesses.append(cleaned)
    game.wrong_guess_records.append((cleaned, speaker_name))
    if game.guesses_left <= 0:
        game.status = "lost"
        return {
            "verdict": verdict,
            "feedback": feedback or "診斷次數已用完，病人先回家休息了。",
            "game_over": True,
        }

    if verdict == "close":
        msg = feedback or "方向很接近，但還可以再更精確一點！"
    else:
        msg = feedback or "不太像是這個診斷，再多問問病史或開點檢查確認看看吧！"

    return {
        "verdict": verdict,
        "feedback": msg,
        "game_over": False,
    }


_BUILTIN_LICENSE_EXAM_QUESTIONS: List[Dict[str, object]] = [
    {
        "question": "一位 58 歲高血壓男子突發「撕裂般劇烈胸痛延伸至背部」，雙手血壓差 30 mmHg，胸部 X 光見縱膈腔變寬。下列何者是『絕對禁忌』、會害死病人的處置？",
        "options": [
            "安排胸部顯影劑電腦斷層（CT angiography）確認",
            "靜脈注射靜脈溶栓劑（tPA）當作心肌梗塞打通血管",
            "給予靜脈乙型阻斷劑（beta-blocker）控制心跳與血壓",
            "緊急會診心臟血管外科評估手術",
        ],
        "answer_idx": 1,
        "explanation": "疑似急性主動脈剝離（Aortic Dissection）若誤打溶栓劑，會引發災難性大出血立即死亡！",
    },
    {
        "question": "一名 22 歲女性在急診注射抗生素後 5 分鐘突然全身蕁麻疹、聲音沙啞、喘鳴且血壓掉到 76/44 mmHg。第一時間最關鍵的救命藥物為何？",
        "options": [
            "讓她回家多喝溫開水觀察",
            "大腿外側肌肉注射腎上腺素（Epinephrine IM）",
            "口服維生素 C 與退燒藥",
            "先安排全身磁振造影（MRI）",
        ],
        "answer_idx": 1,
        "explanation": "過敏性休克（Anaphylaxis）唯一第一線救命首選為肌肉注射腎上腺素（Epinephrine）。",
    },
    {
        "question": "一位 28 歲育齡女性突發劇烈下腹痛併暈厥，血壓 82/50 mmHg、心跳 126 次/分、臉色蒼白。在開刀前最優先必做的床邊檢查是哪一項？",
        "options": [
            "驗孕檢查（尿液或血清 β-hCG）與床邊腹部超音波",
            "直接進行右腿截肢手術",
            "安排腦部電腦斷層",
            "開立止痛藥請她回家睡覺",
        ],
        "answer_idx": 0,
        "explanation": "育齡女性急性下腹痛合併低血壓休克，首要排除子宮外孕破裂內出血，驗孕與床邊超音波絕對不可漏！",
    },
    {
        "question": "一名胸外傷病患呼吸極度困難、單側呼吸音完全消失、氣管偏向對側、頸靜脈怒張且休克（血壓 70/40 mmHg）。此時最正確的處置是？",
        "options": [
            "等 2 小時拍完正式胸部 X 光報告再決定",
            "立即進行患側針刺減壓（Needle Decompression）並接續置放胸管",
            "給予大量鎮靜安眠藥讓他別太緊張",
            "叫他深呼吸五次後返家休養",
        ],
        "answer_idx": 1,
        "explanation": "張力性氣胸（Tension Pneumothorax）為臨床診斷，絕不可等 X 光，必須立刻針刺減壓救命！",
    },
    {
        "question": "關於『希波克拉底誓言』與臨床醫療倫理，當醫師尚未確認病患危急病因、生命徵象不穩時，下列何種行為最容易構成重大醫療過失？",
        "options": [
            "先穩定 ABC（呼吸道、呼吸、循環）並開立必要急診檢驗",
            "未做檢查便對健康器官執行不可逆截肢或摘除手術",
            "會診資深主治醫師（劉主任）討論鑑別診斷",
            "詳細詢問病患過敏史、用藥史與發病時間軸",
        ],
        "answer_idx": 1,
        "explanation": "在無醫學適應症且未檢查的情況下切除健康器官，不僅違反『不傷害原則』，更是地檢署起訴 VIP。",
    },
]


async def generate_license_exam_question() -> Dict[str, object]:
    """產生一題醫師執照復照補考單選題（4 選 1），優先由 AI 出題並備有內建題庫容錯。"""
    if llm.is_configured():
        system_prompt = (
            "你是台灣衛福部醫師執照復照補考的命題委員。請出一題簡短、臨床正確、帶點黑色幽默但醫學嚴謹的單選題（4 個選項，只有 1 個正確答案），"
            "主題涵蓋臨床急症處置、用藥禁忌或醫療安全倫理。\n"
            "請嚴格以台灣繁體中文輸出合法 JSON：\n"
            '{"question":"題目(35-95字)","options":["選項A","選項B","選項C","選項D"],"answer_idx":0到3的整數,"explanation":"簡短解析(25-70字)"}'
        )
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": "請出一題醫師執照復照補考單選題。"}],
                system_prompt=system_prompt,
                temperature=0.8,
                max_tokens=360,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=18.0,
            )
            parsed = llm.extract_json_object(raw)
            q = str(parsed.get("question") or "").strip()
            opts = parsed.get("options")
            ans = int(parsed.get("answer_idx", -1))
            exp = str(parsed.get("explanation") or "").strip()
            if (
                q
                and isinstance(opts, list)
                and len(opts) == 4
                and all(isinstance(o, str) and o.strip() for o in opts)
                and 0 <= ans < 4
            ):
                return {
                    "question": q,
                    "options": [o.strip()[:78] for o in opts],
                    "answer_idx": ans,
                    "explanation": exp or "請務必遵守醫療安全與臨床指引，別再亂開刀囉！",
                }
        except (llm.LLMError, ValueError, TypeError):
            pass

    return dict(random.choice(_BUILTIN_LICENSE_EXAM_QUESTIONS))
