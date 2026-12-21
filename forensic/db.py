"""法醫驗屍／法醫海龜湯 SQLite 戰績、通關紀錄與跨科醫療事故遺體移送佇列。"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple

DATA_DIR = os.environ.get("DATA_DIR", "data")
DB_FILE = os.path.join(DATA_DIR, "forensic.db")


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
            CREATE TABLE IF NOT EXISTS forensic_stats (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                score INTEGER NOT NULL DEFAULT 0,
                solved INTEGER NOT NULL DEFAULT 0,
                played INTEGER NOT NULL DEFAULT 0,
                assists INTEGER NOT NULL DEFAULT 0,
                soup_solved INTEGER NOT NULL DEFAULT 0,
                malpractice_solved INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS forensic_done_cases (
                user_id INTEGER NOT NULL,
                case_no TEXT NOT NULL,
                won INTEGER NOT NULL DEFAULT 0,
                cause_of_death TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, case_no)
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS morgue_queue (
                morgue_id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL DEFAULT 0,
                channel_id INTEGER NOT NULL DEFAULT 0,
                patient_name TEXT NOT NULL,
                sex TEXT NOT NULL,
                age INTEGER NOT NULL,
                original_diagnosis TEXT NOT NULL,
                case_card TEXT NOT NULL,
                vitals_json TEXT NOT NULL DEFAULT '{}',
                exams_json TEXT NOT NULL DEFAULT '{}',
                interventions_json TEXT NOT NULL DEFAULT '[]',
                death_reason TEXT NOT NULL,
                death_report TEXT NOT NULL,
                doctor_name TEXT NOT NULL,
                doctor_id INTEGER NOT NULL DEFAULT 0,
                witnesses_json TEXT NOT NULL DEFAULT '[]',
                autopsied INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def enqueue_malpractice_corpse(
    *,
    guild_id: int,
    channel_id: int,
    patient_name: str,
    sex: str,
    age: int,
    original_diagnosis: str,
    case_card: str,
    vitals: Dict[str, str],
    exams: Dict[str, str],
    interventions: List[Dict[str, str]],
    death_reason: str,
    death_report: str,
    doctor_name: str,
    doctor_id: int,
    witnesses: List[str],
) -> int:
    """將猜病門診醫死的病患寫入法醫室太平間移送佇列，回傳 morgue_id。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO morgue_queue (
                guild_id, channel_id, patient_name, sex, age,
                original_diagnosis, case_card, vitals_json, exams_json,
                interventions_json, death_reason, death_report,
                doctor_name, doctor_id, witnesses_json, autopsied, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                guild_id,
                channel_id,
                patient_name,
                sex,
                int(age),
                original_diagnosis,
                case_card,
                json.dumps(vitals, ensure_ascii=False),
                json.dumps(exams, ensure_ascii=False),
                json.dumps(interventions, ensure_ascii=False),
                death_reason,
                death_report,
                doctor_name,
                doctor_id,
                json.dumps(witnesses, ensure_ascii=False),
                now,
            ),
        )
        conn.commit()
        return int(c.lastrowid)
    finally:
        conn.close()


def _row_to_morgue_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["vitals"] = json.loads(d.pop("vitals_json", "{}") or "{}")
    d["exams"] = json.loads(d.pop("exams_json", "{}") or "{}")
    d["interventions"] = json.loads(d.pop("interventions_json", "[]") or "[]")
    d["witnesses"] = json.loads(d.pop("witnesses_json", "[]") or "[]")
    return d


def get_morgue_corpse(morgue_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM morgue_queue WHERE morgue_id = ?",
            (morgue_id,),
        ).fetchone()
        return _row_to_morgue_dict(row) if row else None
    finally:
        conn.close()


def get_latest_morgue_corpse(
    guild_id: Optional[int] = None, *, unautopsied_first: bool = True
) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        order = "autopsied ASC, morgue_id DESC" if unautopsied_first else "morgue_id DESC"
        if guild_id:
            row = conn.execute(
                f"SELECT * FROM morgue_queue WHERE guild_id = ? ORDER BY {order} LIMIT 1",
                (guild_id,),
            ).fetchone()
            if row:
                return _row_to_morgue_dict(row)
        row = conn.execute(
            f"SELECT * FROM morgue_queue ORDER BY {order} LIMIT 1"
        ).fetchone()
        return _row_to_morgue_dict(row) if row else None
    finally:
        conn.close()


