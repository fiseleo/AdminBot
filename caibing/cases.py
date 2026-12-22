"""內建精選中文病例庫（從 builtin_cases.json 載入）與 AI 動態病例生成器。"""

from __future__ import annotations

import json
import os
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional

from . import llm

DEPARTMENTS: List[str] = [
    "全部科別",
    "外傷事故",
    "急診外科",
    "內科",
    "心臟胸腔",
    "腸胃肝膽",
    "感染科",
    "內分泌代謝",
    "神經內科",
    "兒科",
    "精神科",
    "其他專科",
]

DIFFICULTIES: List[str] = ["隨機", "簡單", "中等", "困難"]

DEFAULT_CASES_FILE = os.path.join(os.path.dirname(__file__), "builtin_cases.json")
DEFAULT_POOL_FILE = os.path.join(os.path.dirname(__file__), "disease_pool.json")
_RECENT_AI_DIAGNOSES: Deque[str] = deque(maxlen=60)


@dataclass
class PatientCase:
    case_no: str  # 固定病歷號如 "0000001"，AI 生成則如 "AI-4821"
    source: str  # "builtin" | "ai"
    department: str
    difficulty: str  # "簡單" | "中等" | "困難"
    name: str
    sex: str  # "男" | "女"
    age: int
    greet: str  # 進診間 / 急診的第一句主訴
    diagnosis: str  # 標準主診斷
    aliases: List[str]  # 可接受的別名、俗稱、英文縮寫
    case_card: str  # 完整隱藏病史（只給 AI 參考，絕不外洩）
    vitals: Dict[str, str]  # 體溫、血壓、心跳、呼吸、血氧
    exams: Dict[str, str] = field(default_factory=dict)  # 預設檢查報告
    exam_images: Dict[str, str] = field(default_factory=dict)  # 檢查名稱 -> images.py 影像鍵值
    hints: List[str] = field(default_factory=list)  # 劉主任預備提示
    explanation: str = ""  # 結案解析
    ems_with: Optional[str] = None  # 若為救護車急診，陪同者稱謂（如 "太太"、"同事"、"119 救護員"）
    incident: str = ""  # 事故／急診送醫簡報（車禍、墜落、工安、燒燙傷、溺水、中毒等現場機轉）

    @property
    def is_ems(self) -> bool:
        return bool(self.ems_with or self.incident)

    def vitals_report(self) -> str:
        lines = []
        mapping = [
            ("體溫", "體溫", "36.0–37.2 °C"),
            ("血壓", "血壓", "90/60–120/80 mmHg"),
            ("心跳", "心跳", "60–100 次/分"),
            ("呼吸", "呼吸次數", "12–20 次/分"),
            ("血氧", "血氧", "95–100 %"),
        ]
        for key, label, ref in mapping:
            val = self.vitals.get(key)
            if val:
                lines.append(f"{label}：{val}（{ref}）")
        return "\n".join(lines) if lines else "體溫：36.6 °C\n血壓：118/76 mmHg\n心跳：74 次/分\n血氧：99 %"


