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
        if "cured" not in existing_cols:
            c.execute("ALTER TABLE caibing_stats ADD COLUMN cured INTEGER NOT NULL DEFAULT 0")
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS hippocratic_streak (
                guild_id INTEGER PRIMARY KEY,
                current_streak INTEGER NOT NULL DEFAULT 0,
                best_streak INTEGER NOT NULL DEFAULT 0,
                best_achieved_at TEXT NOT NULL DEFAULT '',
                last_doctor_id INTEGER NOT NULL DEFAULT 0,
                last_doctor_name TEXT NOT NULL DEFAULT '',
                last_breaker_id INTEGER NOT NULL DEFAULT 0,
                last_breaker_name TEXT NOT NULL DEFAULT '',
                last_broken_streak INTEGER NOT NULL DEFAULT 0,
                last_broken_reason TEXT NOT NULL DEFAULT '',
                last_broken_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS doctor_sanctions (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                case_id INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT '',
                expires_at TEXT NOT NULL DEFAULT '',
                original_minutes INTEGER NOT NULL DEFAULT 0,
                prison_saves INTEGER NOT NULL DEFAULT 0,
                last_exam_fail_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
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
    cured: bool = False,
) -> Tuple[int, int]:
    """記錄玩家這局猜病戰績（含確診／對症治癒、團隊助攻、醫療事故致死與共犯助攻），回傳 (最新排名, 最新總分)。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT OR IGNORE INTO caibing_stats
                (user_id, username, score, solved, played, assists, kills, kill_assists, cured, updated_at)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, 0, ?)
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
                cured = cured + ?,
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
                1 if (won and cured) else 0,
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


# =====================================================================
# 罰款扣分、希波克拉底誓言全院連勝、醫師處分（吊銷執照／入獄服刑）
# =====================================================================
def adjust_user_score(user_id: int, username: str, delta: int) -> Tuple[int, int]:
    """調整玩家猜病分數（例如醫療糾紛罰款扣分，最低扣至 0）。回傳 (實際變動量, 最新分數)。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        c.execute(
            """
            INSERT OR IGNORE INTO caibing_stats
                (user_id, username, score, solved, played, assists, kills, kill_assists, cured, updated_at)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, 0, ?)
            """,
            (int(user_id), username, now),
        )
        row = c.execute(
            "SELECT score FROM caibing_stats WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        old_score = int(row["score"]) if row else 0
        new_score = max(0, old_score + int(delta))
        actual_delta = new_score - old_score
        c.execute(
            "UPDATE caibing_stats SET username = ?, score = ?, updated_at = ? WHERE user_id = ?",
            (username, new_score, now, int(user_id)),
        )
        conn.commit()
        return actual_delta, new_score
    finally:
        conn.close()


def get_hippocratic_streak(guild_id: int) -> Dict[str, object]:
    """取得該伺服器（全院）的希波克拉底誓言連續存活挑戰紀錄。"""
    gid = int(guild_id or 0)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM hippocratic_streak WHERE guild_id = ?",
            (gid,),
        ).fetchone()
        if not row:
            return {
                "guild_id": gid,
                "current_streak": 0,
                "best_streak": 0,
                "best_achieved_at": "",
                "last_doctor_id": 0,
                "last_doctor_name": "",
                "last_breaker_id": 0,
                "last_breaker_name": "",
                "last_broken_streak": 0,
                "last_broken_reason": "",
                "last_broken_at": "",
            }
        return dict(row)
    finally:
        conn.close()


def increment_hippocratic_streak(
    guild_id: int, doctor_id: int, doctor_name: str
) -> Dict[str, object]:
    """全院連續存活 +1（僅限正確診斷或對症治癒主疾病，趕回家不算）。"""
    gid = int(guild_id or 0)
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        row = c.execute(
            "SELECT current_streak, best_streak, best_achieved_at FROM hippocratic_streak WHERE guild_id = ?",
            (gid,),
        ).fetchone()
        cur = int(row["current_streak"]) + 1 if row else 1
        old_best = int(row["best_streak"]) if row else 0
        is_new_record = cur > old_best
        best = cur if is_new_record else old_best
        best_at = now if is_new_record else (str(row["best_achieved_at"]) if row else "")
        c.execute(
            """
            INSERT INTO hippocratic_streak
                (guild_id, current_streak, best_streak, best_achieved_at, last_doctor_id, last_doctor_name, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                current_streak = excluded.current_streak,
                best_streak = excluded.best_streak,
                best_achieved_at = excluded.best_achieved_at,
                last_doctor_id = excluded.last_doctor_id,
                last_doctor_name = excluded.last_doctor_name,
                updated_at = excluded.updated_at
            """,
            (gid, cur, best, best_at, int(doctor_id), doctor_name, now),
        )
        conn.commit()
        return {
            "guild_id": gid,
            "current_streak": cur,
            "best_streak": best,
            "is_new_record": is_new_record,
        }
    finally:
        conn.close()


def reset_hippocratic_streak(
    guild_id: int, breaker_id: int, breaker_name: str, reason: str
) -> Dict[str, object]:
    """任何一位醫師弄死病人，全院連續存活進度立刻歸零。"""
    gid = int(guild_id or 0)
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        c = conn.cursor()
        row = c.execute(
            "SELECT current_streak, best_streak FROM hippocratic_streak WHERE guild_id = ?",
            (gid,),
        ).fetchone()
        prev = int(row["current_streak"]) if row else 0
        best = int(row["best_streak"]) if row else 0
        c.execute(
            """
            INSERT INTO hippocratic_streak
                (guild_id, current_streak, best_streak, last_breaker_id, last_breaker_name,
                 last_broken_streak, last_broken_reason, last_broken_at, updated_at)
            VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                current_streak = 0,
                last_breaker_id = excluded.last_breaker_id,
                last_breaker_name = excluded.last_breaker_name,
                last_broken_streak = excluded.last_broken_streak,
                last_broken_reason = excluded.last_broken_reason,
                last_broken_at = excluded.last_broken_at,
                updated_at = excluded.updated_at
            """,
            (gid, best, int(breaker_id), breaker_name, prev, (reason or "")[:200], now, now),
        )
        conn.commit()
        return {
            "guild_id": gid,
            "previous_streak": prev,
            "best_streak": best,
            "was_broken": prev > 0,
        }
    finally:
        conn.close()


def _parse_iso_utc(raw: str) -> Optional[datetime.datetime]:
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None


def get_doctor_sanction(user_id: int) -> Optional[Dict[str, object]]:
    """查詢醫師目前是否處於「吊銷執照 (revoked)」或「入獄服刑 (jailed)」狀態；已期滿則自動解除。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM doctor_sanctions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if not row:
            return None
        status = str(row["status"] or "active")
        if status not in ("revoked", "jailed"):
            return None
        now = datetime.datetime.utcnow()
        exp = _parse_iso_utc(str(row["expires_at"] or ""))
        if exp is None or exp <= now:
            conn.execute(
                "UPDATE doctor_sanctions SET status = 'active', updated_at = ? WHERE user_id = ?",
                (now.isoformat(), int(user_id)),
            )
            conn.commit()
            return None
        rem_secs = max(1, int((exp - now).total_seconds()))
        rem_mins = max(1, (rem_secs + 59) // 60)
        data = dict(row)
        data["remaining_seconds"] = rem_secs
        data["remaining_minutes"] = rem_mins
        return data
    finally:
        conn.close()


def apply_doctor_sanction(
    user_id: int,
    username: str,
    *,
    status: str,
    minutes: int,
    reason: str,
    case_id: int = 0,
) -> Dict[str, object]:
    """對醫師執行法院處分：吊銷執照 (revoked) 或入獄服刑 (jailed)。若原已在服刑則累加刑期。"""
    now = datetime.datetime.utcnow()
    minutes = max(5, int(minutes))
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT status, expires_at, prison_saves FROM doctor_sanctions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        base_time = now
        prison_saves = 0
        if row and str(row["status"]) == status:
            old_exp = _parse_iso_utc(str(row["expires_at"] or ""))
            if old_exp and old_exp > now:
                base_time = old_exp
                prison_saves = int(row["prison_saves"] or 0)
        new_exp = base_time + datetime.timedelta(minutes=minutes)
        conn.execute(
            """
            INSERT INTO doctor_sanctions
                (user_id, username, status, case_id, reason, expires_at, original_minutes, prison_saves, last_exam_fail_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                status = excluded.status,
                case_id = excluded.case_id,
                reason = excluded.reason,
                expires_at = excluded.expires_at,
                original_minutes = excluded.original_minutes,
                prison_saves = excluded.prison_saves,
                last_exam_fail_at = '',
                updated_at = excluded.updated_at
            """,
            (
                int(user_id),
                username,
                status,
                int(case_id),
                (reason or "")[:240],
                new_exp.isoformat(),
                minutes,
                prison_saves,
                now.isoformat(),
            ),
        )
        conn.commit()
        rem_mins = max(1, int((new_exp - now).total_seconds() + 59) // 60)
        return {
            "user_id": int(user_id),
            "status": status,
            "expires_at": new_exp.isoformat(),
            "remaining_minutes": rem_mins,
            "case_id": int(case_id),
            "reason": reason,
        }
    finally:
        conn.close()


def reduce_prison_sentence(user_id: int, *, minutes_reduced: int = 25) -> Dict[str, object]:
    """入獄醫師在監獄診所成功救活受刑人，獲得減刑或提早假釋出獄！"""
    now = datetime.datetime.utcnow()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM doctor_sanctions WHERE user_id = ? AND status = 'jailed'",
            (int(user_id),),
        ).fetchone()
        if not row:
            return {"was_jailed": False, "released": False, "remaining_minutes": 0, "prison_saves": 0}
        exp = _parse_iso_utc(str(row["expires_at"] or "")) or now
        new_saves = int(row["prison_saves"] or 0) + 1
        new_exp = exp - datetime.timedelta(minutes=max(1, int(minutes_reduced)))
        if new_exp <= now:
            conn.execute(
                """
                UPDATE doctor_sanctions
                SET status = 'active', prison_saves = ?, expires_at = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (new_saves, now.isoformat(), now.isoformat(), int(user_id)),
            )
            conn.commit()
            return {
                "was_jailed": True,
                "released": True,
                "minutes_reduced": minutes_reduced,
                "remaining_minutes": 0,
                "prison_saves": new_saves,
            }
        conn.execute(
            """
            UPDATE doctor_sanctions
            SET prison_saves = ?, expires_at = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (new_saves, new_exp.isoformat(), now.isoformat(), int(user_id)),
        )
        conn.commit()
        rem_mins = max(1, int((new_exp - now).total_seconds() + 59) // 60)
        return {
            "was_jailed": True,
            "released": False,
            "minutes_reduced": minutes_reduced,
            "remaining_minutes": rem_mins,
            "prison_saves": new_saves,
        }
    finally:
        conn.close()


def restore_doctor_license(user_id: int) -> bool:
    """吊銷執照醫師通過補考，立即恢復執業資格。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        cur = conn.execute(
            """
            UPDATE doctor_sanctions
            SET status = 'active', expires_at = ?, updated_at = ?
            WHERE user_id = ? AND status = 'revoked'
            """,
            (now, now, int(user_id)),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def record_license_exam_fail(user_id: int) -> None:
    """記錄醫師執照補考未通過時間（用於短冷卻防止洗題）。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE doctor_sanctions SET last_exam_fail_at = ?, updated_at = ? WHERE user_id = ?",
            (now, now, int(user_id)),
        )
        conn.commit()
    finally:
        conn.close()


def get_license_exam_cooldown_seconds(user_id: int, cooldown_seconds: int = 120) -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT last_exam_fail_at FROM doctor_sanctions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if not row or not row["last_exam_fail_at"]:
            return 0
        last_dt = _parse_iso_utc(str(row["last_exam_fail_at"]))
        if not last_dt:
            return 0
        elapsed = (datetime.datetime.utcnow() - last_dt).total_seconds()
        return max(0, int(cooldown_seconds - elapsed))
    finally:
        conn.close()


def list_active_sanctions(limit: int = 15) -> List[Dict[str, object]]:
    """列出目前仍在服刑或吊銷執照的醫師名單。"""
    now = datetime.datetime.utcnow()
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT * FROM doctor_sanctions
            WHERE status IN ('jailed', 'revoked')
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        active: List[Dict[str, object]] = []
        for r in rows:
            exp = _parse_iso_utc(str(r["expires_at"] or ""))
            if exp and exp > now:
                d = dict(r)
                d["remaining_minutes"] = max(1, int((exp - now).total_seconds() + 59) // 60)
                active.append(d)
        return active
    finally:
        conn.close()
