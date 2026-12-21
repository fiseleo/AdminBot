import datetime
import json
import os
import sqlite3
from typing import Dict, List, Optional

DATA_DIR = os.environ.get("DATA_DIR", ".")
DB_FILE = os.path.join(DATA_DIR, "panel.db")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


def _add_column_if_missing(cursor, table: str, column: str, ddl_type: str) -> None:
    """舊資料庫已存在時，CREATE TABLE IF NOT EXISTS 不會補上新欄位。"""
    existing = {row["name"] for row in cursor.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")


def _extract_attachments(message) -> List[Dict]:
    items = []
    for att in getattr(message, "attachments", []) or []:
        filename = getattr(att, "filename", "") or ""
        content_type = getattr(att, "content_type", None) or ""
        is_image = content_type.startswith("image/") or filename.lower().endswith(IMAGE_EXTENSIONS)
        items.append(
            {
                "url": att.url,
                "filename": filename,
                "is_image": is_image,
            }
        )
    return items


def _decode_attachments(raw) -> List[Dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def init_db() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER UNIQUE,
            guild_id INTEGER,
            channel_id INTEGER,
            channel_name TEXT,
            author_id INTEGER,
            author_name TEXT,
            content TEXT,
            created_at TEXT,
            attachments TEXT
        )"""
    )
    _add_column_if_missing(c, "messages", "attachments", "TEXT")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_guild ON messages(guild_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(channel_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_author ON messages(author_id)")
    c.execute(
        """CREATE TABLE IF NOT EXISTS claimable_roles (
            role_id INTEGER PRIMARY KEY,
            guild_id INTEGER,
            role_name TEXT,
            description TEXT,
            enabled INTEGER DEFAULT 1
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS idx_claimable_roles_guild ON claimable_roles(guild_id)")
    c.execute(
        """CREATE TABLE IF NOT EXISTS temp_voice_channels (
            channel_id INTEGER PRIMARY KEY,
            guild_id INTEGER,
            owner_id INTEGER,
            owner_name TEXT,
            created_at TEXT
        )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS idx_temp_voice_guild ON temp_voice_channels(guild_id)")
    c.execute(
        """CREATE TABLE IF NOT EXISTS voice_hub_channels (
            guild_id INTEGER PRIMARY KEY,
            channel_id INTEGER
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS role_publish (
            guild_id INTEGER PRIMARY KEY,
            channel_id INTEGER,
            message_id INTEGER
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS punish_settings (
            guild_id INTEGER PRIMARY KEY,
            enabled INTEGER DEFAULT 0,
            message_limit INTEGER DEFAULT 10,
            timeout_hours INTEGER DEFAULT 24,
            window_hours INTEGER DEFAULT 0
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS punish_targets (
            guild_id INTEGER,
            user_id INTEGER,
            user_name TEXT,
            message_limit INTEGER,
            timeout_hours INTEGER,
            window_hours INTEGER,
            added_by TEXT,
            added_at TEXT,
            PRIMARY KEY (guild_id, user_id)
        )"""
    )
    c.execute(
        """CREATE TABLE IF NOT EXISTS message_counters (
            guild_id INTEGER,
            user_id INTEGER,
            count INTEGER DEFAULT 0,
            window_start TEXT,
            last_punished_at TEXT,
            PRIMARY KEY (guild_id, user_id)
        )"""
    )
    conn.commit()
    conn.close()


def log_message(message, attachments: Optional[List[Dict]] = None) -> None:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """INSERT OR IGNORE INTO messages
           (message_id, guild_id, channel_id, channel_name, author_id, author_name, content, created_at, attachments)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            message.id,
            message.guild.id if message.guild else None,
            message.channel.id,
            getattr(message.channel, "name", str(message.channel)),
            message.author.id,
            str(message.author),
            message.content,
            datetime.datetime.utcnow().isoformat(),
            json.dumps(_extract_attachments(message) if attachments is None else attachments, ensure_ascii=False),
        ),
    )
    conn.commit()
    conn.close()


def query_messages(
    guild_id: int,
    channel_id: Optional[int] = None,
    author_query: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
):
    conn = _connect()
    c = conn.cursor()
    clauses = ["guild_id = ?"]
    params: List = [guild_id]
    if channel_id:
        clauses.append("channel_id = ?")
        params.append(channel_id)
    if author_query:
        clauses.append("author_name LIKE ?")
        params.append(f"%{author_query}%")
    if keyword:
        clauses.append("content LIKE ?")
        params.append(f"%{keyword}%")
    where = f"WHERE {' AND '.join(clauses)}"

    c.execute(f"SELECT * FROM messages {where} ORDER BY id DESC LIMIT ? OFFSET ?", (*params, limit, offset))
    rows = []
    for row in c.fetchall():
        item = dict(row)
        item["attachments"] = _decode_attachments(item.get("attachments"))
        rows.append(item)

    c.execute(f"SELECT COUNT(*) as cnt FROM messages {where}", params)
    total = c.fetchone()["cnt"]

    conn.close()
    return rows, total


def last_message_times(guild_id: int) -> Dict[int, str]:
    """每位成員在紀錄中最後一次發言的時間 (UTC ISO 字串)。"""
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT author_id, MAX(created_at) AS last_at FROM messages WHERE guild_id = ? GROUP BY author_id",
        (guild_id,),
    )
    rows = {row["author_id"]: row["last_at"] for row in c.fetchall()}
    conn.close()
    return rows


def first_message_time(guild_id: int) -> Optional[str]:
    """訊息紀錄最早的時間，用來判斷紀錄是否涵蓋整個查詢區間。"""
    conn = _connect()
    c = conn.cursor()
    c.execute("SELECT MIN(created_at) AS first_at FROM messages WHERE guild_id = ?", (guild_id,))
    row = c.fetchone()
    conn.close()
    return row["first_at"] if row else None


def distinct_channels(guild_id: int) -> List[Dict]:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT DISTINCT channel_id, channel_name FROM messages WHERE guild_id = ? ORDER BY channel_name",
        (guild_id,),
    )
    rows = [dict(row) for row in c.fetchall()]
    conn.close()
    return rows


def set_claimable_role(guild_id: int, role_id: int, role_name: str, description: str, enabled: bool) -> None:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """INSERT INTO claimable_roles (role_id, guild_id, role_name, description, enabled)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(role_id) DO UPDATE SET
             guild_id=excluded.guild_id,
             role_name=excluded.role_name,
             description=excluded.description,
             enabled=excluded.enabled""",
        (role_id, guild_id, role_name, description, int(enabled)),
    )
    conn.commit()
    conn.close()


def list_claimable_roles(guild_id: int, enabled_only: bool = False) -> List[Dict]:
    conn = _connect()
    c = conn.cursor()
    if enabled_only:
        c.execute("SELECT * FROM claimable_roles WHERE guild_id = ? AND enabled = 1", (guild_id,))
    else:
        c.execute("SELECT * FROM claimable_roles WHERE guild_id = ?", (guild_id,))
    rows = [dict(row) for row in c.fetchall()]
    conn.close()
    return rows


def add_temp_voice_channel(channel_id: int, guild_id: int, owner_id: int, owner_name: str) -> None:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "INSERT INTO temp_voice_channels (channel_id, guild_id, owner_id, owner_name, created_at) VALUES (?, ?, ?, ?, ?)",
        (channel_id, guild_id, owner_id, owner_name, datetime.datetime.utcnow().isoformat()),
    )
    conn.commit()
    conn.close()