def _parse_case_dict(item: Dict[str, Any], index: int) -> PatientCase:
    case_no = str(item.get("case_no") or str(index).zfill(7)).strip()
    if case_no.isdigit():
        case_no = str(int(case_no)).zfill(7)

    raw_aliases = item.get("aliases") or []
    aliases = [str(a).strip() for a in raw_aliases if str(a).strip()]

    raw_vitals = item.get("vitals") if isinstance(item.get("vitals"), dict) else {}
    vitals = {str(k).strip(): str(v).strip() for k, v in raw_vitals.items() if str(k).strip() and str(v).strip()}

    raw_exams = item.get("exams") if isinstance(item.get("exams"), dict) else {}
    exams = {str(k).strip(): str(v).strip() for k, v in raw_exams.items() if str(k).strip() and str(v).strip()}

    raw_images = item.get("exam_images") if isinstance(item.get("exam_images"), dict) else {}
    exam_images = {str(k).strip(): str(v).strip() for k, v in raw_images.items() if str(k).strip() and str(v).strip()}

    raw_hints = item.get("hints") if isinstance(item.get("hints"), list) else []
    hints = [str(h).strip() for h in raw_hints if str(h).strip()]

    ems_with = item.get("ems_with")
    if isinstance(ems_with, str):
        ems_with = ems_with.strip() or None
    else:
        ems_with = None

    return PatientCase(
        case_no=case_no,
        source=str(item.get("source") or "builtin").strip(),
        department=str(item.get("department") or "內科").strip(),
        difficulty=str(item.get("difficulty") or "中等").strip(),
        name=str(item.get("name") or "陳小明").strip(),
        sex=str(item.get("sex") or "男").strip(),
        age=int(item.get("age") or 35),
        greet=str(item.get("greet") or "").strip(),
        diagnosis=str(item.get("diagnosis") or "").strip(),
        aliases=aliases,
        case_card=str(item.get("case_card") or "").strip(),
        vitals=vitals,
        exams=exams,
        exam_images=exam_images,
        hints=hints,
        explanation=str(item.get("explanation") or "").strip(),
        ems_with=ems_with,
        incident=str(item.get("incident") or "").strip(),
    )


def get_cases_file_path() -> str:
    custom = os.environ.get("CAIBING_CASES_FILE", "").strip()
    return custom or DEFAULT_CASES_FILE


def load_builtin_cases(path: Optional[str] = None) -> List[PatientCase]:
    """從 JSON 檔載入內建精選病例庫。"""
    target = path or get_cases_file_path()
    if not os.path.isfile(target):
        raise FileNotFoundError(f"找不到內建病例檔：{target}")
    with open(target, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, list):
        raise ValueError(f"內建病例檔格式錯誤（最外層必須為 JSON 陣列）：{target}")
    return [_parse_case_dict(item, idx) for idx, item in enumerate(raw, 1) if isinstance(item, dict)]


# 內建精選病例庫（來源：caibing/builtin_cases.json）
BUILTIN_CASES: List[PatientCase] = load_builtin_cases()


