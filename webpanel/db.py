import datetime
import os
import sqlite3
from typing import Dict, List, Optional

DATA_DIR = os.environ.get("DATA_DIR", ".")
DB_FILE = os.path.join(DATA_DIR, "panel.db")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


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
            created_at TEXT
        )"""
    )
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
    conn.commit()
    conn.close()


def log_message(message) -> None:
    conn = _connect()
    c = conn.cursor()
    c.execute(
        """INSERT OR IGNORE INTO messages
           (message_id, guild_id, channel_id, channel_name, author_id, author_name, content, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            message.id,
            message.guild.id if message.guild else None,
            message.channel.id,
            getattr(message.channel, "name", str(message.channel)),
            message.author.id,
            str(message.author),
            message.content,
            datetime.datetime.utcnow().isoformat(),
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
    rows = [dict(row) for row in c.fetchall()]

    c.execute(f"SELECT COUNT(*) as cnt FROM messages {where}", params)
    total = c.fetchone()["cnt"]

    conn.close()
    return rows, total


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
