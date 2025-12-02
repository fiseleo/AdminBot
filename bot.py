import discord
import datetime
import sys
import os
import audioop
import uuid
import unicodedata
from discord.ext import commands, tasks
import DownloadStudent
import GuessStudent
import GuessRankSQL
import betting_market

with open("TOKEN.txt", "r") as f:
    TOKEN = f.read().strip()

if not TOKEN:
    print("No token found in TOKEN.txt")
    exit(1)

bot = discord.Bot()

# 儲存等待禁言的成員名單
pending_timeouts = {}
# 儲存猜謎遊戲狀態 {channel_id: {"answer": "Name"}}
active_games = {}
should_restart = False


def _to_unix_timestamp(source: datetime.datetime) -> int:
    return int(source.replace(tzinfo=datetime.timezone.utc).timestamp())


def build_bet_embed(bet: betting_market.Bet) -> discord.Embed:
    embed = discord.Embed(title="🎰 賭盤資訊", description=bet.question, color=discord.Color.purple())
    option_lines = []
    for option in bet.options:
        option_total = bet.option_totals.get(option, 0)
        option_lines.append(f"**{option}**：{option_total} 分")
    embed.add_field(name="選項", value="\n".join(option_lines), inline=False)
    status_text = "開放下注" if bet.is_open else "已截止"
    embed.add_field(name="狀態", value=status_text, inline=True)
    embed.add_field(name="總獎池", value=f"{bet.total_pool} 分", inline=True)
    if bet.close_time:
        if bet.is_open and bet.close_time > datetime.datetime.utcnow():
            embed.add_field(name="截止時間", value=f"<t:{_to_unix_timestamp(bet.close_time)}:R>", inline=False)
        else:
            embed.add_field(name="截止時間", value=f"<t:{_to_unix_timestamp(bet.close_time)}:F>", inline=False)
    embed.set_footer(text=f"開盤管理員: {bet.created_by_name}")
    return embed


async def _send_bet_notification(channel_id: int, message: str) -> None:
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception as err:
            print(f"無法取得頻道 {channel_id} 發送賭盤通知: {err}")
            return
    try:
        await channel.send(message)
    except Exception as err:
        print(f"發送賭盤通知失敗: {err}")


@tasks.loop(seconds=30)
async def bet_watchdog():
    for bet in betting_market.list_active_bets():
        if betting_market.auto_close_if_needed(bet):
            await _send_bet_notification(
                bet.channel_id,
                f"⏰ 賭盤「{bet.question}」已自動截止下注，請管理員使用 /bet_resolve 結算。",
            )


@bet_watchdog.before_loop
async def bet_watchdog_before_loop():
    await bot.wait_until_ready()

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
    if not bet_watchdog.is_running():
        bet_watchdog.start()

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

@bot.event
async def on_message(message):
    if message.author.bot:
        return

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


@bot.slash_command(name="bet_open", description="開啟新的賭盤")
@commands.has_role("admin")
async def bet_open(
    ctx,
    question: str = discord.Option(str, description="賭盤問題內容", max_length=200),
    options: str = discord.Option(str, description="使用 | 分隔選項 (例: 選項A | 選項B)", max_length=200),
    close_minutes: int = discord.Option(
        int,
        description="下注截止分鐘 (0 表示不限)",
        default=5,
        min_value=0,
        max_value=1440,
    ),
):
    option_list = [part.strip() for part in options.split("|")]
    option_list = [opt for opt in option_list if opt]
    if len(option_list) < 2:
        await ctx.respond("請至少提供兩個選項，並以 | 分隔。", ephemeral=True)
        return

    try:
        bet = betting_market.open_bet(
            channel_id=ctx.channel.id,
            question=question,
            options=option_list,
            created_by=ctx.author.id,
            created_by_name=ctx.author.display_name,
            close_after_minutes=close_minutes,
        )
    except ValueError as err:
        await ctx.respond(str(err), ephemeral=True)
        return

    embed = build_bet_embed(bet)
    await ctx.respond(f"{ctx.author.mention} 開啟了新的賭盤！", embed=embed)


