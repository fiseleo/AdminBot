"""檢查項目清單、自然語言開單偵測、預設正常報告與 Discord 報告格式化。"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

MAX_EXAMS_PER_ORDER = 3

# 影像檢查採用兩段式選擇（先選儀器模式，再選部位）
IMAGING_CATEGORY = "影像"
IMAGING_MODALITIES: List[str] = ["X光", "超音波", "電腦斷層", "磁振造影"]
IMAGING_REGIONS: List[str] = [
    "胸部",
    "腹部",
    "頭部",
    "骨盆",
    "脊椎",
    "頸部",
    "上肢",
    "下肢",
]
CUSTOM_IMAGING_REGION = "__custom_imaging__"

# 點選後需要跳出 Modal 指定部位的檢查項目
# key -> (標準前綴名稱, Modal 欄位標題, placeholder)
SITE_REQUIRED_EXAMS: Dict[str, Tuple[str, str, str]] = {
    "病理切片（要指定部位）": (
        "病理切片",
        "病理切片部位（必填）",
        "例如：肝臟、右側頸部淋巴結、皮膚病灶、腎臟、肺部…",
    ),
    "內視鏡（指定部位）": (
        "內視鏡",
        "內視鏡部位或種類（必填）",
        "例如：支氣管、膀胱、鼻咽、關節、膽道…",
    ),
}

# 檢查分類選單（對應 Discord 下拉選單，每類最多 25 項）
EXAM_CATEGORIES: Dict[str, List[str]] = {
    "生命徵象": [
        "生命徵象",
        "體溫",
        "血壓",
        "心跳",
        "呼吸次數",
        "血氧",
        "體重",
    ],
    "理學檢查": [
        "理學檢查",
        "視診",
        "聽診",
        "觸診",
        "叩診",
    ],
    "抽血": [
        "血液常規",
        "生化",
        "發炎指數",
        "肝功能",
        "腎功能",
        "電解質",
        "血糖",
        "血脂",
        "凝血與血栓",
        "心肌酵素",
        "胰臟酵素",
        "動脈血氣體",
        "鐵代謝",
        "血紅素電泳",
        "內分泌",
        "甲狀腺功能",
        "醛固酮／腎素",
        "腫瘤標記",
        "自體免疫抗體",
        "免疫球蛋白",
        "病毒抗體",
        "寄生蟲抗體",
        "藥物濃度",
        "血型",
    ],
    "尿液": [
        "尿液常規",
        "驗孕",
        "濫用藥物篩檢",
        "24小時尿液",
    ],
    "其他檢體": [
        "流感快篩",
        "新冠快篩",
        "鏈球菌快篩",
        "快篩",
        "血液培養",
        "尿液培養",
        "痰液培養",
        "細菌培養",
        "糞便常規",
        "腦脊髓液",
        "胸水分析",
        "腹水分析",
        "關節液分析",
        "精液分析",
    ],
    IMAGING_CATEGORY: [
        f"{region}{modality}"
        for modality in IMAGING_MODALITIES
        for region in IMAGING_REGIONS
    ],
    "血管超音波": [
        "頸動脈超音波",
        "下肢靜脈超音波",
        "下肢動脈超音波",
    ],
    "眼科": [
        "視力",
        "眼壓",
        "裂隙燈",
        "眼底鏡",
    ],
    "其他": [
        "心電圖",
        "心臟超音波",
        "乳房攝影",
        "純音聽力檢查",
        "胃鏡",
        "大腸鏡",
        "內視鏡（指定部位）",
        "病理切片（要指定部位）",
    ],
}

# 下拉選單輔助說明（最多 100 字元）
EXAM_DESCRIPTIONS: Dict[str, str] = {
    "生命徵象": "一次量測體溫、血壓、心跳、呼吸次數、血氧",
    "生化": "肝、腎、電解質、血糖、血脂綜合套組",
    "發炎指數": "CRP、ESR",
    "凝血與血栓": "PT、INR、aPTT、D-dimer",
    "內分泌": "甲狀腺、醛固酮／腎素、皮質醇等內分泌套組",
    "甲狀腺功能": "TSH、Free T4",
    "醛固酮／腎素": "Aldosterone、PRA、ARR",
    "24小時尿液": "24 小時尿蛋白、兒茶酚胺、VMA 等定量",
    "快篩": "呼吸道綜合快篩（流感、新冠、鏈球菌）",
    "細菌培養": "依病況採集血／尿／痰等細菌培養",
    "胃鏡": "上消化道內視鏡（EGD）",
    "大腸鏡": "下消化道內視鏡（Colonoscopy）",
    "內視鏡（指定部位）": "支氣管鏡、膀胱鏡、鼻咽鏡等，點選後填寫部位",
    "病理切片（要指定部位）": "組織病理切片，點選後將跳出視窗填寫部位",
}

ALL_EXAMS: List[str] = [exam for items in EXAM_CATEGORIES.values() for exam in items]

# 同義檢查鍵名對照（讓新舊名稱都能對應到內建病例與預設正常值）
EXAM_ALIASES: Dict[str, List[str]] = {
    "凝血與血栓": ["凝血功能"],
    "凝血功能": ["凝血與血栓"],
    "呼吸次數": ["呼吸"],
    "呼吸": ["呼吸次數"],
    "糞便常規": ["糞便"],
    "糞便": ["糞便常規"],
    "關節液分析": ["關節液"],
    "關節液": ["關節液分析"],
    "精液分析": ["精液"],
    "精液": ["精液分析"],
    "胸腹水": ["胸水分析", "腹水分析"],
    "24小時尿液": ["24 小時尿液"],
    "內分泌": ["甲狀腺功能", "醛固酮／腎素"],
}

# 若內建病例未特別列出某項常見常規檢查，代表該項無顯著異常，可直接給出標準正常參考值（免耗 AI）
# 參考值比照台灣醫學中心（林口長庚／新北市立土城醫院臨床病理科）常用區間
DEFAULT_NORMAL_REPORTS: Dict[str, str] = {
    "血液常規": (
        "WBC：6.8 ×10³/μL（4.0–10.0）\n"
        "RBC：4.65 ×10⁶/μL（4.2–5.5）\n"
        "Hb：13.8 g/dL（12.0–16.0）\n"
        "Hct：41.2 %（36.0–48.0）\n"
        "MCV：88.5 fL（80.0–100.0）\n"
        "Platelet：245 ×10³/μL（150–400）\n"
        "Seg (嗜中性球)：58 %（40–74）\n"
        "Lymph (淋巴球)：33 %（19–48）"
    ),
    "生化": (
        "AST (GOT)：22 U/L（< 34）\n"
        "ALT (GPT)：24 U/L（< 36）\n"
        "Total Bilirubin：0.7 mg/dL（0.2–1.2）\n"
        "BUN：13 mg/dL（7–20）\n"
        "Creatinine：0.82 mg/dL（0.6–1.2）\n"
        "Na：139 mEq/L（136–145）\n"
        "K：4.1 mEq/L（3.5–5.1）\n"
        "Glucose (隨機)：96 mg/dL（70–140）\n"
        "Total Cholesterol：178 mg/dL（< 200）\n"
        "Triglyceride：108 mg/dL（< 150）"
    ),
    "發炎指數": (
        "CRP：0.2 mg/dL（< 0.5）\n"
        "ESR：8 mm/hr（< 15）"
    ),
    "肝功能": (
        "AST (GOT)：22 U/L（< 34）\n"
        "ALT (GPT)：24 U/L（< 36）\n"
        "ALP：68 U/L（35–104）\n"
        "γ-GT：20 U/L（< 40）\n"
        "Total Bilirubin：0.7 mg/dL（0.2–1.2）\n"
        "Albumin：4.2 g/dL（3.5–5.2）"
    ),
    "腎功能": (
        "BUN：13 mg/dL（7–20）\n"
        "Creatinine：0.82 mg/dL（0.6–1.2）\n"
        "eGFR：98 mL/min/1.73m²（> 60）"
    ),
    "電解質": (
        "Na：139 mEq/L（136–145）\n"
        "K：4.1 mEq/L（3.5–5.1）\n"
        "Cl：102 mEq/L（98–107）\n"
        "Ca：9.2 mg/dL（8.6–10.2）\n"
        "Mg：2.0 mg/dL（1.7–2.4）"
    ),
    "血糖": (
        "空腹血糖：92 mg/dL（70–99）\n"
        "HbA1c：5.4 %（< 5.7）"
    ),
    "血脂": (
        "Total Cholesterol：178 mg/dL（< 200）\n"
        "Triglyceride：108 mg/dL（< 150）\n"
        "HDL-C：54 mg/dL（> 40）\n"
        "LDL-C：102 mg/dL（< 130）"
    ),
    "心肌酵素": (
        "Troponin I：< 0.01 ng/mL（< 0.04）\n"
        "CK-MB：1.8 ng/mL（< 5.0）"
    ),
    "凝血與血栓": (
        "PT：10.6 sec（9.5–12.0）\n"
        "INR：1.01（0.90–1.15）\n"
        "aPTT：29.4 sec（25.0–36.0）\n"
        "Fibrinogen：285 mg/dL（200–400）\n"
        "D-dimer：0.28 mg/L（< 0.50）"
    ),
    "凝血功能": (
        "PT：10.6 sec（9.5–12.0）\n"
        "INR：1.01（0.90–1.15）\n"
        "aPTT：29.4 sec（25.0–36.0）\n"
        "D-dimer：0.28 mg/L（< 0.50）"
    ),
    "動脈血氣體": (
        "pH：7.40（7.35–7.45）\n"
        "PaCO2：40 mmHg（35–45）\n"
        "PaO2：92 mmHg（80–100）\n"
        "HCO3-：24.2 mEq/L（22–26）\n"
        "Lactate：1.1 mmol/L（0.5–2.0）"
    ),
    "胰臟酵素": (
        "Amylase：54 U/L（28–100）\n"
        "Lipase：31 U/L（13–60）"
    ),
    "內分泌": (
        "TSH：1.85 μIU/mL（0.27–4.20）\n"
        "Free T4：1.24 ng/dL（0.93–1.70）\n"
        "Morning Cortisol (8 AM)：13.2 μg/dL（6.2–19.4）\n"
        "Plasma Aldosterone (PAC)：10.4 ng/dL（4.0–31.0）\n"
        "Plasma Renin Activity (PRA)：1.4 ng/mL/hr（0.2–2.8）\n"
        "ARR (Aldosterone/Renin Ratio)：7.4（< 30）"
    ),
    "甲狀腺功能": (
        "TSH：1.85 μIU/mL（0.27–4.20）\n"
        "Free T4：1.24 ng/dL（0.93–1.70）"
    ),
    "醛固酮／腎素": (
        "Plasma Aldosterone (PAC)：10.4 ng/dL（4.0–31.0）\n"
        "Plasma Renin Activity (PRA)：1.4 ng/mL/hr（0.2–2.8）\n"
        "ARR (Aldosterone/Renin Ratio)：7.4（< 30）"
    ),
    "鐵代謝": (
        "Serum Iron：88 μg/dL（60–170）\n"
        "TIBC：320 μg/dL（250–400）\n"
        "Transferrin Saturation：27.5 %（20–50）\n"
        "Ferritin：72 ng/mL（20–250）"
    ),
    "血紅素電泳": (
        "HbA：97.2 %（95.0–98.0）\n"
        "HbA2：2.5 %（2.0–3.3）\n"
        "HbF：0.3 %（< 1.0）\n"
        "異常血紅素帶（HbS / HbE / HbH）：未檢出（Negative）"
    ),
    "自體免疫抗體": (
        "ANA：Negative (< 1:80)\n"
        "RF：< 10 IU/mL（< 14）\n"
        "Anti-dsDNA：Negative"
    ),
    "免疫球蛋白": (
        "IgG：1,120 mg/dL（700–1,600）\n"
        "IgA：215 mg/dL（70–400）\n"
        "IgM：118 mg/dL（40–230）\n"
        "IgE：42 IU/mL（< 100）"
    ),
    "腫瘤標記": (
        "CEA：1.6 ng/mL（< 5.0）\n"
        "AFP：2.8 ng/mL（< 8.1）\n"
        "CA 19-9：11 U/mL（< 37）\n"
        "CA-125 / PSA：未見顯著升高"
    ),
    "病毒抗體": (
        "HBsAg：Negative\n"
        "Anti-HCV：Negative\n"
        "HIV Ag/Ab Combo：Negative"
    ),
    "寄生蟲抗體": (
        "阿米巴抗體 (IHA)：Negative (< 1:128)\n"
        "弓漿蟲抗體 (Toxoplasma IgM)：Negative\n"
        "常見組織寄生蟲血清抗體篩檢：Negative"
    ),
    "藥物濃度": (
        "常見治療藥物血中濃度監測（Digoxin / Lithium / Phenytoin / Acetaminophen / Salicylate）：\n"
        "均未檢出中毒濃度或位於正常參考範圍內。"
    ),
    "血型": (
        "ABO 血型：O 型\n"
        "Rh (D) 因子：Positive（陽性）\n"
        "不規則抗體篩檢 (Antibody screen)：Negative"
    ),
    "尿液常規": (
        "外觀：Clear Yellow\n"
        "比重 (SG)：1.015（1.005–1.030）\n"
        "pH：6.0（5.0–8.0）\n"
        "尿蛋白 (Protein)：Negative\n"
        "尿糖 (Glucose)：Negative\n"
        "尿酮體 (Ketone)：Negative\n"
        "尿潛血 (OB)：Negative\n"
        "白血球酯酶 (LE)：Negative\n"
        "亞硝酸鹽 (Nitrite)：Negative\n"
        "鏡檢 WBC / RBC：0–2 /HPF（0–5）"
    ),
    "驗孕": "Urine β-hCG：Negative（陰性）",
    "濫用藥物篩檢": "Amphetamine / Opioid / Benzodiazepine / Ketamine / THC：均為 Negative",
    "24小時尿液": (
        "24 小時尿量：1,480 mL（800–2,000）\n"
        "24 小時尿蛋白：68 mg/day（< 150）\n"
        "24 小時尿液游離皮質醇 (UFC)：34 μg/day（< 90）\n"
        "24 小時尿液 VMA / Metanephrines：於正常參考範圍內"
    ),
    "糞便常規": (
        "外觀：成型黃褐色\n"
        "潛血反應 (OB)：Negative\n"
        "白血球 / 寄生蟲卵：未見異常"
    ),
    "流感快篩": "Influenza A：Negative\nInfluenza B：Negative",
    "新冠快篩": "SARS-CoV-2 Antigen：Negative",
    "鏈球菌快篩": "Group A Streptococcus Antigen：Negative",
    "快篩": (
        "Influenza A / B：Negative\n"
        "SARS-CoV-2 Antigen：Negative\n"
        "Group A Streptococcus Antigen：Negative"
    ),
    "血液培養": "嗜氧／厭氧培養目前無菌株生長（No growth）。",
    "尿液培養": "尿液細菌培養無顯著菌落生長（No significant growth）。",
    "痰液培養": "僅見正常上呼吸道菌叢（Normal flora）。",
    "細菌培養": "血／尿／痰細菌培養目前均無顯著致病菌生長（No significant growth）。",
    "腦脊髓液": (
        "外觀：清澈無色（Clear, colorless）\n"
        "初壓 (Opening pressure)：130 mmH2O（80–180）\n"
        "WBC：1 /μL（< 5）\n"
        "Protein：28 mg/dL（15–45）\n"
        "Glucose：62 mg/dL（45–80）\n"
        "革蘭氏染色：未見細菌"
    ),
    "胸水分析": "胸部影像與理學檢查未見明顯肋膜積液，無需／無法抽取胸水。",
    "腹水分析": "腹部檢查未見明顯腹水積聚，無需／無法進行腹水穿刺。",
    "胸腹水": "目前未見明顯胸水或腹水積聚，無顯著積液可抽取。",
    "關節液分析": (
        "外觀：淡黃色清澈，黏稠度正常\n"
        "WBC：120 /μL（< 200）\n"
        "偏光顯微鏡：未見結晶\n"
        "革蘭氏染色：未見細菌"
    ),
    "精液分析": (
        "精液量：3.2 mL（≥ 1.5）\n"
        "pH：7.4（≥ 7.2）\n"
        "精子濃度：56 ×10⁶/mL（≥ 15）\n"
        "總活動力：62 %（≥ 40）\n"
        "正常型態比例：11 %（≥ 4）"
    ),
    "頸動脈超音波": "雙側總頸動脈及內頸動脈管壁平滑，無明顯動脈硬化斑塊或狹窄，血流波形正常。",
    "下肢靜脈超音波": "雙側股靜脈與膕靜脈均可完全壓扁，管腔內未見血栓回音，血流暢通。",
    "下肢動脈超音波": "雙側股、膕及足背動脈呈現正常三相血流波形（triphasic），ABI 1.08（0.9–1.3），無狹窄阻塞。",
    "視力": "矯正視力：右眼 1.0、左眼 1.0，視野對照正常。",
    "眼壓": "眼壓 (IOP)：右眼 15 mmHg（10–21）、左眼 14 mmHg（10–21）。",
    "裂隙燈": "雙眼結膜無充血、角膜清澈、前房深度正常無發炎細胞、水晶體透明。",
    "眼底鏡": "雙眼視神經盤邊界清晰、杯盤比正常（0.3），黃斑部與視網膜血管無出血、滲出物或水腫。",
    "心電圖": "竇性心律（Normal sinus rhythm），心跳約 76 次/分，無明顯 ST-T 異常或傳導阻滯。",
    "心臟超音波": "左心室收縮功能正常（LVEF 64%），各瓣膜結構與血流正常，無心包膜積液或局部室壁運動異常。",
    "乳房攝影": "雙側乳房實質對稱分佈，無可疑微鈣化群聚、腫塊影或結構扭曲（BI-RADS Category 1）。",
    "純音聽力檢查": "雙耳氣導與骨導聽力閾值於 250–8000 Hz 均 ≤ 20 dB HL，聽力正常。",
    "胃鏡": "食道、胃及十二指腸球部黏膜平滑完整，未見潰瘍、糜爛、出血或腫塊。",
    "大腸鏡": "自直腸至盲腸全段大腸黏膜正常，未見息肉、潰瘍、出血點或腫瘤病灶。",
    "肺功能檢查": "FEV1 94% 預測值、FVC 96% 預測值、FEV1/FVC 82%，通氣功能正常。",
    "胸部X光": "雙側肺野清晰，無明顯浸潤、積水或氣胸；心影大小正常，縱膈無增寬。",
    "腹部X光": "腸氣分佈正常，無異常擴張、氣液平面（air-fluid level）或游離空氣，無明顯不透光結石影。",
    "頭部X光": "顱骨輪廓完整無骨折或骨質破壞，蝶鞍形態正常，副鼻竇透光度正常無積液。",
    "骨盆X光": "骨盆環與雙側髖關節結構對稱完整，關節間隙正常，無骨折、脫臼或骨質病灶。",
    "脊椎X光": "脊椎排列整齊、椎體高度與椎間盤間隙正常，無壓迫性骨折或明顯滑脫。",
    "頸部X光": "頸椎生理前凸弧度正常，椎體與椎間盤間隙完整，軟組織無異常腫脹或氣管偏移。",
    "上肢X光": "上肢骨骼皮質連續完整、關節對位正常，未見骨折線、脫臼或異常鈣化。",
    "下肢X光": "下肢骨骼與關節結構對稱完整，關節間隙正常，未見骨折、脫臼或明顯骨質病變。",
    "頭部電腦斷層": "腦實質密度均勻，無顱內出血、急性梗塞、腫塊佔位效應或腦室擴大。",
    "腹部電腦斷層": "肝、膽、胰、脾與雙側腎臟形態及顯影均勻正常，無腫塊、結石、積液或游離空氣。",
    "頭部磁振造影": "腦實質、腦幹與小腦訊號正常，DWI 無擴散受限，無腫瘤或血管異常。",
    "腹部超音波": "肝臟回音均勻無病灶、膽囊壁未增厚無結石、胰脾與雙側腎臟形態正常，無腹水。",
}

# 自然語言開單比對規則（參考 caibing 網站 typedExams.js 邏輯）
_NEGATION_RE = re.compile(
    r"(?:不要|別|不用|免了|免做|免驗|免查|取消|算了|沒做|沒驗|以前|曾經|上次|請問|為什麼|嗎|呢|\?|？|don'?t|no\b)",
    re.IGNORECASE,
)

# 影像部位與模式（覆蓋標準 8 部位與常見解剖同義詞）
_REGION_MAP: List[Tuple[str, str]] = [
    (r"胸部|胸腔|肺部|肺臟|胸|chest|thorax|thoracic|lung", "胸部"),
    (r"腹部|肚子|肝膽|肝臟|腎臟|腹腔|腹|abdomen|abdominal|liver|renal|kidney", "腹部"),
    (r"頭部|腦部|顱內|腦|頭|brain|head|cranial", "頭部"),
    (r"骨盆腔|骨盆|盆腔|子宮|卵巢|膀胱|攝護腺|pelvis|pelvic", "骨盆"),
    (r"脊椎|脊柱|腰椎|頸椎|胸椎|spine|spinal|lumbar|cervical\s*spine", "脊椎"),
    (r"頸部|脖子|甲狀腺|neck|thyroid", "頸部"),
    (r"上肢|手臂|肩膀|肩部|手肘|手腕|手部|手掌|手指|upper\s*limb|arm|shoulder|wrist|hand", "上肢"),
    (r"下肢|腿部|大腿|小腿|髖部|髖關節|膝蓋|膝部|膝關節|腳踝|足部|腳部|lower\s*limb|leg|hip|knee|ankle|foot", "下肢"),
]
_MODALITY_MAP: List[Tuple[str, str]] = [
    (r"x\s*-?\s*光片|x\s*-?\s*光|x\s*-?\s*rays?|xray", "X光"),
    (r"超音波|超聲波|ultrasound|sonography|sono", "超音波"),
    (r"電腦斷層|斷層掃描|斷層|ct(?:\s*scan)?|ctpa|cta", "電腦斷層"),
    (r"磁振造影|核磁共振|磁振|mri", "磁振造影"),
]

# 具體檢查名稱（長的放前面避免短詞搶先匹配）
_EXAM_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"頸動脈超音波|頸動脈都卜勒|頸動脈杜卜勒|頸動脈|carotid\s*(?:duplex|doppler|ultrasound|sono)", re.I), "頸動脈超音波"),
    (re.compile(r"下肢靜脈超音波|下肢靜脈都卜勒|腿部靜脈超音波|下肢靜脈", re.I), "下肢靜脈超音波"),
    (re.compile(r"下肢動脈超音波|下肢動脈都卜勒|腿部動脈超音波|下肢動脈", re.I), "下肢動脈超音波"),
    (re.compile(r"心臟超音波|心超|echocardiogra(?:m|phy)|\btte\b", re.I), "心臟超音波"),
    (re.compile(r"心電圖|\becg\b|\bekg\b", re.I), "心電圖"),
    (re.compile(r"乳房攝影|乳房x光|乳攝|mammogra(?:m|phy)", re.I), "乳房攝影"),
    (re.compile(r"純音聽力檢查|純音聽力|聽力檢查|聽力測驗|audiometry|audiogram", re.I), "純音聽力檢查"),
    (re.compile(r"肺功能檢查|肺功能|spirometry|\bpft\b", re.I), "肺功能檢查"),
    (re.compile(r"胃鏡|上消化道內視鏡|\begd\b|panendoscopy", re.I), "胃鏡"),
    (re.compile(r"大腸鏡|大腸內視鏡|結腸鏡|colonoscopy", re.I), "大腸鏡"),
    (re.compile(r"支氣管鏡|支氣管內視鏡|bronchoscopy", re.I), "內視鏡（支氣管）"),
    (re.compile(r"膀胱鏡|膀胱內視鏡|cystoscopy", re.I), "內視鏡（膀胱）"),
    (re.compile(r"鼻咽鏡|鼻咽內視鏡|nasopharyngoscopy", re.I), "內視鏡（鼻咽）"),
    (re.compile(r"關節鏡|arthroscopy", re.I), "內視鏡（關節）"),
    (re.compile(r"\bcxr\b|胸片|胸部x光片|照胸", re.I), "胸部X光"),
    (re.compile(r"\bkub\b", re.I), "腹部X光"),
    (re.compile(r"生命徵象|生命跡象|vital\s*signs?|vitals|\bvs\b", re.I), "生命徵象"),
    (re.compile(r"體溫|量體溫|temperature|\bbt\b", re.I), "體溫"),
    (re.compile(r"血壓|量血壓|blood\s*pressure|\bbp\b", re.I), "血壓"),
    (re.compile(r"心跳|心率|脈搏|heart\s*rate|\bhr\b", re.I), "心跳"),
    (re.compile(r"呼吸次數|呼吸頻率|呼吸速率|respiratory\s*rate|\brr\b|呼吸", re.I), "呼吸次數"),
    (re.compile(r"血氧濃度|血氧飽和度|血氧|\bspo2\b", re.I), "血氧"),
    (re.compile(r"體重|量體重|body\s*weight|\bbmi\b", re.I), "體重"),
    (re.compile(r"理學檢查|身體檢查|physical\s*exam(?:ination)?|\bpe\b", re.I), "理學檢查"),
    (re.compile(r"聽診|auscultation", re.I), "聽診"),
    (re.compile(r"觸診|palpation", re.I), "觸診"),
    (re.compile(r"視診|inspection", re.I), "視診"),
    (re.compile(r"叩診|percussion", re.I), "叩診"),
    (re.compile(r"24\s*(?:小時|hr|h)\s*尿液?|24-?hour\s*urine", re.I), "24小時尿液"),
    (re.compile(r"血液培養|血培養|blood\s*cultures?", re.I), "血液培養"),
    (re.compile(r"尿液培養|尿培養|urine\s*cultures?", re.I), "尿液培養"),
    (re.compile(r"痰液培養|痰培養|sputum\s*cultures?", re.I), "痰液培養"),
    (re.compile(r"細菌培養|培養|bacterial\s*cultures?", re.I), "細菌培養"),
    (re.compile(r"糞便常規|糞便檢查|大便檢查|驗大便|糞便|stool\s*(?:routine|exam)", re.I), "糞便常規"),
    (re.compile(r"腦脊髓液|腰椎穿刺|脊椎穿刺|\bcsf\b|lumbar\s*puncture", re.I), "腦脊髓液"),
    (re.compile(r"胸腹水", re.I), "胸腹水"),
    (re.compile(r"胸水分析|胸水|胸腔穿刺|pleural\s*fluid", re.I), "胸水分析"),
    (re.compile(r"腹水分析|腹水|腹腔穿刺|ascitic\s*fluid", re.I), "腹水分析"),
    (re.compile(r"關節液分析|關節液|關節穿刺|synovial\s*fluid", re.I), "關節液分析"),
    (re.compile(r"精液分析|精液檢查|精液|semen\s*analysis", re.I), "精液分析"),
    (re.compile(r"流感快篩|流感篩檢|flu\s*(?:test|rapid)", re.I), "流感快篩"),
    (re.compile(r"新冠快篩|新冠篩檢|covid(?:-?19)?\s*(?:test|快篩)", re.I), "新冠快篩"),
    (re.compile(r"鏈球菌快篩|strep\s*(?:test|快篩)", re.I), "鏈球菌快篩"),
    (re.compile(r"快篩|rapid\s*(?:antigen|test)", re.I), "快篩"),
    (re.compile(r"血液常規|全血球計數|血球計數|\bcbc\b", re.I), "血液常規"),
    (re.compile(r"生化|biochem(?:istry)?|\bbcs\b", re.I), "生化"),
    (re.compile(r"發炎指數|\bcrp\b|\besr\b", re.I), "發炎指數"),
    (re.compile(r"肝功能|肝指數|\blft\b|\bgot\b|\bgpt\b|\bast\b|\balt\b", re.I), "肝功能"),
    (re.compile(r"腎功能|腎指數|\brft\b|\bbun\b|creatinine|肌酸酐", re.I), "腎功能"),
    (re.compile(r"電解質|electrolytes?", re.I), "電解質"),
    (re.compile(r"血糖|糖化血色素|飯前血糖|glucose|hba1c", re.I), "血糖"),
    (re.compile(r"血脂|膽固醇|三酸甘油酯|三酸甘油脂|lipid", re.I), "血脂"),
    (re.compile(r"心肌酵素|心肌旋轉蛋白|troponin|\bck-?mb\b", re.I), "心肌酵素"),
    (re.compile(r"凝血與血栓|凝血功能|凝血|血栓指數|coagulation|\binr\b|\baptt\b|d-?dimer", re.I), "凝血與血栓"),
    (re.compile(r"動脈血氣體|動脈血氣|血液氣體|\babg\b", re.I), "動脈血氣體"),
    (re.compile(r"胰臟酵素|澱粉酶|脂肪酶|amylase|lipase", re.I), "胰臟酵素"),
    (re.compile(r"血紅素電泳|血色素電泳|hb\s*電泳|hemoglobin\s*electrophoresis", re.I), "血紅素電泳"),
    (re.compile(r"醛固酮\s*[/／與和]\s*腎素|醛固酮|腎素|aldosterone|renin|\barr\b", re.I), "醛固酮／腎素"),
    (re.compile(r"甲狀腺功能|甲狀腺素|\btft\b|\btsh\b|free\s*t4", re.I), "甲狀腺功能"),
    (re.compile(r"內分泌|荷爾蒙|激素|endocrine|hormone", re.I), "內分泌"),
    (re.compile(r"鐵代謝|鐵蛋白|ferritin|iron\s*study", re.I), "鐵代謝"),
    (re.compile(r"自體免疫抗體|自體免疫|\bana\b|autoimmune", re.I), "自體免疫抗體"),
    (re.compile(r"免疫球蛋白|immunoglobulins?|\bigg\b|\biga\b|\bigm\b|\bige\b", re.I), "免疫球蛋白"),
    (re.compile(r"腫瘤標記|腫瘤指數|tumor\s*markers?", re.I), "腫瘤標記"),
    (re.compile(r"病毒抗體|肝炎標記|viral\s*serology", re.I), "病毒抗體"),
    (re.compile(r"寄生蟲抗體|寄生蟲篩檢|parasit(?:e|ic)\s*(?:serology|antibody)", re.I), "寄生蟲抗體"),
    (re.compile(r"藥物濃度|血中藥物濃度|drug\s*level|\btdm\b", re.I), "藥物濃度"),
    (re.compile(r"血型|blood\s*type|\babo\b", re.I), "血型"),
    (re.compile(r"尿液常規|尿液檢查|驗尿|尿檢|urinalysis", re.I), "尿液常規"),
    (re.compile(r"驗孕|懷孕測試|妊娠試驗|\bhcg\b", re.I), "驗孕"),
    (re.compile(r"濫用藥物篩檢|藥物篩檢|毒品篩檢|drug\s*screen", re.I), "濫用藥物篩檢"),
    (re.compile(r"視力檢查|視力|visual\s*acuity", re.I), "視力"),
    (re.compile(r"眼壓檢查|眼壓|\biop\b", re.I), "眼壓"),
    (re.compile(r"裂隙燈檢查|裂隙燈|slit[\s-]*lamp", re.I), "裂隙燈"),
    (re.compile(r"眼底鏡|眼底檢查|眼底攝影|fundoscopy|fundus", re.I), "眼底鏡"),
]

# 帶部位的病理切片與內視鏡語句比對
_BIOPSY_SITE_BEFORE_RE = re.compile(
    r"(?P<site>[\u4e00-\u9fffA-Za-z0-9]{1,12}?)\s*(?:的)?\s*(?:病理切片|組織切片|穿刺切片|切片檢查|切片|biopsy)",
    re.I,
)
_BIOPSY_SITE_AFTER_RE = re.compile(
    r"(?:病理切片|組織切片|切片檢查|biopsy)\s*(?:[（(：:\s]+|of\s+)(?P<site>[\u4e00-\u9fffA-Za-z0-9]{1,12})[）)]?",
    re.I,
)
_ENDO_SITE_RE = re.compile(
    r"(?:(?P<site1>[\u4e00-\u9fffA-Za-z0-9]{1,10}?)\s*(?:的)?\s*內視鏡|內視鏡\s*[（(：:\s]+(?P<site2>[\u4e00-\u9fffA-Za-z0-9]{1,10})[）)]?)",
    re.I,
)

# 開單修飾語（去掉這些詞和標點後如果幾乎不剩其他內容，就判定為純開檢查指令）
_FILLER_RE = re.compile(
    r"(?:請|幫我|幫他|幫她|幫病人|麻煩|去|做|驗|開|開個|開一下|照|照個|量|量一下|測|抽|檢查|一下|看看|吧|喔|哦|啊|的|和|跟|與|及|還有|順便|再|也|先|個|項|份|order|do|check|please|and)",
    re.IGNORECASE,
)
_PUNCT_SPACE_RE = re.compile(r"[\s,，、。.;；/／+＋&＆~～!！:：()（）]+")


def _build_imaging_regex() -> List[re.Pattern[str]]:
    r_src = "|".join(p for p, _ in _REGION_MAP)
    m_src = "|".join(p for p, _ in _MODALITY_MAP)
    return [
        re.compile(rf"(?P<r>{r_src})\s*(?:的)?\s*(?P<m>{m_src})", re.I),
        re.compile(rf"(?P<m>{m_src})\s*(?:of\s*(?:the\s*)?)?(?P<r>{r_src})", re.I),
    ]


_IMAGING_RES = _build_imaging_regex()


def _resolve_map(pairs: List[Tuple[str, str]], token: str) -> Optional[str]:
    for pat, label in pairs:
        if re.fullmatch(pat, token, flags=re.I):
            return label
    return None


def _clean_site_token(raw_site: str) -> str:
    site = _FILLER_RE.sub("", raw_site or "").strip()
    site = _PUNCT_SPACE_RE.sub("", site)
    return site


def detect_typed_exams(text: str) -> List[str]:
    """若玩家的發言純粹是在開檢查（無否定、無問症狀），回傳標準檢查名稱列表（最多 3 項）。
    若夾雜問診問題或無法明確識別，回傳空列表，交給 AI 問診處理。
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 80:
        return []
    if _NEGATION_RE.search(raw):
        return []

    found: List[str] = []
    remaining = raw

    def add_exam(name: str) -> None:
        if name not in found:
            found.append(name)

    # 1. 先抓帶部位的病理切片（例：「肝臟病理切片」、「病理切片（淋巴結）」）
    for pat in (_BIOPSY_SITE_AFTER_RE, _BIOPSY_SITE_BEFORE_RE):
        def _replace_biopsy(match: re.Match[str]) -> str:
            site = _clean_site_token(match.group("site"))
            if site and site not in ("病理", "組織", "穿刺", "切片", "檢體"):
                add_exam(f"病理切片（{site}）")
                return " "
            return match.group(0)

        remaining = pat.sub(_replace_biopsy, remaining)

    # 2. 抓「部位 + 影像模式」
    for regex in _IMAGING_RES:
        def _replace_img(match: re.Match[str]) -> str:
            r_label = _resolve_map(_REGION_MAP, match.group("r"))
            m_label = _resolve_map(_MODALITY_MAP, match.group("m"))
            if r_label and m_label:
                add_exam(f"{r_label}{m_label}")
                return " "
            return match.group(0)

        remaining = regex.sub(_replace_img, remaining)

    # 3. 抓具體檢查名稱
    for pat, name in _EXAM_PATTERNS:
        if pat.search(remaining):
            add_exam(name)
            remaining = pat.sub(" ", remaining)

    # 4. 抓自訂部位的內視鏡（例：「鼻咽內視鏡」、「內視鏡（食道）」）
    def _replace_endo(match: re.Match[str]) -> str:
        raw_site = match.group("site1") or match.group("site2") or ""
        site = _clean_site_token(raw_site)
        if site:
            if site in ("胃", "上消化道"):
                add_exam("胃鏡")
            elif site in ("大腸", "結腸", "下消化道"):
                add_exam("大腸鏡")
            else:
                add_exam(f"內視鏡（{site}）")
            return " "
        return match.group(0)

    remaining = _ENDO_SITE_RE.sub(_replace_endo, remaining)

    if not found:
        return []

    # 檢查剩餘文字：如果除了開單連接詞和標點外還剩太多字，代表玩家同時在問病人問題
    leftover = _FILLER_RE.sub("", remaining)
    leftover = _PUNCT_SPACE_RE.sub("", leftover)
    if len(leftover) > 2:
        return []

    return found[:MAX_EXAMS_PER_ORDER]


