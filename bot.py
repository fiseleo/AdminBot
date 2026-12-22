import discord
import csv
import datetime
import io
import re
import sys
import os
import audioop
import uuid
import unicodedata
import asyncio
import uvicorn
import psutil
from mcstatus import JavaServer
from discord.ext import commands, tasks
import DownloadStudent
import GuessStudent
import GuessRankSQL
import RandomLove
import FbLink
import probe_db
from caibing import cases as caibing_cases
from caibing import db as caibing_db
from caibing import engine as caibing_engine
from caibing import exams as caibing_exams
from caibing import llm as caibing_llm
from caibing.progress import LocalLLMProgress
from caibing import ui as caibing_ui
from court import db as court_db
from court import engine as court_engine
from court import ui as court_ui
from forensic import cases as forensic_cases
from forensic import db as forensic_db
from forensic import engine as forensic_engine
from forensic import exams as forensic_exams
from forensic import ui as forensic_ui
from webpanel import config as webpanel_config
from webpanel import db as webpanel_db
from webpanel import punish as webpanel_punish
from webpanel import attachments as webpanel_attachments
from webpanel.server import create_app

TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()

if not TOKEN and os.path.exists("TOKEN.txt"):
    with open("TOKEN.txt", "r") as f:
        TOKEN = f.read().strip()

if not TOKEN:
    print("No token found. Set the DISCORD_TOKEN environment variable or create TOKEN.txt")
    exit(1)

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
bot = discord.Bot(intents=intents)

MC_SERVER_HOST = os.environ.get("MC_SERVER_HOST", "").strip()
MC_SERVER_PORT = int(os.environ.get("MC_SERVER_PORT", "25565") or 25565)

# 儲存等待禁言的成員名單
pending_timeouts = {}
# 儲存猜謎遊戲狀態 {channel_id: {"answer": "Name"}}
active_games = {}
# 儲存猜病遊戲狀態 {channel_id: DiseaseGame}
active_disease_games: dict[int, caibing_engine.DiseaseGame] = {}
# 儲存法醫驗屍／法醫海龜湯遊戲狀態 {channel_id: ForensicGame}
active_forensic_games: dict[int, forensic_engine.ForensicGame] = {}
# 儲存醫療糾紛模擬器開庭狀態 {channel_id: CourtSession}
active_court_sessions: dict[int, court_engine.CourtSession] = {}
_admin_probe_sync_lock = asyncio.Lock()
should_restart = False
_BOT_OWNER_IDS: set[int] = set()


async def _is_bot_owner(user_id: int) -> bool:
    """驗證是否為 Bot 擁有者（Discord App 擁有者 / Team 成員，或 BOT_OWNER_IDS 環境變數）。"""
    env_ids: set[int] = set()
    raw_env = os.environ.get("BOT_OWNER_IDS", "").strip()
    for part in raw_env.replace(";", ",").split(","):
        digits = part.strip()
        if digits.isdigit():
            env_ids.add(int(digits))
    if user_id in env_ids:
        return True

    if not _BOT_OWNER_IDS:
        try:
            app_info = await bot.application_info()
            if getattr(app_info, "team", None):
                for m in app_info.team.members:
                    _BOT_OWNER_IDS.add(m.id)
            elif getattr(app_info, "owner", None):
                _BOT_OWNER_IDS.add(app_info.owner.id)
        except Exception as e:
            print(f"[whitelist] 取得 application_info 失敗: {e}")

    return user_id in _BOT_OWNER_IDS


def _ai_whitelist_blocked_msg(guild_id: int | None) -> str:
    if not guild_id:
        return "⛔ AI 遊戲（猜病／法醫）僅限在已開通白名單的 Discord 伺服器內遊玩，無法於私訊使用。"
    return (
        f"⛔ 此伺服器（ID: `{guild_id}`）尚未開通 AI 遊戲（猜病／法醫）白名單。\n"
        "如需開通，請由 Bot 擁有者執行 `/whitelist_add`。"
    )


def normalize_answer(text: str) -> str:
    """Normalize user input and answers so stylistic punctuation differences still match.
    英文會自動轉小寫，所以不區分大小寫。
    """
    normalized = unicodedata.normalize("NFKC", text or "")
    return normalized.strip().lower()

def get_user_language(locale: str) -> str:
    """根據用戶的 Discord 語言設定返回對應的語言代碼"""
    # Discord locale 對應表
    locale_map = {
        'zh-TW': 'tw',
        'zh-CN': 'tw',
        'ja': 'jp',
        'ko': 'kr',
        'en-US': 'en',
        'en-GB': 'en',
    }
    return locale_map.get(locale, 'en')  # 預設英文

def get_response_text(lang: str, key: str, **kwargs) -> str:
    """根據語言返回對應的回應文字"""
    texts = {
        'correct_answer': {
            'tw': '🎉 恭喜 {mention} 答對了！答案是 **{answer}**！\n獲得 **{points}** 分！(目前總分: {total}, 排名: #{rank})',
            'jp': '🎉 おめでとう {mention}！正解は **{answer}** です！\n**{points}** ポイント獲得！(総得点: {total}, ランキング: #{rank})',
            'kr': '🎉 축하합니다 {mention}！정답은 **{answer}** 입니다！\n**{points}** 점 획득！(총점: {total}, 순위: #{rank})',
            'en': '🎉 Congratulations {mention}! The answer is **{answer}**!\nYou earned **{points}** points! (Total: {total}, Rank: #{rank})',
        },
        'timeout': {
            'tw': '⏰ 時間到！遊戲結束。正確答案是 **{answer}**。',
            'jp': '⏰ 時間切れ！ゲーム終了。正解は **{answer}** でした。',
            'kr': '⏰ 시간 종료! 게임 끝. 정답은 **{answer}** 입니다.',
            'en': '⏰ Time\'s up! Game over. The correct answer was **{answer}**.',
        },
    }
    
    template = texts.get(key, {}).get(lang, texts.get(key, {}).get('en', ''))
    return template.format(**kwargs)

@bot.event
async def on_ready():
    print(f"{bot.user} 已上線!")
    GuessRankSQL.init_db()
    caibing_db.init_db()
    court_db.init_db()
    forensic_db.init_db()
    webpanel_db.init_db()
    probe_db.init_db()
    asyncio.create_task(_sync_adminbot_guilds())
    if not temp_voice_cleanup.is_running():
        temp_voice_cleanup.start()
    if not attachment_cleanup.is_running():
        attachment_cleanup.start()
    if not disease_game_cleanup.is_running():
        disease_game_cleanup.start()


async def _sync_single_admin_guild(guild: discord.Guild) -> dict[str, int]:
    """確保主 Bot 所在伺服器（群組 A）已完整載入成員並寫入共用 probe_members.db。"""
    if not guild.chunked:
        try:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=30.0)
        except Exception as err:
            print(f"同步本伺服器成員 chunk 失敗 ({guild.name} / {guild.id}): {err}")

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
            print(f"同步本伺服器 fetch_members 失敗 ({guild.name} / {guild.id}): {err}")

    records = [probe_db.extract_member_record(m) for m in members]
    return await asyncio.to_thread(
        probe_db.sync_guild_members,
        guild.id,
        guild.name,
        records,
        "admin",
    )


async def _sync_adminbot_guilds() -> None:
    async with _admin_probe_sync_lock:
        for guild in list(bot.guilds):
            try:
                await _sync_single_admin_guild(guild)
            except Exception as err:
                print(f"啟動同步伺服器失敗 ({guild.name} / {guild.id}): {err}")


@bot.listen()
async def on_member_join(member: discord.Member):
    try:
        record = probe_db.extract_member_record(member)
        await asyncio.to_thread(
            probe_db.upsert_member,
            member.guild.id,
            member.guild.name,
            record,
            "admin",
        )
    except Exception as err:
        print(f"記錄新成員至 probe_db 失敗 ({member.guild.id}/{member.id}): {err}")


@bot.listen()
async def on_member_remove(member: discord.Member):
    try:
        await asyncio.to_thread(probe_db.mark_member_left, member.guild.id, member.id)
    except Exception as err:
        print(f"標記成員離開 probe_db 失敗 ({member.guild.id}/{member.id}): {err}")


@tasks.loop(minutes=5)
async def disease_game_cleanup():
    """自動清理閒置逾時的猜病局與法醫局，避免長期佔用頻道。"""
    expired_ids = [
        cid for cid, game in list(active_disease_games.items())
        if game.status != "playing" or game.is_expired
    ]
    for cid in expired_ids:
        game = active_disease_games.pop(cid, None)
        if game is None or game.status != "playing":
            continue
        game.status = "gave_up"
        channel = bot.get_channel(cid)
        if channel is not None:
            try:
                await channel.send(
                    f"⏰ 超過 {caibing_engine.IDLE_TIMEOUT_MINUTES} 分鐘無互動，本場猜病自動結束。",
                    embed=caibing_ui.build_result_embed(game),
                )
                await caibing_ui.refresh_chart_message(channel, game)
            except discord.HTTPException:
                pass

    expired_forensic = [
        cid for cid, fgame in list(active_forensic_games.items())
        if fgame.status != "playing" or fgame.is_expired
    ]
    for cid in expired_forensic:
        fgame = active_forensic_games.pop(cid, None)
        if fgame is None or fgame.status != "playing":
            continue
        fgame.status = "gave_up"
        channel = bot.get_channel(cid)
        if channel is not None:
            try:
                await channel.send(
                    f"⏰ 超過 {forensic_engine.IDLE_TIMEOUT_MINUTES} 分鐘無互動，本場法醫專案自動結案。",
                    embed=forensic_ui.build_result_embed(fgame),
                )
                await forensic_ui.refresh_case_message(channel, fgame)
            except discord.HTTPException:
                pass

    expired_court = [
        cid for cid, csession in list(active_court_sessions.items())
        if csession.status != "in_session" or csession.is_expired
    ]
    for cid in expired_court:
        csession = active_court_sessions.pop(cid, None)
        if csession is None or csession.status != "in_session":
            continue
        csession.status = "cancelled"
        court_db.mark_trial_status(csession.case_id, "waiting")
        channel = bot.get_channel(cid)
        if channel is not None:
            try:
                await channel.send(
                    f"⏰ 超過 {court_engine.IDLE_TIMEOUT_MINUTES} 分鐘無互動，醫療糾紛案 `C{csession.case_id}` 自動休庭（可隨時以 `/court case_id:{csession.case_id}` 重開）。"
                )
                await court_ui.refresh_court_message(channel, csession)
            except discord.HTTPException:
                pass


@disease_game_cleanup.before_loop
async def disease_game_cleanup_before_loop():
    await bot.wait_until_ready()


@tasks.loop(hours=24)
async def attachment_cleanup():
    """定期清掉超過保留天數的圖片備份。"""
    try:
        result = await asyncio.to_thread(webpanel_attachments.cleanup_expired)
    except Exception as err:
        print(f"清理附件備份失敗: {err}")
        return
    if result["removed"]:
        print(f"已清除 {result['removed']} 個過期附件備份，更新 {result['rows']} 筆紀錄")


@tasks.loop(seconds=60)
async def temp_voice_cleanup():
    for row in webpanel_db.list_temp_voice_channels():
        guild = bot.get_guild(row["guild_id"])
        channel = guild.get_channel(row["channel_id"]) if guild else None
        if channel is None:
            webpanel_db.remove_temp_voice_channel(row["channel_id"])
            continue
        if len(channel.members) == 0:
            try:
                await channel.delete(reason="臨時語音頻道無人使用，自動清除")
            except Exception as err:
                print(f"刪除臨時語音頻道失敗: {err}")
            webpanel_db.remove_temp_voice_channel(row["channel_id"])


@temp_voice_cleanup.before_loop
async def temp_voice_cleanup_before_loop():
    await bot.wait_until_ready()


@bot.event
async def on_voice_state_update(member, before, after):
    if member.bot:
        return

    # 有人離開語音頻道時，如果那是一個臨時頻道且已經沒人，立刻清除
    if before.channel is not None and before.channel != after.channel:
        row = webpanel_db.get_temp_voice_channel(before.channel.id)
        if row and len(before.channel.members) == 0:
            try:
                await before.channel.delete(reason="臨時語音頻道無人使用，自動清除")
            except Exception as err:
                print(f"刪除臨時語音頻道失敗: {err}")
            webpanel_db.remove_temp_voice_channel(before.channel.id)

    if after.channel is None:
        return

    guild = member.guild
    hub_channel_id = webpanel_db.get_voice_hub_channel(guild.id)
    if hub_channel_id is None or after.channel.id != hub_channel_id:
        return

    existing = webpanel_db.get_temp_voice_channel_by_owner(guild.id, member.id)
    target_channel = guild.get_channel(existing["channel_id"]) if existing else None
    if existing and target_channel is None:
        webpanel_db.remove_temp_voice_channel(existing["channel_id"])

    if target_channel is None:
        hub_channel = guild.get_channel(hub_channel_id)
        category = hub_channel.category if hub_channel else None
        try:
            target_channel = await guild.create_voice_channel(
                f"{member.display_name} 的頻道",
                category=category,
                reason="成員加入觸發頻道，自動建立專屬語音頻道",
            )
        except Exception as err:
            print(f"自動建立語音頻道失敗: {err}")
            return
        webpanel_db.add_temp_voice_channel(target_channel.id, guild.id, member.id, member.display_name)

    try:
        await member.move_to(target_channel, reason="移動到自己的語音頻道")
    except Exception as err:
        print(f"移動成員到語音頻道失敗: {err}")


