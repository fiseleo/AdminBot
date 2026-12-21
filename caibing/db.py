"""猜病遊戲 SQLite 戰績、排行榜與候診區通關紀錄。"""

from __future__ import annotations

import datetime
import os
import sqlite3
from typing import Dict, List, Optional, Set, Tuple

DATA_DIR = os.environ.get("DATA_DIR", "data")
DB_FILE = os.path.join(DATA_DIR, "caibing.db")


def _connect() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS caibing_stats (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                score INTEGER NOT NULL DEFAULT 0,
                solved INTEGER NOT NULL DEFAULT 0,
                played INTEGER NOT NULL DEFAULT 0,
                assists INTEGER NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                kill_assists INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        # 舊版資料庫平滑遷移：補上 assists / kills / kill_assists 欄位
        existing_cols = {
            row["name"] for row in c.execute("PRAGMA table_info(caibing_stats)").fetchall()
        }
        if "assists" not in existing_cols:
            c.execute("ALTER TABLE caibing_stats ADD COLUMN assists INTEGER NOT NULL DEFAULT 0")
        if "kills" not in existing_cols:
            c.execute("ALTER TABLE caibing_stats ADD COLUMN kills INTEGER NOT NULL DEFAULT 0")
        if "kill_assists" not in existing_cols:
            c.execute("ALTER TABLE caibing_stats ADD COLUMN kill_assists INTEGER NOT NULL DEFAULT 0")
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS caibing_done_cases (
                user_id INTEGER NOT NULL,
                case_no TEXT NOT NULL,
                won INTEGER NOT NULL DEFAULT 0,
                diagnosis TEXT NOT NULL DEFAULT '',
                questions_used INTEGER NOT NULL DEFAULT 0,
                guesses_used INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, case_no)
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_guild_whitelist (
                guild_id INTEGER PRIMARY KEY,
                guild_name TEXT NOT NULL DEFAULT '',
                added_by TEXT NOT NULL DEFAULT '',
                added_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_provider_state (
                provider TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_by TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def record_game_result(
    user_id: int,
    username: str,
    *,
    case_no: str,
    won: bool,
    points: int,
    diagnosis: str,
    questions_used: int,
    guesses_used: int,
    assisted: bool = False,
    killed_patient: bool = False,
    kill_assisted: bool = False,
) -> Tuple[int, int]:
    """記錄玩家這局猜病戰績（含確診、團隊助攻、醫療事故致死與共犯助攻），回傳 (最新排名, 最新總分)。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT OR IGNORE INTO caibing_stats
                (user_id, username, score, solved, played, assists, kills, kill_assists, updated_at)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, ?)
            """,
            (user_id, username, now),
        )
        awarded = points if (won or assisted) else 0
        c.execute(
            """
            UPDATE caibing_stats
            SET username = ?,
                score = score + ?,
                solved = solved + ?,
                played = played + 1,
                assists = assists + ?,
                kills = kills + ?,
                kill_assists = kill_assists + ?,
                updated_at = ?
            WHERE user_id = ?
            """,
            (
                username,
                awarded,
                1 if won else 0,
                1 if assisted else 0,
                1 if killed_patient else 0,
                1 if kill_assisted else 0,
                now,
                user_id,
            ),
        )

        # 固定病歷號記錄候診區通關狀態（本人確診或團隊助攻過關皆記為通關 won=1）
        cleared = won or assisted
        if case_no and not case_no.startswith("AI-"):
            row = c.execute(
                "SELECT won FROM caibing_done_cases WHERE user_id = ? AND case_no = ?",
                (user_id, case_no),
            ).fetchone()
            if row is None or (cleared and not row["won"]):
                c.execute(
                    """
                    INSERT INTO caibing_done_cases
                        (user_id, case_no, won, diagnosis, questions_used, guesses_used, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, case_no) DO UPDATE SET
                        won = excluded.won,
                        diagnosis = excluded.diagnosis,
                        questions_used = excluded.questions_used,
                        guesses_used = excluded.guesses_used,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, case_no, 1 if cleared else 0, diagnosis, questions_used, guesses_used, now),
                )

        conn.commit()

        row = c.execute("SELECT score FROM caibing_stats WHERE user_id = ?", (user_id,)).fetchone()
        total_score = int(row["score"]) if row else 0
        rank_row = c.execute(
            "SELECT COUNT(*) AS cnt FROM caibing_stats WHERE score > ?",
            (total_score,),
        ).fetchone()
        rank = int(rank_row["cnt"]) + 1 if rank_row else 1
        return rank, total_score
    finally:
        conn.close()


def get_leaderboard(limit: int = 10) -> List[Dict[str, object]]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT user_id, username, score, solved, played, assists, kills, kill_assists
            FROM caibing_stats
            ORDER BY score DESC, solved DESC, assists DESC, updated_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _compute_kda_row(row: Dict[str, object], mode: str) -> Dict[str, object]:
    solved = int(row.get("solved") or 0)
    assists = int(row.get("assists") or 0)
    kills = int(row.get("kills") or 0)
    kill_assists = int(row.get("kill_assists") or 0)
    played = int(row.get("played") or 0)
    if mode == "reaper":
        k, d, a = kills, solved, kill_assists
    else:
        k, d, a = solved, kills, assists
    kda = (k + a) / max(1, d)
    perfect = d == 0 and (k + a) > 0
    return {
        "user_id": int(row["user_id"]),
        "username": str(row["username"]),
        "k": k,
        "d": d,
        "a": a,
        "kda": kda,
        "perfect": perfect,
        "played": played,
        "score": int(row.get("score") or 0),
    }


def get_kda_leaderboard(mode: str = "doctor", limit: int = 10) -> List[Dict[str, object]]:
    """取得 KDA 排行榜。
    - mode="doctor"：名醫 KDA（K=確診救活、D=醫死病人、A=會診助攻）
    - mode="reaper"：死神 KDA（K=親手醫死、D=失手救活、A=醫療事故共犯助攻）
    """
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT user_id, username, score, solved, played, assists, kills, kill_assists
            FROM caibing_stats
            WHERE played > 0
            """
        ).fetchall()
    finally:
        conn.close()

    computed = [_compute_kda_row(dict(r), mode) for r in rows]
    if mode == "reaper":
        computed = [c for c in computed if (int(c["k"]) + int(c["a"])) > 0]
    computed.sort(
        key=lambda x: (
            -float(x["kda"]),
            -(1 if x["perfect"] else 0),
            -(int(x["k"]) + int(x["a"])),
            -int(x["k"]),
            int(x["d"]),
            -int(x["played"]),
        )
    )
    for idx, item in enumerate(computed, 1):
        item["rank"] = idx
    return computed[:limit]


def get_user_kda_stats(user_id: int, mode: str = "doctor") -> Optional[Dict[str, object]]:
    all_rows = get_kda_leaderboard(mode=mode, limit=10000)
    for item in all_rows:
        if int(item["user_id"]) == int(user_id):
            return item
    return None


def get_user_stats(user_id: int) -> Optional[Dict[str, object]]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT user_id, username, score, solved, played, assists, kills, kill_assists FROM caibing_stats WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        rank_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM caibing_stats WHERE score > ?",
            (row["score"],),
        ).fetchone()
        data = dict(row)
        data["rank"] = int(rank_row["cnt"]) + 1 if rank_row else 1
        return data
    finally:
        conn.close()


def get_user_done_cases(user_id: int) -> Dict[str, Dict[str, object]]:
    """回傳該玩家在內建候診區的看診紀錄 {case_no: {won, diagnosis, ...}}。"""
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT case_no, won, diagnosis, questions_used, guesses_used
            FROM caibing_done_cases
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()
        return {str(r["case_no"]): dict(r) for r in rows}
    finally:
        conn.close()


def get_solved_case_nos(user_id: int) -> Set[str]:
    done = get_user_done_cases(user_id)
    return {no for no, rec in done.items() if rec.get("won")}


# =====================================================================
# AI 遊戲（猜病／法醫）Discord 伺服器白名單（.env + SQLite 動態管理）
# =====================================================================
def get_env_allowed_guild_ids() -> Set[int]:
    raw = os.environ.get("AI_ALLOWED_GUILD_IDS", "").strip()
    ids: Set[int] = set()
    for part in raw.replace(";", ",").split(","):
        digits = part.strip()
        if digits.isdigit():
            ids.add(int(digits))
    return ids


def add_allowed_guild(guild_id: int, guild_name: str = "", added_by: str = "") -> None:
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO ai_guild_whitelist (guild_id, guild_name, added_by, added_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                guild_name = excluded.guild_name,
                added_by = excluded.added_by,
                added_at = excluded.added_at
            """,
            (int(guild_id), guild_name, added_by, now),
        )
        conn.commit()
    finally:
        conn.close()


def remove_allowed_guild(guild_id: int) -> bool:
    conn = _connect()
    try:
        cur = conn.execute(
            "DELETE FROM ai_guild_whitelist WHERE guild_id = ?",
            (int(guild_id),),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_db_allowed_guilds() -> List[Dict[str, object]]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT guild_id, guild_name, added_by, added_at FROM ai_guild_whitelist ORDER BY added_at ASC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def is_guild_whitelisted(guild_id: Optional[int]) -> bool:
    """回傳該 Discord 伺服器是否已開通 AI 遊戲（猜病／法醫）白名單。"""
    if not guild_id:
        return False
    gid = int(guild_id)
    if gid in get_env_allowed_guild_ids():
        return True
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM ai_guild_whitelist WHERE guild_id = ?",
            (gid,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


# =====================================================================
# 多雲端 AI 供應商動態開關（Gemini / Groq / NVIDIA / Cloudflare / OpenRouter）
# =====================================================================
def set_provider_enabled(provider: str, enabled: bool, updated_by: str = "") -> None:
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO ai_provider_state (provider, enabled, updated_by, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET
                enabled = excluded.enabled,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (provider.strip().lower(), 1 if enabled else 0, updated_by, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_disabled_providers() -> Set[str]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT provider FROM ai_provider_state WHERE enabled = 0"
        ).fetchall()
        return {str(r["provider"]).strip().lower() for r in rows}
    except sqlite3.OperationalError:
        return set()
    finally:
        conn.close()


def is_provider_enabled(provider: str) -> bool:
    return provider.strip().lower() not in get_disabled_providers()