def detect_missing_site_prompt(text: str) -> Optional[str]:
    """若玩家只輸入了需要指定部位的檢查名稱（如「病理切片」、「電腦斷層」、「內視鏡」），
    回傳友善提醒訊息（不消耗問診次數）。"""
    raw = (text or "").strip()
    if not raw or len(raw) > 30 or _NEGATION_RE.search(raw):
        return None

    stripped = _PUNCT_SPACE_RE.sub("", _FILLER_RE.sub("", raw))
    if not stripped:
        return None

    if re.fullmatch(r"(?:病理切片|組織切片|切片|biopsy)", stripped, re.I):
        return (
            "⚠️ 開立「**病理切片**」需要指定部位喔！\n"
            "請直接輸入部位與切片（例如：`肝臟病理切片`、`頸部淋巴結切片`、`皮膚病理切片`），"
            "或點下方「🩺 開檢查」→「**其他**」→「**病理切片（要指定部位）**」。"
        )

    for pat, label in _MODALITY_MAP:
        if re.fullmatch(pat, stripped, re.I):
            regions = "、".join(IMAGING_REGIONS)
            return (
                f"⚠️ 請指定「**{label}**」要照的部位（{regions}）！\n"
                f"可直接輸入例如：`胸部{label}`、`腹部{label}`，或點下方「🩺 開檢查」→「**影像**」挑選部位。"
            )

    if re.fullmatch(r"(?:內視鏡|endoscopy)", stripped, re.I):
        return (
            "⚠️ 請指定「**內視鏡**」種類或部位（例如：`胃鏡`、`大腸鏡`、`支氣管鏡`、`膀胱鏡`），"
            "或點下方「🩺 開檢查」→「**其他**」挑選！"
        )

    return None


_NORMAL_LINE_RE = re.compile(
    r"(?:無明顯|未見明顯|未見|沒有|無)[^，。；;\n]*?(?:異常|陽性)"
)


def count_abnormal_lines(report_text: str) -> int:
    count = 0
    for line in (report_text or "").splitlines():
        if any(mark in line for mark in ("↑", "↓", "＊", "異常", "陽性", "Positive")):
            # 排除明確否定（如「無明顯 ST-T 異常」、「未見異常」、「Negative」與血型 Rh Positive）
            if (
                _NORMAL_LINE_RE.search(line)
                or "Negative" in line
                or "Rh (D) 因子" in line
            ):
                continue
            count += 1
    return count


def format_exam_block(exam_name: str, content: str) -> str:
    """將單份檢查報告整理為適合 Discord Embed 閱讀的區塊。"""
    cleaned_lines = [ln.strip() for ln in (content or "").splitlines() if ln.strip()]
    body = "\n".join(cleaned_lines) if cleaned_lines else "無明顯異常。"
    return f"**【{exam_name}】**\n```\n{body}\n```"