def list_morgue_corpses(guild_id: Optional[int] = None, limit: int = 8) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        if guild_id:
            rows = conn.execute(
                "SELECT * FROM morgue_queue WHERE guild_id = ? ORDER BY morgue_id DESC LIMIT ?",
                (guild_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM morgue_queue ORDER BY morgue_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_morgue_dict(r) for r in rows]
    finally:
        conn.close()


def mark_morgue_autopsied(morgue_id: int) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE morgue_queue SET autopsied = 1 WHERE morgue_id = ?",
            (morgue_id,),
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
    cause_of_death: str,
    assisted: bool = False,
    is_soup: bool = False,
    is_malpractice: bool = False,
) -> Tuple[int, int]:
    """記錄法醫破案戰績，回傳 (最新排名, 最新總分)。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT OR IGNORE INTO forensic_stats
                (user_id, username, score, solved, played, assists, soup_solved, malpractice_solved, updated_at)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, ?)
            """,
            (user_id, username, now),
        )
        awarded = points if (won or assisted) else 0
        c.execute(
            """
            UPDATE forensic_stats
            SET username = ?,
                score = score + ?,
                solved = solved + ?,
                played = played + 1,
                assists = assists + ?,
                soup_solved = soup_solved + ?,
                malpractice_solved = malpractice_solved + ?,
                updated_at = ?
            WHERE user_id = ?
            """,
            (
                username,
                awarded,
                1 if won else 0,
                1 if assisted else 0,
                1 if (won and is_soup) else 0,
                1 if ((won or assisted) and is_malpractice) else 0,
                now,
                user_id,
            ),
        )

        cleared = won or assisted
        if case_no and case_no.startswith("F") and not case_no.startswith("FA-"):
            row = c.execute(
                "SELECT won FROM forensic_done_cases WHERE user_id = ? AND case_no = ?",
                (user_id, case_no),
            ).fetchone()
            if row is None or (cleared and not row["won"]):
                c.execute(
                    """
                    INSERT INTO forensic_done_cases (user_id, case_no, won, cause_of_death, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, case_no) DO UPDATE SET
                        won = excluded.won,
                        cause_of_death = excluded.cause_of_death,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, case_no, 1 if cleared else 0, cause_of_death, now),
                )

        conn.commit()

        row = c.execute("SELECT score FROM forensic_stats WHERE user_id = ?", (user_id,)).fetchone()
        total_score = int(row["score"]) if row else 0
        rank_row = c.execute(
            "SELECT COUNT(*) AS cnt FROM forensic_stats WHERE score > ?",
            (total_score,),
        ).fetchone()
        rank = int(rank_row["cnt"]) + 1 if rank_row else 1
        return rank, total_score
    finally:
        conn.close()


def get_leaderboard(limit: int = 10) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT user_id, username, score, solved, played, assists, soup_solved, malpractice_solved
            FROM forensic_stats
            ORDER BY score DESC, solved DESC, assists DESC, updated_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_user_stats(user_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT user_id, username, score, solved, played, assists, soup_solved, malpractice_solved
            FROM forensic_stats
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        rank_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM forensic_stats WHERE score > ?",
            (row["score"],),
        ).fetchone()
        data = dict(row)
        data["rank"] = int(rank_row["cnt"]) + 1 if rank_row else 1
        return data
    finally:
        conn.close()


def get_solved_case_nos(user_id: int) -> Set[str]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT case_no FROM forensic_done_cases WHERE user_id = ? AND won = 1",
            (user_id,),
        ).fetchall()
        return {str(r["case_no"]) for r in rows}
    finally:
        conn.close()


def get_user_done_cases(user_id: int) -> Dict[str, Dict[str, Any]]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT case_no, won, cause_of_death FROM forensic_done_cases WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        return {str(r["case_no"]): dict(r) for r in rows}
    finally:
        conn.close()
