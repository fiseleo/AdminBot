import datetime
import os
import secrets
from typing import List, Optional, Tuple

import discord
from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import attachments, config, db, punish
from .discord_oauth import build_authorize_url, exchange_code, fetch_discord_user

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _optional_int(value: Optional[str]) -> Optional[int]:
    """把查詢字串轉成 int；空字串或非數字一律當作未填。"""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def create_app(bot: discord.Bot) -> FastAPI:
    app = FastAPI(title="AdminBot 管理面板")
    app.add_middleware(SessionMiddleware, secret_key=config.WEB_SECRET_KEY)
    app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
    templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

    async def get_member(guild: discord.Guild, user_id: int) -> Optional[discord.Member]:
        member = guild.get_member(user_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(user_id)
        except (discord.NotFound, discord.HTTPException):
            return None

    async def get_member_guilds(user_id: int) -> List[discord.Guild]:
        guilds = []
        for guild in bot.guilds:
            member = await get_member(guild, user_id)
            if member is not None:
                guilds.append(guild)
        return guilds

    def is_admin_member(member: discord.Member) -> bool:
        return discord.utils.get(member.roles, name=config.ADMIN_ROLE_NAME) is not None

    def current_user(request: Request) -> Optional[dict]:
        return request.session.get("user")

    async def require_context(request: Request) -> Tuple[Optional[tuple], Optional[HTMLResponse]]:
        """Return ((user, guild, member), None) or (None, redirect/error response)."""
        user = current_user(request)
        if not user:
            return None, RedirectResponse("/login")

        guild_id = request.session.get("guild_id")
        if guild_id is None:
            return None, RedirectResponse("/select-guild")

        guild = bot.get_guild(guild_id)
        if guild is None:
            request.session.pop("guild_id", None)
            return None, RedirectResponse("/select-guild")

        member = await get_member(guild, user["id"])
        if member is None:
            request.session.pop("guild_id", None)
            return None, RedirectResponse("/select-guild")

        return (user, guild, member), None

    async def require_admin_context(request: Request):
        ctx, resp = await require_context(request)
        if resp:
            return None, resp
        user, guild, member = ctx
        if not is_admin_member(member):
            return None, HTMLResponse("你沒有管理員權限。", status_code=403)
        return ctx, None

    # ---------- auth ----------

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        user = current_user(request)
        if not user:
            return templates.TemplateResponse(request, "landing.html", {"user": None})

        guild_id = request.session.get("guild_id")
        if guild_id is None:
            return RedirectResponse("/select-guild")

        guild = bot.get_guild(guild_id)
        member = await get_member(guild, user["id"]) if guild else None
        if guild is None or member is None:
            request.session.pop("guild_id", None)
            return RedirectResponse("/select-guild")

        if is_admin_member(member):
            return RedirectResponse("/admin")
        return RedirectResponse("/me")

    @app.get("/login")
    async def login(request: Request):
        state = secrets.token_urlsafe(16)
        request.session["oauth_state"] = state
        return RedirectResponse(build_authorize_url(state))

    @app.get("/logout")
    async def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/")

    @app.get("/callback")
    async def callback(request: Request, code: Optional[str] = None, state: Optional[str] = None):
        expected_state = request.session.pop("oauth_state", None)
        if not code or not state or state != expected_state:
            return HTMLResponse("登入驗證失敗，請重新登入。", status_code=400)

        try:
            token_data = await exchange_code(code)
            discord_user = await fetch_discord_user(token_data["access_token"])
        except Exception as err:
            return HTMLResponse(f"登入失敗：{err}", status_code=400)

        user_id = int(discord_user["id"])
        request.session["user"] = {
            "id": user_id,
            "username": discord_user.get("username") or str(user_id),
        }
        request.session.pop("guild_id", None)
        return RedirectResponse("/select-guild")

    # ---------- server picker ----------

    @app.get("/select-guild", response_class=HTMLResponse)
    async def select_guild(request: Request):
        user = current_user(request)
        if not user:
            return RedirectResponse("/login")

        guilds = await get_member_guilds(user["id"])
        guild_list = [{"id": g.id, "name": g.name} for g in guilds]

        return templates.TemplateResponse(request, "select_guild.html", {"user": user, "guilds": guild_list})

    @app.post("/select-guild/{guild_id}")
    async def choose_guild(request: Request, guild_id: int):
        user = current_user(request)
        if not user:
            return RedirectResponse("/login")

        guild = bot.get_guild(guild_id)
        member = await get_member(guild, user["id"]) if guild else None
        if guild is None or member is None:
            return HTMLResponse("你不是這個伺服器的成員，或機器人不在這個伺服器。", status_code=403)

        request.session["guild_id"] = guild_id
        return RedirectResponse("/", status_code=303)

    # ---------- member self-service ----------

    @app.get("/me", response_class=HTMLResponse)
    async def member_home(request: Request):
        ctx, resp = await require_context(request)
        if resp:
            return resp
        user, guild, member = ctx
        return templates.TemplateResponse(
            request, "member_home.html", {"user": user, "guild": guild, "is_admin": is_admin_member(member)}
        )

    @app.get("/me/roles", response_class=HTMLResponse)
    async def member_roles(request: Request):
        ctx, resp = await require_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        member_role_ids = {r.id for r in member.roles}
        roles = []
        for row in db.list_claimable_roles(guild.id, enabled_only=True):
            guild_role = guild.get_role(row["role_id"])
            if guild_role is None:
                continue
            roles.append(
                {
                    "id": row["role_id"],
                    "name": guild_role.name,
                    "description": row["description"] or "",
                    "owned": row["role_id"] in member_role_ids,
                }
            )

        publish = db.get_role_publish(guild.id)
        publish_channel = guild.get_channel(publish["channel_id"]) if publish else None

        return templates.TemplateResponse(
            request,
            "roles.html",
            {
                "user": user,
                "guild": guild,
                "roles": roles,
                "publish_channel": publish_channel,
                "is_admin": is_admin_member(member),
            },
        )

    @app.get("/me/voice", response_class=HTMLResponse)
    async def member_voice(request: Request):
        ctx, resp = await require_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        existing = db.get_temp_voice_channel_by_owner(guild.id, user["id"])
        channel = None
        if existing:
            channel = guild.get_channel(existing["channel_id"])
            if channel is None:
                db.remove_temp_voice_channel(existing["channel_id"])

        hub_channel_id = db.get_voice_hub_channel(guild.id)
        hub_channel = guild.get_channel(hub_channel_id) if hub_channel_id else None

        return templates.TemplateResponse(
            request,
            "voice.html",
            {
                "user": user,
                "guild": guild,
                "channel": channel,
                "hub_channel": hub_channel,
                "is_admin": is_admin_member(member),
            },
        )

    @app.post("/me/voice/delete")
    async def member_delete_voice(request: Request):
        ctx, resp = await require_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        existing = db.get_temp_voice_channel_by_owner(guild.id, user["id"])
        if existing:
            channel = guild.get_channel(existing["channel_id"])
            if channel is not None:
                await channel.delete(reason="擁有者手動刪除臨時語音頻道")
            db.remove_temp_voice_channel(existing["channel_id"])

        return RedirectResponse("/me/voice", status_code=303)

    # ---------- admin ----------

    @app.get("/admin", response_class=HTMLResponse)
    async def admin_home(request: Request):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx
        return templates.TemplateResponse(
            request, "admin_home.html", {"user": user, "guild": guild, "is_admin": True}
        )

    @app.get("/admin/logs", response_class=HTMLResponse)
    async def admin_logs(
        request: Request,
        channel_id: Optional[str] = None,
        author: Optional[str] = None,
        keyword: Optional[str] = None,
        page: Optional[str] = None,
    ):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        # 表單的「全部頻道」會送出空字串，直接標註成 int 會觸發 422
        channel_id_value = _optional_int(channel_id)
        page = max(_optional_int(page) or 1, 1)
        limit = 50
        offset = (page - 1) * limit
        rows, total = db.query_messages(
            guild.id, channel_id=channel_id_value, author_query=author, keyword=keyword, limit=limit, offset=offset
        )
        channels = db.distinct_channels(guild.id)
        total_pages = max((total + limit - 1) // limit, 1)

        return templates.TemplateResponse(
            request,
            "admin_logs.html",
            {
                "user": user,
                "guild": guild,
                "is_admin": True,
                "messages": rows,
                "channels": channels,
                "total": total,
                "page": page,
                "total_pages": total_pages,
                "filter_channel_id": channel_id_value,
                "filter_author": author or "",
                "filter_keyword": keyword or "",
            },
        )

    @app.get("/admin/attachments/{file_path:path}")
    async def admin_attachment(request: Request, file_path: str):
        """對話紀錄的圖片備份，跟紀錄本身一樣只開放管理員存取。"""
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        target = attachments.resolve_path(guild.id, file_path)
        if target is None:
            return HTMLResponse("找不到此附件。", status_code=404)
        return FileResponse(target)

    @app.get("/admin/roles", response_class=HTMLResponse)
    async def admin_roles(request: Request):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        claimable = {row["role_id"]: row for row in db.list_claimable_roles(guild.id)}
        roles = []
        for role in guild.roles:
            if role.is_default():
                continue
            row = claimable.get(role.id)
            roles.append(
                {
                    "id": role.id,
                    "name": role.name,
                    "enabled": bool(row["enabled"]) if row else False,
                    "description": row["description"] if row else "",
                }
            )
        roles.sort(key=lambda r: r["name"])

        text_channels = [c for c in guild.channels if isinstance(c, discord.TextChannel)]
        text_channels.sort(key=lambda c: c.name)

        publish = db.get_role_publish(guild.id)

        return templates.TemplateResponse(
            request,
            "admin_roles.html",
            {
                "user": user,
                "guild": guild,
                "is_admin": True,
                "roles": roles,
                "text_channels": text_channels,
                "publish_channel_id": publish["channel_id"] if publish else None,
            },
        )

    @app.post("/admin/roles/publish")
    async def admin_publish_roles(request: Request, channel_id: int = Form(...)):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        channel = guild.get_channel(channel_id)
        if channel is None or not isinstance(channel, discord.TextChannel):
            return HTMLResponse("找不到此文字頻道。", status_code=404)

        claimable = db.list_claimable_roles(guild.id, enabled_only=True)
        if not claimable:
            return HTMLResponse("目前沒有開放任何可自助領取的身分組，請先在上方設定。", status_code=400)

        embed = discord.Embed(
            title="🎭 自助領取身分組",
            description="點擊下方按鈕即可領取或取消該身分組。",
            color=discord.Color.blurple(),
        )
        view = discord.ui.View(timeout=None)
        for row in claimable:
            role = guild.get_role(row["role_id"])
            if role is None:
                continue
            view.add_item(
                discord.ui.Button(
                    label=role.name[:80],
                    style=discord.ButtonStyle.primary,
                    custom_id=f"roleclaim:{role.id}",
                )
            )

        publish = db.get_role_publish(guild.id)
        posted = None

        if publish and publish["channel_id"] == channel.id:
            try:
                old_message = await channel.fetch_message(publish["message_id"])
                posted = await old_message.edit(embed=embed, view=view)
            except (discord.NotFound, discord.HTTPException):
                posted = None
        elif publish:
            old_channel = guild.get_channel(publish["channel_id"])
            if old_channel is not None:
                try:
                    old_message = await old_channel.fetch_message(publish["message_id"])
                    await old_message.delete()
                except (discord.NotFound, discord.HTTPException):
                    pass

        if posted is None:
            posted = await channel.send(embed=embed, view=view)

        db.set_role_publish(guild.id, channel.id, posted.id)
        return RedirectResponse("/admin/roles", status_code=303)

    @app.post("/admin/roles/{role_id}")
    async def admin_update_role(
        request: Request, role_id: int, enabled: Optional[str] = Form(None), description: str = Form("")
    ):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        role = guild.get_role(role_id)
        if role is None:
            return HTMLResponse("找不到此身分組。", status_code=404)

        db.set_claimable_role(guild.id, role_id, role.name, description.strip(), enabled is not None)
        return RedirectResponse("/admin/roles", status_code=303)

    @app.get("/admin/voice", response_class=HTMLResponse)
    async def admin_voice(request: Request):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        channels = []
        for row in db.list_temp_voice_channels(guild.id):
            channel = guild.get_channel(row["channel_id"])
            channels.append(
                {
                    **row,
                    "exists": channel is not None,
                    "member_count": len(channel.members) if channel is not None else 0,
                }
            )

        hub_channel_id = db.get_voice_hub_channel(guild.id)
        voice_channels = [c for c in guild.channels if isinstance(c, discord.VoiceChannel)]
        voice_channels.sort(key=lambda c: c.name)

        return templates.TemplateResponse(
            request,
            "admin_voice.html",
            {
                "user": user,
                "guild": guild,
                "is_admin": True,
                "channels": channels,
                "voice_channels": voice_channels,
                "hub_channel_id": hub_channel_id,
            },
        )

    @app.post("/admin/voice/hub")
    async def admin_set_voice_hub(request: Request, hub_channel_id: Optional[str] = Form(None)):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        if not hub_channel_id:
            db.set_voice_hub_channel(guild.id, None)
            return RedirectResponse("/admin/voice", status_code=303)

        channel = guild.get_channel(int(hub_channel_id))
        if channel is None or not isinstance(channel, discord.VoiceChannel):
            return HTMLResponse("找不到此語音頻道。", status_code=404)

        db.set_voice_hub_channel(guild.id, channel.id)
        return RedirectResponse("/admin/voice", status_code=303)

    @app.post("/admin/voice/{channel_id}/delete")
    async def admin_delete_voice(request: Request, channel_id: int):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        channel = guild.get_channel(channel_id)
        if channel is not None:
            await channel.delete(reason=f"管理員 {user['username']} 於面板手動刪除")
        db.remove_temp_voice_channel(channel_id)

        return RedirectResponse("/admin/voice", status_code=303)

    # ---------- 發言懲罰 ----------

    @app.get("/admin/punish", response_class=HTMLResponse)
    async def admin_punish(request: Request):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        settings = db.get_punish_settings(guild.id)
        now = datetime.datetime.now(datetime.timezone.utc)

        # 只有被加入名單的成員會被計數與禁言
        counters = []
        for row in db.list_punish_targets(guild.id):
            target = guild.get_member(row["user_id"])
            timed_out_until = None
            if target is not None and target.communication_disabled_until is not None:
                if target.communication_disabled_until > now:
                    timed_out_until = target.communication_disabled_until
            counters.append(
                {
                    **row,
                    "name": target.display_name
                    if target is not None
                    else f"(已離開) {row['user_name'] or row['user_id']}",
                    "exempt": target is not None and punish.is_exempt(target),
                    "timed_out_until": timed_out_until,
                }
            )

        return templates.TemplateResponse(
            request,
            "admin_punish.html",
            {
                "user": user,
                "guild": guild,
                "is_admin": True,
                "settings": settings,
                "counters": counters,
            },
        )

    @app.post("/admin/punish/settings")
    async def admin_punish_settings(
        request: Request,
        enabled: Optional[str] = Form(None),
        message_limit: int = Form(...),
        timeout_hours: int = Form(...),
        window_hours: int = Form(0),
    ):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        if message_limit < 1:
            return HTMLResponse("發言上限必須至少為 1。", status_code=400)
        # Discord 的禁言上限是 28 天
        if not 1 <= timeout_hours <= 672:
            return HTMLResponse("禁言時數必須介於 1 到 672 小時 (28 天)。", status_code=400)
        if window_hours < 0:
            return HTMLResponse("計算時間窗不可為負數。", status_code=400)

        db.set_punish_settings(
            guild.id,
            enabled=enabled is not None,
            message_limit=message_limit,
            timeout_hours=timeout_hours,
            window_hours=window_hours,
        )
        return RedirectResponse("/admin/punish", status_code=303)

    @app.post("/admin/punish/targets")
    async def admin_punish_add_target(
        request: Request,
        user_id: str = Form(...),
        message_limit: Optional[str] = Form(None),
        timeout_hours: Optional[str] = Form(None),
        window_hours: Optional[str] = Form(None),
    ):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        target_id = _optional_int(user_id)
        if target_id is None:
            return HTMLResponse("請填寫正確的 Discord 使用者 ID。", status_code=400)

        limit_value = _optional_int(message_limit)
        hours_value = _optional_int(timeout_hours)
        window_value = _optional_int(window_hours)
        if limit_value is not None and limit_value < 1:
            return HTMLResponse("發言上限必須至少為 1。", status_code=400)
        if hours_value is not None and not 1 <= hours_value <= 672:
            return HTMLResponse("禁言時數必須介於 1 到 672 小時 (28 天)。", status_code=400)
        if window_value is not None and window_value < 0:
            return HTMLResponse("計算時間窗不可為負數。", status_code=400)

        target = await get_member(guild, target_id)
        if target is None:
            return HTMLResponse("在這個伺服器找不到此成員。", status_code=404)

        db.add_punish_target(
            guild.id,
            target.id,
            str(target),
            message_limit=limit_value,
            timeout_hours=hours_value,
            window_hours=window_value,
            added_by=user["username"],
        )
        db.reset_message_count(guild.id, target.id)
        return RedirectResponse("/admin/punish", status_code=303)

    @app.post("/admin/punish/{user_id}/remove")
    async def admin_punish_remove_target(request: Request, user_id: int):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        db.remove_punish_target(guild.id, user_id)
        db.reset_message_count(guild.id, user_id)
        return RedirectResponse("/admin/punish", status_code=303)

    @app.post("/admin/punish/{user_id}/reset")
    async def admin_punish_reset(request: Request, user_id: int):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        db.reset_message_count(guild.id, user_id)
        return RedirectResponse("/admin/punish", status_code=303)

    @app.post("/admin/punish/{user_id}/untimeout")
    async def admin_punish_untimeout(request: Request, user_id: int):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        target = await get_member(guild, user_id)
        if target is None:
            return HTMLResponse("找不到此成員。", status_code=404)

        try:
            await target.remove_timeout(reason=f"管理員 {user['username']} 於面板解除禁言")
        except discord.Forbidden:
            return HTMLResponse("機器人權限不足，無法解除禁言。", status_code=403)

        db.reset_message_count(guild.id, user_id)
        return RedirectResponse("/admin/punish", status_code=303)

    return app
