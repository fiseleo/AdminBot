"""共用 SQLite 資料庫模組：供主 Bot（群組 A）與探針 Bot（群組 B）同步成員並透過 INNER JOIN 查詢重疊成員。"""

from __future__ import annotations

import datetime
import os
import sqlite3
from typing import Dict, Iterable, List, Optional

DATA_DIR = os.environ.get("DATA_DIR", ".")
DB_FILE = os.environ.get("PROBE_DB_PATH") or os.path.join(DATA_DIR, "probe_members.db")


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _dt_to_iso(dt: Optional[datetime.datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    else:
        dt = dt.astimezone(datetime.timezone.utc)
    return dt.isoformat()


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = db_path or DB_FILE
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path: Optional[str] = None) -> None:
    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute(
            """CREATE TABLE IF NOT EXISTS probe_guilds (
                guild_id INTEGER PRIMARY KEY,
                guild_name TEXT NOT NULL,
                member_count INTEGER DEFAULT 0,
                human_count INTEGER DEFAULT 0,
                source_bot TEXT NOT NULL,
                bot_present INTEGER DEFAULT 1,
                last_synced_at TEXT NOT NULL
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS guild_members (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT,
                display_name TEXT,
                is_bot INTEGER DEFAULT 0,
                joined_at TEXT,
                created_at TEXT,
                in_guild INTEGER DEFAULT 1,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                left_at TEXT,
                source_bot TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_guild_members_user ON guild_members(user_id)")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_guild_members_guild_in ON guild_members(guild_id, in_guild)"
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS probe_meta (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT NOT NULL
            )"""
        )
        conn.commit()
    finally:
        conn.close()


def extract_member_record(member) -> Dict:
    """從 discord.Member 萃取寫入資料庫所需的欄位。"""
    return {
        "user_id": int(member.id),
        "username": str(member),
        "display_name": getattr(member, "display_name", str(member)),
        "is_bot": 1 if getattr(member, "bot", False) else 0,
        "joined_at": _dt_to_iso(getattr(member, "joined_at", None)),
        "created_at": _dt_to_iso(getattr(member, "created_at", None)),
    }


def sync_guild_members(
    guild_id: int,
    guild_name: str,
    members: Iterable[Dict],
    source_bot: str,
    db_path: Optional[str] = None,
) -> Dict[str, int]:
    """以完整快照原子化同步單一伺服器的所有成員。

    不在本次快照中的舊成員會標記為 in_guild=0 並保留 left_at，不會硬刪除歷史紀錄。
    """
    now = _utc_now_iso()
    member_list = list(members)
    total_count = len(member_list)
    human_count = sum(1 for m in member_list if not m.get("is_bot"))

    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute("BEGIN IMMEDIATE")
        c.execute("CREATE TEMP TABLE IF NOT EXISTS _sync_seen (user_id INTEGER PRIMARY KEY)")
        c.execute("DELETE FROM _sync_seen")

        if member_list:
            c.executemany(
                "INSERT OR IGNORE INTO _sync_seen (user_id) VALUES (?)",
                ((int(m["user_id"]),) for m in member_list),
            )
            c.executemany(
                """INSERT INTO guild_members (
                       guild_id, user_id, username, display_name, is_bot,
                       joined_at, created_at, in_guild, first_seen_at, last_seen_at,
                       left_at, source_bot
                   )
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL, ?)
                   ON CONFLICT(guild_id, user_id) DO UPDATE SET
                       username = excluded.username,
                       display_name = excluded.display_name,
                       is_bot = excluded.is_bot,
                       joined_at = COALESCE(excluded.joined_at, guild_members.joined_at),
                       created_at = COALESCE(excluded.created_at, guild_members.created_at),
                       in_guild = 1,
                       last_seen_at = excluded.last_seen_at,
                       left_at = NULL,
                       source_bot = excluded.source_bot""",
                (
                    (
                        int(guild_id),
                        int(m["user_id"]),
                        m.get("username") or "",
                        m.get("display_name") or "",
                        1 if m.get("is_bot") else 0,
                        m.get("joined_at"),
                        m.get("created_at"),
                        now,
                        now,
                        source_bot,
                    )
                    for m in member_list
                ),
            )

        c.execute(
            """UPDATE guild_members
               SET in_guild = 0,
                   left_at = COALESCE(left_at, ?)
               WHERE guild_id = ?
                 AND in_guild = 1
                 AND user_id NOT IN (SELECT user_id FROM _sync_seen)""",
            (now, int(guild_id)),
        )
        marked_left = c.rowcount

        c.execute(
            """INSERT INTO probe_guilds (
                   guild_id, guild_name, member_count, human_count,
                   source_bot, bot_present, last_synced_at
               )
               VALUES (?, ?, ?, ?, ?, 1, ?)
               ON CONFLICT(guild_id) DO UPDATE SET
                   guild_name = excluded.guild_name,
                   member_count = excluded.member_count,
                   human_count = excluded.human_count,
                   source_bot = excluded.source_bot,
                   bot_present = 1,
                   last_synced_at = excluded.last_synced_at""",
            (int(guild_id), guild_name, total_count, human_count, source_bot, now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {"total": total_count, "humans": human_count, "marked_left": marked_left}


def _refresh_guild_counts(cursor: sqlite3.Cursor, guild_id: int) -> None:
    cursor.execute(
        """SELECT
               COUNT(*) AS total,
               SUM(CASE WHEN is_bot = 0 THEN 1 ELSE 0 END) AS humans
           FROM guild_members
           WHERE guild_id = ? AND in_guild = 1""",
        (int(guild_id),),
    )
    row = cursor.fetchone()
    total = int(row["total"] or 0) if row else 0
    humans = int(row["humans"] or 0) if row else 0
    cursor.execute(
        """UPDATE probe_guilds
           SET member_count = ?, human_count = ?, last_synced_at = ?
           WHERE guild_id = ?""",
        (total, humans, _utc_now_iso(), int(guild_id)),
    )


def upsert_member(
    guild_id: int,
    guild_name: str,
    member: Dict,
    source_bot: str,
    db_path: Optional[str] = None,
) -> None:
    """即時新增或更新單一成員（on_member_join / on_member_update）。"""
    now = _utc_now_iso()
    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            """INSERT INTO guild_members (
                   guild_id, user_id, username, display_name, is_bot,
                   joined_at, created_at, in_guild, first_seen_at, last_seen_at,
                   left_at, source_bot
               )
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL, ?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                   username = excluded.username,
                   display_name = excluded.display_name,
                   is_bot = excluded.is_bot,
                   joined_at = COALESCE(excluded.joined_at, guild_members.joined_at),
                   created_at = COALESCE(excluded.created_at, guild_members.created_at),
                   in_guild = 1,
                   last_seen_at = excluded.last_seen_at,
                   left_at = NULL,
                   source_bot = excluded.source_bot""",
            (
                int(guild_id),
                int(member["user_id"]),
                member.get("username") or "",
                member.get("display_name") or "",
                1 if member.get("is_bot") else 0,
                member.get("joined_at"),
                member.get("created_at"),
                now,
                now,
                source_bot,
            ),
        )
        c.execute(
            """INSERT INTO probe_guilds (
                   guild_id, guild_name, member_count, human_count,
                   source_bot, bot_present, last_synced_at
               )
               VALUES (?, ?, 0, 0, ?, 1, ?)
               ON CONFLICT(guild_id) DO UPDATE SET
                   guild_name = excluded.guild_name,
                   bot_present = 1""",
            (int(guild_id), guild_name, source_bot, now),
        )
        _refresh_guild_counts(c, guild_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mark_member_left(
    guild_id: int,
    user_id: int,
    db_path: Optional[str] = None,
) -> None:
    """即時標記單一成員離開伺服器（on_member_remove），保留歷史紀錄。"""
    now = _utc_now_iso()
    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            """UPDATE guild_members
               SET in_guild = 0, left_at = ?
               WHERE guild_id = ? AND user_id = ?""",
            (now, int(guild_id), int(user_id)),
        )
        _refresh_guild_counts(c, guild_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mark_guild_removed(guild_id: int, db_path: Optional[str] = None) -> None:
    """探針 Bot 被移出目標群組時只標記 bot_present=0，保留最後一次同步的成員名單快照。"""
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE probe_guilds SET bot_present = 0 WHERE guild_id = ?",
            (int(guild_id),),
        )
        conn.commit()
    finally:
        conn.close()


def list_guilds(
    exclude_guild_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> List[Dict]:
    conn = _connect(db_path)
    try:
        c = conn.cursor()
        if exclude_guild_id is not None:
            c.execute(
                """SELECT * FROM probe_guilds
                   WHERE guild_id != ?
                   ORDER BY bot_present DESC, last_synced_at DESC""",
                (int(exclude_guild_id),),
            )
        else:
            c.execute(
                """SELECT * FROM probe_guilds
                   ORDER BY bot_present DESC, last_synced_at DESC"""
            )
        return [dict(row) for row in c.fetchall()]
    finally:
        conn.close()


def get_guild(guild_id: int, db_path: Optional[str] = None) -> Optional[Dict]:
    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM probe_guilds WHERE guild_id = ?", (int(guild_id),))
        row = c.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def find_overlapping_members(
    guild_a_id: int,
    guild_b_id: int,
    *,
    include_bots: bool = False,
    include_left_target: bool = False,
    db_path: Optional[str] = None,
) -> List[Dict]:
    """透過 SQL INNER JOIN 找出同時存在於群組 A 與目標群組 B 的重疊成員。"""
    clauses = [
        "a.guild_id = ?",
        "a.in_guild = 1",
        "b.guild_id = ?",
    ]
    params: List = [int(guild_a_id), int(guild_b_id)]

    if not include_left_target:
        clauses.append("b.in_guild = 1")
    if not include_bots:
        clauses.append("a.is_bot = 0")

    where_sql = " AND ".join(clauses)
    sql = f"""
        SELECT
            a.user_id,
            a.username AS a_username,
            a.display_name AS a_display_name,
            a.is_bot,
            a.joined_at AS a_joined_at,
            a.created_at AS created_at,
            b.username AS b_username,
            b.display_name AS b_display_name,
            b.joined_at AS b_joined_at,
            b.in_guild AS b_in_guild,
            b.left_at AS b_left_at,
            b.last_seen_at AS b_last_seen_at
        FROM guild_members a
        INNER JOIN guild_members b ON a.user_id = b.user_id
        WHERE {where_sql}
        ORDER BY b.in_guild DESC, COALESCE(a.joined_at, '') DESC, a.user_id ASC
    """

    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute(sql, params)
        return [dict(row) for row in c.fetchall()]
    finally:
        conn.close()


def set_meta(key: str, value: str, db_path: Optional[str] = None) -> None:
    now = _utc_now_iso()
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO probe_meta (key, value, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value,
                   updated_at = excluded.updated_at""",
            (key, value, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_meta(key: str, db_path: Optional[str] = None) -> Optional[Dict]:
    conn = _connect(db_path)
    try:
        c = conn.cursor()
        c.execute("SELECT key, value, updated_at FROM probe_meta WHERE key = ?", (key,))
        row = c.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def request_probe_sync(requested_by: str, db_path: Optional[str] = None) -> str:
    """由主 Bot 寫入立即同步請求，探針 Bot 偵測到後會立即重新掃描所有伺服器。"""
    token = _utc_now_iso()
    set_meta("sync_request_id", token, db_path=db_path)
    set_meta("sync_requested_by", requested_by, db_path=db_path)
    return token
