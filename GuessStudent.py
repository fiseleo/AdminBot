#TODO  把學生猜謎功能實作出來
#TODO　把圖片分割成多個小圖片 ✓
#TODO  Normal 為 分割成 3x3 Hard 為 分割成 4x4  Very Hard 為 分割成 5x5 HardCore 為 6x6 Extreme 為 7x7 insane 為 8x8 Torment 為 9x9 Lunatic 為 10x10 ✓
#TODO  實作圖片隨機打亂功能 ✓
#TODO  實作使用者輸入答案功能 ✓
#TODO  實作選擇難度功能 在discord指令中加入參數選擇難度 ✓
#TODO  實作計時功能 ✓
#TODO  ML判斷擷取圖片的資訊量 ✓
import json
import os
import random
import io
from typing import Dict, List, Optional, Tuple

import numpy as np
import cv2
from PIL import Image

import DownloadStudent

# 修正資料夾名稱以配合 DownloadStudent.py
PotraitsDIR = DownloadStudent.PictureDIR
_alias_cache: Optional[Dict[str, List[str]]] = None


def _load_alias_cache() -> Dict[str, List[str]]:
    """Load and cache TW/JP student names keyed by ID for alias matching."""
    global _alias_cache
    if _alias_cache is not None:
        return _alias_cache

    alias_map: Dict[str, List[str]] = {}

    def read_cached_dataset(path):
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fp:
                return json.load(fp)
        except Exception as exc:
            print(f"讀取快取 {path} 失敗: {exc}")
            return None

    def collect_names(dataset):
        if not dataset:
            return
        students = dataset.values() if isinstance(dataset, dict) else dataset
        for student in students:
            sid = student.get("Id")
            name = student.get("Name")
            if sid is None or not name:
                continue
            key = str(sid)
            names = alias_map.setdefault(key, [])
            if name not in names:
                names.append(name)

    tw_dataset = read_cached_dataset(DownloadStudent.TW_CACHE_PATH)
    if tw_dataset is None:
        try:
            tw_dataset = DownloadStudent.download_student_data()
        except Exception as exc:
            print(f"載入中文學生資料失敗: {exc}")
    collect_names(tw_dataset)

    jp_dataset = read_cached_dataset(DownloadStudent.JP_CACHE_PATH)
    if jp_dataset is None:
        try:
            jp_dataset = DownloadStudent.download_student_data_jp()
        except Exception as exc:
            print(f"載入日文學生資料失敗: {exc}")
    collect_names(jp_dataset)
    
    en_dataset = read_cached_dataset(DownloadStudent.EN_CACHE_PATH)
    if en_dataset is None:
        try:
            en_dataset = DownloadStudent.download_student_data_en()
        except Exception as exc:
            print(f"載入英文學生資料失敗: {exc}")
    collect_names(en_dataset)
    
    kr_dataset = read_cached_dataset(DownloadStudent.KR_CACHE_PATH)
    if kr_dataset is None:
        try:
            kr_dataset = DownloadStudent.download_student_data_kr()
        except Exception as exc:
            print(f"載入韓文學生資料失敗: {exc}")
    collect_names(kr_dataset)

    _alias_cache = alias_map
    return alias_map