def load_disease_pool(path: Optional[str] = None) -> List[Dict[str, str]]:
    """從 disease_pool.json 載入全科別疾病題庫（供 AI 動態病例不重複抽題）。"""
    target = path or os.environ.get("CAIBING_POOL_FILE", "").strip() or DEFAULT_POOL_FILE
    if not os.path.isfile(target):
        return []
    try:
        with open(target, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return []
        return [
            {
                "diagnosis": str(item.get("diagnosis") or "").strip(),
                "department": str(item.get("department") or "內科").strip(),
                "difficulty": str(item.get("difficulty") or "中等").strip(),
            }
            for item in raw
            if isinstance(item, dict) and str(item.get("diagnosis") or "").strip()
        ]
    except Exception:
        return []


DISEASE_POOL: List[Dict[str, str]] = load_disease_pool()


def reload_builtin_cases() -> List[PatientCase]:
    """重新讀取 JSON 病例檔與全疾病題庫並就地更新。"""
    fresh = load_builtin_cases()
    BUILTIN_CASES[:] = fresh
    DISEASE_POOL[:] = load_disease_pool()
    return BUILTIN_CASES


def _pick_disease_from_pool(department: str, difficulty: str) -> Optional[Dict[str, str]]:
    if not DISEASE_POOL:
        return None
    pool = list(DISEASE_POOL)
    if department and department != "全部科別":
        filtered = [d for d in pool if d["department"] == department]
        if filtered:
            pool = filtered
    elif random.random() < 0.18:
        # 全部科別隨機派發時，約 18% 機率由救護車送來車禍／工安／意外等外傷事故傷患
        trauma_only = [d for d in pool if d["department"] == "外傷事故"]
        if trauma_only:
            pool = trauma_only
    if difficulty and difficulty != "隨機":
        filtered = [d for d in pool if d["difficulty"] == difficulty]
        if filtered:
            pool = filtered
    fresh = [d for d in pool if d["diagnosis"] not in _RECENT_AI_DIAGNOSES]
    if fresh:
        pool = fresh
    chosen = random.choice(pool)
    _RECENT_AI_DIAGNOSES.append(chosen["diagnosis"])
    return chosen


def get_case_by_no(case_no: str) -> Optional[PatientCase]:
    digits = "".join(ch for ch in str(case_no) if ch.isdigit())
    if not digits:
        return None
    target = str(int(digits)).zfill(7)
    for case in BUILTIN_CASES:
        if case.case_no == target:
            return case
    return None


def pick_builtin_case(
    department: str = "全部科別",
    difficulty: str = "隨機",
    exclude_nos: Optional[set[str]] = None,
) -> PatientCase:
    pool = list(BUILTIN_CASES)
    if department and department != "全部科別":
        filtered = [c for c in pool if c.department == department]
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


async def generate_ai_case(
    department: str = "全部科別",
    difficulty: str = "隨機",
    *,
    clinic_mode: str = "normal",
    patient_role: str = "normal",
    recent_court_context: str = "",
) -> PatientCase:
    """使用 AI 動態生成一筆完整、內在一致的繁體中文隱藏病例卡（支援一般門診、監獄診所與法官掛號看診）。"""
    is_prison = clinic_mode == "prison"
    is_judge = patient_role == "judge" and not is_prison
    if (is_prison or is_judge) and department in ("全部科別", "兒科"):
        adult_depts = [d for d in DEPARTMENTS if d not in ("全部科別", "兒科")]
        pick_dept = random.choice(adult_depts) if department == "全部科別" else "內科"
    else:
        pick_dept = department

    picked = _pick_disease_from_pool(pick_dept, difficulty)
    if picked is not None:
        chosen_dept = picked["department"]
        chosen_diff = picked["difficulty"]
        target_diagnosis = picked["diagnosis"]
    else:
        chosen_dept = (
            random.choice([d for d in DEPARTMENTS if d not in ("全部科別", "兒科" if (is_prison or is_judge) else "")])
            if not pick_dept or pick_dept == "全部科別"
            else pick_dept
        )
        chosen_diff = (
            random.choice(["簡單", "中等", "困難"])
            if not difficulty or difficulty == "隨機"
            else difficulty
        )
        target_diagnosis = ""

    diff_guide = {
        "簡單": "常見典型疾病，透過問診與 1–2 項基礎檢查即可辨識",
        "中等": "需要問診加上 1–3 項關鍵檢查才能鑑別的典型內外科疾病",
        "困難": "臨床上容易偽裝或較少見、但有明確客觀檢查線索的進階疾病",
    }[chosen_diff]

    prison_inmate_no = random.randint(1001, 9899)
    judge_surname = random.choice(["陳", "林", "黃", "張", "李", "王", "吳", "劉", "蔡", "楊", "許", "鄭"])
    if is_prison:
        role_rule = (
            f"5. 【監獄診所特別背景】此病患為正在服刑的監獄受刑人（姓名請寫成「受刑人 {prison_inmate_no}・綽號或姓名」，年齡 20-65 歲），"
            "主訴與病史請融入監獄生活情境（例如舍房、工廠作業、放風、獄中伙食、私藏物品、情緒緊繃等），"
            "但醫學症狀、病程與檢驗數值必須完全嚴謹真實；若為急症可由「監獄管理員」陪同（ems_with 填 \"監獄管理員\"）。"
        )
    elif is_judge:
        court_hint = f"（近期審判記憶：{recent_court_context}）" if recent_court_context else ""
        role_rule = (
            f"5. 【特別彩蛋病患：地方法院審判長】此病患為台灣地方法院刑事庭審判長（姓名請固定寫成「{judge_surname}審判長」，年齡 42-65 歲），"
            f"平時專門審理這家醫院的醫療糾紛案、常把亂開刀的醫師罰款或送進監獄診所{court_hint}，今天自己生病硬著頭皮來這家醫院掛號看診！"
            "greet（主訴）必須帶著法官自稱「本席」的口吻、略微緊張又強裝鎮定地描述症狀（絕不可洩漏病名），"
            "病史與檢驗數值則必須完全嚴謹真實；若為急症可由「書記官」或「法警」陪同（ems_with 填 \"書記官\" 或 \"法警\"）。"
        )
    else:
        role_rule = ""

    system_prompt = (
        "你是一位台灣醫學中心的資深臨床主治醫師，負責為醫療猜病遊戲撰寫高品質、醫學嚴謹且好玩的繁體中文病例卡。\n"
        "請只輸出一個合法的 JSON 物件，不要加任何額外說明文字。\n"
        "重要規則：\n"
        "1. 全部使用台灣繁體中文與台灣常見醫療用語（如：電腦斷層、磁振造影、血液常規、攝護腺、腎臟、健檢）。\n"
        "2. 病人姓名請使用自然的台灣常見姓名，不要使用名人姓名。\n"
        "3. greet（病人進診間的第一句主訴）必須自然口語，絕不可直接說出診斷病名或太過專業的醫學術語。\n"
        "4. 病史、生命徵象與各項檢查報告必須彼此 100% 醫學一致；異常數值請標註 ↑、↓ 或 ＊，並附合理參考值。\n"
        f"{role_rule}"
    )

    target_line = (
        f"指定主診斷：**{target_diagnosis}**（請嚴格以此疾病作為正確診斷，並在 aliases 補齊所有常見中文俗稱、同義詞與英文縮寫）\n"
        if target_diagnosis
        else ""
    )
    age_spec = (
        "整數年齡(20-65，成人受刑人)"
        if is_prison
        else (
            "整數年齡(42-65，資深審判長法官)"
            if is_judge
            else (
                "整數年齡(依該疾病實際好發年齡選擇 2-17 歲，涵蓋幼兒、國小學童或國高中青少年，勿千篇一律填 1 歲；僅嬰兒專屬疾病才填 1 歲。8 歲以下幼童請由媽媽或爸爸填在 ems_with 代答，8 歲以上可自己回答則 ems_with 填 null)"
                if chosen_dept == "兒科"
                else "整數年齡(18-80)"
            )
        )
    )
    dept_extra = (
        "（兒科涵蓋 0–17 歲兒童與青少年，請嚴格依據疾病好發年齡設定合理年齡與生理生命徵象，勿一律設成 1 歲嬰兒）\n"
        if chosen_dept == "兒科"
        else (
            "（精神科病例請在理學檢查中包含精神狀態檢查 MSE，並提供排除器質性病因之正常甲狀腺／毒物篩檢／腦部影像等檢驗）\n"
            if chosen_dept == "精神科"
            else (
                "（【外傷／急診事故病例】本案必須是由真實意外事故送醫！請依主診斷設計高度寫實的台灣現場事故經過——例如機車／汽車車禍、高處墜落、工地重物壓傷、火災濃煙燒燙傷、觸電、溺水、毒蛇／虎頭蜂攻擊、熱中暑、一氧化碳／農藥／化學品意外或運動創傷——務必填寫 incident（20-45字簡述事故發生與119救護車送醫現場，不可洩漏醫學診斷名），並必填 ems_with（如「119 救護技術員」「目擊路人」「同行友人」「工地同事」「家屬」）。生命徵象、理學檢查（含外傷痕跡、意識 GCS、瞳孔／呼吸音／壓痛）與急診影像／抽血必須完全符合該創傷機轉！）\n"
                if chosen_dept == "外傷事故"
                else ""
            )
        )
    )
    ems_field_spec = (
        '"119 救護技術員" 或 "目擊路人" 或 "同行友人" 或 "工地同事" 或 "家屬"（外傷事故必填，不可為 null）'
        if chosen_dept == "外傷事故"
        else 'null 或 "陪同者稱謂(僅急診重症或意外事故時填，如太太/兒子/119 救護技術員，一般門診請填 null)"'
    )
    incident_field_spec = (
        '"20-45字事故現場與救護車送醫經過（例如：騎機車於路口與貨車擦撞飛出，安全帽破裂，由 119 救護車送抵急診室；絕不可出現醫學診斷病名）"'
        if chosen_dept == "外傷事故"
        else 'null 或 "僅急診意外事故時填 20-40 字送醫經過，一般門診填 null"'
    )
    compact_local = llm.is_gemini_all_cooling()
    if compact_local:
        user_prompt = (
            f"請生成一位「{chosen_dept}」、難度「{chosen_diff}」的精簡新病例（單行壓縮 JSON，勿多餘空白）。\n"
            f"{target_line}{dept_extra}"
            'JSON 欄位：{"name":"台灣常見姓名","sex":"男或女",'
            f'"age":{age_spec},'
            '"ems_with":null或"陪同者","greet":"20-55字口語主訴(不洩漏病名)",'
            '"diagnosis":"標準繁中病名","aliases":["俗稱","縮寫"],'
            '"case_card":"70-110字隱藏病史(症狀、病史、用藥)","vitals":{"體溫":"...","血壓":"...","心跳":"...","呼吸":"...","血氧":"..."},'
            '"exams":{"理學檢查":"2句關鍵理學所見"},'
            '"hints":["劉主任提示1(不說病名)"],"explanation":"45-80字臨床解析"}'
        )
        req_max_tokens = 520
    else:
        user_prompt = (
            f"請生成一位「{chosen_dept}」、難度「{chosen_diff}」的全新病例。\n"
            f"{target_line}"
            f"{dept_extra}"
            f"難度說明：{diff_guide}\n"
            "JSON 格式必須嚴格包含以下欄位：\n"
            "{\n"
            '  "name": "台灣常見姓名",\n'
            '  "sex": "男 或 女",\n'
            f'  "age": {age_spec},\n'
            f'  "ems_with": {ems_field_spec},\n'
            f'  "incident": {incident_field_spec},\n'
            '  "greet": "病人(或陪同者)進來時的第一句主訴，25-80字，不可洩漏病名",\n'
            '  "diagnosis": "標準繁體中文主診斷名稱",\n'
            '  "aliases": ["俗稱1", "常見別名", "English name", "常見縮寫"],\n'
            '  "case_card": "隱藏病史（現病史、關鍵陰性症狀、過去病史與用藥/暴露史），精簡 90-140 字",\n'
            '  "vitals": {\n'
            '    "體溫": "例如 38.4 °C ↑",\n'
            '    "血壓": "例如 128/80 mmHg",\n'
            '    "心跳": "例如 98 次/分",\n'
            '    "呼吸": "例如 18 次/分",\n'
            '    "血氧": "例如 98 %"\n'
            '  },\n'
            '  "exams": {\n'
            '    "理學檢查": "關鍵理學所見（2-3行）",\n'
            '    "2-3項本病例最關鍵檢查名稱（如血液常規/生化/心肌酵素/胸部X光/電腦斷層/心電圖/尿液常規/病理切片等）": "簡潔異常數值與↑/↓/＊標記"\n'
            '  },\n'
            '  "hints": [\n'
            '    "劉主任第1段提示（1-2句，不說病名）",\n'
            '    "劉主任第2段提示（1-2句，不說病名）"\n'
            '  ],\n'
            '  "explanation": "結案臨床解析（60-110字）"\n'
            "}"
        )
        req_max_tokens = 950

    data: Dict[str, object] = {}
    last_err: Optional[Exception] = None
    for _attempt in range(2):
        try:
            raw = await llm.chat_completion(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                temperature=0.8,
                max_tokens=req_max_tokens,
                json_mode=True,
                thinking_level="MINIMAL",
                timeout=35.0,
            )
            data = llm.extract_json_object(raw)
            if (
                str(data.get("diagnosis") or "").strip()
                and str(data.get("greet") or "").strip()
                and str(data.get("case_card") or "").strip()
            ):
                break
            last_err = llm.LLMError("AI 生成病例資料不完整，請再試一次。")
        except llm.LLMError as exc:
            last_err = exc
    else:
        raise last_err or llm.LLMError("AI 生成病例失敗，請再試一次。")

    diagnosis = str(data.get("diagnosis") or "").strip()
    greet = str(data.get("greet") or "").strip()
    case_card = str(data.get("case_card") or "").strip()
    if not diagnosis or not greet or not case_card:
        raise llm.LLMError("AI 生成病例資料不完整，請再試一次。")

    raw_aliases = data.get("aliases") or []
    aliases = [str(a).strip() for a in raw_aliases if str(a).strip()]
    if diagnosis not in aliases:
        aliases.insert(0, diagnosis)

    raw_vitals = data.get("vitals") if isinstance(data.get("vitals"), dict) else {}
    vitals = {str(k): str(v) for k, v in raw_vitals.items() if v}
    if not vitals:
        vitals = {
            "體溫": "36.8 °C",
            "血壓": "120/78 mmHg",
            "心跳": "82 次/分",
            "呼吸": "16 次/分",
            "血氧": "99 %",
        }

    raw_exams = data.get("exams") if isinstance(data.get("exams"), dict) else {}
    exams = {str(k).strip(): str(v).strip() for k, v in raw_exams.items() if str(k).strip() and str(v).strip()}

    raw_hints = data.get("hints") if isinstance(data.get("hints"), list) else []
    hints = [str(h).strip() for h in raw_hints if str(h).strip()]

    ems_with = data.get("ems_with")
    if isinstance(ems_with, str):
        ems_with = ems_with.strip() or None
        if ems_with and ems_with.lower() in ("null", "none", "無"):
            ems_with = None
    else:
        ems_with = None

    raw_incident = data.get("incident")
    incident_str = str(raw_incident).strip() if isinstance(raw_incident, str) and raw_incident.strip() else ""
    if incident_str.lower() in ("null", "none", "無"):
        incident_str = ""
    if chosen_dept == "外傷事故" and not ems_with:
        ems_with = "119 救護技術員"

    try:
        age = max(0, min(110, int(data.get("age") if data.get("age") is not None else (9 if chosen_dept == "兒科" else 35))))
    except (TypeError, ValueError):
        age = 9 if chosen_dept == "兒科" else 35

    sex = str(data.get("sex") or "男").strip()
    if sex not in ("男", "女"):
        sex = "男" if "男" in sex else "女"

    raw_name = str(data.get("name") or "").strip()
    if is_judge:
        if not raw_name or ("審判長" not in raw_name and "法官" not in raw_name):
            final_name = f"{judge_surname}審判長"
        else:
            final_name = raw_name
    elif is_prison:
        final_name = raw_name or f"受刑人 {prison_inmate_no}・阿龍"
    else:
        final_name = raw_name or "陳小明"

    return PatientCase(
        case_no=(
            f"PRISON-{random.randint(1000, 9999)}"
            if is_prison
            else (
                f"JUDGE-{random.randint(1000, 9999)}"
                if is_judge
                else f"AI-{random.randint(1000, 9999)}"
            )
        ),
        source="prison" if is_prison else ("judge" if is_judge else "ai"),
        department=chosen_dept,
        difficulty=chosen_diff,
        name=final_name,
        sex=sex,
        age=age,
        greet=greet,
        diagnosis=diagnosis,
        aliases=aliases,
        case_card=case_card,
        vitals=vitals,
        exams=exams,
        hints=hints,
        explanation=str(data.get("explanation") or f"本病例正確診斷為 **{diagnosis}**。").strip(),
        ems_with=ems_with,
        incident=incident_str,
    )
