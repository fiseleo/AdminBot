"""第二隻「探針 Bot」（方案二）：
專責加入目標伺服器（群組 B 等）並透過 Members Intent 將成員清單持續同步至共用 SQLite 資料庫，
供主 Bot（adminbot）直接執行 SQL INNER JOIN 查詢跨群重疊成員。

探針 Bot 不註冊任何 Slash 指令，也不主動發送訊息，保持最低調運作。
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from typing import List

import discord
from discord.ext import tasks

import probe_db

SOURCE_BOT = "probe"
SYNC_INTERVAL_MINUTES = max(1, int(os.environ.get("PROBE_SYNC_INTERVAL_MINUTES", "30") or 30))


def _load_token() -> str:
    token = os.environ.get("PROBE_DISCORD_TOKEN", "").strip()
    if not token and os.path.exists("PROBE_TOKEN.txt"):
        with open("PROBE_TOKEN.txt", "r", encoding="utf-8") as f:
            token = f.read().strip()
    return token


def _standby_until_stopped() -> None:
    """未設定 PROBE_DISCORD_TOKEN 時待命，避免 Docker/Dockge 重複崩潰重啟。"""
    print(
        "[probe_bot] 未設定 PROBE_DISCORD_TOKEN，探針 Bot 目前處於待命狀態。"
        "請在 .env 填入 PROBE_DISCORD_TOKEN（並確認已於 Discord Developer Portal 開啟 Server Members Intent）後重啟容器。",
        flush=True,
    )
    stop_requested = False

    def _handle_stop(signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    while not stop_requested:
        time.sleep(5)
    print("[probe_bot] 收到停止訊號，結束待命。", flush=True)


intents = discord.Intents.default()
intents.members = True
client = discord.Client(intents=intents)

_sync_lock = asyncio.Lock()
_last_handled_request_id: str = ""


async def _collect_guild_members(guild: discord.Guild) -> List[dict]:
    """確保拉取完整伺服器成員清單（優先 chunk，若仍不完整則退回 REST fetch_members）。"""
    if not guild.chunked:
        try:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=45.0)
        except Exception as err:
            print(f"[probe_bot] guild.chunk 失敗 ({guild.name} / {guild.id}): {err}", flush=True)

    members = list(guild.members)
    expected = guild.member_count or 0
    if expected > 0 and len(members) < expected * 0.9:
        try:
            fetched = []
            async for member in guild.fetch_members(limit=None):
                fetched.append(member)
            if len(fetched) >= len(members):
                members = fetched
        except Exception as err:
            print(f"[probe_bot] guild.fetch_members 失敗 ({guild.name} / {guild.id}): {err}", flush=True)

    return [probe_db.extract_member_record(m) for m in members]


async def sync_single_guild(guild: discord.Guild) -> None:
    records = await _collect_guild_members(guild)
    stats = await asyncio.to_thread(
        probe_db.sync_guild_members,
        guild.id,
        guild.name,
        records,
        SOURCE_BOT,
    )
    print(
        f"[probe_bot] 已同步伺服器「{guild.name}」({guild.id})："
        f"共 {stats['total']} 人（人類 {stats['humans']} 人，標記離開 {stats['marked_left']} 人）",
        flush=True,
    )


async def sync_all_guilds(reason: str = "scheduled") -> None:
    async with _sync_lock:
        guilds = list(client.guilds)
        print(f"[probe_bot] 開始同步全部 {len(guilds)} 個伺服器 (reason={reason})...", flush=True)
        for guild in guilds:
            try:
                await sync_single_guild(guild)
            except Exception as err:
                print(f"[probe_bot] 同步伺服器 {guild.name} ({guild.id}) 時發生錯誤: {err}", flush=True)
            await asyncio.sleep(1.0)

        if client.user is not None:
            await asyncio.to_thread(
                probe_db.set_meta,
                "probe_bot_user",
                f"{client.user} ({client.user.id})",
            )
        await asyncio.to_thread(probe_db.set_meta, "probe_last_heartbeat", str(len(guilds)))
        print(f"[probe_bot] 全部伺服器同步完成 (reason={reason})。", flush=True)


@tasks.loop(minutes=SYNC_INTERVAL_MINUTES)
async def periodic_sync():
    await sync_all_guilds(reason="periodic")


@periodic_sync.before_loop
async def periodic_sync_before_loop():
    await client.wait_until_ready()


@tasks.loop(seconds=5)
async def watch_sync_requests():
    global _last_handled_request_id
    req = await asyncio.to_thread(probe_db.get_meta, "sync_request_id")
    if not req:
        return
    req_id = req.get("value") or ""
    if not req_id or req_id == _last_handled_request_id:
        return
    _last_handled_request_id = req_id
    await sync_all_guilds(reason=f"manual_request:{req_id}")
    await asyncio.to_thread(probe_db.set_meta, "sync_completed_id", req_id)


@watch_sync_requests.before_loop
async def watch_sync_requests_before_loop():
    await client.wait_until_ready()


@client.event
async def on_ready():
    print(f"[probe_bot] 探針 Bot {client.user} 已上線！目前所在伺服器數：{len(client.guilds)}", flush=True)
    probe_db.init_db()
    if client.user is not None:
        await asyncio.to_thread(
            probe_db.set_meta,
            "probe_bot_user",
            f"{client.user} ({client.user.id})",
        )
    # 啟動時記下既有同步請求 ID，避免重複跑舊請求；接著立即執行一次完整同步
    existing_req = await asyncio.to_thread(probe_db.get_meta, "sync_request_id")
    if existing_req and existing_req.get("value"):
        global _last_handled_request_id
        _last_handled_request_id = existing_req["value"]

    await sync_all_guilds(reason="on_ready")

    if not periodic_sync.is_running():
        periodic_sync.start()
    if not watch_sync_requests.is_running():
        watch_sync_requests.start()


@client.event
async def on_guild_join(guild: discord.Guild):
    print(f"[probe_bot] 已加入新伺服器：「{guild.name}」({guild.id})", flush=True)
    async with _sync_lock:
        try:
            await sync_single_guild(guild)
        except Exception as err:
            print(f"[probe_bot] 新伺服器同步失敗 ({guild.id}): {err}", flush=True)


@client.event
async def on_guild_remove(guild: discord.Guild):
    print(f"[probe_bot] 已離開伺服器：「{guild.name}」({guild.id})，保留歷史成員快照。", flush=True)
    await asyncio.to_thread(probe_db.mark_guild_removed, guild.id)


@client.event
async def on_member_join(member: discord.Member):
    try:
        record = probe_db.extract_member_record(member)
        await asyncio.to_thread(
            probe_db.upsert_member,
            member.guild.id,
            member.guild.name,
            record,
            SOURCE_BOT,
        )
    except Exception as err:
        print(f"[probe_bot] on_member_join 寫入失敗 ({member.guild.id}/{member.id}): {err}", flush=True)


@client.event
async def on_member_remove(member: discord.Member):
    try:
        await asyncio.to_thread(probe_db.mark_member_left, member.guild.id, member.id)
    except Exception as err:
        print(f"[probe_bot] on_member_remove 寫入失敗 ({member.guild.id}/{member.id}): {err}", flush=True)


@client.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if before.display_name == after.display_name and str(before) == str(after):
        return
    try:
        record = probe_db.extract_member_record(after)
        await asyncio.to_thread(
            probe_db.upsert_member,
            after.guild.id,
            after.guild.name,
            record,
            SOURCE_BOT,
        )
    except Exception as err:
        print(f"[probe_bot] on_member_update 寫入失敗 ({after.guild.id}/{after.id}): {err}", flush=True)


def main() -> None:
    probe_db.init_db()
    token = _load_token()
    if not token:
        _standby_until_stopped()
        return

    try:
        client.run(token)
    except discord.PrivilegedIntentsRequired:
        print(
            "[probe_bot] 錯誤：探針 Bot 尚未開啟 Server Members Intent！"
            "請到 Discord Developer Portal -> Bot -> Privileged Gateway Intents 開啟 SERVER MEMBERS INTENT。",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