def calculate_tile_information_score(tile: Image.Image) -> float:
    """
    使用多種圖像特徵計算圖片的資訊量分數
    分數越高代表資訊量越豐富
    
    特徵包括：
    1. 邊緣強度 (Sobel)
    2. 顏色複雜度 (色彩熵)
    3. 紋理複雜度 (灰階標準差)
    4. 非透明區域比例
    5. 純色檢測（排除純色或接近純色的圖塊）
    """
    # 轉換為 numpy array
    img_array = np.array(tile)
    
    # 如果是 RGBA，分離 alpha 通道
    if img_array.shape[2] == 4:
        alpha = img_array[:, :, 3]
        rgb = img_array[:, :, :3]
    else:
        alpha = np.ones((img_array.shape[0], img_array.shape[1]), dtype=np.uint8) * 255
        rgb = img_array
    
    # 特徵 1: 非透明區域比例
    total_pixels = alpha.size
    non_transparent_pixels = np.sum(alpha > 0)
    transparency_ratio = non_transparent_pixels / total_pixels if total_pixels > 0 else 0
    
    # 如果透明度太低，直接返回低分
    if transparency_ratio < 0.15:
        return 0.0
    
    # 只處理非透明區域
    mask = alpha > 0
    if not np.any(mask):
        return 0.0
    
    # 特徵 5: 純色檢測（提前檢測，排除純色圖塊）
    visible_pixels = rgb[mask]
    if len(visible_pixels) > 0:
        # 計算 RGB 三個通道的標準差
        std_r = np.std(visible_pixels[:, 0])
        std_g = np.std(visible_pixels[:, 1])
        std_b = np.std(visible_pixels[:, 2])
        avg_std = (std_r + std_g + std_b) / 3
        
        # 如果平均標準差太低（< 5），視為純色或接近純色
        if avg_std < 5.0:
            return 0.0  # 直接淘汰純色圖塊
    
    # 特徵 2: 邊緣強度 (Sobel)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # 只計算非透明區域的邊緣
    gray_masked = gray.copy()
    gray_masked[~mask] = 0
    
    sobelx = cv2.Sobel(gray_masked, cv2.CV_64F, 1, 0, ksize=3)
    sobely = cv2.Sobel(gray_masked, cv2.CV_64F, 0, 1, ksize=3)
    edge_magnitude = np.sqrt(sobelx**2 + sobely**2)
    edge_score = np.mean(edge_magnitude[mask]) if np.any(mask) else 0
    
    # 特徵 3: 顏色複雜度 (使用色彩直方圖的熵)
    color_entropy = 0
    for i in range(3):  # RGB 三個通道
        channel = rgb[:, :, i][mask]
        if len(channel) > 0:
            hist, _ = np.histogram(channel, bins=32, range=(0, 256))
            hist = hist / hist.sum()  # 正規化
            hist = hist[hist > 0]  # 移除零值
            channel_entropy = -np.sum(hist * np.log2(hist))
            color_entropy += channel_entropy
    color_entropy /= 3  # 平均三個通道
    
    # 特徵 4: 紋理複雜度 (灰階標準差)
    gray_values = gray[mask]
    texture_score = np.std(gray_values) if len(gray_values) > 0 else 0
    
    # 二次純色檢查：紋理分數太低也視為純色
    if texture_score < 3.0:
        return 0.0  # 紋理變化太小，可能是純色或漸層
    
    # 綜合分數 (各特徵加權)
    # 正規化各項分數到 0-1 範圍
    edge_score_norm = min(edge_score / 50.0, 1.0)  # 邊緣強度通常在 0-50 範圍
    color_entropy_norm = min(color_entropy / 5.0, 1.0)  # 熵值通常在 0-5 範圍
    texture_score_norm = min(texture_score / 50.0, 1.0)  # 標準差通常在 0-50 範圍
    
    # 加權組合 (可以調整權重)
    final_score = (
        transparency_ratio * 0.2 +  # 透明度權重 20%
        edge_score_norm * 0.3 +      # 邊緣權重 30%
        color_entropy_norm * 0.25 +  # 顏色複雜度權重 25%
        texture_score_norm * 0.25    # 紋理複雜度權重 25%
    )
    
    return final_score

def RamdomStudentPortrait():
    """隨機選取一張學生圖片，回傳 (圖片路徑, 學生ID, 名稱列表)。"""
    if not os.path.exists(PotraitsDIR):
        return None, None, []
    
    # 只選取圖片檔
    files = [f for f in os.listdir(PotraitsDIR) if f.endswith('.webp') or f.endswith('.png')]
    if not files:
        return None, None, []
        
    chosen_file = random.choice(files)
    
    # 檔名格式通常是 ID_Name.webp，我們需要提取名字
    # 例如: 10000_Aru.webp -> Aru
    base_name = os.path.splitext(chosen_file)[0]
    parts = base_name.split('_', 1)
    student_id = parts[0]
    stored_name = parts[1] if len(parts) >= 2 else base_name
    stored_name = stored_name.rstrip('_')

    alias_map = _load_alias_cache()
    aliases = list(alias_map.get(student_id, []))

    if stored_name and stored_name not in aliases:
        aliases.append(stored_name)

    if not aliases:
        aliases.append(stored_name or student_id)

    return os.path.join(PotraitsDIR, chosen_file), student_id, aliases

