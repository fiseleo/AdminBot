"""法醫驗屍與法醫海龜湯核心引擎：鑑識檢驗、海龜湯是非主持人、專案問答、主任提示與結案判定。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import datetime
import re
from typing import Any, Dict, List, Optional, Tuple
import unicodedata

from caibing import llm
from . import cases, exams

MAX_GUESSES = 5
MAX_HINTS = 2
IDLE_TIMEOUT_MINUTES = 30
ASSIST_POINTS = 5

DIFFICULTY_POINTS = {
    "簡單": 15,
    "中等": 25,
    "困難": 35,
}

_NORM_STRIP_RE = re.compile(r"[\s\-_.,，。、()（）/／'\"`~!！?？:：;；]+")


def normalize_text(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text or "").strip().lower()
    return _NORM_STRIP_RE.sub("", norm)


@dataclass
class ForensicParticipant:
    user_id: int
    display_name: str
    mention: str
    questions: int = 0
    exams: int = 0
    wrong_guesses: int = 0
    chief_calls: int = 0

    def summary_tag(self) -> str:
        parts: List[str] = []
        if self.questions:
            parts.append(f"問{self.questions}")
        if self.exams:
            parts.append(f"驗{self.exams}")
        if self.chief_calls:
            parts.append(f"📞{self.chief_calls}")
        if self.wrong_guesses:
            parts.append(f"誤{self.wrong_guesses}")
        detail = f"（{'・'.join(parts)}）" if parts else ""
        return f"**{self.display_name}**{detail}"


@dataclass
class ForensicTurnResult:
    reply: str
    soup_verdict: Optional[str] = None  # "yes" | "no" | "irrelevant" | "both" | "close"


@dataclass
class ForensicGame:
    channel_id: int
    starter_id: int
    starter_name: str
    case: cases.ForensicCase
    game_mode: str = "autopsy"  # "autopsy" | "soup"
    started_at: datetime.datetime = field(default_factory=datetime.datetime.now)
    last_activity: datetime.datetime = field(default_factory=datetime.datetime.now)
    questions_used: int = 0
    hints_used: int = 0
    guesses: List[str] = field(default_factory=list)
    wrong_guesses: List[str] = field(default_factory=list)
    wrong_guess_records: List[Tuple[str, str]] = field(default_factory=list)
    ordered_exams: List[str] = field(default_factory=list)
    exam_cache: Dict[str, str] = field(default_factory=dict)
    participants: Dict[int, ForensicParticipant] = field(default_factory=dict)
    history: List[Dict[str, str]] = field(default_factory=list)
    status: str = "playing"  # "playing" | "won" | "lost" | "gave_up"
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
        wrong_guesses: int = 0,
        chief_calls: int = 0,
    ) -> ForensicParticipant:
        stats = self.participants.get(user_id)
        if stats is None:
            stats = ForensicParticipant(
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
        stats.wrong_guesses += wrong_guesses
        stats.chief_calls += chief_calls
        return stats

    @property
    def is_expired(self) -> bool:
        return (datetime.datetime.now() - self.last_activity) > datetime.timedelta(
            minutes=IDLE_TIMEOUT_MINUTES
        )

    @property
    def guesses_left(self) -> int:
        return max(0, MAX_GUESSES - len(self.guesses))

    @property
    def hints_left(self) -> int:
        return max(0, MAX_HINTS - self.hints_used)

    def calculate_points(self) -> Tuple[int, List[str]]:
        base = DIFFICULTY_POINTS.get(self.case.difficulty, 20)
        bonuses: List[str] = []
        total = base
        if self.game_mode == "soup":
            total += 5
            bonuses.append("海龜湯喝湯破案 +5")
        if self.case.source == "malpractice":
            total += 5
            bonuses.append("揭露醫療事故 +5")
        if self.hints_used == 0:
            total += 5
            bonuses.append("未請示主任 +5")
        if len(self.wrong_guesses) == 0:
            total += 5
            bonuses.append("一次結案 +5")
        return total, bonuses


def _scrub_truth_leak(reply: str, case: cases.ForensicCase) -> str:
    """防止 AI 意外直接說出完整標準死因名稱。"""
    if not reply:
        return reply
    protected = [case.cause_of_death] + [a for a in case.aliases if len(a) >= 4]
    lowered = reply.lower()
    for term in protected:
        if term and term.lower() in lowered:
            reply = re.sub(re.escape(term), "關鍵死因", reply, flags=re.IGNORECASE)
    return reply


async def ask_question(
    game: ForensicGame, question: str, speaker_name: str
) -> ForensicTurnResult:
    """處理玩家在頻道 @機器人 的提問：
    - 法醫驗屍模式：由法醫助理／現場刑警就已掌握資訊與法醫觀察回答（絕不直接劇透死因）
    - 法醫海龜湯模式：嚴格以海龜湯『是／否／無關／是也不是／很接近』風格回應
    """
    if game.status != "playing":
        raise llm.LLMError("這起案件已經結案了。")

    game.touch()
    case = game.case
    ordered_str = "、".join(game.ordered_exams) if game.ordered_exams else "尚未執行任何鑑識檢驗"

    convo: List[Dict[str, str]] = []
    for item in game.history[-10:]:
        role = item["role"]
        if role in ("user", "assistant"):
            convo.append({"role": role, "content": item["content"]})
    convo.append({"role": "user", "content": f"【{speaker_name} 法醫】：{question}"})

    if game.game_mode == "soup":
        system_prompt = (
            "你正在主持一場硬核『法醫海龜湯』多人推理遊戲。你手上有完整隱藏案情（湯底），玩家會問是非題來逐步拼湊真相。\n"
            f"案件：{case.title}｜死者：{case.deceased_name}（{case.sex}，{case.age} 歲）\n"
            f"湯面：{case.soup_surface}\n"
            f"隱藏死亡方式：{case.manner_of_death}｜隱藏直接死因：{case.cause_of_death}\n"
            f"隱藏完整湯底與解剖檔案：\n{case.autopsy_card}\n{case.truth_summary}\n"
            f"已調閱之法醫檢驗：{ordered_str}\n\n"
            "主持人嚴格規則：\n"
            "1. 先在 JSON 的 check 欄位私下核對「玩家問題跟隱藏檔案的真實關係」，再決定 verdict：\n"
            '   - "yes"：符合湯底事實（⭕ 是）\n'
            '   - "no"：與湯底事實相反或錯誤（❌ 不是）\n'
            '   - "both"：部分對部分錯、或有前提條件才對（⚖️ 是也不是）\n'
            '   - "close"：玩家非常接近核心死因或關鍵反差手法（🔥 非常接近！）\n'
            '   - "irrelevant"：只有在確實跟本案死因、手法、動機毫無關係時才用（➖ 無關）\n'
            '   - "open"：玩家問的是開放式問題（如「他怎麼死的？」「兇手是誰？」），無法用是非回答\n'
            "2. reply 用台灣繁體中文簡短一句（12–45字）回應；**絕對不可直接說出玩家還沒猜到的死因名稱或兇手名字**，但要誠實一致，不可自相矛盾！\n"
            "3. 只輸出合法 JSON：\n"
            '{"check":"簡短內部核對事實","verdict":"yes|no|both|close|irrelevant|open","reply":"簡短主持人回應"}'
        )
        raw = await llm.chat_completion(
            convo,
            system_prompt=system_prompt,
            temperature=0.2,
            max_tokens=260,
            json_mode=True,
            thinking_level="MINIMAL",
            timeout=25.0,
        )
        verdict = "irrelevant"
        reply = ""
        try:
            data = llm.extract_json_object(raw)
            v = str(data.get("verdict") or "irrelevant").strip().lower()
            if v in ("yes", "no", "irrelevant", "both", "close", "open"):
                verdict = v
            reply = str(data.get("reply") or "").strip()
        except llm.LLMError:
            reply = raw.strip()
        reply = _scrub_truth_leak(reply or "請再換個方向用是非題問看看！", case)
        game.questions_used += 1
        game.history.append({"role": "user", "content": f"[{speaker_name}] {question}"})
        game.history.append({"role": "assistant", "content": f"[{verdict}] {reply}"})
        return ForensicTurnResult(reply=reply, soup_verdict=verdict)

    # 硬核法醫驗屍模式：法醫助理＋刑警專案回報
    known_exams = "\n".join(
        f"- 【{k}】{game.exam_cache[k][:140]}" for k in game.ordered_exams[-6:] if k in game.exam_cache
    )
    system_prompt = (
        "你在硬核寫實繁中『法醫驗屍』多人推理遊戲中，扮演「法醫助理與現場刑警」協助專案法醫團隊辦案。\n"
        f"案件：{case.title}｜死者：{case.deceased_name}（{case.sex}，{case.age} 歲）\n"
        f"警方初報：{case.discovery_scene}\n"
        f"隱藏真相（嚴禁直接說出死因與結論）：死亡方式={case.manner_of_death}，死因={case.cause_of_death}\n"
        f"隱藏完整檔案：\n{case.autopsy_card}\n{case.truth_summary}\n"
        f"目前已做檢驗：{ordered_str}\n"
        f"已出爐檢驗摘要：\n{known_exams or '（尚無）'}\n\n"
        "規則：\n"
        "1. 針對現場狀況、證人說詞、基礎外觀或辦案疑問，以專業台灣法醫／刑警口語回答（2–4 句，40–130 字）。\n"
        "2. 若玩家詢問的是必須靠特定解剖、毒物或實驗室儀器才能知道的硬數據，且他們還沒執行該項目：請客觀告知「尚未化驗／解剖該部位」，並自然建議他們執行哪一項檢驗（如「建議先做『矽藻檢驗』或『頸部軟組織與舌骨解剖』」）。\n"
        "3. 若玩家問現場細節、目擊者口供矛盾或已做完檢驗的法醫學意義，請如實提供有助推理的細節。\n"
        f"4. 絕對不可直接說出最終死因「{case.cause_of_death}」或直接宣告兇手是誰，讓法醫團隊自己下結論！"
    )
    reply = await llm.chat_completion(
        convo,
        system_prompt=system_prompt,
        temperature=0.55,
        max_tokens=320,
        thinking_level="MINIMAL",
        timeout=25.0,
    )
    reply = _scrub_truth_leak(reply.strip(), case)
    game.questions_used += 1
    game.history.append({"role": "user", "content": f"[{speaker_name}] {question}"})
    game.history.append({"role": "assistant", "content": reply})
    return ForensicTurnResult(reply=reply, soup_verdict=None)


def _resolve_local_exam(case: cases.ForensicCase, exam_name: str) -> Optional[str]:
    if exam_name in case.exams:
        return case.exams[exam_name]
    if case.source == "builtin":
        if exam_name in exams.DEFAULT_NORMAL_REPORTS:
            return exams.DEFAULT_NORMAL_REPORTS[exam_name]
        if not llm.is_configured():
            return f"「{exam_name}」未見與死因相關之特異性異常所見。"
    return None


def _build_exam_system_prompt(game: ForensicGame) -> str:
    case = game.case
    known = "\n".join(f"- {k}：{v}" for k, v in list(case.exams.items())[:8])
    return (
        "你是台灣法務部法醫研究所的硬核鑑識與解剖報告系統。請依下方隱藏檔案出具專業、科學一致的法醫檢驗報告。\n"
        f"死者：{case.deceased_name}（{case.sex}，{case.age} 歲）｜死亡方式：{case.manner_of_death}｜真實死因：{case.cause_of_death}\n"
        f"隱藏檔案：{case.autopsy_card}\n"
        f"已預寫關鍵檢驗：\n{known or '（尚無）'}\n\n"
        "規則：\n"
        "1. 台灣繁體中文法醫學術語，異常所見或關鍵鑑識發現請標註 ↑（偏高）、↓（偏低）或 ＊（關鍵異常／陽性）。\n"
        "2. 只寫客觀解剖、毒理、微物或勘驗所見，**絕對不可直接寫出最終死因結論名稱或「本案為他殺」等定論**。\n"
        "3. 若該檢驗項目與本案死因無關，請給出正常的法醫陰性／無異常所見。\n"
        "4. 每項報告 2–6 行，簡潔精準，不加開場白或結語。"
    )


async def _generate_exam_ai(game: ForensicGame, exam_name: str) -> str:
    rep = await llm.chat_completion(
        [{"role": "user", "content": f"請出具「{exam_name}」法醫檢驗報告。"}],
        system_prompt=_build_exam_system_prompt(game),
        temperature=0.25,
        max_tokens=340,
        thinking_level="MINIMAL",
        timeout=25.0,
    )
    return _scrub_truth_leak(rep.strip(), game.case)


async def _generate_exams_batch_ai(
    game: ForensicGame, exam_names: List[str]
) -> Dict[str, str]:
    if len(exam_names) == 1:
        n = exam_names[0]
        return {n: await _generate_exam_ai(game, n)}

    system_prompt = (
        _build_exam_system_prompt(game)
        + "\n5. 請只輸出一個合法 JSON 物件，key 必須與要求的檢驗名稱完全一致，value 為報告純文字（可含 \\n）。"
    )
    names_str = "、".join(f"「{n}」" for n in exam_names)
    generated: Dict[str, str] = {}
    try:
        raw = await llm.chat_completion(
            [{"role": "user", "content": f"請同時出具以下法醫檢驗報告並以 JSON 回傳：{names_str}"}],
            system_prompt=system_prompt,
            temperature=0.25,
            max_tokens=min(950, 320 * len(exam_names)),
            json_mode=True,
            thinking_level="MINIMAL",
            timeout=30.0,
        )
        parsed = llm.extract_json_object(raw)
        for name in exam_names:
            val = parsed.get(name)
            if isinstance(val, str) and val.strip():
                generated[name] = _scrub_truth_leak(val.strip(), game.case)
    except llm.LLMError:
        pass

    missing = [n for n in exam_names if n not in generated]
    if missing:
        fetched = await asyncio.gather(*(_generate_exam_ai(game, n) for n in missing))
        for n, rep in zip(missing, fetched):
            generated[n] = rep
    return generated


async def order_exams(
    game: ForensicGame, exam_names: List[str]
) -> List[Tuple[str, str, bool]]:
    """執行 1–3 項法醫鑑識／解剖檢驗。回傳 [(exam_name, report_text, used_ai), ...]。"""
    if game.status != "playing":
        raise llm.LLMError("這起案件已經結案了。")

    game.touch()
    unique: List[str] = []
    for n in exam_names:
        c = (n or "").strip()
        if c and c not in unique:
            unique.append(c)
    unique = unique[: exams.MAX_EXAMS_PER_ORDER]

    resolved: Dict[str, Tuple[str, bool, bool]] = {}
    pending_ai: List[str] = []
    for name in unique:
        if name in game.exam_cache:
            resolved[name] = (game.exam_cache[name], False, False)
            continue
        local = _resolve_local_exam(game.case, name)
        if local is not None:
            resolved[name] = (local, False, True)
            continue
        pending_ai.append(name)

    if pending_ai:
        ai_map = await _generate_exams_batch_ai(game, pending_ai)
        for name in pending_ai:
            resolved[name] = (ai_map[name], True, True)

    results: List[Tuple[str, str, bool]] = []
    for name in unique:
        report, used_ai, is_new = resolved[name]
        if is_new:
            game.exam_cache[name] = report
            if name not in game.ordered_exams:
                game.ordered_exams.append(name)
            game.history.append({"role": "exam", "content": f"【{name}】{report}"})
        results.append((name, report, used_ai))
    return results


async def ask_chief_forensic(game: ForensicGame, caller_name: str = "") -> str:
    """請示資深主任法醫提示（每案最多 2 次）。"""
    if game.status != "playing":
        raise llm.LLMError("這起案件已經結案了。")
    if game.hints_left <= 0:
        raise llm.LLMError("主任法醫已經給完所有提示了！（每案最多 2 次）")

    game.touch()
    stage = game.hints_used + 1
    case = game.case

    if llm.is_configured():
        ordered_str = "、".join(game.ordered_exams) if game.ordered_exams else "尚未做任何檢驗"
        wrong_str = "、".join(game.wrong_guesses) if game.wrong_guesses else "無"
        recent_hist = "\n".join(
            f"{it['role']}: {it['content'][:140]}" for it in game.history[-10:]
        )
        stage_rule = (
            "第 1 次提示：指出案情最關鍵的一個物理／法醫矛盾點，並建議 1–2 項尚未執行過的關鍵檢驗。"
            if stage == 1
            else "第 2 次（最後一次）提示：協助把已發現的異常線索與致命機制串連起來大幅縮小範圍，但仍嚴禁直接說出完整死因名稱！"
        )
        system_prompt = (
            "你是台灣法醫研究所的資深『主任法醫』，語氣沉穩專業又帶點銳利洞察，正在指導年輕法醫團隊。\n"
            f"致電者：{caller_name or '值班法醫'}｜模式：{'法醫海龜湯' if game.game_mode == 'soup' else '硬核法醫驗屍'}\n"
            f"隱藏真相：死亡方式={case.manner_of_death}，直接死因={case.cause_of_death}\n"
            f"完整檔案：{case.autopsy_card}\n{case.truth_summary}\n"
            f"已執行檢驗：{ordered_str}\n已排除錯誤結論：{wrong_str}\n"
            f"任務：{stage_rule}\n"
            "規則：繁體中文 2–3 句（50–120字），不要重複建議已做過的檢驗，嚴禁說出正確死因名詞。"
        )
        try:
            hint_text = await llm.chat_completion(
                [{"role": "user", "content": f"主任！目前專案進度如下：\n{recent_hist or case.discovery_scene}"}],
                system_prompt=system_prompt,
                temperature=0.45,
                max_tokens=240,
                thinking_level="MINIMAL",
                timeout=25.0,
            )
            hint_text = _scrub_truth_leak(hint_text.strip(), case)
            game.hints_used += 1
            game.history.append({"role": "chief", "content": hint_text})
            return hint_text
        except llm.LLMError:
            pass

    idx = min(game.hints_used, max(0, len(case.hints) - 1))
    hint_text = (
        case.hints[idx]
        if case.hints
        else "先比對體表屍斑、關鍵臟器解剖與毒物檢驗之間的矛盾，往往真相就藏在違反常理的那一項數據裡。"
    )
    game.hints_used += 1
    game.history.append({"role": "chief", "content": hint_text})
    return hint_text


def _exact_match_cause(guess_cause: str, case: cases.ForensicCase) -> bool:
    ng = normalize_text(guess_cause)
    if not ng:
        return False
    accepted = {normalize_text(case.cause_of_death)}
    for a in case.aliases:
        na = normalize_text(a)
        if na:
            accepted.add(na)
    return ng in accepted


def _normalize_manner(manner: str) -> str:
    m = (manner or "").strip()
    for valid in cases.MANNERS_OF_DEATH:
        if valid in m:
            return valid
    if "醫療事故" in m or "醫療過失" in m or "醫死" in m:
        return "意外"
    if "謀殺" in m or ("殺" in m and "自" not in m):
        return "他殺"
    if "輕生" in m or "自殺" in m:
        return "自殺"
    if "病死" in m or "自然" in m or "猝死" in m:
        return "自然死"
    if "過失" in m or "意外" in m or "事故" in m:
        return "意外"
    return m


def _check_manner_ok(norm_manner: str, case: cases.ForensicCase) -> bool:
    if not norm_manner:
        return False
    # 跨科醫療事故遺體（猜病醫師亂開刀醫死）：界於醫療過失（意外）與蓄意亂搞（他殺），兩者皆認定合理！
    if case.source == "malpractice":
        return norm_manner in ("意外", "他殺")
    return norm_manner == case.manner_of_death


async def submit_conclusion(
    game: ForensicGame,
    *,
    manner: str,
    cause_or_truth: str,
    mechanism: str = "",
    speaker_name: str = "",
) -> Dict[str, Any]:
    """提交驗屍結案報告或海龜湯真相還原，回傳透明的分項判定結果。"""
    if game.status != "playing":
        raise llm.LLMError("這起案件已經結案了。")

    cleaned_cause = (cause_or_truth or "").strip()
    cleaned_mech = (mechanism or "").strip()
    norm_manner = _normalize_manner(manner)

    if not cleaned_cause:
        raise llm.LLMError("請填寫你的死因推論或真相還原內容。")

    display_guess = (
        f"[{norm_manner}] {cleaned_cause}"
        if game.game_mode == "autopsy" and norm_manner
        else cleaned_cause
    )
    if cleaned_mech:
        display_guess += f"（{cleaned_mech[:60]}）"

    norm_full = normalize_text(display_guess)
    if any(normalize_text(g) == norm_full for g in game.guesses):
        return {
            "verdict": "duplicate",
            "feedback": "這份結案推論已經提交過了，換個判斷試試看！（不扣次數）",
            "game_over": False,
            "breakdown": [],
        }

    game.touch()
    case = game.case
    verdict = "wrong"
    feedback = ""
    breakdown: List[str] = []

    if game.game_mode == "autopsy":
        manner_ok = _check_manner_ok(norm_manner, case)
        cause_status = "wrong"

        # 1. 快速精準比對（標準死因與別名）
        if _exact_match_cause(cleaned_cause, case):
            cause_status = "correct"
        elif llm.is_configured():
            elements_str = "\n".join(f"- {e}" for e in case.key_elements)
            malpractice_note = (
                "【本案為跨科醫療事故移送案件】只要玩家說出「醫師做了什麼致命手術／錯誤處置／用藥」或其直接生理致死機制（如大出血、休克、中樞毀損、兒茶酚胺風暴等），即使未背出所有專有名詞，cause_status 一律給 \"correct\"！\n"
                if case.source == "malpractice"
                else ""
            )
            system_prompt = (
                "你是台灣法醫研究所資深且公正的主考官，只負責評核玩家的「直接死因與關鍵機制」是否命中標準答案（死亡方式已由系統另外核對）。\n"
                f"{malpractice_note}"
                '只輸出合法 JSON：{"analysis":"簡短內部比對","cause_status":"correct"或"close"或"wrong","feedback":"1句繁中評語（清楚指出死因還缺什麼方向，未過關時絕不可說出正確答案名詞）"}\n'
                "公正給分標準（不要咬文嚼字！）：\n"
                '- "correct"：玩家說出的直接死因與標準死因同義、俗稱或醫學等價（例如「勒死／掐死／扼頸窒息」對應「徒手扼頸窒息」，「煤氣／一氧化碳」對應「一氧化碳中毒」，「假酒中毒」對應「甲醇中毒」，「打胰島素低血糖」對應「外源性胰島素過量注射」，「失溫凍死」對應「低體溫症」，「觸電」對應「電擊死」，「肺栓塞／血栓」對應「肺動脈鞍狀栓塞」）。\n'
                '- "close"：大方向或受損系統對了，但太籠統（例如只寫「中毒」沒說什麼毒、只寫「內出血」沒說哪裡破、只寫「窒息」沒說怎麼窒息）。\n'
                '- "wrong"：死因方向完全錯誤（例如明明是被勒死卻猜溺斃）。'
            )
            user_prompt = (
                f"標準直接死因：{case.cause_of_death}\n"
                f"可接受別名：{'、'.join(case.aliases)}\n"
                f"完整案情：{case.truth_summary}\n"
                f"核心要素：\n{elements_str}\n\n"
                f"玩家填寫的直接死因：{cleaned_cause}\n"
                f"玩家補充的關鍵機制：{cleaned_mech or '無'}"
            )
            try:
                raw = await llm.chat_completion(
                    [{"role": "user", "content": user_prompt}],
                    system_prompt=system_prompt,
                    temperature=0.0,
                    max_tokens=260,
                    json_mode=True,
                    thinking_level="MINIMAL",
                    timeout=25.0,
                )
                parsed = llm.extract_json_object(raw)
                cs = str(parsed.get("cause_status") or "wrong").strip().lower()
                if cs in ("correct", "close", "wrong"):
                    cause_status = cs
                fb = str(parsed.get("feedback") or "").strip()
                feedback = fb if cause_status == "correct" else _scrub_truth_leak(fb, case)
            except llm.LLMError:
                cause_status = "wrong"

        # 程式端確定性結算 verdict（杜絕 AI 亂判）
        if manner_ok and cause_status == "correct":
            verdict = "correct"
        elif (manner_ok and cause_status == "close") or (
            not manner_ok and cause_status in ("correct", "close")
        ):
            verdict = "close"
        else:
            verdict = "wrong"

        manner_line = (
            f"• **死亡方式（{norm_manner}）**：✅ 正確"
            if manner_ok
            else f"• **死亡方式（{norm_manner or '未填'}）**：❌ 不符（請重檢 他殺／意外／自殺／自然死）"
        )
        cause_line_map = {
            "correct": "• **直接死因**：✅ 完全命中！",
            "close": "• **直接死因**：🟡 方向接近（請再寫得更精確一點！）",
            "wrong": "• **直接死因**：❌ 與解剖／毒理證據不符",
        }
        breakdown = [manner_line, cause_line_map[cause_status]]
        if not manner_ok and cause_status == "correct":
            feedback = "死因已經完全猜中了！但**死亡方式**判斷有誤——想想這真的是意外／自殺／自然死嗎？"
    else:
        # 法醫海龜湯模式：逐項比對核心要素，用白話講對重點就大方判過！
        total_elems = max(1, len(case.key_elements))
        hits = 0
        core_solved = False
        if llm.is_configured():
            elements_str = "\n".join(f"{i+1}. {e}" for i, e in enumerate(case.key_elements))
            system_prompt = (
                "你是繁體中文『法醫海龜湯』的公正裁判。玩家用日常白話還原湯底真相，**不要苛求專業醫學名詞**。\n"
                '只輸出合法 JSON：{"analysis":"簡短內部核對各要素","elements_hit":整數,"core_solved":true或false,"feedback":"1-2句繁中評語（先肯定猜對的部分，再提示還缺哪個方向的環節，未過關時絕不可洩漏答案）"}\n'
                "判定標準：\n"
                "- core_solved=true：玩家已點出『真正怎麼死的（核心死因或手法）』以及『案件最關鍵的反差／真相』，即便少一兩項細節或沒寫出英文專有名詞，也應大方判 true 讓玩家過關！\n"
                "- elements_hit：下方核心要素中玩家已說中或實質涵蓋了幾項。"
            )
            user_prompt = (
                f"標準死亡方式：{case.manner_of_death}\n"
                f"標準直接死因：{case.cause_of_death}\n"
                f"完整湯底：{case.truth_summary}\n"
                f"核心要素（共 {total_elems} 項）：\n{elements_str}\n\n"
                f"玩家提交的真相還原：{cleaned_cause}\n"
                f"玩家選填死亡方式：{norm_manner or '未填'}"
            )
            try:
                raw = await llm.chat_completion(
                    [{"role": "user", "content": user_prompt}],
                    system_prompt=system_prompt,
                    temperature=0.0,
                    max_tokens=280,
                    json_mode=True,
                    thinking_level="MINIMAL",
                    timeout=25.0,
                )
                parsed = llm.extract_json_object(raw)
                core_solved = bool(parsed.get("core_solved") is True)
                try:
                    hits = max(0, min(total_elems, int(parsed.get("elements_hit") or 0)))
                except (TypeError, ValueError):
                    hits = 0
                fb = str(parsed.get("feedback") or "").strip()
                feedback = fb if core_solved else _scrub_truth_leak(fb, case)
            except llm.LLMError:
                pass
        elif _exact_match_cause(cleaned_cause, case):
            core_solved = True
            hits = total_elems

        if core_solved or (hits >= total_elems):
            verdict = "correct"
            hits = total_elems
        elif hits >= 1:
            verdict = "close"
        else:
            verdict = "wrong"

        breakdown = [f"• **湯底核心要素進度**：已命中 **{hits} / {total_elems}** 項"]

    game.guesses.append(display_guess)
    if verdict == "correct":
        game.status = "won"
        return {
            "verdict": "correct",
            "feedback": feedback or f"破案成功！真相正是【{case.manner_of_death}】— **{case.cause_of_death}**！",
            "game_over": True,
            "breakdown": breakdown,
        }

    game.wrong_guesses.append(display_guess)
    game.wrong_guess_records.append((display_guess, speaker_name))
    if game.guesses_left <= 0:
        game.status = "lost"
        return {
            "verdict": verdict,
            "feedback": feedback or "結案提交次數已用完，本案轉交檢察署封存結案。",
            "game_over": True,
            "breakdown": breakdown,
        }

    if verdict == "close":
        msg = feedback or "非常接近真相了！請對照上方分項核對結果微調結論！"
    else:
        msg = feedback or "與遺體客觀證據不符，建議再多開幾項鑑識檢驗或重新檢視矛盾點！"

    return {
        "verdict": verdict,
        "feedback": msg,
        "game_over": False,
        "breakdown": breakdown,
    }
