import os
import secrets
from typing import List, Optional, Tuple

import discord
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import config, db
from .discord_oauth import build_authorize_url, exchange_code, fetch_discord_user

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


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
        channel_id: Optional[int] = None,
        author: Optional[str] = None,
        keyword: Optional[str] = None,
        page: int = 1,
    ):
        ctx, resp = await require_admin_context(request)
        if resp:
            return resp
        user, guild, member = ctx

        page = max(page, 1)
        limit = 50
        offset = (page - 1) * limit
        rows, total = db.query_messages(
            guild.id, channel_id=channel_id, author_query=author, keyword=keyword, limit=limit, offset=offset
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
                "filter_channel_id": channel_id,
                "filter_author": author or "",
                "filter_keyword": keyword or "",
            },
        )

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

    return app