@bot.listen()
async def on_interaction(interaction: discord.Interaction):
    # NOTE: must use @bot.listen(), not @bot.event — discord.Bot's built-in
    # on_interaction calls process_application_commands() to route slash commands.
    # @bot.event would replace that default handler and break every slash command.
    if not interaction.is_component() or not (interaction.custom_id or "").startswith("roleclaim:"):
        return

    try:
        role_id = int(interaction.custom_id.split(":", 1)[1])
    except (IndexError, ValueError):
        return

    guild = interaction.guild
    member = interaction.user
    if guild is None or not isinstance(member, discord.Member):
        await interaction.response.send_message("這個功能只能在伺服器內使用。", ephemeral=True)
        return

    claimable_ids = {row["role_id"] for row in webpanel_db.list_claimable_roles(guild.id, enabled_only=True)}
    if role_id not in claimable_ids:
        await interaction.response.send_message("這個身分組目前不開放自助領取。", ephemeral=True)
        return

    role = guild.get_role(role_id)
    if role is None:
        await interaction.response.send_message("找不到這個身分組。", ephemeral=True)
        return

    try:
        if role in member.roles:
            await member.remove_roles(role, reason="使用者透過身分組選單取消")
            await interaction.response.send_message(f"已取消 **{role.name}**。", ephemeral=True)
        else:
            await member.add_roles(role, reason="使用者透過身分組選單領取")
            await interaction.response.send_message(f"已領取 **{role.name}**！", ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("機器人權限不足，無法變更身分組。", ephemeral=True)
    except Exception as err:
        print(f"處理身分組按鈕失敗: {err}")
        await interaction.response.send_message("發生錯誤，請稍後再試。", ephemeral=True)


@bot.event
async def on_application_command_error(ctx, error):
    if isinstance(error, commands.MissingRole):
        await ctx.respond("你沒有權限使用此指令 (需要 'admin' 身分組)。", ephemeral=True)
    else:
        raise error

@bot.slash_command(name="kick", description="踢出成員")
@commands.has_role("admin")
async def kick(ctx, member: discord.Member, reason: str = "無理由"):
    await member.kick(reason=reason)
    await ctx.respond(f"{member.mention} 已被踢出。理由: {reason}")

@bot.slash_command(name="ban", description="封鎖成員")
@commands.has_role("admin")
async def ban(ctx, member: discord.Member, reason: str = "無理由"):
    await member.ban(reason=reason)
    await ctx.respond(f"{member.mention} 已被封鎖。理由: {reason}")

@bot.slash_command(name="timeout", description="禁言成員 (分鐘) - 下次發言時生效")
@commands.has_role("admin")
async def timeout(ctx, member: discord.Member, minutes: int, reason: str = "無理由"):
    # 將成員加入等待禁言名單
    pending_timeouts[member.id] = {
        "minutes": minutes,
        "reason": reason
    }
    await ctx.respond(f"{member.mention} 將在下次發言時被禁言 {minutes} 分鐘。理由: {reason}")

@bot.slash_command(name="clear", description="清除訊息")
@commands.has_role("admin")
async def clear(ctx, amount: int):
    await ctx.channel.purge(limit=amount)
    await ctx.respond(f"已清除 {amount} 則訊息。", delete_after=3)
@bot.slash_command(name="clear_person", description="清除指定成員的訊息")
@commands.has_role("admin")
async def clear_person(ctx, member: discord.Member, amount: int):
    def is_member(m):
        return m.author == member

    deleted = await ctx.channel.purge(limit=amount, check=is_member)
    await ctx.respond(f"已清除 {len(deleted)} 則來自 {member.mention} 的訊息。", delete_after=3)

@bot.slash_command(name="clear_since_join", description="清除機器人加入伺服器後至今的所有訊息")
@commands.has_role("admin")
async def clear_since_join(ctx):
    joined_at = ctx.guild.me.joined_at
    if joined_at is None:
        await ctx.respond("無法取得機器人加入時間。", ephemeral=True)
        return

    # 訊息量可能很大，且超過 14 天的訊息需逐則刪除，先延遲回應避免互動逾時
    await ctx.defer(ephemeral=True)
    deleted = await ctx.channel.purge(limit=None, after=joined_at)
    await ctx.followup.send(
        f"已清除自 {discord.utils.format_dt(joined_at, 'F')} 以來的 {len(deleted)} 則訊息。",
        ephemeral=True,
    )


def _format_punish_settings(settings: dict) -> str:
    state = "✅ 已啟用" if settings["enabled"] else "⛔ 已停用"
    window = f"{settings['window_hours']} 小時內" if settings["window_hours"] else "累計 (不重置)"
    return (
        f"**發言懲罰系統**\n"
        f"狀態: {state}\n"
        f"發言上限: {settings['message_limit']} 則\n"
        f"禁言時間: {settings['timeout_hours']} 小時\n"
        f"計算方式: {window}\n"
        f"適用對象: 只有 `/punish_add` 加入名單的成員 (目前 {settings.get('target_count', 0)} 人)"
    )


@bot.slash_command(name="punish_config", description="設定發言次數懲罰系統 (超過次數自動禁言)")
@commands.has_role("admin")
async def punish_config(
    ctx,
    enabled: bool = discord.Option(bool, description="啟用或停用懲罰系統", default=None, required=False),
    limit: int = discord.Option(int, description="發言上限次數 (預設 10)", default=None, required=False, min_value=1),
    hours: int = discord.Option(int, description="禁言時數 (預設 24，最多 672)", default=None, required=False, min_value=1, max_value=672),
    window_hours: int = discord.Option(int, description="幾小時內計算，0 表示累計不重置", default=None, required=False, min_value=0),
):
    if enabled is None and limit is None and hours is None and window_hours is None:
        settings = webpanel_db.get_punish_settings(ctx.guild.id)
        settings["target_count"] = len(webpanel_db.list_punish_targets(ctx.guild.id))
        await ctx.respond(_format_punish_settings(settings), ephemeral=True)
        return

    settings = webpanel_db.set_punish_settings(
        ctx.guild.id,
        enabled=enabled,
        message_limit=limit,
        timeout_hours=hours,
        window_hours=window_hours,
    )
    settings["target_count"] = len(webpanel_db.list_punish_targets(ctx.guild.id))
    await ctx.respond("已更新設定。\n" + _format_punish_settings(settings), ephemeral=True)


@bot.slash_command(name="punish_status", description="查看發言次數 (不填成員則查看自己)")
async def punish_status(ctx, member: discord.Member = None):
    if ctx.guild is None:
        await ctx.respond("這個指令只能在伺服器內使用。", ephemeral=True)
        return

    target = member or ctx.author
    settings = webpanel_db.get_punish_settings(ctx.guild.id)
    if not settings["enabled"]:
        await ctx.respond("本伺服器目前未啟用發言懲罰系統。", ephemeral=True)
        return

    effective = webpanel_db.get_effective_punish_settings(ctx.guild.id, target.id)
    if effective is None:
        await ctx.respond(
            f"{target.mention} 不在發言限制名單內，可用 `/punish_add` 加入。", ephemeral=True
        )
        return

    if isinstance(target, discord.Member) and is_punish_exempt(target):
        await ctx.respond(f"{target.mention} 有管理權限，實際上不會被禁言。", ephemeral=True)
        return

    record = webpanel_db.get_message_count(ctx.guild.id, target.id)
    remaining = max(effective["message_limit"] - record["count"], 0)
    text = (
        f"{target.mention} 已發言 **{record['count']} / {effective['message_limit']}** 則，"
        f"還剩 **{remaining}** 則就會被禁言 {effective['timeout_hours']} 小時。"
    )
    if record.get("last_punished_at"):
        text += f"\n上次被自動禁言: {record['last_punished_at']} (UTC)"
    await ctx.respond(text, ephemeral=True)


@bot.slash_command(name="punish_add", description="把成員加入發言限制名單 (只有名單內的人會被禁言)")
@commands.has_role("admin")
async def punish_add(
    ctx,
    member: discord.Member,
    message_limit: int = discord.Option(int, description="這名成員的發言上限 (不填則用伺服器預設)", default=None, required=False, min_value=1),
    timeout_hours: int = discord.Option(int, description="禁言時數 (不填則用伺服器預設)", default=None, required=False, min_value=1, max_value=672),
    window_hours: int = discord.Option(int, description="幾小時內計算，0 表示累計不重置", default=None, required=False, min_value=0),
):
    if message_limit is not None and message_limit < 1:
        await ctx.respond("發言上限必須至少為 1。", ephemeral=True)
        return
    if timeout_hours is not None and not 1 <= timeout_hours <= 672:
        await ctx.respond("禁言時數必須介於 1 到 672 小時 (28 天)。", ephemeral=True)
        return
    if window_hours is not None and window_hours < 0:
        await ctx.respond("計算時間窗不可為負數。", ephemeral=True)
        return

    webpanel_db.add_punish_target(
        ctx.guild.id,
        member.id,
        str(member),
        message_limit=message_limit,
        timeout_hours=timeout_hours,
        window_hours=window_hours,
        added_by=str(ctx.author),
    )
    webpanel_db.reset_message_count(ctx.guild.id, member.id)
    effective = webpanel_db.get_effective_punish_settings(ctx.guild.id, member.id)

    settings = webpanel_db.get_punish_settings(ctx.guild.id)
    note = "" if settings["enabled"] else "\n⚠️ 發言懲罰系統目前為關閉狀態，需在管理面板啟用後才會生效。"
    if is_punish_exempt(member):
        note += "\n⚠️ 這名成員有管理權限，不會被自動禁言。"

    await ctx.respond(
        f"已把 {member.mention} 加入發言限制名單："
        f"上限 **{effective['message_limit']}** 則，超過禁言 **{effective['timeout_hours']}** 小時"
        + (f"，每 {effective['window_hours']} 小時重新計算" if effective["window_hours"] else "")
        + f"。{note}",
        ephemeral=True,
    )


@bot.slash_command(name="punish_remove", description="把成員移出發言限制名單")
@commands.has_role("admin")
async def punish_remove(ctx, member: discord.Member):
    if webpanel_db.remove_punish_target(ctx.guild.id, member.id):
        webpanel_db.reset_message_count(ctx.guild.id, member.id)
        await ctx.respond(f"已把 {member.mention} 移出發言限制名單。", ephemeral=True)
    else:
        await ctx.respond(f"{member.mention} 本來就不在名單內。", ephemeral=True)


@bot.slash_command(name="punish_list", description="查看發言限制名單")
@commands.has_role("admin")
async def punish_list(ctx):
    rows = webpanel_db.list_punish_targets(ctx.guild.id)
    if not rows:
        await ctx.respond("目前沒有任何成員被加入發言限制名單。", ephemeral=True)
        return

    lines = []
    for row in rows:
        member = ctx.guild.get_member(row["user_id"])
        name = member.display_name if member else (row["user_name"] or f"<@{row['user_id']}>")
        lines.append(
            f"**{name}** - {row['count']} / {row['message_limit']} 則，禁言 {row['timeout_hours']} 小時"
        )

    settings = webpanel_db.get_punish_settings(ctx.guild.id)
    embed = discord.Embed(
        title="📋 發言限制名單",
        description="\n".join(lines),
        color=discord.Color.orange(),
    )
    if not settings["enabled"]:
        embed.set_footer(text="⚠️ 發言懲罰系統目前為關閉狀態")
    await ctx.respond(embed=embed, ephemeral=True)


@bot.slash_command(name="punish_reset", description="重置成員的發言次數")
@commands.has_role("admin")
async def punish_reset(ctx, member: discord.Member):
    webpanel_db.reset_message_count(ctx.guild.id, member.id)
    await ctx.respond(f"已重置 {member.mention} 的發言次數。", ephemeral=True)


@bot.slash_command(name="punish_ranking", description="查看名單成員的發言次數排行")
@commands.has_role("admin")
async def punish_ranking(ctx):
    rows = webpanel_db.list_punish_targets(ctx.guild.id)[:10]
    if not rows:
        await ctx.respond("目前沒有任何成員被加入發言限制名單。", ephemeral=True)
        return

    lines = []
    for row in rows:
        member = ctx.guild.get_member(row["user_id"])
        name = member.display_name if member else (row["user_name"] or f"<@{row['user_id']}>")
        lines.append(f"**{name}** - {row['count']} / {row['message_limit']}")

    embed = discord.Embed(
        title="📊 發言次數統計",
        description="\n".join(lines),
        color=discord.Color.orange(),
    )
    await ctx.respond(embed=embed, ephemeral=True)


@bot.slash_command(name="lurkers", description="查看潛水名單 (超過指定天數沒有發言的成員)")
@commands.has_role("admin")
async def lurkers(
    ctx,
    days: int = discord.Option(int, description="幾天內沒發言算潛水 (預設 30)", default=30, required=False, min_value=1, max_value=3650),
):
    await ctx.defer(ephemeral=True)

    now = datetime.datetime.utcnow()
    cutoff = now - datetime.timedelta(days=days)
    cutoff_iso = cutoff.isoformat()
    last_times = webpanel_db.last_message_times(ctx.guild.id)

    entries = []
    for member in ctx.guild.members:
        if member.bot:
            continue
        # 加入時間還不到指定天數的新成員不算潛水
        if member.joined_at and member.joined_at.replace(tzinfo=None) > cutoff:
            continue
        last_at = last_times.get(member.id)
        if last_at and last_at >= cutoff_iso:
            continue
        entries.append((last_at or "", member))

    # 從沒發言的排最前面，其次是最久沒發言的
    entries.sort(key=lambda item: item[0])

    if not entries:
        await ctx.followup.send(f"最近 {days} 天內所有成員都有發言，沒有潛水的人 🎉", ephemeral=True)
        return

    lines = []
    for last_at, member in entries:
        if last_at:
            last_dt = datetime.datetime.fromisoformat(last_at).replace(tzinfo=datetime.timezone.utc)
            lines.append(f"{member.mention} - 最後發言 {discord.utils.format_dt(last_dt, 'R')}")
        else:
            lines.append(f"{member.mention} - 沒有發言紀錄")

    note = ""
    first_at = webpanel_db.first_message_time(ctx.guild.id)
    if first_at is None or first_at > cutoff_iso:
        note = "⚠️ 訊息紀錄不足指定天數，「沒有發言紀錄」的成員可能在紀錄開始前有發言過。"

    title = f"🤿 潛水名單 ({len(entries)} 人，{days} 天內未發言)"
    description = "\n".join(lines)
    if len(description) <= 4000:
        embed = discord.Embed(title=title, description=description, color=discord.Color.blue())
        if note:
            embed.set_footer(text=note)
        await ctx.followup.send(embed=embed, ephemeral=True)
        return

    # 名單太長塞不進 embed，改成文字檔
    file_lines = []
    for last_at, member in entries:
        file_lines.append(f"{member.display_name} ({member}, {member.id}) - {last_at or '沒有發言紀錄'}")
    content = "\n".join(file_lines)
    if note:
        content = note + "\n\n" + content
    file = discord.File(io.BytesIO(content.encode("utf-8")), filename=f"lurkers_{days}d.txt")
    await ctx.followup.send(f"{title}\n名單太長，改以檔案附上 (時間為 UTC)。", file=file, ephemeral=True)


def _parse_guild_id(raw: str) -> int | None:
    text = (raw or "").strip()
    if text.isdigit():
        return int(text)
    match = re.search(r"(\d{15,22})", text)
    return int(match.group(1)) if match else None


def _format_iso_dt(iso_str: str | None, style: str = "R") -> str:
    if not iso_str:
        return "未知"
    try:
        dt = datetime.datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return discord.utils.format_dt(dt, style)
    except ValueError:
        return iso_str


async def _probe_guild_autocomplete(ctx: discord.AutocompleteContext):
    query = (ctx.value or "").strip().lower()
    current_guild_id = getattr(ctx.interaction, "guild_id", None)
    try:
        guilds = await asyncio.to_thread(probe_db.list_guilds, current_guild_id)
    except Exception:
        return []

    choices = []
    for g in guilds:
        gid_str = str(g["guild_id"])
        gname = g["guild_name"] or gid_str
        if query and query not in gname.lower() and query not in gid_str:
            continue
        status_tag = f"🟢 {g['human_count']}人" if g.get("bot_present") else f"⚠️快照 {g['human_count']}人"
        label = f"{gname} ({gid_str}) [{status_tag}]"
        choices.append(discord.OptionChoice(name=label[:100], value=gid_str))
        if len(choices) >= 25:
            break
    return choices


def _build_mutual_csv(rows: list[dict]) -> io.BytesIO:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "user_id",
            "username",
            "guild_a_display_name",
            "guild_b_display_name",
            "guild_a_joined_at_utc",
            "guild_b_joined_at_utc",
            "account_created_at_utc",
            "in_target_guild",
            "target_left_at_utc",
            "is_bot",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r["user_id"],
                r["a_username"] or r["b_username"] or "",
                r["a_display_name"] or "",
                r["b_display_name"] or "",
                r["a_joined_at"] or "",
                r["b_joined_at"] or "",
                r["created_at"] or "",
                "yes" if r["b_in_guild"] else "no",
                r["b_left_at"] or "",
                "yes" if r["is_bot"] else "no",
            ]
        )
    # 加上 UTF-8 BOM，方便直接用 Excel 開啟不亂碼
    return io.BytesIO(buf.getvalue().encode("utf-8-sig"))


