import discord
import datetime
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
should_restart = False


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
    webpanel_db.init_db()
    if not temp_voice_cleanup.is_running():
        temp_voice_cleanup.start()
    if not attachment_cleanup.is_running():
        attachment_cleanup.start()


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


def _format_punish_settings(settings: dict) -> str:
    state = "✅ 已啟用" if settings["enabled"] else "⛔ 已停用"
    window = f"{settings['window_hours']} 小時內" if settings["window_hours"] else "累計 (不重置)"
    return (
        f"**發言懲罰系統**\n"
        f"狀態: {state}\n"
        f"發言上限: {settings['message_limit']} 則\n"
        f"禁言時間: {settings['timeout_hours']} 小時\n"
        f"計算方式: {window}"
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
        await ctx.respond(_format_punish_settings(settings), ephemeral=True)
        return

    settings = webpanel_db.set_punish_settings(
        ctx.guild.id,
        enabled=enabled,
        message_limit=limit,
        timeout_hours=hours,
        window_hours=window_hours,
    )
    await ctx.respond("已更新設定。\n" + _format_punish_settings(settings), ephemeral=True)


@bot.slash_command(name="punish_status", description="查看發言次數 (不填成員則查看自己)")
async def punish_status(ctx, member: discord.Member = None):
    if ctx.guild is None:
        await ctx.respond("這個指令只能在伺服器內使用。", ephemeral=True)
        return

    target = member or ctx.author
    settings = webpanel_db.get_punish_settings(ctx.guild.id)
    record = webpanel_db.get_message_count(ctx.guild.id, target.id)

    if not settings["enabled"]:
        await ctx.respond("本伺服器目前未啟用發言懲罰系統。", ephemeral=True)
        return

    if isinstance(target, discord.Member) and is_punish_exempt(target):
        await ctx.respond(f"{target.mention} 不受發言次數限制 (管理權限)。", ephemeral=True)
        return

    remaining = max(settings["message_limit"] - record["count"], 0)
    text = (
        f"{target.mention} 已發言 **{record['count']} / {settings['message_limit']}** 則，"
        f"還剩 **{remaining}** 則就會被禁言 {settings['timeout_hours']} 小時。"
    )
    if record.get("last_punished_at"):
        text += f"\n上次被自動禁言: {record['last_punished_at']} (UTC)"
    await ctx.respond(text, ephemeral=True)


@bot.slash_command(name="punish_reset", description="重置成員的發言次數")
@commands.has_role("admin")
async def punish_reset(ctx, member: discord.Member):
    webpanel_db.reset_message_count(ctx.guild.id, member.id)
    await ctx.respond(f"已重置 {member.mention} 的發言次數。", ephemeral=True)


@bot.slash_command(name="punish_ranking", description="查看發言次數排行 (接近上限的成員)")
@commands.has_role("admin")
async def punish_ranking(ctx):
    settings = webpanel_db.get_punish_settings(ctx.guild.id)
    rows = webpanel_db.list_message_counts(ctx.guild.id, limit=10)
    if not rows:
        await ctx.respond("目前沒有任何發言紀錄。", ephemeral=True)
        return

    lines = []
    for row in rows:
        member = ctx.guild.get_member(row["user_id"])
        name = member.display_name if member else f"<@{row['user_id']}>"
        lines.append(f"**{name}** - {row['count']} / {settings['message_limit']}")

    embed = discord.Embed(
        title="📊 發言次數統計",
        description="\n".join(lines),
        color=discord.Color.orange(),
    )
    await ctx.respond(embed=embed, ephemeral=True)


is_punish_exempt = webpanel_punish.is_exempt


async def handle_punish_quota(message):
    """統計成員發言次數，超過上限就自動禁言。"""
    settings = webpanel_db.get_punish_settings(message.guild.id)
    if not settings["enabled"]:
        return

    member = message.author
    if not isinstance(member, discord.Member) or is_punish_exempt(member):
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


@bot.event
async def on_message(message):
    if message.author.bot:
        return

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
    if ctx.channel.id in active_games:
        await ctx.respond("這個頻道已經有一場猜謎遊戲正在進行中！請先猜出答案或等待遊戲結束。", ephemeral=True)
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
