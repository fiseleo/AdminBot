"""醫療糾紛模擬器 SQLite 資料庫：移送案件、起訴書、判決書與法庭戰績。"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

DATA_DIR = os.environ.get("DATA_DIR", "data")
DB_FILE = os.path.join(DATA_DIR, "court.db")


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
            CREATE TABLE IF NOT EXISTS malpractice_cases (
                case_id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL DEFAULT 0,
                channel_id INTEGER NOT NULL DEFAULT 0,
                morgue_id INTEGER NOT NULL DEFAULT 0,
                hospital_case_no TEXT NOT NULL DEFAULT '',
                clinic_mode TEXT NOT NULL DEFAULT 'normal',
                patient_name TEXT NOT NULL,
                sex TEXT NOT NULL DEFAULT '男',
                age INTEGER NOT NULL DEFAULT 35,
                department TEXT NOT NULL DEFAULT '',
                original_diagnosis TEXT NOT NULL,
                case_card TEXT NOT NULL,
                vitals_json TEXT NOT NULL DEFAULT '{}',
                ordered_exams_json TEXT NOT NULL DEFAULT '[]',
                exam_reports_json TEXT NOT NULL DEFAULT '{}',
                interventions_json TEXT NOT NULL DEFAULT '[]',
                wrong_guesses_json TEXT NOT NULL DEFAULT '[]',
                history_json TEXT NOT NULL DEFAULT '[]',
                participants_json TEXT NOT NULL DEFAULT '[]',
                death_reason TEXT NOT NULL,
                death_report TEXT NOT NULL,
                doctor_id INTEGER NOT NULL DEFAULT 0,
                doctor_name TEXT NOT NULL,
                co_defendants_json TEXT NOT NULL DEFAULT '[]',
                prosecutor_status TEXT NOT NULL DEFAULT 'pending',
                indictment_json TEXT NOT NULL DEFAULT '{}',
                trial_status TEXT NOT NULL DEFAULT 'waiting',
                verdict_type TEXT NOT NULL DEFAULT '',
                verdict_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS court_stats (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                trials_as_defendant INTEGER NOT NULL DEFAULT 0,
                acquittals INTEGER NOT NULL DEFAULT 0,
                fines_count INTEGER NOT NULL DEFAULT 0,
                total_fine_points INTEGER NOT NULL DEFAULT 0,
                revocations INTEGER NOT NULL DEFAULT 0,
                imprisonments INTEGER NOT NULL DEFAULT 0,
                lawyer_appearances INTEGER NOT NULL DEFAULT 0,
                lawyer_wins INTEGER NOT NULL DEFAULT 0,
                prosecutor_appearances INTEGER NOT NULL DEFAULT 0,
                prosecutor_wins INTEGER NOT NULL DEFAULT 0,
                witness_appearances INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        # 平滑遷移既有 court_stats 與 malpractice_cases 資料表
        case_cols = {
            row["name"] for row in c.execute("PRAGMA table_info(malpractice_cases)").fetchall()
        }
        if "co_defendants_json" not in case_cols:
            c.execute("ALTER TABLE malpractice_cases ADD COLUMN co_defendants_json TEXT NOT NULL DEFAULT '[]'")
        existing_cols = {
            row["name"] for row in c.execute("PRAGMA table_info(court_stats)").fetchall()
        }
        if "prosecutor_appearances" not in existing_cols:
            c.execute("ALTER TABLE court_stats ADD COLUMN prosecutor_appearances INTEGER NOT NULL DEFAULT 0")
        if "prosecutor_wins" not in existing_cols:
            c.execute("ALTER TABLE court_stats ADD COLUMN prosecutor_wins INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    finally:
        conn.close()


def _hydrate_case(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    json_fields = [
        ("vitals_json", "vitals", {}),
        ("ordered_exams_json", "ordered_exams", []),
        ("exam_reports_json", "exam_reports", {}),
        ("interventions_json", "interventions", []),
        ("wrong_guesses_json", "wrong_guesses", []),
        ("history_json", "history", []),
        ("participants_json", "participants", []),
        ("co_defendants_json", "co_defendants", []),
        ("indictment_json", "indictment", {}),
        ("verdict_json", "verdict", {}),
    ]
    for raw_key, out_key, default in json_fields:
        try:
            parsed = json.loads(d.get(raw_key) or "")
            d[out_key] = parsed if isinstance(parsed, type(default)) else default
        except (ValueError, TypeError):
            d[out_key] = default
    return d


def create_malpractice_case(
    *,
    guild_id: int,
    channel_id: int,
    morgue_id: int,
    hospital_case_no: str,
    clinic_mode: str,
    patient_name: str,
    sex: str,
    age: int,
    department: str,
    original_diagnosis: str,
    case_card: str,
    vitals: Dict[str, str],
    ordered_exams: List[str],
    exam_reports: Dict[str, str],
    interventions: List[Dict[str, str]],
    wrong_guesses: List[Any],
    history: List[Dict[str, str]],
    participants: List[Dict[str, Any]],
    death_reason: str,
    death_report: str,
    doctor_id: int,
    doctor_name: str,
    co_defendants: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """病患死亡後自動移送地檢署建檔，回傳案號 case_id。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        cur = conn.execute(
            """
            INSERT INTO malpractice_cases (
                guild_id, channel_id, morgue_id, hospital_case_no, clinic_mode,
                patient_name, sex, age, department, original_diagnosis, case_card,
                vitals_json, ordered_exams_json, exam_reports_json, interventions_json,
                wrong_guesses_json, history_json, participants_json,
                death_reason, death_report, doctor_id, doctor_name, co_defendants_json,
                prosecutor_status, trial_status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'waiting', ?, ?)
            """,
            (
                int(guild_id or 0),
                int(channel_id or 0),
                int(morgue_id or 0),
                hospital_case_no,
                clinic_mode,
                patient_name,
                sex,
                int(age or 35),
                department,
                original_diagnosis,
                case_card,
                json.dumps(vitals, ensure_ascii=False),
                json.dumps(ordered_exams, ensure_ascii=False),
                json.dumps(exam_reports, ensure_ascii=False),
                json.dumps(interventions, ensure_ascii=False),
                json.dumps(wrong_guesses, ensure_ascii=False),
                json.dumps(history, ensure_ascii=False),
                json.dumps(participants, ensure_ascii=False),
                death_reason,
                death_report,
                int(doctor_id or 0),
                doctor_name,
                json.dumps(co_defendants or [], ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


def save_prosecutor_review(
    case_id: int, *, indicted: bool, indictment: Dict[str, Any]
) -> None:
    now = datetime.datetime.utcnow().isoformat()
    p_status = "indicted" if indicted else "dismissed"
    t_status = "waiting" if indicted else "dismissed"
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE malpractice_cases
            SET prosecutor_status = ?,
                indictment_json = ?,
                trial_status = ?,
                updated_at = ?
            WHERE case_id = ?
            """,
            (p_status, json.dumps(indictment, ensure_ascii=False), t_status, now, int(case_id)),
        )
        conn.commit()
    finally:
        conn.close()


def mark_trial_status(case_id: int, trial_status: str) -> None:
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE malpractice_cases SET trial_status = ?, updated_at = ? WHERE case_id = ?",
            (trial_status, now, int(case_id)),
        )
        conn.commit()
    finally:
        conn.close()


def save_verdict(case_id: int, *, verdict_type: str, verdict: Dict[str, Any]) -> None:
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE malpractice_cases
            SET trial_status = 'verdict',
                verdict_type = ?,
                verdict_json = ?,
                updated_at = ?
            WHERE case_id = ?
            """,
            (verdict_type, json.dumps(verdict, ensure_ascii=False), now, int(case_id)),
        )
        conn.commit()
    finally:
        conn.close()


def get_case(case_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM malpractice_cases WHERE case_id = ?",
            (int(case_id),),
        ).fetchone()
        return _hydrate_case(row) if row else None
    finally:
        conn.close()


def get_latest_indicted_case(
    guild_id: Optional[int], *, waiting_first: bool = True
) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        gid = int(guild_id or 0)
        if waiting_first:
            row = conn.execute(
                """
                SELECT * FROM malpractice_cases
                WHERE guild_id = ?
                  AND ((prosecutor_status = 'indicted' AND trial_status = 'waiting')
                       OR prosecutor_status = 'pending')
                ORDER BY case_id DESC LIMIT 1
                """,
                (gid,),
            ).fetchone()
            if row:
                return _hydrate_case(row)
        row = conn.execute(
            """
            SELECT * FROM malpractice_cases
            WHERE guild_id = ? AND prosecutor_status IN ('indicted', 'pending')
            ORDER BY case_id DESC LIMIT 1
            """,
            (gid,),
        ).fetchone()
        return _hydrate_case(row) if row else None
    finally:
        conn.close()


def list_recent_cases(guild_id: Optional[int], limit: int = 10) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        if guild_id:
            rows = conn.execute(
                """
                SELECT * FROM malpractice_cases
                WHERE guild_id = ?
                ORDER BY case_id DESC
                LIMIT ?
                """,
                (int(guild_id), int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM malpractice_cases ORDER BY case_id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [_hydrate_case(r) for r in rows]
    finally:
        conn.close()


def record_trial_stats(
    *,
    defendant_id: int,
    defendant_name: str,
    co_defendants: Optional[List[Dict[str, Any]]] = None,
    co_fine_points: int = 0,
    verdict_type: str,
    fine_points: int,
    lawyers: Dict[int, str],
    prosecutors: Dict[int, str],
    witnesses: Dict[int, Dict[str, Any]],
) -> None:
    """結算被告、共同被告（實際執刀醫師）、律師團、公訴檢察官團、證人團的法庭紀錄。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()

        def _ensure(uid: int, uname: str) -> None:
            c.execute(
                """
                INSERT OR IGNORE INTO court_stats (user_id, username, updated_at)
                VALUES (?, ?, ?)
                """,
                (int(uid), uname, now),
            )

        if defendant_id:
            _ensure(defendant_id, defendant_name)
            c.execute(
                """
                UPDATE court_stats
                SET username = ?,
                    trials_as_defendant = trials_as_defendant + 1,
                    acquittals = acquittals + ?,
                    fines_count = fines_count + ?,
                    total_fine_points = total_fine_points + ?,
                    revocations = revocations + ?,
                    imprisonments = imprisonments + ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (
                    defendant_name,
                    1 if verdict_type == "acquitted" else 0,
                    1 if verdict_type == "fine" else 0,
                    max(0, int(fine_points)) if verdict_type == "fine" else 0,
                    1 if verdict_type == "revoked" else 0,
                    1 if verdict_type == "jailed" else 0,
                    now,
                    int(defendant_id),
                ),
            )

        for cd in co_defendants or []:
            cd_id = int(cd.get("user_id") or 0)
            cd_name = str(cd.get("display_name") or "執刀醫師")
            if not cd_id or cd_id == int(defendant_id or 0):
                continue
            _ensure(cd_id, cd_name)
            c.execute(
                """
                UPDATE court_stats
                SET username = ?,
                    trials_as_defendant = trials_as_defendant + 1,
                    acquittals = acquittals + ?,
                    fines_count = fines_count + ?,
                    total_fine_points = total_fine_points + ?,
                    revocations = revocations + ?,
                    imprisonments = imprisonments + ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (
                    cd_name,
                    1 if verdict_type == "acquitted" else 0,
                    1 if verdict_type == "fine" else 0,
                    max(0, int(co_fine_points)) if verdict_type == "fine" else 0,
                    1 if verdict_type == "revoked" else 0,
                    1 if verdict_type == "jailed" else 0,
                    now,
                    cd_id,
                ),
            )

        for uid, lname in lawyers.items():
            if not uid:
                continue
            _ensure(uid, lname)
            c.execute(
                """
                UPDATE court_stats
                SET username = ?,
                    lawyer_appearances = lawyer_appearances + 1,
                    lawyer_wins = lawyer_wins + ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (lname, 1 if verdict_type == "acquitted" else 0, now, int(uid)),
            )

        convicted = verdict_type in ("fine", "revoked", "jailed")
        for uid, pname in prosecutors.items():
            if not uid:
                continue
            _ensure(uid, pname)
            c.execute(
                """
                UPDATE court_stats
                SET username = ?,
                    prosecutor_appearances = prosecutor_appearances + 1,
                    prosecutor_wins = prosecutor_wins + ?,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (pname, 1 if convicted else 0, now, int(uid)),
            )

        for uid, winfo in witnesses.items():
            if not uid:
                continue
            wname = str(winfo.get("name") or "證人")
            _ensure(uid, wname)
            c.execute(
                """
                UPDATE court_stats
                SET username = ?,
                    witness_appearances = witness_appearances + 1,
                    updated_at = ?
                WHERE user_id = ?
                """,
                (wname, now, int(uid)),
            )

        conn.commit()
    finally:
        conn.close()


def get_user_court_stats(user_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM court_stats WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