@bot.slash_command(
    name="mutual_members",
    description="查詢本伺服器與目標伺服器（由探針 Bot 同步）的重疊成員名單",
)
@commands.has_role(webpanel_config.ADMIN_ROLE_NAME)
async def mutual_members(
    ctx,
    target_guild: str = discord.Option(
        str,
        description="選擇目標伺服器（或直接貼上目標伺服器 ID）",
        autocomplete=_probe_guild_autocomplete,
    ),
    include_bots: bool = discord.Option(
        bool,
        description="是否包含 Bot 帳號（預設不含）",
        default=False,
        required=False,
    ),
    include_left: bool = discord.Option(
        bool,
        description="是否包含曾待過目標伺服器但已離開的成員（預設不含）",
        default=False,
        required=False,
    ),
    export_csv: bool = discord.Option(
        bool,
        description="同時匯出 CSV 名單檔案（方便留存或批次處理）",
        default=False,
        required=False,
    ),
):
    if ctx.guild is None:
        await ctx.respond("這個指令只能在伺服器內使用。", ephemeral=True)
        return

    target_guild_id = _parse_guild_id(target_guild)
    if target_guild_id is None:
        await ctx.respond(
            "❌ 無法解析目標伺服器 ID，請從自動補全清單選擇或直接輸入純數字伺服器 ID。",
            ephemeral=True,
        )
        return

    if target_guild_id == ctx.guild.id:
        await ctx.respond("❌ 目標伺服器不能與本伺服器相同。", ephemeral=True)
        return

    await ctx.defer(ephemeral=True)

    # 先將本伺服器（群組 A）最新成員寫入共用資料庫，再以 SQL INNER JOIN 比對
    a_stats = await _sync_single_admin_guild(ctx.guild)
    target_meta = await asyncio.to_thread(probe_db.get_guild, target_guild_id)

    if target_meta is None:
        available = await asyncio.to_thread(probe_db.list_guilds, ctx.guild.id)
        if available:
            hint_lines = [
                f"- **{g['guild_name']}** (`{g['guild_id']}`)｜{g['human_count']} 人"
                for g in available[:10]
            ]
            hint = "\n目前資料庫中已同步的目標伺服器：\n" + "\n".join(hint_lines)
        else:
            hint = (
                "\n目前資料庫內還沒有任何其他伺服器的資料。\n"
                "請確認 `.env` 已填入 `PROBE_DISCORD_TOKEN`、探針 Bot 已開啟 **Server Members Intent**，"
                "且已被邀請進入目標伺服器（可用 `/probe_guilds` 確認狀態）。"
            )
        await ctx.followup.send(
            f"❌ 資料庫中找不到目標伺服器 `{target_guild_id}` 的同步資料。{hint}",
            ephemeral=True,
        )
        return

    rows = await asyncio.to_thread(
        probe_db.find_overlapping_members,
        ctx.guild.id,
        target_guild_id,
        include_bots=include_bots,
        include_left_target=include_left,
    )

    presence_text = (
        "🟢 探針仍在目標伺服器內"
        if target_meta.get("bot_present")
        else "⚠️ 探針已不在目標伺服器內（以下為最後快照）"
    )
    target_synced_rel = _format_iso_dt(target_meta.get("last_synced_at"), "R")
    target_synced_full = _format_iso_dt(target_meta.get("last_synced_at"), "f")
    a_count = a_stats["total"] if include_bots else a_stats["humans"]
    b_count = target_meta["member_count"] if include_bots else target_meta["human_count"]

    header = (
        f"**目標伺服器**：{target_meta['guild_name']} (`{target_guild_id}`)\n"
        f"**探針狀態**：{presence_text}\n"
        f"**目標最後同步**：{target_synced_rel}（{target_synced_full}）\n"
        f"**比對規模**：本伺服器 {a_count} 人 ∩ 目標伺服器 {b_count} 人 → **重疊 {len(rows)} 人**"
    )

    if not rows:
        embed = discord.Embed(
            title="🔍 跨群重疊成員查詢結果",
            description=header + "\n\n✅ 本伺服器目前沒有與目標伺服器重疊的成員。",
            color=discord.Color.green(),
        )
        await ctx.followup.send(embed=embed, ephemeral=True)
        return

    lines = []
    for idx, r in enumerate(rows, 1):
        uid = r["user_id"]
        a_name = r["a_display_name"] or r["a_username"] or str(uid)
        b_name = r["b_display_name"] or r["b_username"] or ""
        alias_note = f"（目標群暱稱：{b_name}）" if b_name and b_name != a_name else ""
        left_tag = " `[已離開目標群]`" if not r["b_in_guild"] else ""
        bot_tag = " `[BOT]`" if r["is_bot"] else ""
        joined_rel = _format_iso_dt(r["a_joined_at"], "d")
        lines.append(
            f"{idx}. <@{uid}> `{r['a_username']}` (`{uid}`){alias_note}{left_tag}{bot_tag}｜本群加入：{joined_rel}"
        )

    csv_filename = f"mutual_{ctx.guild.id}_{target_guild_id}.csv"
    body = "\n".join(lines)
    full_desc = f"{header}\n\n{body}"

    if len(full_desc) <= 3900:
        embed = discord.Embed(
            title=f"🚨 跨群重疊成員名單（共 {len(rows)} 人）",
            description=full_desc,
            color=discord.Color.red(),
        )
        embed.set_footer(text="資料來源：共用 SQLite INNER JOIN｜如需匯出 CSV 請將 export_csv 設為 True")
        if export_csv:
            csv_file = discord.File(_build_mutual_csv(rows), filename=csv_filename)
            await ctx.followup.send(embed=embed, file=csv_file, ephemeral=True)
        else:
            await ctx.followup.send(embed=embed, ephemeral=True)
        return

    # 名單太長時，在 Embed 顯示前幾筆預覽並自動附上完整 CSV 檔
    preview_lines = []
    budget = 3500 - len(header)
    used = 0
    for ln in lines:
        if used + len(ln) + 1 > budget:
            break
        preview_lines.append(ln)
        used += len(ln) + 1

    omitted = len(rows) - len(preview_lines)
    preview_text = (
        f"{header}\n\n"
        + "\n".join(preview_lines)
        + f"\n\n…其餘 **{omitted}** 人已完整匯出至附件 CSV。"
    )
    embed = discord.Embed(
        title=f"🚨 跨群重疊成員名單（共 {len(rows)} 人）",
        description=preview_text,
        color=discord.Color.red(),
    )
    embed.set_footer(text="名單過長，已自動附上完整 CSV 檔案（UTF-8 BOM，可用 Excel 直接開啟）")
    csv_file = discord.File(_build_mutual_csv(rows), filename=csv_filename)
    await ctx.followup.send(embed=embed, file=csv_file, ephemeral=True)


@bot.slash_command(
    name="probe_guilds",
    description="查看探針 Bot 狀態與所有已同步至共用資料庫的伺服器清單",
)
@commands.has_role(webpanel_config.ADMIN_ROLE_NAME)
async def probe_guilds(ctx):
    await ctx.defer(ephemeral=True)

    probe_user = await asyncio.to_thread(probe_db.get_meta, "probe_bot_user")
    probe_hb = await asyncio.to_thread(probe_db.get_meta, "probe_last_heartbeat")
    guilds = await asyncio.to_thread(probe_db.list_guilds)

    if probe_user:
        hb_str = _format_iso_dt(probe_hb["updated_at"], "R") if probe_hb else "尚無同步紀錄"
        probe_status = f"🟢 已連線過：`{probe_user['value']}`｜最後同步：{hb_str}"
    else:
        probe_status = (
            "⚪ 尚未收到探針 Bot 回報\n"
            "請確認 `.env` 已設定 `PROBE_DISCORD_TOKEN` 並啟動 `probebot` 容器。"
        )

    if not guilds:
        desc = f"**探針 Bot 狀態**\n{probe_status}\n\n目前資料庫尚無任何已同步的伺服器。"
    else:
        lines = []
        for g in guilds:
            is_current = ctx.guild is not None and g["guild_id"] == ctx.guild.id
            cur_tag = "（本伺服器）" if is_current else ""
            present_icon = "🟢" if g.get("bot_present") else "⚠️ 已離開(快照)"
            synced_rel = _format_iso_dt(g.get("last_synced_at"), "R")
            lines.append(
                f"{present_icon} **{g['guild_name']}**{cur_tag}\n"
                f"　ID: `{g['guild_id']}`｜人數: {g['human_count']} 人（含 Bot 共 {g['member_count']}）｜"
                f"來源: `{g['source_bot']}`｜更新: {synced_rel}"
            )
        desc = f"**探針 Bot 狀態**\n{probe_status}\n\n**已同步伺服器（{len(guilds)}）**\n" + "\n".join(lines)

    embed = discord.Embed(
        title="🛰️ 探針 Bot 與共用資料庫狀態",
        description=desc[:4000],
        color=discord.Color.blurple(),
    )
    await ctx.followup.send(embed=embed, ephemeral=True)


@bot.slash_command(
    name="probe_sync",
    description="立即重新同步本伺服器，並通知探針 Bot 立即刷新目標伺服器成員名單",
)
@commands.has_role(webpanel_config.ADMIN_ROLE_NAME)
async def probe_sync(ctx):
    if ctx.guild is None:
        await ctx.respond("這個指令只能在伺服器內使用。", ephemeral=True)
        return

    await ctx.defer(ephemeral=True)
    a_stats = await _sync_single_admin_guild(ctx.guild)
    req_id = await asyncio.to_thread(probe_db.request_probe_sync, str(ctx.author))

    probe_user = await asyncio.to_thread(probe_db.get_meta, "probe_bot_user")
    if not probe_user:
        await ctx.followup.send(
            f"✅ 已重新同步本伺服器 **{ctx.guild.name}**（{a_stats['humans']} 位成員，含 Bot 共 {a_stats['total']}）。\n"
            "⚠️ 尚未偵測到探針 Bot 上線，請確認 `.env` 已填入 `PROBE_DISCORD_TOKEN` 並重啟 `probebot` 容器。",
            ephemeral=True,
        )
        return

    # 探針 Bot 每 5 秒輪詢一次同步請求，最多等 15 秒回報結果
    completed = False
    for _ in range(10):
        await asyncio.sleep(1.5)
        done_meta = await asyncio.to_thread(probe_db.get_meta, "sync_completed_id")
        if done_meta and done_meta.get("value") == req_id:
            completed = True
            break

    if completed:
        guilds = await asyncio.to_thread(probe_db.list_guilds, ctx.guild.id)
        summary = "\n".join(
            f"- **{g['guild_name']}** (`{g['guild_id']}`)：{g['human_count']} 人"
            for g in guilds[:10]
        ) or "（探針 Bot 目前尚未加入其他伺服器）"
        await ctx.followup.send(
            f"✅ 本伺服器（{a_stats['humans']} 人）與探針 Bot 皆已同步完成！\n"
            f"目標伺服器清單：\n{summary}",
            ephemeral=True,
        )
    else:
        await ctx.followup.send(
            f"✅ 已完成本伺服器同步（{a_stats['humans']} 人），並已向探針 Bot 送出立即同步請求。\n"
            "若目標伺服器人數較多，探針 Bot 仍在背景掃描中，稍候幾秒可用 `/probe_guilds` 查看最新同步時間。",
            ephemeral=True,
        )


is_punish_exempt = webpanel_punish.is_exempt


async def handle_punish_quota(message):
    """只統計被指令加入名單的成員，超過上限就自動禁言。"""
    settings = webpanel_db.get_punish_settings(message.guild.id)
    if not settings["enabled"]:
        return

    member = message.author
    if not isinstance(member, discord.Member) or is_punish_exempt(member):
        return

    # 沒有被 /punish_add 指定的人不受限制
    settings = webpanel_db.get_effective_punish_settings(message.guild.id, member.id)
    if settings is None:
        return

    limit = settings["message_limit"]
    hours = settings["timeout_hours"]
    count = webpanel_db.bump_message_count(message.guild.id, member.id, settings["window_hours"])
    if count < limit:
        return

    # 先歸零，禁言結束後重新開始計算，避免解禁後每則訊息都再被禁言
    webpanel_db.reset_message_count(message.guild.id, member.id, punished=True)

    reason = f"發言次數達到上限 ({limit} 則)，自動禁言 {hours} 小時"
    try:
        await member.timeout_for(datetime.timedelta(hours=hours), reason=reason)
    except discord.Forbidden:
        print(f"自動禁言失敗 (權限不足): {member}")
        return
    except Exception as err:
        print(f"自動禁言時發生錯誤: {err}")
        return

    try:
        await message.channel.send(
            f"🔇 {member.mention} 發言已達 {limit} 則上限，禁言 {hours} 小時。",
            delete_after=30,
        )
    except discord.HTTPException:
        pass


