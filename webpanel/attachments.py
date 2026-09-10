"""把訊息圖片備份到本機，避免 Discord CDN 連結過期後看不到內容。"""
import asyncio
import datetime
import os
import re
from typing import Dict, List, Optional

from . import config, db

STORAGE_DIR = os.path.join(db.DATA_DIR, "attachments")

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_filename(filename: str) -> str:
    name = _SAFE_NAME.sub("_", filename or "").strip("._") or "file"
    return name[-80:]


def _write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.part"
    with open(tmp, "wb") as fp:
        fp.write(data)
    os.replace(tmp, path)


async def backup_message_attachments(message) -> List[Dict]:
    """回傳要寫進資料庫的附件清單；圖片會另外存一份在本機。"""
    items = db._extract_attachments(message)
    if not config.ATTACHMENT_BACKUP or message.guild is None:
        return items

    for index, (item, attachment) in enumerate(zip(items, message.attachments)):
        if not item["is_image"]:
            continue
        if (getattr(attachment, "size", 0) or 0) > config.ATTACHMENT_MAX_BYTES:
            continue

        relative = os.path.join(
            str(message.guild.id), f"{message.id}_{index}_{_safe_filename(item['filename'])}"
        )
        target = os.path.join(STORAGE_DIR, relative)
        try:
            data = await attachment.read()
            await asyncio.to_thread(_write, target, data)
        except Exception as err:  # 備份失敗仍保留原始連結
            print(f"備份附件失敗 ({item['filename']}): {err}")
            continue
        item["local"] = relative.replace(os.sep, "/")

    return items


def resolve_path(guild_id: int, relative: str) -> Optional[str]:
    """把面板傳來的相對路徑轉成實體檔案路徑，並擋掉跨伺服器與路徑跳脫。"""
    prefix = f"{guild_id}/"
    if not relative or not relative.startswith(prefix):
        return None
    base = os.path.realpath(os.path.join(STORAGE_DIR, str(guild_id)))
    target = os.path.realpath(os.path.join(base, relative[len(prefix):]))
    if not target.startswith(base + os.sep):
        return None
    if not os.path.isfile(target):
        return None
    return target


def cleanup_expired(retention_days: Optional[int] = None) -> Dict[str, int]:
    """刪除超過保留天數的備份檔，並清掉資料庫裡對應的本機路徑。"""
    days = config.ATTACHMENT_RETENTION_DAYS if retention_days is None else retention_days
    if days <= 0 or not os.path.isdir(STORAGE_DIR):
        return {"removed": 0, "rows": 0}

    cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=days)
    cutoff_ts = cutoff.timestamp()
    removed = 0

    for guild_dir in os.listdir(STORAGE_DIR):
        full_dir = os.path.join(STORAGE_DIR, guild_dir)
        if not os.path.isdir(full_dir):
            continue
        for name in os.listdir(full_dir):
            path = os.path.join(full_dir, name)
            try:
                if not os.path.isfile(path) or os.path.getmtime(path) >= cutoff_ts:
                    continue
                os.remove(path)
                removed += 1
            except OSError as err:
                print(f"清理附件失敗 ({path}): {err}")
        try:
            os.rmdir(full_dir)  # 空目錄才會被移除
        except OSError:
            pass

    rows = db.strip_local_attachments(cutoff.isoformat()) if removed else 0
    return {"removed": removed, "rows": rows}
