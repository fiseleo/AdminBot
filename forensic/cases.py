"""法醫驗屍／法醫海龜湯案件資料結構、JSON 題庫載入、AI 案件生成與猜病醫療事故遺體移送轉換。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
from pathlib import Path
import random
from typing import Any, Deque, Dict, List, Optional

from caibing import llm

CATEGORIES = [
    "全部類型",
    "毒物化學",
    "機械性窒息",
    "鈍銳器與外傷",
    "環境與物理",
    "醫療與自然猝死",
]

DIFFICULTIES = ["隨機", "簡單", "中等", "困難"]
MANNERS_OF_DEATH = ["他殺", "意外", "自殺", "自然死"]

BUILTIN_CASES_PATH = Path(__file__).resolve().parent / "builtin_cases.json"
CASE_POOL_PATH = Path(__file__).resolve().parent / "case_pool.json"
_RECENT_AI_TITLES: Deque[str] = deque(maxlen=40)


@dataclass
class ForensicCase:
    case_no: str
    title: str
    category: str
    difficulty: str
    deceased_name: str
    sex: str
    age: int
    discovery_scene: str
    soup_surface: str
    manner_of_death: str  # "他殺" | "意外" | "自殺" | "自然死"
    cause_of_death: str
    aliases: List[str]
    truth_summary: str
    key_elements: List[str]
    autopsy_card: str
    exams: Dict[str, str] = field(default_factory=dict)
    hints: List[str] = field(default_factory=list)
    source: str = "builtin"  # "builtin" | "ai" | "malpractice"
    # 跨科彩蛋：由猜病醫療事故移送時的原始資訊
    malpractice_meta: Optional[Dict[str, Any]] = None


def _case_from_dict(raw: Dict[str, Any]) -> ForensicCase:
    return ForensicCase(
        case_no=str(raw["case_no"]),
        title=str(raw["title"]),
        category=str(raw["category"]),
        difficulty=str(raw["difficulty"]),
        deceased_name=str(raw["deceased_name"]),
        sex=str(raw["sex"]),
        age=int(raw["age"]),
        discovery_scene=str(raw["discovery_scene"]),
        soup_surface=str(raw["soup_surface"]),
        manner_of_death=str(raw["manner_of_death"]),
        cause_of_death=str(raw["cause_of_death"]),
        aliases=[str(a) for a in raw.get("aliases", [])],
        truth_summary=str(raw["truth_summary"]),
        key_elements=[str(k) for k in raw.get("key_elements", [])],
        autopsy_card=str(raw["autopsy_card"]),
        exams={str(k): str(v) for k, v in (raw.get("exams") or {}).items()},
        hints=[str(h) for h in raw.get("hints", [])],
        source=str(raw.get("source") or "builtin"),
    )


def load_builtin_cases(path: Path = BUILTIN_CASES_PATH) -> List[ForensicCase]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError(f"法醫內建案件庫格式錯誤或為空：{path}")
    return [_case_from_dict(item) for item in data]


def load_case_pool(path: Path = CASE_POOL_PATH) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    out: List[Dict[str, str]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("title"):
                out.append(
                    {
                        "category": str(item.get("category") or "毒物化學"),
                        "difficulty": str(item.get("difficulty") or "中等"),
                        "manner": str(item.get("manner") or "他殺"),
                        "title": str(item["title"]),
                        "cause": str(item.get("cause") or item["title"]),
                    }
                )
    return out


BUILTIN_CASES: List[ForensicCase] = load_builtin_cases()
CASE_POOL: List[Dict[str, str]] = load_case_pool()


def get_case_by_no(case_no: str) -> Optional[ForensicCase]:
    raw = (case_no or "").strip().upper()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return None
    target = f"F{int(digits):03d}"
    for c in BUILTIN_CASES:
        if c.case_no.upper() == target:
            return c
    return None


def pick_builtin_case(
    category: str = "全部類型",
    difficulty: str = "隨機",
    exclude_nos: Optional[set[str]] = None,
) -> ForensicCase:
    pool = list(BUILTIN_CASES)
    if category and category != "全部類型":
        filtered = [c for c in pool if c.category == category]
        if filtered:
            pool = filtered
    if difficulty and difficulty != "隨機":
        filtered = [c for c in pool if c.difficulty == difficulty]
        if filtered:
            pool = filtered
    if exclude_nos:
        unseen = [c for c in pool if c.case_no not in exclude_nos]
        if unseen:
            pool = unseen
    return random.choice(pool)


def _pick_seed_from_pool(category: str, difficulty: str) -> Optional[Dict[str, str]]:
    if not CASE_POOL:
        return None
    pool = list(CASE_POOL)
    if category and category != "全部類型":
        filtered = [d for d in pool if d["category"] == category]
        if filtered:
            pool = filtered
    if difficulty and difficulty != "隨機":
        filtered = [d for d in pool if d["difficulty"] == difficulty]
        if filtered:
            pool = filtered
    fresh = [d for d in pool if d["title"] not in _RECENT_AI_TITLES]
    if fresh:
        pool = fresh
    chosen = random.choice(pool)
    _RECENT_AI_TITLES.append(chosen["title"])
    return chosen


async def generate_ai_case(
    category: str = "全部類型",
    difficulty: str = "隨機",
) -> ForensicCase:
    """使用 AI 動態生成一筆硬核寫實的法醫驗屍＋法醫海龜湯案件。"""
    picked = _pick_seed_from_pool(category, difficulty)
    if picked is not None:
        chosen_cat = picked["category"]
        chosen_diff = picked["difficulty"]
        target_manner = picked["manner"]
        target_title = picked["title"]
        target_cause = picked["cause"]
    else:
        chosen_cat = (
            random.choice([c for c in CATEGORIES if c != "全部類型"])
            if not category or category == "全部類型"
            else category
        )
        chosen_diff = (
            random.choice(["簡單", "中等", "困難"])
            if not difficulty or difficulty == "隨機"
            else difficulty
        )
        target_manner = ""
        target_title = ""
        target_cause = ""

    system_prompt = (
        "你是台灣法務部法醫研究所的資深主任法醫師，負責為『硬核法醫驗屍 × 法醫海龜湯』推理遊戲設計醫學嚴謹、證據鏈完整、沒有邏輯漏洞的繁體中文案件。\n"
        "請只輸出一個合法的 JSON 物件，不要加額外說明文字。\n"
        "規則：\n"
        "1. 使用台灣繁體中文與專業法醫學術語（屍斑、屍僵、生活反應、COHb、玻璃體液、矽藻、毒理數值與參考值）。\n"
        "2. 異常檢驗項目請以 ↑、↓ 或 ＊ 標註關鍵鑑識發現。\n"
        "3. discovery_scene（現場發現簡報）與 soup_surface（海龜湯懸疑湯面）絕不可直接洩漏死因與真相，但要製造強烈反差與推理懸念。\n"
        "4. 檢驗報告必須高度硬核且彼此 100% 科學一致。"
    )
    seed_line = (
        f"指定案件核心主題：**{target_title}**｜參考死因：**{target_cause}**｜死亡方式：**{target_manner}**\n"
        if target_title
        else ""
    )
    compact_local = llm.is_gemini_all_cooling()
    if compact_local:
        user_prompt = (
            f"請生成一筆「{chosen_cat}」、難度「{chosen_diff}」的精簡法醫案件（單行壓縮 JSON，勿多餘空白）。\n"
            f"{seed_line}"
            'JSON 欄位：{"title":"6-12字懸疑標題","deceased_name":"台灣姓名","sex":"男或女","age":40,'
            '"discovery_scene":"40-70字警方初報(不洩漏死因)","soup_surface":"35-65字海龜湯湯面(不洩漏答案)",'
            '"manner_of_death":"他殺/意外/自殺/自然死","cause_of_death":"標準死因","aliases":["別名"],'
            '"truth_summary":"60-100字完整真相","key_elements":["要素1","要素2"],'
            '"autopsy_card":"70-110字隱藏法醫檔案","exams":{"體表總檢":"簡短所見"},"hints":["提示1(不破梗)"]}'
        )
        req_max_tokens = 560
    else:
        user_prompt = (
            f"請生成一筆「{chosen_cat}」、難度「{chosen_diff}」的全新硬核法醫案件。\n"
            f"{seed_line}"
            "JSON 欄位格式如下：\n"
            "{\n"
            '  "title": "有懸疑感的案件標題（6-14字，不可洩漏死因）",\n'
            '  "deceased_name": "台灣常見姓名",\n'
            '  "sex": "男 或 女",\n'
            '  "age": 整數年齡(16-80),\n'
            '  "discovery_scene": "警方送驗簡報（發現地點、表象疑點、初步誤判，45-95字，不可洩漏真實死因）",\n'
            '  "soup_surface": "海龜湯風格的離奇湯面（40-85字，強調反差與法醫關鍵動作，不可洩漏答案）",\n'
            '  "manner_of_death": "他殺 或 意外 或 自殺 或 自然死",\n'
            '  "cause_of_death": "標準繁體中文直接死因",\n'
            '  "aliases": ["俗稱或簡稱1", "同義死因2", "英文術語"],\n'
            '  "truth_summary": "完整案情真相與鑑識證據鏈（70-120字）",\n'
            '  "key_elements": ["核心破案要素1", "核心破案要素2", "核心破案要素3"],\n'
            '  "autopsy_card": "精簡隱藏法醫檔案與現場經過（100-160字）",\n'
            '  "exams": {\n'
            '    "3-4項最關鍵法醫檢驗（如體表總檢/屍斑檢驗/開顱與腦部解剖/胸腔與心肺解剖/腹腔臟器解剖/血液毒物篩檢/氰化物與特殊毒物/玻璃體液生化檢驗/矽藻檢驗/現場環境勘驗等）": "簡潔法醫專業所見與↑/↓/＊標記"\n'
            '  },\n'
            '  "hints": [\n'
            '    "主任法醫第1段提示（1-2句，不洩漏死因）",\n'
            '    "主任法醫第2段提示（1-2句，不洩漏死因）"\n'
            '  ]\n'
            "}"
        )
        req_max_tokens = 1050

    data: Dict[str, object] = {}
    last_err: Optional[Exception] = None
    for _attempt in range(2):
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.75,
                max_tokens=req_max_tokens,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=35.0,
            )
            data = llm.extract_json_object(raw)
            if (
                str(data.get("cause_of_death") or target_cause or "").strip()
                and str(data.get("discovery_scene") or "").strip()
                and str(data.get("truth_summary") or "").strip()
            ):
                break
            last_err = llm.LLMError("AI 生成法醫案件資料不完整，請再試一次。")
        except llm.LLMError as exc:
            last_err = exc
    else:
        raise last_err or llm.LLMError("AI 生成法醫案件失敗，請再試一次。")

    cause = str(data.get("cause_of_death") or target_cause or "").strip()
    scene = str(data.get("discovery_scene") or "").strip()
    soup = str(data.get("soup_surface") or scene).strip()
    truth = str(data.get("truth_summary") or "").strip()
    card = str(data.get("autopsy_card") or truth).strip()
    if not cause or not scene or not truth:
        raise llm.LLMError("AI 生成法醫案件資料不完整，請再試一次。")

    manner = str(data.get("manner_of_death") or target_manner or "他殺").strip()
    if manner not in MANNERS_OF_DEATH:
        for m in MANNERS_OF_DEATH:
            if m in manner:
                manner = m
                break
        else:
            manner = "他殺"

    sex = str(data.get("sex") or "男").strip()
    if sex not in ("男", "女"):
        sex = "男" if "男" in sex else "女"

    try:
        age = max(12, min(95, int(data.get("age") or 38)))
    except (TypeError, ValueError):
        age = 38

    aliases = [str(a).strip() for a in (data.get("aliases") or []) if str(a).strip()]
    if cause not in aliases:
        aliases.insert(0, cause)

    key_elements = [str(k).strip() for k in (data.get("key_elements") or []) if str(k).strip()]
    if not key_elements:
        key_elements = [cause, manner]

    exams = {
        str(k).strip(): str(v).strip()
        for k, v in (data.get("exams") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    hints = [str(h).strip() for h in (data.get("hints") or []) if str(h).strip()]

    return ForensicCase(
        case_no=f"FA-{random.randint(1000, 9999)}",
        title=str(data.get("title") or "無名屍案").strip(),
        category=chosen_cat,
        difficulty=chosen_diff,
        deceased_name=str(data.get("deceased_name") or "陳無名").strip(),
        sex=sex,
        age=age,
        discovery_scene=scene,
        soup_surface=soup,
        manner_of_death=manner,
        cause_of_death=cause,
        aliases=aliases,
        truth_summary=truth,
        key_elements=key_elements,
        autopsy_card=card,
        exams=exams,
        hints=hints,
        source="ai",
    )


async def build_malpractice_case_from_record(rec: Dict[str, Any]) -> ForensicCase:
    """跨科彩蛋：將『猜病』中遭醫師醫死的病患遺體轉換成硬核醫療事故法醫驗屍案件！"""
    patient_name = str(rec["patient_name"])
    sex = str(rec["sex"])
    age = int(rec["age"])
    orig_diag = str(rec["original_diagnosis"])
    case_card = str(rec["case_card"])
    death_reason = str(rec["death_reason"])
    death_report = str(rec["death_report"])
    doctor_name = str(rec["doctor_name"])
    interventions = rec.get("interventions") or []
    witnesses = rec.get("witnesses") or []
    morgue_id = int(rec["morgue_id"])

    interventions_lines = "\n".join(
        f"- [{it.get('by', doctor_name)} 醫師] {it.get('action', '')}（{it.get('outcome_type', '')}）：{it.get('report', '')}"
        for it in interventions
    ) or f"- [{doctor_name} 醫師] 致命處置：{death_report}"

    witnesses_str = "、".join(witnesses) if witnesses else doctor_name

    # 若 AI 可用，即時把猜病醫療事故轉寫成高度專業且不劇透的硬核法醫解剖檔案
    if llm.is_configured():
        system_prompt = (
            "你是台灣法醫研究所資深主任法醫師。現在本院門診／手術室移送來一具『醫療事故遺體』，"
            "病患生前原本有潛在原發疾病，卻因為主治醫師下達離譜或不當的手術／處置／用藥而當場喪命。\n"
            "請把這起醫療事故改寫成一份嚴謹、寫實且充滿黑色幽默反差的硬核法醫解剖推理檔案（只輸出合法 JSON）。\n"
            "重要規則：\n"
            "1. discovery_scene 與 soup_surface 絕不可直接說出「醫師做了什麼致命處置」或「原本得了什麼病」，只寫送進解剖室時看到的詭異表象與病歷疑點。\n"
            "2. exams 請提供 5–6 項具體硬核解剖／毒物／病理／筆錄報告，忠實反映「醫源性破壞痕跡」與「原本疾病的病灶」。\n"
            "3. 台灣繁體中文，異常所見加註 ↑、↓ 或 ＊。"
        )
        user_prompt = (
            f"死者：{patient_name}（{sex}，{age} 歲）\n"
            f"原本潛在疾病：{orig_diag}\n"
            f"原病史：{case_card}\n"
            f"主責醫師：{doctor_name}（同場目擊醫師：{witnesses_str}）\n"
            f"門診／手術室處置紀錄：\n{interventions_lines}\n"
            f"宣告死因：{death_reason}\n"
            f"事故詳情：{death_report}\n\n"
            "請輸出 JSON：\n"
            "{\n"
            '  "title": "6-14字懸疑標題（不劇透處置與病名）",\n'
            '  "discovery_scene": "遺體移送解剖室的初報與詭異外觀（50-95字，不劇透處置細節）",\n'
            '  "soup_surface": "海龜湯風格湯面（45-85字，強調病人笑著進醫院卻慘死手術台的反差，不劇透細節）",\n'
            '  "manner_of_death": "意外 或 他殺（蓄意致命亂搞可填他殺，醫療過失填意外）",\n'
            '  "cause_of_death": "精準法醫直接死因（含醫源性致命機制）",\n'
            '  "aliases": ["簡稱1", "關鍵死因2"],\n'
            '  "truth_summary": "完整醫療事故還原（包含原本疾病、醫師做了什麼致命處置、誰主刀，100-180字）",\n'
            '  "key_elements": ["致命醫源性處置／死因", "原本疾病或術中關鍵破壞", "醫療事故責任歸屬"],\n'
            '  "exams": {\n'
            '    "體表總檢": "...",\n'
            '    "胸腔與心肺解剖 或 腹腔臟器解剖 或 開顱與腦部解剖（挑最相關的2項）": "...",\n'
            '    "血液毒物篩檢 或 組織病理切片": "...",\n'
            '    "報案人與目擊者筆錄": "院方護理師或同場人員支吾其詞的供詞（不直接破梗）",\n'
            '    "家屬與病史背景": "家屬描述死者生前原本的症狀，且極度崇拜醫師"\n'
            '  },\n'
            '  "hints": ["提示1（不破梗）", "提示2（不破梗）"]\n'
            "}"
        )
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.65,
                max_tokens=1500,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=35.0,
            )
            data = llm.extract_json_object(raw)
            manner = str(data.get("manner_of_death") or "意外").strip()
            if manner not in MANNERS_OF_DEATH:
                manner = "意外"
            cause = str(data.get("cause_of_death") or death_reason).strip()
            aliases = [str(a).strip() for a in (data.get("aliases") or []) if str(a).strip()]
            for extra in (cause, death_reason):
                if extra and extra not in aliases:
                    aliases.append(extra)
            return ForensicCase(
                case_no=f"MED-{morgue_id:03d}",
                title=str(data.get("title") or f"門診移送遺體 #{morgue_id}").strip(),
                category="醫療與自然猝死",
                difficulty="中等",
                deceased_name=patient_name,
                sex=sex,
                age=age,
                discovery_scene=str(data.get("discovery_scene") or f"本院門診緊急移送一具醫療事故遺體（{patient_name}，{sex}，{age}歲），院方對手術過程語焉不詳，要求法醫解剖釐清真正死因。").strip(),
                soup_surface=str(data.get("soup_surface") or f"一位滿臉感激、百分之百相信醫師的病患走進醫院看病，沒多久就被推進了冰櫃。法醫打開手術縫線一看，震驚地轉頭瞪向值班醫師！").strip(),
                manner_of_death=manner,
                cause_of_death=cause,
                aliases=aliases,
                truth_summary=str(data.get("truth_summary") or f"病患原本罹患【{orig_diag}】，卻遭 {doctor_name} 醫師執行致命處置，最終因「{death_reason}」不治身亡。").strip(),
                key_elements=[str(k).strip() for k in (data.get("key_elements") or [death_reason, orig_diag]) if str(k).strip()],
                autopsy_card=(
                    f"【跨科移送醫療事故遺體】死者 {patient_name}（{sex}，{age}歲）原為本院猜病門診病患。\n"
                    f"原本潛在疾病：{orig_diag}\n原病史：{case_card}\n"
                    f"主責醫師：{doctor_name}（目擊團隊：{witnesses_str}）\n"
                    f"院內實際處置紀錄：\n{interventions_lines}\n"
                    f"臨床宣告死因：{death_reason}\n詳細後果：{death_report}"
                ),
                exams={
                    str(k).strip(): str(v).strip()
                    for k, v in (data.get("exams") or {}).items()
                    if str(k).strip() and str(v).strip()
                },
                hints=[str(h).strip() for h in (data.get("hints") or []) if str(h).strip()],
                source="malpractice",
                malpractice_meta=rec,
            )
        except llm.LLMError:
            pass

    # Fallback（無 AI 或失敗時直接組合）
    return ForensicCase(
        case_no=f"MED-{morgue_id:03d}",
        title=f"門診移送醫療事故 #{morgue_id}",
        category="醫療與自然猝死",
        difficulty="中等",
        deceased_name=patient_name,
        sex=sex,
        age=age,
        discovery_scene=(
            f"本院猜病門診移送一具非預期死亡遺體：{patient_name}（{sex}，{age}歲）。"
            f"護理站稱該名病患直到斷氣前仍對主治醫師深信不疑，院方緊急封存病歷送交法醫室釐清死因。"
        ),
        soup_surface=(
            f"一名病人笑著簽下同意書走進診間，沒過多久就被推進了太平間。"
            f"法醫一看解剖台上的傷口與紀錄，立刻質問門診醫師：「你到底對他做了什麼？！」"
        ),
        manner_of_death="意外",
        cause_of_death=death_reason,
        aliases=[death_reason, orig_diag],
        truth_summary=(
            f"死者原本罹患【{orig_diag}】，就診期間遭 {doctor_name} 醫師下達不當致命處置，"
            f"最終因「{death_reason}」不治身亡（{death_report}）。"
        ),
        key_elements=[death_reason, f"主責醫師 {doctor_name} 之醫療處置失當"],
        autopsy_card=(
            f"原病史：{case_card}\n原本疾病：{orig_diag}\n"
            f"主責醫師：{doctor_name}（目擊：{witnesses_str}）\n"
            f"處置紀錄：\n{interventions_lines}\n死因：{death_reason}"
        ),
        exams={
            "體表總檢": f"遺體送驗時仍穿著本院病患服，可見近期院內處置痕跡＊；其餘詳細解剖所見請進一步開檢驗。",
            "報案人與目擊者筆錄": f"值班護理師緊張表示：「當時是 {doctor_name} 醫師下的醫囑，病人自己說完全相信醫生就照做了……」＊",
            "家屬與病史背景": f"家屬表示死者原本只是覺得身體不舒服來門診看病，沒想到卻再也出不來。",
        },
        hints=[
            "先查「報案人與目擊者筆錄」與解剖檢查，找出遺體上最顯眼的醫源性破壞痕跡！",
            "這起死亡與門診醫師執行的處置直接相關，請從手術創口或毒物檢驗反推醫師到底做了什麼。",
        ],
        source="malpractice",
        malpractice_meta=rec,
    )