def GetRandomTile(image_path, difficulty):
    """讀取圖片，根據難度分割，隨機回傳其中一塊拼圖 (BytesIO)"""
    difficulty_map = {
        "Normal": 3,
        "Hard": 4,
        "Very Hard": 5,
        "HardCore": 6,
        "Extreme": 7,
        "Insane": 8,
        "Torment": 9,
        "Lunatic": 10
    }
    
    # 每個難度對應的資訊量閾值（分數越低越難）
    difficulty_threshold = {
        "Normal": 0.5,      
        "Hard": 0.45,       
        "Very Hard": 0.4,   
        "HardCore": 0.35,  
        "Extreme": 0.3,     
        "Insane": 0.25,     
        "Torment": 0.2,     
        "Lunatic": 0.15     
    }
    
    if difficulty not in difficulty_map:
        raise ValueError(f"無效的難度。可用難度: {', '.join(difficulty_map.keys())}")
    
    grid_size = difficulty_map[difficulty]
    threshold = difficulty_threshold[difficulty]
    
    img = Image.open(image_path).convert('RGBA')
    img_width, img_height = img.size
    
    # 計算每個 tile 的大小
    tile_width = img_width // grid_size
    tile_height = img_height // grid_size
    
    # 調整原圖大小以完美符合 grid (避免邊緣裁切問題)
    new_width = tile_width * grid_size
    new_height = tile_height * grid_size
    img = img.resize((new_width, new_height))
    
    scored_tiles: List[Tuple[float, Image.Image]] = []
    
    # 分割圖片並計算每塊的資訊量分數
    print(f"正在分割圖片為 {grid_size}x{grid_size} 網格並計算資訊量... (難度: {difficulty}, 閾值: {threshold})")
    for row in range(grid_size):
        for col in range(grid_size):
            left = col * tile_width
            upper = row * tile_height
            right = left + tile_width
            lower = upper + tile_height
            
            tile = img.crop((left, upper, right, lower))
            
            # 使用 ML 特徵計算資訊量分數
            info_score = calculate_tile_information_score(tile)
            scored_tiles.append((info_score, tile))
            
            # Debug: 輸出分數 (可選)
            # print(f"Tile [{row},{col}] 資訊分數: {info_score:.4f}")
    
    # 根據難度閾值過濾出符合條件的圖片
    qualified_tiles = [(score, tile) for score, tile in scored_tiles if score >= threshold]
    
    if qualified_tiles:
        # 從符合閾值的圖片中隨機選擇
        random_tile = random.choice([tile for _, tile in qualified_tiles])
        avg_score = sum(score for score, _ in qualified_tiles) / len(qualified_tiles)
        print(f"從 {len(qualified_tiles)} 個符合閾值的圖塊中選擇 (平均分數: {avg_score:.4f})")
    elif scored_tiles:
        # 如果沒有符合閾值的圖片，選擇分數最接近閾值的（避免太難或太簡單）
        sorted_tiles = sorted(scored_tiles, key=lambda item: abs(item[0] - threshold))
        best_score, random_tile = sorted_tiles[0]
        print(f"無符合閾值圖塊，選擇最接近的圖塊，分數: {best_score:.4f}")
        if best_score == 0:
            random_tile = img.copy()
            print("所有圖塊分數為 0，使用完整圖片")
    else:
        random_tile = img.copy()
        print("無法分割圖片，使用完整圖片")
    
    # 將圖片存入 BytesIO 以便直接傳送給 Discord，不用存檔
    img_byte_arr = io.BytesIO()
    random_tile.save(img_byte_arr, format='PNG')
    img_byte_arr.seek(0)
    
    return img_byte_arr