def remove_temp_voice_channel(channel_id: int) -> None:
    conn = _connect()
    c = conn.cursor()
    c.execute("DELETE FROM temp_voice_channels WHERE channel_id = ?", (channel_id,))
    conn.commit()
    conn.close()


def get_temp_voice_channel_by_owner(guild_id: int, owner_id: int) -> Optional[Dict]:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM temp_voice_channels WHERE guild_id = ? AND owner_id = ?", (guild_id, owner_id)
    )
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def get_temp_voice_channel(channel_id: int) -> Optional[Dict]:
    conn = _connect()
    c = conn.cursor()
    c.execute("SELECT * FROM temp_voice_channels WHERE channel_id = ?", (channel_id,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def list_temp_voice_channels(guild_id: Optional[int] = None) -> List[Dict]:
    conn = _connect()
    c = conn.cursor()
    if guild_id is None:
        c.execute("SELECT * FROM temp_voice_channels ORDER BY created_at DESC")
    else:
        c.execute(
            "SELECT * FROM temp_voice_channels WHERE guild_id = ? ORDER BY created_at DESC", (guild_id,)
        )
    rows = [dict(row) for row in c.fetchall()]
    conn.close()
    return rows


def set_voice_hub_channel(guild_id: int, channel_id: Optional[int]) -> None:
    conn = _connect()
    c = conn.cursor()
    if channel_id is None:
        c.execute("DELETE FROM voice_hub_channels WHERE guild_id = ?", (guild_id,))
    else:
        c.execute(
            """INSERT INTO voice_hub_channels (guild_id, channel_id)
               VALUES (?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id""",
            (guild_id, channel_id),
        )
    conn.commit()
    conn.close()


def get_voice_hub_channel(guild_id: int) -> Optional[int]:
    conn = _connect()
    c = conn.cursor()
    c.execute("SELECT channel_id FROM voice_hub_channels WHERE guild_id = ?", (guild_id,))
    row = c.fetchone()
    conn.close()
    return row["channel_id"] if row else None


def set_role_publish(guild_id: int, channel_id: int, message_id: int) -> None:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """INSERT INTO role_publish (guild_id, channel_id, message_id)
           VALUES (?, ?, ?)
           ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id, message_id=excluded.message_id""",
        (guild_id, channel_id, message_id),
    )
    conn.commit()
    conn.close()


def get_role_publish(guild_id: int) -> Optional[Dict]:
    conn = _connect()
    c = conn.cursor()
    c.execute("SELECT * FROM role_publish WHERE guild_id = ?", (guild_id,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


DEFAULT_PUNISH_SETTINGS = {
    "enabled": 0,
    "message_limit": 10,
    "timeout_hours": 24,
    "window_hours": 0,  # 0 = 累計計算，不因時間重置
}


def get_punish_settings(guild_id: int) -> Dict:
    conn = _connect()
    c = conn.cursor()
    c.execute("SELECT * FROM punish_settings WHERE guild_id = ?", (guild_id,))
    row = c.fetchone()
    conn.close()
    settings = dict(DEFAULT_PUNISH_SETTINGS)
    settings["guild_id"] = guild_id
    if row:
        settings.update({k: row[k] for k in DEFAULT_PUNISH_SETTINGS if row[k] is not None})
    return settings


def set_punish_settings(
    guild_id: int,
    enabled: Optional[bool] = None,
    message_limit: Optional[int] = None,
    timeout_hours: Optional[int] = None,
    window_hours: Optional[int] = None,
) -> Dict:
    """更新懲罰設定，只覆寫有給值的欄位，回傳更新後的完整設定。"""
    settings = get_punish_settings(guild_id)
    if enabled is not None:
        settings["enabled"] = int(enabled)
    if message_limit is not None:
        settings["message_limit"] = int(message_limit)
    if timeout_hours is not None:
        settings["timeout_hours"] = int(timeout_hours)
    if window_hours is not None:
        settings["window_hours"] = int(window_hours)

    conn = _connect()
    c = conn.cursor()
    c.execute(
        """INSERT INTO punish_settings (guild_id, enabled, message_limit, timeout_hours, window_hours)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(guild_id) DO UPDATE SET
             enabled=excluded.enabled,
             message_limit=excluded.message_limit,
             timeout_hours=excluded.timeout_hours,
             window_hours=excluded.window_hours""",
        (
            guild_id,
            settings["enabled"],
            settings["message_limit"],
            settings["timeout_hours"],
            settings["window_hours"],
        ),
    )
    conn.commit()
    conn.close()
    return settings


def add_punish_target(
    guild_id: int,
    user_id: int,
    user_name: str,
    message_limit: Optional[int] = None,
    timeout_hours: Optional[int] = None,
    window_hours: Optional[int] = None,
    added_by: Optional[str] = None,
) -> Dict:
    """把成員加入發言限制名單；沒給的欄位沿用伺服器預設值。"""
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """INSERT INTO punish_targets
           (guild_id, user_id, user_name, message_limit, timeout_hours, window_hours, added_by, added_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(guild_id, user_id) DO UPDATE SET
             user_name=excluded.user_name,
             message_limit=excluded.message_limit,
             timeout_hours=excluded.timeout_hours,
             window_hours=excluded.window_hours,
             added_by=excluded.added_by,
             added_at=excluded.added_at""",
        (
            guild_id,
            user_id,
            user_name,
            message_limit,
            timeout_hours,
            window_hours,
            added_by,
            datetime.datetime.utcnow().isoformat(),
        ),
    )
    conn.commit()
    conn.close()
    return get_punish_target(guild_id, user_id)


def remove_punish_target(guild_id: int, user_id: int) -> bool:
    conn = _connect()
    c = conn.cursor()
    c.execute("DELETE FROM punish_targets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
    removed = c.rowcount > 0
    conn.commit()
    conn.close()
    return removed


def get_punish_target(guild_id: int, user_id: int) -> Optional[Dict]:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM punish_targets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
    )
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def list_punish_targets(guild_id: int) -> List[Dict]:
    """名單內的成員與各自的發言計數。"""
    settings = get_punish_settings(guild_id)
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """SELECT t.*, COALESCE(m.count, 0) AS count, m.window_start, m.last_punished_at
           FROM punish_targets t
           LEFT JOIN message_counters m
             ON m.guild_id = t.guild_id AND m.user_id = t.user_id
           WHERE t.guild_id = ?
           ORDER BY count DESC""",
        (guild_id,),
    )
    rows = []
    for row in c.fetchall():
        item = dict(row)
        for key in ("message_limit", "timeout_hours", "window_hours"):
            item[f"{key}_override"] = item[key]
            if item[key] is None:
                item[key] = settings[key]
        rows.append(item)
    conn.close()
    return rows


def get_effective_punish_settings(guild_id: int, user_id: int) -> Optional[Dict]:
    """回傳這名成員實際生效的限制；不在名單內回傳 None。"""
    target = get_punish_target(guild_id, user_id)
    if target is None:
        return None
    settings = get_punish_settings(guild_id)
    for key in ("message_limit", "timeout_hours", "window_hours"):
        if target[key] is not None:
            settings[key] = target[key]
    return settings


def bump_message_count(guild_id: int, user_id: int, window_hours: int = 0) -> int:
    """發言次數 +1，回傳目前計數。window_hours > 0 時，超過時間的舊計數會先歸零。"""
    now = datetime.datetime.utcnow()
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT count, window_start FROM message_counters WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id),
    )
    row = c.fetchone()

    count = row["count"] or 0 if row else 0
    window_start = row["window_start"] if row else None
    if window_hours > 0 and window_start:
        try:
            started = datetime.datetime.fromisoformat(window_start)
        except ValueError:
            started = now
        if now - started >= datetime.timedelta(hours=window_hours):
            count = 0
            window_start = None

    count += 1
    if not window_start:
        window_start = now.isoformat()

    c.execute(
        """INSERT INTO message_counters (guild_id, user_id, count, window_start)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(guild_id, user_id) DO UPDATE SET
             count=excluded.count,
             window_start=excluded.window_start""",
        (guild_id, user_id, count, window_start),
    )
    conn.commit()
    conn.close()
    return count


