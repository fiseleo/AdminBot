import requests
import json
import os
import re
import concurrent.futures
# https://schaledb.com/images/student/portrait/XXXXX.webp
dataURLEN = "https://schaledb.com/data/en/students.json"
dataURLKR = "https://schaledb.com/data/kr/students.json"
dataURLJP = "https://schaledb.com/data/jp/students.json"
dataURLTW = "https://schaledb.com/data/tw/students.json"
DATA_DIR = os.environ.get("DATA_DIR", ".")
PictureDIR = os.path.join(DATA_DIR, "StudentPortraits")
TW_CACHE_PATH = os.path.join(DATA_DIR, "students_tw_cache.json")
JP_CACHE_PATH = os.path.join(DATA_DIR, "students_jp_cache.json")
EN_CACHE_PATH = os.path.join(DATA_DIR, "students_en_cache.json")
KR_CACHE_PATH = os.path.join(DATA_DIR, "students_kr_cache.json")
if not os.path.exists(PictureDIR):
    os.makedirs(PictureDIR)

def download_student_data_jp():
    response = requests.get(dataURLJP)
    if response.status_code == 200:
        return response.json()
    else:
        print("Failed to retrieve data")
        return None
def download_student_data():
    response = requests.get(dataURLTW)
    if response.status_code == 200:
        return response.json()
    else:
        print("Failed to retrieve data")
        return None

def download_student_data_en():
    response = requests.get(dataURLEN)
    if response.status_code == 200:
        return response.json()
    else:
        print("Failed to retrieve EN data")
        return None

def download_student_data_kr():
    response = requests.get(dataURLKR)
    if response.status_code == 200:
        return response.json()
    else:
        print("Failed to retrieve KR data")
        return None
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')


def sanitize_filename(name):
    """Remove characters that Windows does not allow in filenames."""
    if not name:
        return "Unknown"
    sanitized = INVALID_FILENAME_CHARS.sub("_", str(name))
    sanitized = sanitized.strip()
    return sanitized or "Unknown"


def download_single_student(student, jp_name_map=None):
    student_id = student.get("Id")
    name = student.get("Name")
    jp_name = None
    if jp_name_map is not None and student_id is not None:
        jp_name = jp_name_map.get(str(student_id))
    display_name = jp_name or name
    
    if not student_id:
        return None

    portrait_url = f"https://schaledb.com/images/student/portrait/{student_id}.webp"
    
    try:
        # 設定 timeout 避免卡住
        img_response = requests.get(portrait_url, timeout=10)
        if img_response.status_code == 200:
            safe_name = sanitize_filename(display_name)
            with open(os.path.join(PictureDIR, f"{student_id}_{safe_name}_.webp"), "wb") as img_file:
                img_file.write(img_response.content)
            print(f"Downloaded portrait for {name} (ID: {student_id})")
            return str(student_id)
        else:
            print(f"Failed to download portrait for {name} (ID: {student_id})")
    except Exception as e:
        print(f"Error downloading {name}: {e}")
    return str(student_id)

def ProcessStudentData(data):
    if not data:
        return

    # 預先下載所有語言資料，用於設定檔名
    jp_data = download_student_data_jp()
    en_data = download_student_data_en()
    kr_data = download_student_data_kr()
    
    jp_name_map = {}
    if jp_data:
        students = jp_data.values() if isinstance(jp_data, dict) else jp_data
        for student in students:
            sid = student.get("Id")
            if sid is not None:
                jp_name_map[str(sid)] = student.get("Name")

    # 將所有語言資料快取到本地
    try:
        with open(TW_CACHE_PATH, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False)
    except Exception as exc:
        print(f"快取台版學生資料失敗: {exc}")

    if jp_data:
        try:
            with open(JP_CACHE_PATH, "w", encoding="utf-8") as fp:
                json.dump(jp_data, fp, ensure_ascii=False)
        except Exception as exc:
            print(f"快取日版學生資料失敗: {exc}")
    
    if en_data:
        try:
            with open(EN_CACHE_PATH, "w", encoding="utf-8") as fp:
                json.dump(en_data, fp, ensure_ascii=False)
        except Exception as exc:
            print(f"快取英文學生資料失敗: {exc}")
    
    if kr_data:
        try:
            with open(KR_CACHE_PATH, "w", encoding="utf-8") as fp:
                json.dump(kr_data, fp, ensure_ascii=False)
        except Exception as exc:
            print(f"快取韓文學生資料失敗: {exc}")

    id_list = []
    
    print("開始多線程下載...")
    # 使用 ThreadPoolExecutor 開啟 20 個線程
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        students = data.values() if isinstance(data, dict) else data
        futures = [executor.submit(download_single_student, student, jp_name_map) for student in students]
        
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            if result:
                id_list.append(result)
    
    # 排序 ID
    id_list.sort(key=lambda x: int(x) if x.isdigit() else x)
    
if __name__ == "__main__":

    json_data = download_student_data()
    ProcessStudentData(json_data)