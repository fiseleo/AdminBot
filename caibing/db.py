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
                updated_at TEXT NOT NULL
            )
            """
        )
        # 舊版資料庫平滑遷移：補上 assists / kills 欄位
        existing_cols = {
            row["name"] for row in c.execute("PRAGMA table_info(caibing_stats)").fetchall()
        }
        if "assists" not in existing_cols:
            c.execute("ALTER TABLE caibing_stats ADD COLUMN assists INTEGER NOT NULL DEFAULT 0")
        if "kills" not in existing_cols:
            c.execute("ALTER TABLE caibing_stats ADD COLUMN kills INTEGER NOT NULL DEFAULT 0")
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
) -> Tuple[int, int]:
    """記錄玩家這局猜病戰績（含確診、團隊助攻、醫療事故致死），回傳 (最新排名, 最新總分)。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT OR IGNORE INTO caibing_stats
                (user_id, username, score, solved, played, assists, kills, updated_at)
            VALUES (?, ?, 0, 0, 0, 0, 0, ?)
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
                updated_at = ?
            WHERE user_id = ?
            """,
            (
                username,
                awarded,
                1 if won else 0,
                1 if assisted else 0,
                1 if killed_patient else 0,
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
            SELECT user_id, username, score, solved, played, assists, kills
            FROM caibing_stats
            ORDER BY score DESC, solved DESC, assists DESC, updated_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_user_stats(user_id: int) -> Optional[Dict[str, object]]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT user_id, username, score, solved, played, assists, kills FROM caibing_stats WHERE user_id = ?",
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