@bot.slash_command(name="bet", description="對目前賭盤下注")
async def bet_place(
    ctx,
    amount: int = discord.Option(int, description="下注分數", min_value=1),
    option: str = discord.Option(str, description="要下注的選項", max_length=80),
):
    bet = betting_market.get_active_bet(ctx.channel.id)
    if not bet:
        await ctx.respond("這個頻道目前沒有進行中的賭盤。", ephemeral=True)
        return

    betting_market.auto_close_if_needed(bet)
    if not bet.is_open:
        await ctx.respond("賭盤已停止下注。", ephemeral=True)
        return

    balance = GuessRankSQL.get_user_score(ctx.author.id)
    if balance < amount:
        await ctx.respond(f"你的可用分數不足，目前僅有 {balance} 分。", ephemeral=True)
        return

    try:
        bet, entry, is_new_entry = betting_market.place_bet(
            channel_id=ctx.channel.id,
            user_id=ctx.author.id,
            username=ctx.author.name,
            option=option,
            amount=amount,
        )
    except ValueError as err:
        await ctx.respond(str(err), ephemeral=True)
        return

    GuessRankSQL.add_score(ctx.author.id, ctx.author.name, -amount)

    action_text = "下注" if is_new_entry else "加注"
    option_total = bet.option_totals.get(entry.option, 0)
    await ctx.respond(
        f"{ctx.author.mention} {action_text} {amount} 分於 **{entry.option}**。"
        f" (個人總注 {entry.amount} 分，該選項總注 {option_total} 分，總獎池 {bet.total_pool} 分)",
        allowed_mentions=discord.AllowedMentions(users=True),
    )


@bot.slash_command(name="bet_status", description="查看賭盤狀態")
async def bet_status(ctx):
    bet = betting_market.get_active_bet(ctx.channel.id)
    if not bet:
        await ctx.respond("這個頻道目前沒有賭盤。", ephemeral=True)
        return

    betting_market.auto_close_if_needed(bet)
    embed = build_bet_embed(bet)
    await ctx.respond(embed=embed)


@bot.slash_command(name="bet_close", description="停止賭盤下注")
@commands.has_role("admin")
async def bet_close(ctx):
    try:
        bet = betting_market.close_betting(ctx.channel.id)
    except ValueError as err:
        await ctx.respond(str(err), ephemeral=True)
        return

    embed = build_bet_embed(bet)
    await ctx.respond("賭盤已停止下注，請稍後結算。", embed=embed)


@bot.slash_command(name="bet_resolve", description="結算賭盤結果")
@commands.has_role("admin")
async def bet_resolve(
    ctx,
    winning_option: str = discord.Option(str, description="獲勝選項", max_length=80),
):
    try:
        bet, results = betting_market.resolve_bet(ctx.channel.id, winning_option)
    except ValueError as err:
        await ctx.respond(str(err), ephemeral=True)
        return

    canonical_option = bet.normalize_option(winning_option) or winning_option.strip()

    if not results:
        await ctx.respond(
            f"賭盤結算完成。獲勝選項為 **{canonical_option}**，但沒有玩家獲勝。總獎池 {bet.total_pool} 分。"
        )
        return

    lines = []
    for result in results:
        GuessRankSQL.add_score(result["user_id"], result["username"], result["payout"])
        net_gain = result["payout"] - result["bet_amount"]
        lines.append(
            f"<@{result['user_id']}> 投注 {result['bet_amount']} 分 → 領回 {result['payout']} 分 (淨收益 {net_gain:+} 分)"
        )

    embed = discord.Embed(title="🎉 賭盤結算", description=bet.question, color=discord.Color.green())
    embed.add_field(name="獲勝選項", value=canonical_option, inline=False)
    embed.add_field(name="獎勵明細", value="\n".join(lines), inline=False)
    embed.set_footer(text=f"總獎池 {bet.total_pool} 分")
    await ctx.respond(embed=embed)


@bot.slash_command(name="bet_cancel", description="取消賭盤並退款")
@commands.has_role("admin")
async def bet_cancel(ctx):
    try:
        bet = betting_market.cancel_bet(ctx.channel.id)
    except ValueError as err:
        await ctx.respond(str(err), ephemeral=True)
        return

    refunded_total = 0
    for entry in bet.bets.values():
        GuessRankSQL.add_score(entry.user_id, entry.username, entry.amount)
        refunded_total += entry.amount

    await ctx.respond(
        f"賭盤已取消並退款，共退還 {refunded_total} 分給 {len(bet.bets)} 位玩家。"
    )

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

bot.run(TOKEN)

if should_restart:
    python = sys.executable
    os.execl(python, python, *sys.argv)