async def handle_fb_links(message):
    """把 FB share 連結換成乾淨、可預覽的貼文 / Reel 連結。"""
    mapping = await FbLink.clean_links(message.content)
    if not mapping:
        return

    new_content = message.content
    for original, cleaned in mapping.items():
        new_content = new_content.replace(original, cleaned)

    # 有附件時不刪原訊息，只回覆乾淨連結
    if not message.attachments:
        try:
            await message.delete()
        except discord.HTTPException as err:
            print(f"FB 連結原訊息刪除失敗，改用回覆: {err}")
        else:
            await message.channel.send(
                f"**{message.author.display_name}**：{new_content}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

    await message.reply(
        "\n".join(mapping.values()),
        mention_author=False,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    try:
        await message.edit(suppress=True)
    except discord.HTTPException:
        pass


@bot.event
async def on_message(message):
    if message.author.bot:
        return

    if (
        message.guild is not None
        and message.author.id not in pending_timeouts
        and FbLink.URL_RE.search(message.content or "")
    ):
        asyncio.create_task(handle_fb_links(message))

    if message.guild is not None:
        try:
            saved = await webpanel_attachments.backup_message_attachments(message)
            webpanel_db.log_message(message, attachments=saved)
        except Exception as err:
            print(f"記錄訊息失敗: {err}")

        try:
            await handle_punish_quota(message)
        except Exception as err:
            print(f"處理發言次數懲罰失敗: {err}")

    # 檢查是否在等待禁言名單中
    if message.author.id in pending_timeouts:
        try:
            # 取得禁言設定
            timeout_info = pending_timeouts.pop(message.author.id)
            minutes = timeout_info["minutes"]
            reason = timeout_info["reason"]

            # 刪除觸發的訊息
            await message.delete()

            # 執行禁言
            duration = datetime.timedelta(minutes=minutes)
            await message.author.timeout_for(duration, reason=reason)
            
            await message.channel.send(f"{message.author.mention} 剛才試圖發言，現已被禁言 {minutes} 分鐘。理由: {reason}", delete_after=10)
        except discord.Forbidden:
            print("不能禁言管理員 (或權限不足)")
            await message.channel.send("❌ 無法禁言該成員，可能是因為對方是管理員或權限比機器人高。", delete_after=5)
        except Exception as e:
            print(f"執行延遲禁言時發生錯誤: {e}")
            
    # 檢查猜謎遊戲答案
    if message.channel.id in active_games:
        game_data = active_games[message.channel.id]
        
        # 檢查是否超時
        if datetime.datetime.now() > game_data["end_time"]:
            # 使用遊戲儲存的語言設定（開始遊戲時記錄）
            user_lang = game_data.get('language', 'tw')  # 預設中文
            timeout_text = get_response_text(
                user_lang,
                'timeout',
                answer=game_data['answer']
            )
            await message.channel.send(timeout_text)
            active_games.pop(message.channel.id, None)
            return

        correct_answer = game_data["answer"]
        all_aliases = game_data.get("aliases", [correct_answer])
        normalized_answers = game_data.get("normalized_answers") or {normalize_answer(correct_answer)}
        
        user_input_normalized = normalize_answer(message.content)
        if user_input_normalized in normalized_answers:
            # 找出用戶使用的是哪個語言的答案
            matched_answer = correct_answer
            for alias in all_aliases:
                if normalize_answer(alias) == user_input_normalized:
                    matched_answer = alias
                    break
            
            # 計算分數
            difficulty = game_data.get("difficulty", "Normal")
            points_map = {
                "Normal": 1,
                "Hard": 1.5,
                "Very Hard": 3,
                "HardCore": 4,
                "Extreme": 5,
                "Insane": 6,
            }

            if difficulty in {"Torment", "Lunatic"}:
                start_time: datetime.datetime = game_data.get("start_time", datetime.datetime.now())
                elapsed_minutes = (datetime.datetime.now() - start_time).total_seconds() / 60

                if difficulty == "Torment":
                    if elapsed_minutes <= 5:
                        points = 5
                    elif elapsed_minutes <= 15:
                        points = 10
                    else:
                        points = 10
                else:  # Lunatic
                    if elapsed_minutes <= 5:
                        points = 8
                    elif elapsed_minutes <= 10:
                        points = 12
                    elif elapsed_minutes <= 20:
                        points = 20
                    else:
                        points = 20
            else:
                points = points_map.get(difficulty, 1)
            
            # 更新資料庫
            GuessRankSQL.add_score(message.author.id, message.author.name, points)
            
            # 取得最新排名
            rank, total_score = GuessRankSQL.get_user_rank(message.author.id)
            
            # 使用遊戲儲存的語言設定（開始遊戲時記錄的指令執行者語言）
            user_lang = game_data.get('language', 'tw')  # 預設中文
            response_text = get_response_text(
                user_lang,
                'correct_answer',
                mention=message.author.mention,
                answer=matched_answer,
                points=points,
                total=total_score,
                rank=rank
            )

            file_to_send = None
            full_image_path = game_data.get("image_path")
            if full_image_path and os.path.exists(full_image_path):
                try:
                    file_to_send = discord.File(full_image_path, filename=os.path.basename(full_image_path))
                except Exception as err:
                    print(f"載入完整立繪失敗: {err}")

            if file_to_send:
                await message.reply(content=response_text, file=file_to_send)
            else:
                await message.reply(response_text)
            # 遊戲結束，移除狀態
            active_games.pop(message.channel.id, None)

    # 檢查猜病遊戲問診或打字開檢查／法醫／醫療糾紛法庭
    if message.channel.id in active_disease_games:
        await handle_disease_message(message)
    elif message.channel.id in active_forensic_games:
        await handle_forensic_message(message)
    elif message.channel.id in active_court_sessions:
        await handle_court_message(message)


async def handle_disease_message(message: discord.Message):
    """處理猜病進行中的頻道訊息：需 @機器人（或回覆機器人訊息）才觸發問診、開檢查、手術或直接猜病名。"""
    game = active_disease_games.get(message.channel.id)
    if game is None or game.status != "playing":
        return

    if bot.user is None or bot.user not in message.mentions:
        return

    content = re.sub(rf"<@!?{bot.user.id}>", "", message.content or "").strip()
    if not content or content.startswith("/"):
        return

    if game.is_expired:
        active_disease_games.pop(message.channel.id, None)
        game.status = "gave_up"
        await message.channel.send(
            f"⏰ 超過 {caibing_engine.IDLE_TIMEOUT_MINUTES} 分鐘無互動，本場猜病自動結束。",
            embed=caibing_ui.build_result_embed(game),
        )
        await caibing_ui.refresh_chart_message(message.channel, game)
        return

    if len(content) > 200:
        await message.reply("一次問診最多 200 字喔，精簡一點再問病人吧！", mention_author=False, delete_after=10)
        return

    blocked_msg = caibing_ui.format_sanction_block_message(
        message.author.id, clinic_mode=game.clinic_mode
    )
    if blocked_msg:
        await message.reply(blocked_msg, mention_author=False, delete_after=25)
        return

    async with game.lock:
        if game.status != "playing":
            return

        # 1. 先偵測是不是純開檢查的關鍵字（如「血液常規、胸部X光」、「CBC」、「肝臟病理切片」）
        detected_exams = caibing_exams.detect_typed_exams(content)
        if detected_exams:
            async with message.channel.typing():
                try:
                    async with LocalLLMProgress(reply_to=message, label="開立檢查報告中"):
                        results = await caibing_engine.order_exams(game, detected_exams)
                except caibing_llm.LLMError as err:
                    await message.reply(f"❌ 開檢查失敗：{err}", mention_author=False)
                    return

            game.record_participant(
                message.author.id,
                message.author.display_name,
                message.author.mention,
                exams_count=len(results),
            )
            embeds, files = caibing_ui.build_exam_report_payload(
                game, results, message.author.display_name
            )
            await message.reply(
                embeds=embeds,
                files=files,
                mention_author=False,
            )
            await caibing_ui.refresh_chart_message(message.channel, game)
            return

        missing_site_hint = caibing_exams.detect_missing_site_prompt(content)
        if missing_site_hint:
            await message.reply(missing_site_hint, mention_author=False, delete_after=25)
            return

        # 1.5 直接打字命中正確診斷即可直接通關（免按「下診斷」按鈕；猜錯不扣診斷次數）
        matched_diag = await caibing_engine.try_direct_correct_diagnosis(game, content)
        if matched_diag:
            active_disease_games.pop(message.channel.id, None)
            settled = caibing_ui.settle_game_records(
                game,
                primary_user_id=message.author.id,
                primary_name=message.author.display_name,
                primary_mention=message.author.mention,
            )
            result_embed = caibing_ui.build_result_embed(
                game,
                actor_mention=message.author.mention,
                points=int(settled["points"]),
                bonuses=list(settled["bonuses"]),
                rank=settled["rank"],  # type: ignore[arg-type]
                total_score=settled["total_score"],  # type: ignore[arg-type]
                assist_mentions=list(settled["assist_mentions"]),
                hippocratic=settled.get("hippocratic"),  # type: ignore[arg-type]
                parole_updates=settled.get("parole_updates"),  # type: ignore[arg-type]
            )
            await message.reply(embed=result_embed, mention_author=False)
            await caibing_ui.refresh_chart_message(message.channel, game)
            return

        # 2. 一般問診（含自然語言手術／處置、@tag 人動刀同意書與後果判定，問診次數無上限）
        tagged_surgeons: list[dict[str, object]] = []
        skipped_sanctioned: list[str] = []
        clean_content = content
        for m in message.mentions:
            if m.bot or m.id == bot.user.id or m.id == message.author.id:
                continue
            clean_content = re.sub(rf"<@!?{m.id}>", f"{m.display_name} 醫師", clean_content)
            if caibing_ui.format_sanction_block_message(m.id, clinic_mode=game.clinic_mode):
                skipped_sanctioned.append(m.display_name)
                continue
            if all(int(s["user_id"]) != m.id for s in tagged_surgeons):
                tagged_surgeons.append(
                    {
                        "user_id": m.id,
                        "display_name": m.display_name,
                        "mention": m.mention,
                    }
                )
        tagged_surgeons = tagged_surgeons[:4]

        # 若點名的執刀醫師全都在服刑／吊照中，直接提醒而不擅自開刀
        if not tagged_surgeons and skipped_sanctioned and caibing_engine._SURGERY_INTENT_RE.search(clean_content):
            await message.reply(
                f"⚠️ 你點名的 **{'、'.join(skipped_sanctioned)}** 目前正處於入獄服刑或吊銷執照期間，無法在此診間接刀喔！",
                mention_author=False,
                delete_after=20,
            )
            return

        # 若玩家在聊天室 @tag 別人一起開刀／動刀／處置，先發出執刀同意書，必須被 tag 者按「✅ 同意接刀」才進手術室！
        if tagged_surgeons and caibing_engine._SURGERY_INTENT_RE.search(clean_content):
            consent_view = caibing_ui.SurgeryConsentView(
                game,
                active_disease_games,
                guild_id=message.guild.id if message.guild else game.guild_id or 0,
                orderer_id=message.author.id,
                orderer_name=message.author.display_name,
                orderer_mention=message.author.mention,
                order_text=clean_content,
                surgeons=tagged_surgeons,
            )
            ping_str = " ".join(str(s["mention"]) for s in tagged_surgeons)
            await message.reply(
                content=f"🩸 {ping_str}，{message.author.mention} 點名你幫忙動刀「**{clean_content}**」！必須你點「✅ 同意接刀」才會開刀喔！",
                embed=consent_view.build_embed(),
                view=consent_view,
                mention_author=False,
            )
            return

        async with message.channel.typing():
            try:
                async with LocalLLMProgress(reply_to=message, label="病人回應中"):
                    turn = await caibing_engine.ask_patient(
                        game,
                        clean_content,
                        message.author.display_name,
                    )
            except caibing_llm.LLMError as err:
                await message.reply(f"❌ {err}", mention_author=False)
                return

        game.record_participant(
            message.author.id,
            message.author.display_name,
            message.author.mention,
            questions=1,
            interventions=1 if turn.action_taken else 0,
        )
        reply_embed = caibing_ui.build_patient_reply_embed(
            game, message.author.display_name, clean_content, turn
        )
        if turn.died:
            active_disease_games.pop(message.channel.id, None)
            settled = caibing_ui.settle_game_records(
                game,
                primary_user_id=message.author.id,
                primary_name=message.author.display_name,
                primary_mention=message.author.mention,
            )
            death_embed = caibing_ui.build_result_embed(
                game,
                actor_mention=message.author.mention,
                death_surgeon_mentions=list(settled["death_surgeon_mentions"]),
                hippocratic=settled.get("hippocratic"),  # type: ignore[arg-type]
            )
            guild_id = message.guild.id if message.guild else game.guild_id or 0
            transfer_view = caibing_ui.build_death_transfer_view(
                game,
                guild_id,
                message.author.id,
                message.author.display_name,
            )
            if transfer_view is not None:
                await message.reply(
                    embeds=[reply_embed, death_embed],
                    view=transfer_view,
                    mention_author=False,
                )
            else:
                await message.reply(embeds=[reply_embed, death_embed], mention_author=False)
            caibing_ui.schedule_death_notify(
                message.channel,
                game,
                guild_id,
                message.author.id,
                message.author.display_name,
            )
        elif turn.cured:
            active_disease_games.pop(message.channel.id, None)
            settled = caibing_ui.settle_game_records(
                game,
                primary_user_id=message.author.id,
                primary_name=message.author.display_name,
                primary_mention=message.author.mention,
            )
            result_embed = caibing_ui.build_result_embed(
                game,
                actor_mention=message.author.mention,
                points=int(settled["points"]),
                bonuses=list(settled["bonuses"]),
                rank=settled["rank"],  # type: ignore[arg-type]
                total_score=settled["total_score"],  # type: ignore[arg-type]
                assist_mentions=list(settled["assist_mentions"]),
                surgeon_assist_mentions=list(settled["surgeon_assist_mentions"]),
                hippocratic=settled.get("hippocratic"),  # type: ignore[arg-type]
                parole_updates=settled.get("parole_updates"),  # type: ignore[arg-type]
            )
            await message.reply(embeds=[reply_embed, result_embed], mention_author=False)
        elif turn.discharged:
            active_disease_games.pop(message.channel.id, None)
            caibing_ui.settle_game_records(
                game,
                primary_user_id=message.author.id,
                primary_name=message.author.display_name,
                primary_mention=message.author.mention,
            )
            result_embed = caibing_ui.build_result_embed(
                game,
                actor_mention=message.author.mention,
            )
            await message.reply(embeds=[reply_embed, result_embed], mention_author=False)
        else:
            if game.permanent_harm_reasons and not game.permanent_harm_by_id:
                game.permanent_harm_by_id = message.author.id
            await message.reply(embed=reply_embed, mention_author=False)
        asyncio.create_task(caibing_ui.refresh_chart_message(message.channel, game))


async def _start_malpractice_autopsy_from_button(
    interaction: discord.Interaction, morgue_id: int, game_mode: str
) -> None:
    """從猜病死亡卡片按鈕一鍵將該具遺體推進法醫解剖室。"""
    channel = interaction.channel
    if channel is None:
        await interaction.response.send_message("無法在此頻道啟動法醫室。", ephemeral=True)
        return
    if not caibing_db.is_guild_whitelisted(interaction.guild_id):
        await interaction.response.send_message(
            _ai_whitelist_blocked_msg(interaction.guild_id),
            ephemeral=True,
        )
        return
    if (
        channel.id in active_forensic_games
        or channel.id in active_disease_games
        or channel.id in active_court_sessions
        or channel.id in active_games
    ):
        await interaction.response.send_message(
            "這個頻道已經有一場遊戲正在進行中！請先結束目前這局再移送法醫室。",
            ephemeral=True,
        )
        return

    rec = forensic_db.get_morgue_corpse(morgue_id)
    if rec is None:
        await interaction.response.send_message("找不到這具醫療事故遺體紀錄。", ephemeral=True)
        return

    await interaction.response.defer()
    async with LocalLLMProgress(channel=channel, label="建構醫療事故驗屍檔案中"):
        fcase = await forensic_cases.build_malpractice_case_from_record(rec)
    fgame = forensic_engine.ForensicGame(
        channel_id=channel.id,
        starter_id=interaction.user.id,
        starter_name=interaction.user.display_name,
        case=fcase,
        game_mode=game_mode,
    )
    fgame.record_participant(
        interaction.user.id, interaction.user.display_name, interaction.user.mention
    )
    view = forensic_ui.ForensicControlView(fgame, active_forensic_games)
    fgame.panel_view = view
    active_forensic_games[channel.id] = fgame

    mode_str = "🐢 法醫海龜湯" if game_mode == "soup" else "🔪 硬核法醫驗屍"
    sent = await interaction.followup.send(
        content=f"⚰️ **跨科移送通知**：猜病門診醫療事故遺體（編號 `#{morgue_id}`）已推進法醫室！開始【{mode_str}】！",
        embed=forensic_ui.build_case_embed(fgame),
        view=view,
    )
    fgame.panel_message_id = sent.id


class DeathTransferView(discord.ui.View):
    """附掛於猜病死亡卡片下方的跨科按鈕列：移送法醫室（硬核驗屍／海龜湯）＋移送地檢署（醫療糾紛模擬器）。"""

    def __init__(
        self,
        morgue_id: int,
        on_forensic_transfer,
        court_case_id: int,
        on_court_transfer,
    ) -> None:
        super().__init__(timeout=1800)
        self.morgue_id = morgue_id
        self.on_transfer = on_forensic_transfer
        self.transferred = False
        self.court_case_id = court_case_id
        self.on_court_transfer = on_court_transfer
        self.court_triggered = False

    async def _trigger_forensic(self, interaction: discord.Interaction, mode: str) -> None:
        if self.transferred:
            await interaction.response.send_message(
                "這具遺體已經推進法醫解剖室囉！（也可以用 `/forensic source:🏥 醫療事故移送` 再次調檔）",
                ephemeral=True,
            )
            return
        self.transferred = True
        self.autopsy_btn.disabled = True
        self.soup_btn.disabled = True
        await self.on_transfer(interaction, self.morgue_id, mode)
        try:
            if interaction.message is not None:
                await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass

    @discord.ui.button(
        label="送往法醫室（硬核驗屍）",
        emoji="⚰️",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def autopsy_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await self._trigger_forensic(interaction, "autopsy")

    @discord.ui.button(
        label="送往法醫室（海龜湯）",
        emoji="🐢",
        style=discord.ButtonStyle.primary,
        row=0,
    )
    async def soup_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        await self._trigger_forensic(interaction, "soup")

    @discord.ui.button(
        label="移送地檢署（醫療糾紛）",
        emoji="⚖️",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def court_btn(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ) -> None:
        if self.court_triggered:
            await interaction.response.send_message(
                f"案號 `C{self.court_case_id}` 已經移送地檢署囉！（可用 `/court case_id:{self.court_case_id}` 開庭）",
                ephemeral=True,
            )
            return
        started = await self.on_court_transfer(interaction, self.court_case_id)
        if started:
            self.court_triggered = True
            button.disabled = True
            try:
                if interaction.message is not None:
                    await interaction.message.edit(view=self)
            except discord.HTTPException:
                pass


def _on_caibing_patient_died(
    game: caibing_engine.DiseaseGame, guild_id: int, doctor_id: int, doctor_name: str
) -> discord.ui.View | None:
    """當猜病病患死亡時自動建檔入太平間與地檢署卷宗，並回傳『法醫室＋地檢署』按鈕列。"""
    forensic_db.init_db()
    court_db.init_db()
    case = game.case
    witnesses = [p.display_name for p in game.participants.values()]
    morgue_id = forensic_db.enqueue_malpractice_corpse(
        guild_id=guild_id,
        channel_id=game.channel_id,
        patient_name=case.name,
        sex=case.sex,
        age=case.age,
        original_diagnosis=case.diagnosis,
        case_card=case.case_card,
        vitals=case.vitals,
        exams=case.exams,
        interventions=game.interventions,
        death_reason=game.death_reason or "醫療處置不當併發致命事故",
        death_report=game.death_report or "病患於處置後不治身亡。",
        doctor_name=doctor_name,
        doctor_id=doctor_id,
        witnesses=witnesses,
    )
    participants_list = [
        {
            "user_id": p.user_id,
            "display_name": p.display_name,
            "questions": p.questions,
            "exams": p.exams,
            "interventions": p.interventions,
            "wrong_guesses": p.wrong_guesses,
        }
        for p in game.participants.values()
    ]
    co_defendants_list = [
        {
            "user_id": int(s.get("user_id") or 0),
            "display_name": str(s.get("display_name") or "執刀醫師"),
        }
        for s in game.death_surgeons
        if isinstance(s, dict) and int(s.get("user_id") or 0) not in (0, doctor_id)
    ]
    court_case_id = court_db.create_malpractice_case(
        guild_id=guild_id,
        channel_id=game.channel_id,
        morgue_id=morgue_id,
        hospital_case_no=case.case_no,
        clinic_mode=game.clinic_mode,
        patient_name=case.name,
        sex=case.sex,
        age=case.age,
        department=case.department,
        original_diagnosis=case.diagnosis,
        case_card=case.case_card,
        vitals=case.vitals,
        ordered_exams=game.ordered_exams,
        exam_reports=game.exam_cache,
        interventions=game.interventions,
        wrong_guesses=list(game.wrong_guess_records),
        history=game.history,
        participants=participants_list,
        death_reason=game.death_reason or "醫療處置不當併發致命事故",
        death_report=game.death_report or "病患於處置後不治身亡。",
        doctor_id=doctor_id,
        doctor_name=doctor_name,
        co_defendants=co_defendants_list,
    )
    return DeathTransferView(
        morgue_id,
        _start_malpractice_autopsy_from_button,
        court_case_id,
        _start_malpractice_court_from_button,
    )


caibing_ui.register_death_view_factory(_on_caibing_patient_died)


async def _launch_court_session_in_channel(
    channel: discord.abc.Messageable,
    guild_id: int,
    starter_id: int,
    starter_name: str,
    case_record: dict,
    *,
    send_fn,
) -> bool:
    """審查地檢署卷宗（若尚未審查），若不起訴貼出處分書，若起訴則立即開庭並當庭宣讀證據。"""
    case_id = int(case_record["case_id"])
    indictment = case_record.get("indictment") or {}
    if case_record.get("prosecutor_status") == "pending" or not indictment:
        async with LocalLLMProgress(channel=channel, label="地檢署 AI 檢察官調閱完整問診紀錄審查中"):
            indicted, indictment = await court_engine.review_malpractice_case(case_record)
        court_db.save_prosecutor_review(case_id, indicted=indicted, indictment=indictment)
        case_record["indictment"] = indictment
        case_record["prosecutor_status"] = "indicted" if indicted else "dismissed"
        if not indicted:
            embed = court_ui.build_indictment_embed(case_id, case_record, indictment)
            await send_fn(
                content=f"📜 **地檢署偵查終結**：案號 `C{case_id}` 經 AI 檢察官調閱完整病歷後作成**不起訴處分**！",
                embed=embed,
            )
            return True

    session = court_engine.CourtSession(
        channel_id=channel.id,  # type: ignore[attr-defined]
        guild_id=guild_id,
        case_id=case_id,
        starter_id=starter_id,
        starter_name=starter_name,
        case_record=case_record,
        indictment=indictment,
    )
    view = court_ui.CourtroomView(session, active_court_sessions)
    session.panel_view = view
    active_court_sessions[channel.id] = session  # type: ignore[attr-defined]
    court_db.mark_trial_status(case_id, "in_session")

    indictment_embed = court_ui.build_indictment_embed(case_id, case_record, indictment)
    court_embed = court_ui.build_courtroom_embed(session)
    evidence_embed = court_ui.build_evidence_reading_embed(session, reveal_all=True)
    co_mentions = "、".join(
        f"<@{int(c['user_id'])}>" for c in session.co_defendants if int(c.get("user_id") or 0)
    )
    defendants_call = (
        f"{session.defendant_mention} 與執刀共同被告 {co_mentions}"
        if co_mentions
        else session.defendant_mention
    )
    await send_fn(
        content=(
            f"⚖️ **移送地檢署並提起公訴！肅靜，現在開庭！** 醫療糾紛案 `C{case_id}` 正式開審，"
            f"請被告 {defendants_call} 就位，以下宣讀起訴書與關鍵證據！"
        ),
        embeds=[indictment_embed, evidence_embed],
    )
    sent = await channel.send(
        embed=court_embed,
        view=view,
    )
    if sent is not None:
        session.panel_message_id = sent.id
    return True


async def _start_malpractice_court_from_button(
    interaction: discord.Interaction, case_id: int
) -> bool:
    """從猜病死亡卡片下方的『⚖️ 移送地檢署（醫療糾紛）』按鈕一鍵啟動檢察官審查與開庭！"""
    channel = interaction.channel
    if channel is None:
        await interaction.response.send_message("無法在此頻道移送地檢署。", ephemeral=True)
        return False
    if not caibing_db.is_guild_whitelisted(interaction.guild_id):
        await interaction.response.send_message(
            _ai_whitelist_blocked_msg(interaction.guild_id), ephemeral=True
        )
        return False
    if (
        channel.id in active_court_sessions
        or channel.id in active_disease_games
        or channel.id in active_forensic_games
        or channel.id in active_games
    ):
        await interaction.response.send_message(
            f"這個頻道目前有其他遊戲或庭審正在進行中！請先結束後再按按鈕，或使用 `/court case_id:{case_id}` 開庭。",
            ephemeral=True,
        )
        return False

    rec = court_db.get_case(case_id)
    if rec is None:
        await interaction.response.send_message(f"找不到案號 `C{case_id}` 的地檢署卷宗。", ephemeral=True)
        return False
    if rec.get("prosecutor_status") == "dismissed":
        await interaction.response.send_message(f"案號 `C{case_id}` 已獲不起訴處分，無需開庭。", ephemeral=True)
        return True
    if rec.get("trial_status") == "verdict":
        await interaction.response.send_message(f"案號 `C{case_id}` 已經宣判結案囉！", ephemeral=True)
        return True

    await interaction.response.defer()
    return await _launch_court_session_in_channel(
        channel,
        interaction.guild_id or 0,
        interaction.user.id,
        interaction.user.display_name,
        rec,
        send_fn=interaction.followup.send,
    )


async def handle_court_message(message: discord.Message):
    """處理醫療糾紛開庭進行中的 @機器人 發言（被告自辯、已登記律師或證人直接陳述）。"""
    session = active_court_sessions.get(message.channel.id)
    if session is None or session.status != "in_session":
        return
    if bot.user is None or bot.user not in message.mentions:
        return

    content = re.sub(rf"<@!?{bot.user.id}>", "", message.content or "").strip()
    if not content or content.startswith("/"):
        return

    if session.is_expired:
        active_court_sessions.pop(message.channel.id, None)
        session.status = "cancelled"
        court_db.mark_trial_status(session.case_id, "waiting")
        await message.channel.send(
            f"⏰ 超過 {court_engine.IDLE_TIMEOUT_MINUTES} 分鐘無互動，案號 `C{session.case_id}` 自動休庭。"
        )
        await court_ui.refresh_court_message(message.channel, session)
        return

    if len(content) > 350:
        await message.reply("單次庭上發言最多 350 字喔，請精簡陳述！", mention_author=False, delete_after=10)
        return

    role_state = session.role_of(message.author.id)
    if role_state == "observer":
        await message.reply(
            "⚖️ 你目前尚未登錄出庭身分！請先點擊法庭面板上的「⚖️ 擔任檢察官」、「👔 擔任律師」或「👀 證人作證」按鈕登錄角色後，即可直接 `@機器人` 發言！",
            mention_author=False,
            delete_after=15,
        )
        return

    if role_state == "witness":
        side = str(session.witnesses.get(message.author.id, {}).get("side") or "neutral")
        role_key = f"witness_{side}"
    else:
        role_key = role_state  # "defendant" | "prosecutor" | "lawyer"

    async with session.lock:
        if session.status != "in_session":
            return
        prog_label = (
            "AI 法官聽審記錄中"
            if (role_key == "prosecutor" or session.prosecutors)
            else "AI 檢察官庭上聽審回應中"
        )
        async with message.channel.typing():
            try:
                async with LocalLLMProgress(reply_to=message, label=prog_label):
                    entry = await court_engine.submit_statement(
                        session,
                        user_id=message.author.id,
                        display_name=message.author.display_name,
                        role=role_key,
                        content=content,
                    )
            except caibing_llm.LLMError as err:
                await message.reply(f"❌ {err}", mention_author=False)
                return

        await message.reply(embed=court_ui.build_statement_embed(session, entry), mention_author=False)
        asyncio.create_task(court_ui.refresh_court_message(message.channel, session))


async def handle_forensic_message(message: discord.Message):
    """處理法醫驗屍／法醫海龜湯頻道訊息：需 @機器人 才觸發提問或打字開鑑識項目。"""
    game = active_forensic_games.get(message.channel.id)
    if game is None or game.status != "playing":
        return

    if bot.user is None or bot.user not in message.mentions:
        return

    content = re.sub(rf"<@!?{bot.user.id}>", "", message.content or "").strip()
    if not content or content.startswith("/"):
        return

    if game.is_expired:
        active_forensic_games.pop(message.channel.id, None)
        game.status = "gave_up"
        await message.channel.send(
            f"⏰ 超過 {forensic_engine.IDLE_TIMEOUT_MINUTES} 分鐘無互動，本場法醫專案自動結案。",
            embed=forensic_ui.build_result_embed(game),
        )
        await forensic_ui.refresh_case_message(message.channel, game)
        return

    if len(content) > 250:
        await message.reply("一次提問最多 250 字喔，精簡一點再問吧！", mention_author=False, delete_after=10)
        return

    async with game.lock:
        if game.status != "playing":
            return

        # 1. 偵測是不是直接打字開立鑑識／解剖項目（例如「屍斑、開顱、血液毒物」）
        detected_exams = forensic_exams.detect_typed_exams(content)
        if detected_exams:
            async with message.channel.typing():
                try:
                    async with LocalLLMProgress(reply_to=message, label="法醫鑑識化驗中"):
                        results = await forensic_engine.order_exams(game, detected_exams)
                except caibing_llm.LLMError as err:
                    await message.reply(f"❌ 執行鑑識失敗：{err}", mention_author=False)
                    return

            game.record_participant(
                message.author.id,
                message.author.display_name,
                message.author.mention,
                exams_count=len(results),
            )
            embed = forensic_ui.build_exam_report_embed(game, results, message.author.display_name)
            await message.reply(embed=embed, mention_author=False)
            await forensic_ui.refresh_case_message(message.channel, game)
            return

        # 2. 專案詢問（法醫驗屍模式問法醫助理／刑警；海龜湯模式問是非主持人）
        async with message.channel.typing():
            try:
                ask_label = "海龜湯主持人判讀中" if game.game_mode == "soup" else "法醫助理回覆中"
                async with LocalLLMProgress(reply_to=message, label=ask_label):
                    turn = await forensic_engine.ask_question(
                        game, content, message.author.display_name
                    )
            except caibing_llm.LLMError as err:
                await message.reply(f"❌ {err}", mention_author=False)
                return

        game.record_participant(
            message.author.id,
            message.author.display_name,
            message.author.mention,
            questions=1,
        )
        reply_embed = forensic_ui.build_turn_reply_embed(
            game, message.author.display_name, content, turn
        )
        await message.reply(embed=reply_embed, mention_author=False)
        asyncio.create_task(forensic_ui.refresh_case_message(message.channel, game))

@bot.slash_command(name="mc_status", description="查看 Minecraft 伺服器目前狀態")
async def mc_status(ctx):
    if not MC_SERVER_HOST:
        await ctx.respond("尚未設定 Minecraft 伺服器位址，請聯絡管理員設定 MC_SERVER_HOST。", ephemeral=True)
        return

    await ctx.defer()

    try:
        server = JavaServer(MC_SERVER_HOST, MC_SERVER_PORT)
        status = await server.async_status()
    except Exception:
        embed = discord.Embed(title="🎮 Minecraft 伺服器狀態", color=discord.Color.red())
        embed.add_field(name="狀態", value="🔴 離線或無法連線", inline=False)
        embed.set_footer(text=f"{MC_SERVER_HOST}:{MC_SERVER_PORT}")
        await ctx.followup.send(embed=embed)
        return

    embed = discord.Embed(title="🎮 Minecraft 伺服器狀態", color=discord.Color.green())
    embed.add_field(name="狀態", value="🟢 線上", inline=False)
    embed.add_field(name="版本", value=status.version.name, inline=True)
    embed.add_field(name="玩家", value=f"{status.players.online} / {status.players.max}", inline=True)
    embed.add_field(name="延遲", value=f"{status.latency:.0f} ms", inline=True)

    motd = status.motd.to_plain().strip()
    if motd:
        embed.add_field(name="MOTD", value=motd[:200], inline=False)

    if status.players.sample:
        names = ", ".join(p.name for p in status.players.sample[:10])
        embed.add_field(name="線上玩家", value=names, inline=False)

    embed.set_footer(text=f"{MC_SERVER_HOST}:{MC_SERVER_PORT}")
    await ctx.followup.send(embed=embed)


@bot.slash_command(name="rank", description="查看猜謎排行榜")
async def rank(ctx):
    leaderboard = GuessRankSQL.get_leaderboard(10)
    if not leaderboard:
        await ctx.respond("目前還沒有人上榜喔！快來玩猜謎遊戲吧！")
        return
    
    embed = discord.Embed(title="🏆 猜謎大師排行榜", color=discord.Color.gold())
    
    rank_text = ""
    for i, (username, score) in enumerate(leaderboard, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        rank_text += f"{medal} **{username}** - {score} 分\n"
        
    embed.description = rank_text
    
    # 顯示自己的排名
    my_rank, my_score = GuessRankSQL.get_user_rank(ctx.author.id)
    if my_rank:
        embed.set_footer(text=f"你的排名: #{my_rank} (分數: {my_score})")
    else:
        embed.set_footer(text="你還沒有分數，快去答題吧！")
        
    await ctx.respond(embed=embed)

@bot.slash_command(name="cancel_guess", description="取消當前頻道的猜謎遊戲")
async def cancel_guess(ctx):
    if ctx.channel.id in active_games:
        game_data = active_games[ctx.channel.id]
        answer = game_data["answer"]
        active_games.pop(ctx.channel.id, None)
        await ctx.respond(f"🚫 已取消猜謎遊戲。正確答案是 **{answer}**。")
    else:
        await ctx.respond("這個頻道目前沒有進行中的猜謎遊戲。", ephemeral=True)


def _read_cpu_temp():
    try:
        temps = psutil.sensors_temperatures()
    except Exception:
        return None
    if not temps:
        return None

    # 優先使用常見的 CPU 封裝溫度感測器名稱
    preferred_keys = ("coretemp", "k10temp", "cpu_thermal", "acpitz")
    for key in preferred_keys:
        entries = temps.get(key)
        if entries:
            return entries[0].current

    for entries in temps.values():
        if entries:
            return entries[0].current
    return None


def _collect_system_status():
    cpu_percent = psutil.cpu_percent(interval=1)
    cpu_count = psutil.cpu_count() or 0
    cpu_temp = _read_cpu_temp()

    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    return {
        "cpu_percent": cpu_percent,
        "cpu_count": cpu_count,
        "cpu_temp": cpu_temp,
        "mem_used_gb": mem.used / (1024 ** 3),
        "mem_total_gb": mem.total / (1024 ** 3),
        "mem_percent": mem.percent,
        "disk_used_gb": disk.used / (1024 ** 3),
        "disk_total_gb": disk.total / (1024 ** 3),
        "disk_percent": disk.percent,
    }


@bot.slash_command(name="system_status", description="查看主機 CPU / 記憶體 / 硬碟使用狀況與溫度")
@commands.has_role("admin")
async def system_status(ctx):
    await ctx.defer()

    status = await bot.loop.run_in_executor(None, _collect_system_status)

    embed = discord.Embed(title="🖥️ 主機狀態", color=discord.Color.blue())
    cpu_value = f"{status['cpu_percent']}%（{status['cpu_count']} 核心）"
    if status["cpu_temp"] is not None:
        cpu_value += f"\n溫度：{status['cpu_temp']:.1f}°C"
    embed.add_field(name="CPU", value=cpu_value, inline=True)
    embed.add_field(
        name="記憶體",
        value=f"{status['mem_used_gb']:.1f} / {status['mem_total_gb']:.1f} GB（{status['mem_percent']}%）",
        inline=True,
    )
    embed.add_field(
        name="硬碟",
        value=f"{status['disk_used_gb']:.1f} / {status['disk_total_gb']:.1f} GB（{status['disk_percent']}%）",
        inline=True,
    )
    await ctx.followup.send(embed=embed)


@bot.slash_command(name="restart", description="重新啟動機器人")
@commands.has_role("admin")
async def restart(ctx):
    global should_restart
    await ctx.respond("機器人正在重新啟動...", ephemeral=True)
    should_restart = True
    await bot.close()

@bot.slash_command(name="update_students", description="更新學生資料與圖片")
@commands.has_role("admin")
async def update_students(ctx):
    await ctx.defer(ephemeral=True)
    
    def run_update():
        try:
            print("開始執行 DownloadStudent...")
            data = DownloadStudent.download_student_data()
            if data:
                DownloadStudent.ProcessStudentData(data)
                return True
            return False
        except Exception as e:
            print(f"執行 DownloadStudent 時發生錯誤: {e}")
            return False

    success = await bot.loop.run_in_executor(None, run_update)
    
    if success:
        await ctx.followup.send("✅ 學生資料與圖片更新完成！")
    else:
        await ctx.followup.send("❌ 更新失敗，請檢查後台日誌。")

@bot.slash_command(name="guess_student", description="猜猜這是哪位學生？")
async def guess_student(
    ctx,
    difficulty: str = discord.Option(
        str,
        description="選擇難度",
        choices=["Normal", "Hard", "Very Hard", "HardCore", "Extreme", "Insane", "Torment", "Lunatic"],
        default="Normal"
    )
):
    # 檢查該頻道是否已有進行中的遊戲
    if (
        ctx.channel.id in active_games
        or ctx.channel.id in active_disease_games
        or ctx.channel.id in active_forensic_games
    ):
        await ctx.respond(
            "這個頻道已經有一場猜謎、猜病或法醫遊戲正在進行中！請先完成或取消後再開始。",
            ephemeral=True,
        )
        return

    # 延遲回應，避免處理圖片超時 (Unknown interaction)
    await ctx.defer()

    # 最多嘗試 5 次找到合適的學生圖片
    max_attempts = 5
    img_bytes = None
    
    for attempt in range(max_attempts):
        # 隨機取得學生圖片與名稱
        image_path, student_id, student_names = GuessStudent.RamdomStudentPortrait()
        if not image_path:
            await ctx.followup.send("找不到學生圖片，請先執行 /update_students 下載資料。", ephemeral=True)
            return

        primary_name = student_names[0] if student_names else student_id
        normalized_answers = {normalize_answer(name) for name in student_names if name}
        if not normalized_answers:
            normalized_answers.add(normalize_answer(primary_name))

        try:
            # 取得隨機拼圖 (BytesIO)
            img_bytes = GuessStudent.GetRandomTile(image_path, difficulty)
            
            # 如果成功取得圖片，跳出迴圈
            if img_bytes is not None:
                break
            else:
                print(f"嘗試 {attempt + 1}/{max_attempts}: 學生 {primary_name} 不適合此難度，重新選擇...")
        except Exception as e:
            print(f"嘗試 {attempt + 1}/{max_attempts} 發生錯誤: {e}")
            continue
    
    # 檢查是否成功取得圖片
    if img_bytes is None:
        await ctx.followup.send(f"⚠️ 嘗試 {max_attempts} 次後無法找到適合 {difficulty} 難度的圖片，請稍後再試或選擇其他難度。", ephemeral=True)
        return

    try:
        
        # 生成隨機檔名 (打亂檔名)
        random_filename = f"{uuid.uuid4()}.png"
        
        # 建立 Discord 檔案物件
        file = discord.File(img_bytes, filename=random_filename)
        
        # 儲存正確答案與遊戲資訊
        # 設定時間限制 (分鐘)
        time_limits = {
            "Normal": 5,
            "Hard": 10,
            "Very Hard": 10,
            "HardCore": 10,
            "Extreme": 10,
            "Insane": 10,
            "Torment": 15,
            "Lunatic": 20
        }
        limit_minutes = time_limits.get(difficulty, 5)
        end_time = datetime.datetime.now() + datetime.timedelta(minutes=limit_minutes)

        # 獲取執行指令用戶的語言設定
        user_lang = get_user_language(ctx.locale)
        
        active_games[ctx.channel.id] = {
            "answer": primary_name,
            "aliases": student_names,
            "normalized_answers": normalized_answers,
            "image_path": image_path,
            "end_time": end_time,
            "difficulty": difficulty,
            "language": user_lang,
            "start_time": datetime.datetime.now(),  # 記錄遊戲開始時間供計分使用
        }
        
        # 根據語言設定顯示提示文字
        prompt_texts = {
            'tw': f"猜猜這是誰？(難度: {difficulty}, 限時: {limit_minutes} 分鐘)",
            'jp': f"これは誰でしょう？(難易度: {difficulty}, 制限時間: {limit_minutes} 分)",
            'kr': f"이 사람은 누구일까요? (난이도: {difficulty}, 제한시간: {limit_minutes} 분)",
            'en': f"Guess who this is? (Difficulty: {difficulty}, Time limit: {limit_minutes} minutes)"
        }
        prompt_text = prompt_texts.get(user_lang, prompt_texts['en'])
        
        await ctx.followup.send(prompt_text, file=file)
    except Exception as e:
        print(f"猜謎指令發生錯誤: {e}")
        await ctx.followup.send("發生錯誤，請稍後再試。", ephemeral=True)

@bot.slash_command(name="guess_disease", description="開始「猜病」：由 AI 即時生成全新病例，扮演醫師問診、開檢查推理病因！")
async def guess_disease(
    ctx,
    department: str = discord.Option(
        str,
        description="指定科別",
        choices=caibing_cases.DEPARTMENTS,
        default="全部科別",
    ),
    difficulty: str = discord.Option(
        str,
        description="選擇難度",
        choices=caibing_cases.DIFFICULTIES,
        default="隨機",
    ),
    patient_type: str = discord.Option(
        str,
        description="選擇病患身分（可直接召喚地方法院審判長來掛號看病！）",
        choices=["一般病患（含隨機法官彩蛋）", "👨‍⚖️ 法官掛號看診"],
        default="一般病患（含隨機法官彩蛋）",
    ),
):
    if not caibing_db.is_guild_whitelisted(ctx.guild_id):
        await ctx.respond(_ai_whitelist_blocked_msg(ctx.guild_id), ephemeral=True)
        return
    if (
        ctx.channel.id in active_disease_games
        or ctx.channel.id in active_forensic_games
        or ctx.channel.id in active_court_sessions
        or ctx.channel.id in active_games
    ):
        await ctx.respond(
            "這個頻道已經有一場遊戲或庭審正在進行中！請先完成目前這局，或使用 `/cancel_disease` / `/cancel_forensic` / `/cancel_court` / `/cancel_guess` 結束。",
            ephemeral=True,
        )
        return

    blocked_msg = caibing_ui.format_sanction_block_message(ctx.author.id, clinic_mode="normal")
    if blocked_msg:
        await ctx.respond(blocked_msg, ephemeral=True)
        return

    if not caibing_llm.is_configured():
        await ctx.respond("❌ 尚未設定任何 AI 供應商金鑰，無法生成病例！請管理員檢查 `.env`。", ephemeral=True)
        return

    await ctx.defer()

    import random as _rnd
    is_judge_patient = (patient_type == "👨‍⚖️ 法官掛號看診") or (
        department != "兒科" and _rnd.random() < 0.10
    )
    recent_court_ctx = ""
    if is_judge_patient:
        try:
            court_db.init_db()
            recent_cases = court_db.list_recent_cases(ctx.guild_id, limit=2)
            if recent_cases:
                parts = [
                    f"「{r['doctor_name']}醫師涉{(r.get('indictment') or {}).get('case_title') or r['patient_name'] + '案'}」"
                    for r in recent_cases
                ]
                recent_court_ctx = "最近曾審理 " + "、".join(parts)
        except Exception:
            recent_court_ctx = ""

    notice = ""
    try:
        gen_label = "地方法院審判長掛號報到中" if is_judge_patient else "生成 AI 猜病新病例中"
        async with LocalLLMProgress(channel=ctx.channel, label=gen_label):
            chosen_case = await caibing_cases.generate_ai_case(
                department=department,
                difficulty=difficulty,
                clinic_mode="normal",
                patient_role="judge" if is_judge_patient else "normal",
                recent_court_context=recent_court_ctx,
            )
    except caibing_llm.LLMError as err:
        await ctx.followup.send(f"❌ 無法生成 AI 新病例：{err}", ephemeral=True)
        return

    game = caibing_engine.DiseaseGame(
        channel_id=ctx.channel.id,
        starter_id=ctx.author.id,
        starter_name=ctx.author.display_name,
        case=chosen_case,
        guild_id=ctx.guild_id or 0,
        clinic_mode="normal",
    )
    game.record_participant(ctx.author.id, ctx.author.display_name, ctx.author.mention)
    view = caibing_ui.ClinicControlView(game, active_disease_games)
    game.panel_view = view
    active_disease_games[ctx.channel.id] = game

    if chosen_case.source == "judge":
        intro_text = (
            f"{notice}👨‍⚖️ **全院肅靜！地方法院審判長（{chosen_case.name}）親自來掛號看診了！**\n"
            "💡 救活審判長額外 **+10 分**；但要是把法官醫死在手術台上……全法界會直接暴動喔 😂"
        )
    elif chosen_case.incident:
        escort = f"（**{chosen_case.ems_with}**陪同）" if chosen_case.ems_with else ""
        intro_text = f"{notice}🚑 救護車緊急送來一位事故傷患{escort}！快進急救室接手！"
    elif chosen_case.is_ems:
        intro_text = f"{notice}🚑 救護車送來一位急診病人，**{chosen_case.ems_with}**陪在旁邊！"
    else:
        intro_text = f"{notice}🩺 病人進診間了，開始問診吧！"
    sent = await ctx.followup.send(
        content=intro_text,
        embed=caibing_ui.build_chart_embed(game),
        view=view,
    )
    game.panel_message_id = sent.id


@bot.slash_command(name="cancel_disease", description="結束當前頻道的猜病遊戲並公布答案")
async def cancel_disease(ctx):
    game = active_disease_games.pop(ctx.channel.id, None)
    if game is None:
        await ctx.respond("這個頻道目前沒有進行中的猜病遊戲。", ephemeral=True)
        return

    game.status = "gave_up"
    await ctx.respond(
        content="🚫 已結束本場猜病。",
        embed=caibing_ui.build_result_embed(game),
    )
    await caibing_ui.refresh_chart_message(ctx.channel, game)


@bot.slash_command(name="disease_cases", description="查看猜病候診區（內建固定病歷與個人通關進度）")
async def disease_cases(
    ctx,
    department: str = discord.Option(
        str,
        description="篩選科別",
        choices=caibing_cases.DEPARTMENTS,
        default="全部科別",
    ),
):
    done_map = caibing_db.get_user_done_cases(ctx.author.id)
    pool = caibing_cases.BUILTIN_CASES
    if department != "全部科別":
        pool = [c for c in pool if c.department == department]

    solved_total = sum(1 for c in caibing_cases.BUILTIN_CASES if done_map.get(c.case_no, {}).get("won"))
    lines = []
    for c in pool:
        rec = done_map.get(c.case_no)
        ems_tag = " 🚑" if c.is_ems else ""
        if rec and rec.get("won"):
            status = f"✅ 已確診（{c.diagnosis}）"
        elif rec:
            status = "🔄 曾看診未確診"
        else:
            status = "⬜ 候診中"
        lines.append(
            f"`#{int(c.case_no):02d}` **{c.name}**（{c.sex}，{c.age}歲）{ems_tag}｜{c.department}｜{c.difficulty}｜{status}"
        )

    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for ln in lines:
        if cur and cur_len + len(ln) + 1 > 3800:
            chunks.append("\n".join(cur))
            cur = [ln]
            cur_len = len(ln)
        else:
            cur.append(ln)
            cur_len += len(ln) + 1
    if cur:
        chunks.append("\n".join(cur))

    embeds: list[discord.Embed] = []
    total_diseases = len(caibing_cases.BUILTIN_CASES) + len(caibing_cases.DISEASE_POOL)
    footer_text = (
        f"內建固定病歷：{solved_total} / {len(caibing_cases.BUILTIN_CASES)}｜"
        f"AI 全科別題庫：{len(caibing_cases.DISEASE_POOL)} 種（總計 {total_diseases} 種病）｜"
        "用 /guess_disease case_no:號碼 指定看診"
    )
    if not chunks:
        embed = discord.Embed(
            title=f"🏥 猜病候診區（{department}）",
            description="此科別目前沒有內建病歷，可直接使用 `/guess_disease mode:AI 新病例` 生成！",
            color=discord.Color.teal(),
        )
        embed.set_footer(text=footer_text)
        embeds.append(embed)
    else:
        for idx, chunk in enumerate(chunks, 1):
            page_tag = f"（第 {idx}/{len(chunks)} 頁）" if len(chunks) > 1 else ""
            em = discord.Embed(
                title=f"🏥 猜病候診區（{department}）{page_tag}",
                description=chunk,
                color=discord.Color.teal(),
            )
            if idx == len(chunks):
                em.set_footer(text=footer_text)
            embeds.append(em)
    await ctx.respond(embeds=embeds, ephemeral=True)


@bot.slash_command(name="disease_rank", description="查看猜病醫師排行榜與個人戰績")
async def disease_rank(ctx):
    rows = caibing_db.get_leaderboard(10)
    if not rows:
        await ctx.respond("目前還沒有醫師上榜喔！快用 `/guess_disease` 開始看診吧！")
        return

    embed = discord.Embed(title="🩺 猜病名醫排行榜", color=discord.Color.gold())
    lines = []
    for i, row in enumerate(rows, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        played = int(row["played"])
        solved = int(row["solved"])
        assists = int(row.get("assists") or 0)
        kills = int(row.get("kills") or 0)
        rate = f"{(solved / played * 100):.0f}%" if played > 0 else "0%"
        extra = []
        if assists:
            extra.append(f"助攻 {assists}")
        if kills:
            extra.append(f"💀 事故 {kills}")
        extra_str = f"｜{'・'.join(extra)}" if extra else ""
        lines.append(
            f"{medal} **{row['username']}** — **{row['score']}** 分（確診 {solved}/{played}，勝率 {rate}{extra_str}）"
        )
    embed.description = "\n".join(lines)

    me = caibing_db.get_user_stats(ctx.author.id)
    if me:
        me_assists = int(me.get("assists") or 0)
        me_kills = int(me.get("kills") or 0)
        embed.set_footer(
            text=(
                f"你的排名：#{me['rank']}｜總分 {me['score']} 分｜"
                f"確診 {me['solved']}/{me['played']} 局｜助攻 {me_assists}｜💀 事故 {me_kills}"
            )
        )
    else:
        embed.set_footer(text="你還沒有看診紀錄，快用 /guess_disease 試試手氣！")
    await ctx.respond(embed=embed)


@bot.slash_command(name="kda_rank", description="查看猜病 KDA 排行榜（可切換「🩺 名醫 KDA」與「💀 死神醫死 KDA」）")
async def kda_rank(
    ctx,
    board: str = discord.Option(
        str,
        description="預設顯示的 KDA 榜單",
        choices=["🩺 名醫 KDA 榜", "💀 死神醫死 KDA 榜"],
        default="🩺 名醫 KDA 榜",
    ),
):
    mode = "reaper" if "死神" in board else "doctor"
    rows = caibing_db.get_kda_leaderboard(mode=mode, limit=10)
    me = caibing_db.get_user_kda_stats(ctx.author.id, mode=mode)
    embed = caibing_ui.build_kda_embed(mode, rows, me)
    view = caibing_ui.KdaBoardView(current_mode=mode)
    await ctx.respond(embed=embed, view=view)


@bot.slash_command(name="disease_help", description="查看猜病玩法規則與本院可開立檢查清單")
async def disease_help(ctx):
    await ctx.respond(embed=caibing_ui.build_help_embed(), ephemeral=True)


@bot.slash_command(name="disease_credits", description="查看猜病醫學影像來源與授權清單")
async def disease_credits(ctx):
    await ctx.respond(embed=caibing_ui.build_credits_embed(), ephemeral=True)


@bot.slash_command(
    name="prison_clinic",
    description="⛓️ 進入「監獄診所」幫受刑人看診（入獄醫師專屬服刑減刑診間，成功救活可提前假釋！）",
)
async def prison_clinic(
    ctx,
    difficulty: str = discord.Option(
        str,
        description="選擇難度",
        choices=caibing_cases.DIFFICULTIES,
        default="隨機",
    ),
):
    if not caibing_db.is_guild_whitelisted(ctx.guild_id):
        await ctx.respond(_ai_whitelist_blocked_msg(ctx.guild_id), ephemeral=True)
        return
    if (
        ctx.channel.id in active_disease_games
        or ctx.channel.id in active_forensic_games
        or ctx.channel.id in active_court_sessions
        or ctx.channel.id in active_games
    ):
        await ctx.respond(
            "這個頻道已經有一場遊戲或庭審正在進行中！請先完成目前這局再進入監獄診所。",
            ephemeral=True,
        )
        return

    blocked_msg = caibing_ui.format_sanction_block_message(ctx.author.id, clinic_mode="prison")
    if blocked_msg:
        await ctx.respond(blocked_msg, ephemeral=True)
        return

    if not caibing_llm.is_configured():
        await ctx.respond("❌ 尚未設定任何 AI 供應商金鑰，無法生成監獄病例！", ephemeral=True)
        return

    await ctx.defer()
    try:
        async with LocalLLMProgress(channel=ctx.channel, label="提解監獄受刑人就診中"):
            chosen_case = await caibing_cases.generate_ai_case(
                department="全部科別",
                difficulty=difficulty,
                clinic_mode="prison",
            )
    except caibing_llm.LLMError as err:
        await ctx.followup.send(f"❌ 無法生成監獄診所病例：{err}", ephemeral=True)
        return

    game = caibing_engine.DiseaseGame(
        channel_id=ctx.channel.id,
        starter_id=ctx.author.id,
        starter_name=ctx.author.display_name,
        case=chosen_case,
        guild_id=ctx.guild_id or 0,
        clinic_mode="prison",
    )
    game.record_participant(ctx.author.id, ctx.author.display_name, ctx.author.mention)
    view = caibing_ui.ClinicControlView(game, active_disease_games)
    game.panel_view = view
    active_disease_games[ctx.channel.id] = game

    sanction = caibing_db.get_doctor_sanction(ctx.author.id)
    if sanction and sanction.get("status") == "jailed":
        intro = (
            f"⛓️ **監獄診所開門！** 服刑醫師 {ctx.author.mention}（剩餘刑期約 **{sanction['remaining_minutes']} 分鐘**）"
            f"前來值班，獄警押解受刑人 **{chosen_case.name}** 進來了！"
        )
    else:
        intro = f"⛓️ **監獄診所支援值班！** 獄警押解受刑人 **{chosen_case.name}** 進診間了，開始問診吧！"

    sent = await ctx.followup.send(
        content=intro,
        embed=caibing_ui.build_chart_embed(game),
        view=view,
    )
    game.panel_message_id = sent.id


@bot.slash_command(
    name="hippocratic",
    description="🏛️ 查看全院「希波克拉底誓言挑戰」連續存活紀錄與目前受處分醫師名單",
)
async def hippocratic_status(ctx):
    guild_id = ctx.guild_id or 0
    guild_name = ctx.guild.name if ctx.guild else "本院"
    embed = caibing_ui.build_hippocratic_embed(guild_id, guild_name)
    await ctx.respond(embed=embed)


@bot.slash_command(
    name="license_exam",
    description="📋 衛福部醫師執照復照補考（遭吊銷執照時答對考題即可立即恢復執業！）",
)
async def license_exam(ctx):
    sanction = caibing_db.get_doctor_sanction(ctx.author.id)
    if not sanction or sanction.get("status") != "revoked":
        if sanction and sanction.get("status") == "jailed":
            await ctx.respond(
                f"⛓️ 你目前是**入獄服刑中**（非吊銷執照），無法靠補考出獄喔！請前往 **`/prison_clinic`（監獄診所）** 救活受刑人減刑（剩餘約 {sanction['remaining_minutes']} 分鐘）！",
                ephemeral=True,
            )
        else:
            await ctx.respond("✅ 你的醫師執照目前完全有效，不需要補考喔！", ephemeral=True)
        return

    cd = caibing_db.get_license_exam_cooldown_seconds(ctx.author.id, cooldown_seconds=120)
    if cd > 0:
        await ctx.respond(
            f"⏳ 你剛才補考未通過，請再冷卻 **{cd} 秒** 後重新應考（或等待吊銷剩餘 {sanction['remaining_minutes']} 分鐘自動期滿）！",
            ephemeral=True,
        )
        return

    await ctx.defer(ephemeral=True)
    question_data = await caibing_engine.generate_license_exam_question()
    view = caibing_ui.LicenseExamView(ctx.author.id, question_data)
    await ctx.followup.send(embed=view.build_embed(), view=view, ephemeral=True)


@bot.slash_command(
    name="court",
    description="⚖️ 開啟「醫療糾紛模擬器」法庭：宣讀證據、玩家擔任檢察官／律師／證人與被告攻防、AI 法官判決！",
)
async def court_start(
    ctx,
    case_id: int = discord.Option(
        int,
        description="指定起訴案號數字（例如輸入 1 代表 C1），留空則自動開啟最新待審起訴案",
        default=0,
        required=False,
    ),
):
    if not caibing_db.is_guild_whitelisted(ctx.guild_id):
        await ctx.respond(_ai_whitelist_blocked_msg(ctx.guild_id), ephemeral=True)
        return
    if (
        ctx.channel.id in active_court_sessions
        or ctx.channel.id in active_disease_games
        or ctx.channel.id in active_forensic_games
        or ctx.channel.id in active_games
    ):
        await ctx.respond(
            "這個頻道已經有一場遊戲或庭審正在進行中！請先結束目前局勢（可用 `/cancel_court` / `/cancel_disease` / `/cancel_forensic`）。",
            ephemeral=True,
        )
        return

    court_db.init_db()
    if case_id and case_id > 0:
        rec = court_db.get_case(case_id)
        if rec is None:
            await ctx.respond(
                f"❌ 找不到案號 `C{case_id}` 的地檢署卷宗！請用 `/court_cases` 查看清單。",
                ephemeral=True,
            )
            return
        if rec.get("prosecutor_status") == "dismissed":
            await ctx.respond(f"📜 案號 `C{case_id}` 已獲檢察官不起訴處分，無需開庭。", ephemeral=True)
            return
        if rec.get("trial_status") == "verdict":
            await ctx.respond(f"🔨 案號 `C{case_id}` 已經宣判結案囉！請用 `/court_cases` 查看其他待審案件。", ephemeral=True)
            return
    else:
        rec = court_db.get_latest_indicted_case(ctx.guild_id, waiting_first=True)
        if rec is None:
            await ctx.respond(
                "⚖️ 地檢署目前沒有待審的醫療糾紛起訴案！（當 `/guess_disease` 有病患死亡時，將自動移送地檢署審查起訴）",
                ephemeral=True,
            )
            return
        if rec.get("trial_status") == "verdict":
            await ctx.respond(
                "⚖️ 目前所有起訴案件都已經宣判結案囉！可輸入 `/court_cases` 查看歷次判決紀錄。",
                ephemeral=True,
            )
            return

    await ctx.defer()
    await _launch_court_session_in_channel(
        ctx.channel,
        ctx.guild_id or 0,
        ctx.author.id,
        ctx.author.display_name,
        rec,
        send_fn=ctx.followup.send,
    )


@bot.slash_command(name="cancel_court", description="休庭結束當前頻道的醫療糾紛庭審（案件保留待審）")
async def cancel_court(ctx):
    session = active_court_sessions.pop(ctx.channel.id, None)
    if session is None:
        await ctx.respond("這個頻道目前沒有進行中的醫療糾紛法庭。", ephemeral=True)
        return
    session.status = "cancelled"
    court_db.mark_trial_status(session.case_id, "waiting")
    await ctx.respond(
        f"🏳️ 已宣布案號 `C{session.case_id}` 休庭（案件保留於地檢署待審，隨時可用 `/court case_id:{session.case_id}` 重新開庭）。"
    )
    await court_ui.refresh_court_message(ctx.channel, session)


@bot.slash_command(name="court_cases", description="查看地檢署醫療糾紛起訴清單、歷次判決與個人出庭紀錄")
async def court_cases(ctx):
    court_db.init_db()
    rows = court_db.list_recent_cases(ctx.guild_id, limit=10)
    embed = discord.Embed(
        title="⚖️ 台灣地檢署／醫療糾紛法庭卷宗清單",
        color=discord.Color.dark_blue(),
    )
    if not rows:
        embed.description = "目前尚無任何醫療事故移送地檢署紀錄。本院醫師都很守規矩嗎？😂"
    else:
        verdict_icons = {
            "acquitted": "🕊️ 無罪",
            "fine": "💰 罰款",
            "revoked": "🚫 吊照",
            "jailed": "⛓️ 入獄",
        }
        lines = []
        for r in rows:
            cid = r["case_id"]
            p_st = r["prosecutor_status"]
            t_st = r["trial_status"]
            if p_st == "pending":
                tag = "📨 待移送審查"
            elif p_st == "dismissed":
                tag = "📜 不起訴"
            elif t_st == "verdict":
                tag = verdict_icons.get(str(r.get("verdict_type") or ""), "🔨 已宣判")
            elif t_st == "in_session":
                tag = "⚖️ 審理中"
            else:
                tag = "🆕 待開庭"
            title = (r.get("indictment") or {}).get("case_title") or f"{r['patient_name']}醫療致死案"
            lines.append(
                f"`C{cid}` 《**{title}**》｜被告：**{r['doctor_name']}**｜病患：{r['patient_name']}｜{tag}"
            )
        embed.description = "\n".join(lines)[:3900]

    my_court = court_db.get_user_court_stats(ctx.author.id)
    if my_court:
        pros_app = int(my_court.get("prosecutor_appearances") or 0)
        pros_win = int(my_court.get("prosecutor_wins") or 0)
        embed.set_footer(
            text=(
                f"你的出庭紀錄：被告 {my_court['trials_as_defendant']} 次（無罪 {my_court['acquittals']} / 罰款 {my_court['fines_count']} / "
                f"吊照 {my_court['revocations']} / 入獄 {my_court['imprisonments']}）｜"
                f"檢察官 {pros_app} 次（定罪 {pros_win}）｜律師 {my_court['lawyer_appearances']} 次（勝訴 {my_court['lawyer_wins']}）｜作證 {my_court['witness_appearances']} 次"
            )
        )
    else:
        embed.set_footer(text="輸入 /court case_id:案號數字 即可開庭審理待審起訴案！")
    await ctx.respond(embed=embed)


@bot.slash_command(name="forensic", description="開始「法醫驗屍」或「法醫海龜湯」：由 AI 即時生成全新案件，找出遺體真正死因！")
async def forensic_start(
    ctx,
    game_mode: str = discord.Option(
        str,
        description="遊玩模式",
        choices=["🔪 硬核法醫驗屍", "🐢 法醫海龜湯"],
        default="🔪 硬核法醫驗屍",
    ),
    source: str = discord.Option(
        str,
        description="案件來源",
        choices=["AI 新案件", "🏥 醫療事故移送（猜病遺體）"],
        default="AI 新案件",
    ),
    category: str = discord.Option(
        str,
        description="案件類型",
        choices=forensic_cases.CATEGORIES,
        default="全部類型",
    ),
    difficulty: str = discord.Option(
        str,
        description="選擇難度",
        choices=forensic_cases.DIFFICULTIES,
        default="隨機",
    ),
    morgue_no: str = discord.Option(
        str,
        description="指定太平間遺體編號（例如 M1），留空則由 AI 生成全新案件",
        default="",
        required=False,
    ),
):
    if not caibing_db.is_guild_whitelisted(ctx.guild_id):
        await ctx.respond(_ai_whitelist_blocked_msg(ctx.guild_id), ephemeral=True)
        return
    if (
        ctx.channel.id in active_forensic_games
        or ctx.channel.id in active_disease_games
        or ctx.channel.id in active_court_sessions
        or ctx.channel.id in active_games
    ):
        await ctx.respond(
            "這個頻道已經有一場遊戲或庭審正在進行中！請先完成目前這局，或使用 `/cancel_forensic` / `/cancel_disease` / `/cancel_court` / `/cancel_guess` 結束。",
            ephemeral=True,
        )
        return

    if not caibing_llm.is_configured():
        await ctx.respond("❌ 尚未設定任何 AI 供應商金鑰，無法生成案件！請管理員檢查 `.env`。", ephemeral=True)
        return

    await ctx.defer()

    internal_mode = "soup" if "海龜湯" in game_mode else "autopsy"
    chosen_case = None
    notice = ""

    raw_no = (morgue_no or "").strip().upper()
    if raw_no:
        digits = "".join(ch for ch in raw_no if ch.isdigit())
        rec = forensic_db.get_morgue_corpse(int(digits)) if digits else None
        if rec is None:
            await ctx.followup.send(
                f"❌ 找不到醫療事故遺體編號 `{raw_no}`！請用 `/forensic_cases` 查看太平間清單。",
                ephemeral=True,
            )
            return
        async with LocalLLMProgress(channel=ctx.channel, label="建構醫療事故驗屍檔案中"):
            chosen_case = await forensic_cases.build_malpractice_case_from_record(rec)
    elif "醫療事故" in source:
        rec = forensic_db.get_latest_morgue_corpse(
            ctx.guild.id if ctx.guild else None, unautopsied_first=True
        )
        if rec is None:
            await ctx.followup.send(
                "🏥 太平間目前空空如也！還沒有在 `/guess_disease` 猜病裡被醫師醫死的病人喔～（先去門診亂開個刀再來吧 😂）",
                ephemeral=True,
            )
            return
        async with LocalLLMProgress(channel=ctx.channel, label="建構醫療事故驗屍檔案中"):
            chosen_case = await forensic_cases.build_malpractice_case_from_record(rec)
    else:
        try:
            async with LocalLLMProgress(channel=ctx.channel, label="生成 AI 法醫新案件中"):
                chosen_case = await forensic_cases.generate_ai_case(
                    category=category, difficulty=difficulty
                )
        except caibing_llm.LLMError as err:
            await ctx.followup.send(f"❌ 無法生成 AI 法醫案件：{err}", ephemeral=True)
            return

    game = forensic_engine.ForensicGame(
        channel_id=ctx.channel.id,
        starter_id=ctx.author.id,
        starter_name=ctx.author.display_name,
        case=chosen_case,
        game_mode=internal_mode,
    )
    game.record_participant(ctx.author.id, ctx.author.display_name, ctx.author.mention)
    view = forensic_ui.ForensicControlView(game, active_forensic_games)
    game.panel_view = view
    active_forensic_games[ctx.channel.id] = game

    intro = (
        f"{notice}🐢 法醫海龜湯開煮！直接 `@機器人` 問是非題，或點「🔬 執行鑑識／解剖」調閱證據！"
        if internal_mode == "soup"
        else f"{notice}🔪 遺體已送抵解剖台，開始硬核法醫鑑識！"
    )
    sent = await ctx.followup.send(
        content=intro,
        embed=forensic_ui.build_case_embed(game),
        view=view,
    )
    game.panel_message_id = sent.id


@bot.slash_command(name="cancel_forensic", description="結束當前頻道的法醫驗屍／法醫海龜湯並公布真相")
async def cancel_forensic(ctx):
    game = active_forensic_games.pop(ctx.channel.id, None)
    if game is None:
        await ctx.respond("這個頻道目前沒有進行中的法醫專案。", ephemeral=True)
        return
    game.status = "gave_up"
    await ctx.respond(
        content="🚫 已結束本場法醫專案並揭曉真相。",
        embed=forensic_ui.build_result_embed(game),
    )
    await forensic_ui.refresh_case_message(ctx.channel, game)


@bot.slash_command(name="forensic_cases", description="查看法醫精選奇案庫進度與太平間待驗醫療事故遺體")
async def forensic_cases_cmd(
    ctx,
    category: str = discord.Option(
        str,
        description="篩選案件類型",
        choices=forensic_cases.CATEGORIES,
        default="全部類型",
    ),
):
    done_map = forensic_db.get_user_done_cases(ctx.author.id)
    pool = forensic_cases.BUILTIN_CASES
    if category != "全部類型":
        pool = [c for c in pool if c.category == category]

    solved_total = sum(
        1 for c in forensic_cases.BUILTIN_CASES if done_map.get(c.case_no, {}).get("won")
    )
    lines = []
    for c in pool:
        rec = done_map.get(c.case_no)
        if rec and rec.get("won"):
            st = f"✅ 已破案（{c.manner_of_death}・{c.cause_of_death[:18]}）"
        elif rec:
            st = "🔄 曾偵辦未破案"
        else:
            st = "⬜ 未驗屍"
        lines.append(f"`{c.case_no}` 《**{c.title}**》｜{c.category}｜{c.difficulty}｜{st}")

    embed = discord.Embed(
        title=f"🔬 法醫精選奇案庫（{category}）",
        description="\n".join(lines) if lines else "此類型尚無內建案件。",
        color=discord.Color.dark_teal(),
    )

    morgue_list = forensic_db.list_morgue_corpses(ctx.guild.id if ctx.guild else None, limit=6)
    if morgue_list:
        m_lines = []
        for m in morgue_list:
            tag = "✅ 已驗屍" if m["autopsied"] else "🆕 待驗屍"
            m_lines.append(
                f"`M{m['morgue_id']}` **{m['patient_name']}**（{m['sex']}，{m['age']}歲）｜主責醫師：{m['doctor_name']}｜{tag}"
            )
        embed.add_field(
            name="⚰️ 太平間：猜病醫療事故移送遺體（可用 case_no:M編號 指定驗屍）",
            value="\n".join(m_lines),
            inline=False,
        )
    else:
        embed.add_field(
            name="⚰️ 太平間：猜病醫療事故移送遺體",
            value="目前無待驗遺體（當 `/guess_disease` 有病人被醫死時會自動建檔送來這裡！）",
            inline=False,
        )

    total_pool = len(forensic_cases.BUILTIN_CASES) + len(forensic_cases.CASE_POOL)
    embed.set_footer(
        text=(
            f"內建奇案進度：{solved_total} / {len(forensic_cases.BUILTIN_CASES)}｜"
            f"AI 法醫題庫：{len(forensic_cases.CASE_POOL)} 題（總計 {total_pool} 題）｜"
            "用 /forensic case_no:F001 或 M1 指定辦案"
        )
    )
    await ctx.respond(embed=embed, ephemeral=True)


@bot.slash_command(name="forensic_rank", description="查看法醫鑑識與海龜湯排行榜")
async def forensic_rank(ctx):
    rows = forensic_db.get_leaderboard(10)
    if not rows:
        await ctx.respond("目前還沒有法醫上榜喔！快用 `/forensic` 開始驗屍或開海龜湯吧！")
        return

    embed = discord.Embed(title="🔪 法醫鑑識排行榜", color=discord.Color.gold())
    lines = []
    for i, row in enumerate(rows, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        played = int(row["played"])
        solved = int(row["solved"])
        assists = int(row.get("assists") or 0)
        soups = int(row.get("soup_solved") or 0)
        mals = int(row.get("malpractice_solved") or 0)
        rate = f"{(solved / played * 100):.0f}%" if played > 0 else "0%"
        extra = []
        if soups:
            extra.append(f"🐢湯 {soups}")
        if assists:
            extra.append(f"助攻 {assists}")
        if mals:
            extra.append(f"🏥醫事 {mals}")
        extra_str = f"｜{'・'.join(extra)}" if extra else ""
        lines.append(
            f"{medal} **{row['username']}** — **{row['score']}** 分（破案 {solved}/{played}，勝率 {rate}{extra_str}）"
        )
    embed.description = "\n".join(lines)

    me = forensic_db.get_user_stats(ctx.author.id)
    if me:
        embed.set_footer(
            text=(
                f"你的排名：#{me['rank']}｜總分 {me['score']} 分｜"
                f"破案 {me['solved']}/{me['played']}｜🐢湯 {me.get('soup_solved', 0)}｜助攻 {me.get('assists', 0)}"
            )
        )
    else:
        embed.set_footer(text="你還沒有驗屍紀錄，快用 /forensic 試試手氣！")
    await ctx.respond(embed=embed)


@bot.slash_command(name="forensic_help", description="查看法醫驗屍與法醫海龜湯玩法及可執行鑑識清單")
async def forensic_help(ctx):
    await ctx.respond(embed=forensic_ui.build_help_embed(), ephemeral=True)


# =====================================================================
# AI 遊戲伺服器白名單管理（僅限 Bot 擁有者）
# =====================================================================
@bot.slash_command(name="whitelist_add", description="【擁有者專用】將伺服器加入 AI 遊戲（猜病／法醫）白名單")
async def whitelist_add(
    ctx,
    guild_id: str = discord.Option(
        str,
        description="伺服器 ID（留空則預設為目前所在伺服器）",
        default="",
        required=False,
    ),
):
    if not await _is_bot_owner(ctx.author.id):
        await ctx.respond("⛔ 此指令僅限 Bot 擁有者使用。", ephemeral=True)
        return

    raw = (guild_id or "").strip()
    if raw:
        if not raw.isdigit():
            await ctx.respond("❌ `guild_id` 必須為純數字的 Discord 伺服器 ID。", ephemeral=True)
            return
        target_gid = int(raw)
    else:
        if not ctx.guild_id:
            await ctx.respond("❌ 在私訊中使用時請指定 `guild_id`。", ephemeral=True)
            return
        target_gid = int(ctx.guild_id)

    guild = bot.get_guild(target_gid)
    gname = guild.name if guild else "(未加入或名稱未知)"
    caibing_db.add_allowed_guild(
        target_gid,
        guild_name=guild.name if guild else "",
        added_by=f"{ctx.author} ({ctx.author.id})",
    )
    await ctx.respond(
        f"✅ 已將伺服器 **{gname}**（ID: `{target_gid}`）加入 AI 遊戲白名單！\n"
        "此伺服器現在可以使用 `/guess_disease` 與 `/forensic`。",
        ephemeral=True,
    )


@bot.slash_command(name="whitelist_remove", description="【擁有者專用】將伺服器移出 AI 遊戲（猜病／法醫）白名單")
async def whitelist_remove(
    ctx,
    guild_id: str = discord.Option(
        str,
        description="伺服器 ID（留空則預設為目前所在伺服器）",
        default="",
        required=False,
    ),
):
    if not await _is_bot_owner(ctx.author.id):
        await ctx.respond("⛔ 此指令僅限 Bot 擁有者使用。", ephemeral=True)
        return

    raw = (guild_id or "").strip()
    if raw:
        if not raw.isdigit():
            await ctx.respond("❌ `guild_id` 必須為純數字的 Discord 伺服器 ID。", ephemeral=True)
            return
        target_gid = int(raw)
    else:
        if not ctx.guild_id:
            await ctx.respond("❌ 在私訊中使用時請指定 `guild_id`。", ephemeral=True)
            return
        target_gid = int(ctx.guild_id)

    guild = bot.get_guild(target_gid)
    gname = guild.name if guild else f"ID {target_gid}"
    removed = caibing_db.remove_allowed_guild(target_gid)
    in_env = target_gid in caibing_db.get_env_allowed_guild_ids()

    if in_env:
        note = "⚠️ 但此伺服器仍寫在 `.env` 的 `AI_ALLOWED_GUILD_IDS` 中，若要完全停用請同步移除 `.env` 設定並重啟。"
        prefix = f"🗑️ 已從動態白名單移除 **{gname}**（`{target_gid}`）。\n" if removed else f"ℹ️ **{gname}**（`{target_gid}`）不在動態白名單中。\n"
        await ctx.respond(prefix + note, ephemeral=True)
    elif removed:
        await ctx.respond(
            f"🗑️ 已將伺服器 **{gname}**（ID: `{target_gid}`）移出 AI 遊戲白名單。",
            ephemeral=True,
        )
    else:
        await ctx.respond(
            f"ℹ️ 伺服器 **{gname}**（ID: `{target_gid}`）原本就不在白名單中。",
            ephemeral=True,
        )


@bot.slash_command(name="whitelist_list", description="【擁有者專用】查看 AI 遊戲白名單與 Bot 已加入的伺服器列表")
async def whitelist_list(ctx):
    if not await _is_bot_owner(ctx.author.id):
        await ctx.respond("⛔ 此指令僅限 Bot 擁有者使用。", ephemeral=True)
        return

    env_ids = caibing_db.get_env_allowed_guild_ids()
    db_rows = caibing_db.list_db_allowed_guilds()
    db_map = {int(r["guild_id"]): r for r in db_rows}
    all_allowed = env_ids | set(db_map.keys())

    embed = discord.Embed(
        title="🛡️ AI 遊戲（猜病／法醫）伺服器白名單",
        description=f"目前共開通 **{len(all_allowed)}** 個伺服器（Bot 共加入 **{len(bot.guilds)}** 個伺服器）。",
        color=discord.Color.blue(),
    )

    if all_allowed:
        lines = []
        for gid in sorted(all_allowed):
            g = bot.get_guild(gid)
            gname = g.name if g else (db_map.get(gid, {}).get("guild_name") or "未加入 / 未知")
            sources = []
            if gid in env_ids:
                sources.append(".env")
            if gid in db_map:
                sources.append("動態指令")
            lines.append(f"✅ **{gname}** — `{gid}`（{' + '.join(sources)}）")
        text = "\n".join(lines)
        if len(text) > 1000:
            text = text[:990] + "\n…"
        embed.add_field(name="已開通白名單", value=text, inline=False)
    else:
        embed.add_field(
            name="已開通白名單",
            value="（目前為空，所有伺服器皆暫停使用 `/guess_disease` 與 `/forensic`。請在目標伺服器執行 `/whitelist_add` 開通）",
            inline=False,
        )

    joined_lines = []
    for g in sorted(bot.guilds, key=lambda x: x.name.lower()):
        mark = "✅" if g.id in all_allowed else "⛔"
        joined_lines.append(f"{mark} **{g.name}** — `{g.id}`（{g.member_count or '?'} 人）")
    joined_text = "\n".join(joined_lines) if joined_lines else "（無）"
    if len(joined_text) > 1000:
        joined_text = joined_text[:990] + "\n…"
    embed.add_field(name="Bot 目前所在伺服器總覽", value=joined_text, inline=False)
    embed.set_footer(text="使用 /whitelist_add 或 /whitelist_remove（可填 guild_id）管理白名單")

    await ctx.respond(embed=embed, ephemeral=True)


# =====================================================================
# 多雲端 AI 供應商開關與狀態監控（僅限 Bot 擁有者）
# =====================================================================
@bot.slash_command(name="ai_provider", description="【擁有者專用】動態啟用或停用指定雲端 AI 供應商")
async def ai_provider_toggle(
    ctx,
    provider: str = discord.Option(
        str,
        description="選擇 AI 供應商",
        choices=["Gemini", "Groq", "Cerebras", "NVIDIA NIM", "Cloudflare", "OpenRouter"],
    ),
    action: str = discord.Option(
        str,
        description="要執行的操作",
        choices=["啟用", "停用"],
    ),
):
    if not await _is_bot_owner(ctx.author.id):
        await ctx.respond("⛔ 此指令僅限 Bot 擁有者使用。", ephemeral=True)
        return

    key_map = {
        "Gemini": "gemini",
        "Groq": "groq",
        "Cerebras": "cerebras",
        "NVIDIA NIM": "nvidia",
        "Cloudflare": "cloudflare",
        "OpenRouter": "openrouter",
    }
    pkey = key_map[provider]
    enable = action == "啟用"
    caibing_db.set_provider_enabled(pkey, enable, updated_by=f"{ctx.author} ({ctx.author.id})")

    statuses = {s["name"]: s for s in caibing_llm.get_providers_status()}
    st = statuses.get(pkey, {})
    warn = ""
    if enable and not st.get("configured"):
        warn = "\n⚠️ 注意：`.env` 尚未填入此供應商的 API 金鑰，填入並重啟容器後就會自動啟用。"

    emoji = "✅" if enable else "⏸️"
    await ctx.respond(
        f"{emoji} 已**{action}** AI 供應商：**{provider}**（立即生效）。{warn}",
        ephemeral=True,
    )


@bot.slash_command(name="ai_status", description="【擁有者專用】查看所有雲端 AI 供應商的啟用狀態、速度與冷卻情形")
async def ai_status(ctx):
    if not await _is_bot_owner(ctx.author.id):
        await ctx.respond("⛔ 此指令僅限 Bot 擁有者使用。", ephemeral=True)
        return

    statuses = caibing_llm.get_providers_status()
    active_cnt = sum(1 for s in statuses if s["configured"] and s["enabled"])
    next_item = next((s for s in statuses if s.get("is_next")), None)
    next_str = f"｜🏃 下一棒：**{next_item['label']}**" if next_item else ""
    embed = discord.Embed(
        title="🔄 多雲端 AI 輪流接力狀態總覽",
        description=(
            f"模式：**輪流接力（Round-Robin）**（單發不雙燒額度，每輪交棒平均分攤各家 RPM／日額度）\n"
            f"目前共 **{active_cnt}** 家啟用在線{next_str}"
        ),
        color=discord.Color.green() if active_cnt > 0 else discord.Color.red(),
    )
    for s in statuses:
        if not s["configured"]:
            badge = "⚪ 未設金鑰"
        elif not s["enabled"]:
            badge = "⏸️ 已停用"
        elif s["healthy_models"] == 0:
            badge = "🟠 冷卻中"
        else:
            badge = "✅ 啟用中"

        baton_tag = " 🏃**【下一棒】**" if s.get("is_next") else ""
        ewma = s["ewma_sec"]
        lat_str = f"`{ewma:.2f}s`" if isinstance(ewma, (int, float)) else "尚無紀錄"
        calls = int(s.get("calls", 0))
        models_str = "、".join(f"`{m}`" for m in s["models"][:3])
        if len(s["models"]) > 3:
            models_str += f" 等 {len(s['models'])} 顆"
        reason_line = ""
        if s["configured"] and s["enabled"] and s["healthy_models"] == 0:
            cd_sec = int(s.get("cooldown_left_sec") or 0)
            cd_str = f"{cd_sec // 60}分{cd_sec % 60}秒" if cd_sec >= 60 else f"{cd_sec}秒"
            last_err = s.get("last_error") or "暫時異常"
            reason_line = f"\n原因：{last_err}（預計 `{cd_str}` 後自動重試）"
        embed.add_field(
            name=f"第 {s['order']} 棒｜{badge}｜{s['label']}{baton_tag}",
            value=(
                f"已接力：`{calls}` 次｜健康模型：`{s['healthy_models']}/{s['total_models']}`｜平均延遲：{lat_str}\n"
                f"模型：{models_str}{reason_line}"
            ),
            inline=False,
        )
    embed.set_footer(text="使用 /ai_provider 動態啟用／停用各供應商；失敗自動冷卻跳過並交棒下一家")
    await ctx.respond(embed=embed, ephemeral=True)


def _love_embed(target, result, revealed: int, spinning: str = None) -> discord.Embed:
    done = revealed >= len(RandomLove.FIELDS)
    embed = discord.Embed(
        title="💘 隨機戀愛挑戰",
        description=(
            f"{target.mention} 的命定對象是……" if not done
            else f"{target.mention} 的命定對象出爐了！"
        ),
        color=discord.Color.from_rgb(255, 105, 180),
    )
    for i, (key, label) in enumerate(RandomLove.FIELDS):
        if i < revealed:
            value = f"**{result[key]}**"
        elif i == revealed and spinning is not None:
            value = f"🎰 {spinning}"
        else:
            value = "❔"
        embed.add_field(name=label, value=value, inline=True)
    if done:
        embed.set_footer(text="不滿意？再抽一次 /love_challenge 吧！")
    return embed


@bot.slash_command(name="love_challenge", description="隨機戀愛挑戰：抽出你的命定對象條件")
async def love_challenge(ctx, member: discord.Member = None):
    target = member or ctx.author
    result = RandomLove.roll()

    await ctx.respond(embed=_love_embed(target, result, 0, RandomLove.random_value(RandomLove.FIELDS[0][0])))
    try:
        for i, (key, _) in enumerate(RandomLove.FIELDS):
            # 每個欄位輪播幾次再停下
            for _ in range(2):
                await asyncio.sleep(0.6)
                await ctx.edit(embed=_love_embed(target, result, i, RandomLove.random_value(key)))
            await asyncio.sleep(0.6)
            next_spin = None
            if i + 1 < len(RandomLove.FIELDS):
                next_spin = RandomLove.random_value(RandomLove.FIELDS[i + 1][0])
            await ctx.edit(embed=_love_embed(target, result, i + 1, next_spin))
    except discord.HTTPException as e:
        print(f"love_challenge 動畫失敗: {e}")
        await ctx.edit(embed=_love_embed(target, result, len(RandomLove.FIELDS)))


async def main():
    app = create_app(bot)
    server_config = uvicorn.Config(
        app,
        host=webpanel_config.WEB_HOST,
        port=webpanel_config.WEB_PORT,
        log_level="info",
    )
    server = uvicorn.Server(server_config)

    async with bot:
        bot_task = asyncio.create_task(bot.start(TOKEN))
        server_task = asyncio.create_task(server.serve())

        done, pending = await asyncio.wait({bot_task, server_task}, return_when=asyncio.FIRST_COMPLETED)

        if server_task in done:
            await bot.close()
        else:
            server.should_exit = True

        for task in pending:
            await task
        for task in done:
            task.result()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

    if should_restart:
        python = sys.executable
        os.execl(python, python, *sys.argv)
