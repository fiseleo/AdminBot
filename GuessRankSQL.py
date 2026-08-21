import sqlite3
import os

DATA_DIR = os.environ.get("DATA_DIR", ".")
DB_FILE = os.path.join(DATA_DIR, "guess_rank.db")

def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS scores
                 (user_id INTEGER PRIMARY KEY, username TEXT, score INTEGER DEFAULT 0)''')
    conn.commit()
    conn.close()

def add_score(user_id, username, points=1):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    # 嘗試插入新用戶，如果已存在則忽略
    c.execute("INSERT OR IGNORE INTO scores (user_id, username, score) VALUES (?, ?, 0)", (user_id, username))
    # 更新分數與使用者名稱 (以防改名)
    c.execute("UPDATE scores SET score = score + ?, username = ? WHERE user_id = ?", (points, username, user_id))
    conn.commit()
    conn.close()

def get_leaderboard(limit=10):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT username, score FROM scores ORDER BY score DESC LIMIT ?", (limit,))
    rows = c.fetchall()
    conn.close()
    return rows

def get_user_rank(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    # 取得分數
    c.execute("SELECT score FROM scores WHERE user_id = ?", (user_id,))
    result = c.fetchone()
    if not result:
        conn.close()
        return None, None
    
    score = result[0]
    
    # 計算排名 (分數大於該用戶的人數 + 1)
    c.execute("SELECT COUNT(*) FROM scores WHERE score > ?", (score,))
    rank = c.fetchone()[0] + 1
    
    conn.close()
    return rank, score

def get_user_score(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT score FROM scores WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    if not row:
        return 0
    return row[0]