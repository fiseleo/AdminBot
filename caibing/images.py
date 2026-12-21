"""醫學檢查影像資源管理、病例影像對應與授權來源資訊。"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from . import exams

ASSETS_DIR = os.path.join(os.path.dirname(__file__), "assets")
MANIFEST_PATH = os.path.join(ASSETS_DIR, "manifest.json")

CREDITS_SUMMARY = (
    "本遊戲的核心玩法靈感部分來自 HeyDoctor、Diagnostle、猜盐每日挑战-猜病等遊戲，"
    "檢查影像來自 Wikimedia Commons、美國國家衛生研究院（NIH）ChestX-ray14、FracAtlas、"
    "PTB-XL、HyperKvasir、CMMD 等公開資料集，以及開放取用的醫學期刊，依各自的授權使用。"
    "檢驗參考值參考新北市立土城醫院與林口長庚醫院臨床病理科公開的資料。"
    "完整清單請見「[影像來源與授權](https://caibing-tw.065924423aaa.workers.dev/credits.html)」。"
)

# 正常報告／區域基準對應的標準影像
NORMAL_EXAM_IMAGES: Dict[str, str] = {
    "胸部X光": "cxr_normal",
    "腹部X光": "kub_normal",
    "頭部X光": "skull_normal",
    "骨盆X光": "pelvis_normal",
    "脊椎X光": "spine_normal",
    "頸部X光": "neck_normal",
    "上肢X光": "upper_limb_normal",
    "下肢X光": "lower_limb_normal",
    "心電圖": "ecg_normal",
    "腹部超音波": "us_normal_abdomen",
    "腎臟超音波": "us_kidney_normal",
    "骨盆超音波": "us_pelvis_normal",
    "頭部電腦斷層": "ct_brain_normal",
    "腹部電腦斷層": "ct_abdomen_normal",
    "頭部磁振造影": "mri_brain_normal",
    "眼底鏡": "fundus_normal",
    "乳房攝影": "mg_normal",
}

# 自訂器官／解剖部位名稱對應到標準 8 大影像區域（讓「肝臟電腦斷層」「腎臟超音波」等都能自動配圖）
_CUSTOM_SITE_REGION_MAP: List[Tuple[Tuple[str, ...], str]] = [
    (("肺", "胸", "縱膈", "肋膜", "肋骨", "乳房"), "胸部"),
    (("肝", "膽", "胰", "脾", "腎上腺", "腎", "胃", "腸", "闌尾", "腹"), "腹部"),
    (("腦", "頭", "顱", "鼻竇", "眼眶"), "頭部"),
    (("骨盆", "盆腔", "子宮", "卵巢", "膀胱", "攝護腺", "前列腺"), "骨盆"),
    (("脊椎", "脊柱", "腰椎", "胸椎", "頸椎", "椎間盤"), "脊椎"),
    (("甲狀腺", "頸", "脖子", "喉"), "頸部"),
    (("上肢", "肩", "手臂", "手肘", "手腕", "手掌", "手指"), "上肢"),
    (("下肢", "髖", "大腿", "膝", "小腿", "腳踝", "足", "腳"), "下肢"),
]

# 異常報告／AI 動態病例自動配對規則：(允許檢查名集合, 關鍵字列表, image_key)
_PATHOLOGY_IMAGE_RULES: List[Tuple[Tuple[str, ...], Tuple[str, ...], str]] = [
    # X 光
    (("胸部X光",), ("氣胸", "臟層肋膜線", "pneumothorax"), "cxr_pneumothorax"),
    (("胸部X光",), ("肺氣腫", "copd", "慢性阻塞性肺病", "橫膈低平"), "cxr_copd"),
    (("胸部X光",), ("肺結核", "空洞", "tuberculosis"), "cxr_tb"),
    (("胸部X光",), ("肺炎", "浸潤", "實質化", "pneumonia", "consolidation"), "cxr_pneumonia"),
    (("胸部X光",), ("肺水腫", "心臟衰竭", "kerley", "血管紋理略增加", "肺門血管"), "cxr_kerley_b"),
    (("腹部X光",), ("游離空氣", "游離氣體", "氣腹", "腸穿孔", "pneumoperitoneum"), "kub_pneumoperitoneum"),
    (("頭部X光",), ("鼻竇炎", "副鼻竇", "液氣平面", "sinusitis"), "skull_sinusitis"),
    (("下肢X光",), ("退化性關節炎", "關節間隙狹窄", "骨刺", "osteoarthritis"), "lower_limb_oa"),
    # 心電圖
    (("心電圖",), ("心房顫動", "atrial fibrillation", "afib"), "ecg_afib"),
    (("心電圖",), ("st 段上升", "st段上升", "st elevation", "stemi", "心肌梗塞"), "ecg_inferior_stemi"),
    # 超音波 & 血管超音波
    (("腹部超音波",), ("膽囊炎", "膽囊壁增厚", "膽結石", "cholecystitis"), "us_cholecystitis"),
    (("腹部超音波",), ("闌尾炎", "闌尾", "管狀盲端", "appendicitis"), "us_appendicitis"),
    (("腹部超音波",), ("腎水腫", "輸尿管結石", "腎結石", "hydronephrosis"), "us_hydronephrosis"),
    (("腹部超音波",), ("脂肪肝", "steatosis", "fatty liver"), "us_fatty_liver"),
    (("腹部超音波", "腎臟超音波"), ("慢性腎", "腎實質", "腎絲球", "glomerulonephritis", "ckd"), "us_ckd"),
    (("頸部超音波",), ("橋本", "甲狀腺炎", "甲狀腺低下", "hashimoto"), "us_hashimoto"),
    (("頸部超音波",), ("甲狀腺", "graves", "瀰漫性", "血流增加"), "us_graves"),
    (("胸部超音波", "乳房攝影"), ("乳房腫塊", "乳癌", "breast cancer"), "us_breast_mass"),
    (("下肢靜脈超音波",), ("深層靜脈血栓", "血栓", "無法被探頭壓扁", "dvt"), "us_dvt"),
    # 電腦斷層
    (("胸部電腦斷層",), ("肺栓塞", "充盈缺損", "pulmonary embolism", "ctpa"), "ct_pe"),
    (("胸部電腦斷層",), ("主動脈剝離", "內膜撕裂", "intimal flap", "aortic dissection"), "ct_aortic_dissection"),
    (("胸部電腦斷層",), ("氣胸", "pneumothorax"), "ct_pneumothorax"),
    (("胸部電腦斷層",), ("肺氣腫", "copd", "emphysema"), "ct_chest_emphysema"),
    (("胸部電腦斷層",), ("肺炎", "實質化", "pneumonia"), "ct_pneumonia"),
    (("腹部電腦斷層",), ("闌尾炎", "闌尾", "糞石", "appendicitis"), "ct_appendicitis"),
    (("腹部電腦斷層",), ("膽囊炎", "膽囊壁", "cholecystitis"), "ct_cholecystitis"),
    (("腹部電腦斷層",), ("胰臟炎", "胰臟瀰漫性腫大", "pancreatitis"), "ct_pancreatitis"),
    (("腹部電腦斷層",), ("輸尿管", "腎結石", "腎水腫", "urolithiasis"), "ct_ureter_stone"),
    (("腹部電腦斷層",), ("嗜鉻細胞瘤", "腎上腺", "pheochromocytoma"), "ct_pheochromocytoma"),
    (
        ("腹部電腦斷層",),
        ("肝硬化", "慢性肝", "肝病變", "肝腫瘤", "肝癌", "肝臟體積", "脾臟腫大", "脾腫大", "cirrhosis", "splenomegaly", "hepatomegaly", "hepatocellular"),
        "ct_cirrhosis",
    ),
    # 磁振造影
    (("頭部磁振造影",), ("梗塞", "腦中風", "擴散受限", "dwi", "stroke", "infarction"), "mri_stroke_dwi"),
    (("脊椎磁振造影",), ("椎間盤突出", "herniation"), "mri_spine_herniation"),
    # 內視鏡
    (("胃鏡",), ("十二指腸潰瘍", "胃潰瘍", "潰瘍", "ulcer"), "endo_duodenal_ulcer"),
    (("大腸鏡",), ("大腸癌", "直腸癌", "腫塊", "腫瘤", "carcinoma"), "endo_colon_ca"),
    # 眼底鏡
    (("眼底鏡",), ("糖尿病視網膜", "微動脈瘤", "視網膜出血", "retinopathy"), "fundus_diabetic"),
    # 顯微鏡
    (("關節液分析",), ("痛風", "尿酸鈉結晶", "針狀", "msu"), "micro_gout_crystals"),
    (("血液常規", "鐵代謝"), ("缺鐵性貧血", "小球性低色素", "iron deficiency"), "micro_ida_smear"),
    (("血液常規", "血紅素電泳"), ("地中海貧血", "海洋性貧血", "標靶紅血球", "thalassemia"), "micro_thal_smear"),
]

_ABNORMAL_HINTS = (
    "異常",
    "病變",
    "腫塊",
    "腫瘤",
    "結石",
    "出血",
    "浸潤",
    "積液",
    "血栓",
    "剝離",
    "梗塞",
    "潰瘍",
    "氣胸",
    "增厚",
    "擴大",
    "腫大",
    "增大",
    "不均勻",
    "硬化",
    "狹窄",
    "阻塞",
    "破損",
    "骨折",
    "塌陷",
    "陽性",
    "Positive",
    "↑",
    "↓",
    "＊",
)

_CLAUSE_SPLIT_RE = re.compile(r"[，,；;。]+")

_MANIFEST_CACHE: Optional[Dict[str, Dict[str, Any]]] = None


def load_manifest() -> Dict[str, Dict[str, Any]]:
    global _MANIFEST_CACHE
    if _MANIFEST_CACHE is not None:
        return _MANIFEST_CACHE
    if not os.path.exists(MANIFEST_PATH):
        _MANIFEST_CACHE = {}
        return _MANIFEST_CACHE
    try:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        _MANIFEST_CACHE = data if isinstance(data, dict) else {}
    except Exception:
        _MANIFEST_CACHE = {}
    return _MANIFEST_CACHE


def get_image_asset(key: str) -> Optional[Dict[str, str]]:
    """依內部 key 取得本地影像路徑與授權資訊（不外洩病名檔名）。"""
    manifest = load_manifest()
    entry = manifest.get(key)
    if not entry:
        return None
    fpath = os.path.join(ASSETS_DIR, str(entry.get("file", "")))
    if not os.path.isfile(fpath):
        return None
    return {
        "key": key,
        "path": fpath,
        "file": str(entry.get("file", "")),
        "kind": str(entry.get("kind", "")),
        "title": str(entry.get("title", "")),
        "author": str(entry.get("author", "")),
        "license": str(entry.get("license", "")),
        "source_url": str(entry.get("source_url", "")),
    }


def _looks_normal(report_text: str) -> bool:
    if exams.count_abnormal_lines(report_text) > 0:
        return False
    for line in (report_text or "").splitlines():
        for clause in _CLAUSE_SPLIT_RE.split(line):
            clause = clause.strip()
            if not clause:
                continue
            if any(neg in clause for neg in ("無", "未見", "沒有", "正常", "Negative")):
                continue
            if any(word in clause for word in _ABNORMAL_HINTS):
                return False
    return True


def _expand_exam_candidates(exam_name: str) -> List[str]:
    """展開檢查名稱的別名與標準影像區域名稱（例：「肝臟電腦斷層」-> ['肝臟電腦斷層', '腹部電腦斷層']）。"""
    cands: List[str] = [exam_name]
    for alias in exams.EXAM_ALIASES.get(exam_name, []):
        if alias not in cands:
            cands.append(alias)
    for mod in exams.IMAGING_MODALITIES:
        if exam_name.endswith(mod):
            prefix = exam_name[: -len(mod)].strip()
            for keywords, std_region in _CUSTOM_SITE_REGION_MAP:
                if any(kw in prefix for kw in keywords):
                    std_name = f"{std_region}{mod}"
                    if std_name not in cands:
                        cands.append(std_name)
                    break
            break
    return cands


def resolve_exam_image(
    case: Any,
    exam_name: str,
    report_text: str,
) -> Optional[Dict[str, str]]:
    """為單項檢查報告挑選對應的本地醫學影像（若無適合影像則回傳 None）。"""
    candidate_names = _expand_exam_candidates(exam_name)

    # 1. 病例明確指定的影像（優先）
    exam_images = getattr(case, "exam_images", None) or {}
    for name in candidate_names:
        img_key = exam_images.get(name)
        if img_key:
            asset = get_image_asset(img_key)
            if asset:
                return asset

    # 2. 報告若呈現正常，對照該檢查的標準正常影像
    if _looks_normal(report_text):
        for name in candidate_names:
            normal_key = NORMAL_EXAM_IMAGES.get(name)
            if normal_key:
                asset = get_image_asset(normal_key)
                if asset:
                    return asset

    # 3. 依診斷與報告內容自動配對病理影像（同時支援內建、AI 動態病例與自訂部位影像）
    haystack = f"{getattr(case, 'diagnosis', '')} {exam_name} {report_text}".lower()
    for allowed_exams, keywords, img_key in _PATHOLOGY_IMAGE_RULES:
        if any(n in allowed_exams for n in candidate_names):
            if any(kw.lower() in haystack for kw in keywords):
                asset = get_image_asset(img_key)
                if asset:
                    return asset

    # 4. 若為標準影像類檢查但無專屬罕病病理圖，退回該區域基準影像（確保影像報告有真實片子可看）
    for name in candidate_names:
        fallback_key = NORMAL_EXAM_IMAGES.get(name)
        if fallback_key:
            asset = get_image_asset(fallback_key)
            if asset:
                return asset

    return None


def list_bundled_credits() -> List[Dict[str, str]]:
    """回傳所有已收錄本地影像的授權清單（供來源說明用）。"""
    manifest = load_manifest()
    items: List[Dict[str, str]] = []
    for key, entry in manifest.items():
        fpath = os.path.join(ASSETS_DIR, str(entry.get("file", "")))
        if os.path.isfile(fpath):
            items.append(
                {
                    "key": key,
                    "kind": str(entry.get("kind", "")),
                    "title": str(entry.get("title", "")),
                    "author": str(entry.get("author", "")),
                    "license": str(entry.get("license", "")),
                    "source_url": str(entry.get("source_url", "")),
                }
            )
    return items