def get_message_count(guild_id: int, user_id: int) -> Dict:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM message_counters WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
    )
    row = c.fetchone()
    conn.close()
    return dict(row) if row else {"guild_id": guild_id, "user_id": user_id, "count": 0,
                                  "window_start": None, "last_punished_at": None}


def reset_message_count(guild_id: int, user_id: int, punished: bool = False) -> None:
    """把發言計數歸零；punished=True 時同時記錄這次懲罰時間。"""
    now = datetime.datetime.utcnow().isoformat()
    conn = _connect()
    c = conn.cursor()
    if punished:
        c.execute(
            """INSERT INTO message_counters (guild_id, user_id, count, window_start, last_punished_at)
               VALUES (?, ?, 0, ?, ?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                 count=0, window_start=excluded.window_start, last_punished_at=excluded.last_punished_at""",
            (guild_id, user_id, now, now),
        )
    else:
        c.execute(
            """INSERT INTO message_counters (guild_id, user_id, count, window_start)
               VALUES (?, ?, 0, ?)
               ON CONFLICT(guild_id, user_id) DO UPDATE SET
                 count=0, window_start=excluded.window_start""",
            (guild_id, user_id, now),
        )
    conn.commit()
    conn.close()


def list_message_counts(guild_id: int, limit: int = 50) -> List[Dict]:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM message_counters WHERE guild_id = ? ORDER BY count DESC LIMIT ?",
        (guild_id, limit),
    )
    rows = [dict(row) for row in c.fetchall()]
    conn.close()
    return rows


def strip_local_attachments(before_iso: str) -> int:
    """備份檔被清掉後，移除紀錄裡的本機路徑，面板改回顯示原始連結。"""
    conn = _connect()
    c = conn.cursor()
    rows = c.execute(
        "SELECT id, attachments FROM messages WHERE created_at < ? AND attachments LIKE '%\"local\"%'",
        (before_iso,),
    ).fetchall()

    updated = 0
    for row in rows:
        items = _decode_attachments(row["attachments"])
        cleaned = [{k: v for k, v in item.items() if k != "local"} for item in items]
        c.execute(
            "UPDATE messages SET attachments = ? WHERE id = ?",
            (json.dumps(cleaned, ensure_ascii=False), row["id"]),
        )
        updated += 1

    conn.commit()
    conn.close()
    return updated
