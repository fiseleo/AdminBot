"""發言次數懲罰系統的共用規則，bot 與管理面板共用同一份判斷。"""
import discord

from . import config


def is_exempt(member: discord.Member) -> bool:
    """管理員、伺服器擁有者與有管理權限的人不受發言次數限制。"""
    guild = getattr(member, "guild", None)
    if guild is not None and member.id == guild.owner_id:
        return True
    perms = member.guild_permissions
    if perms.administrator or perms.manage_messages or perms.manage_guild:
        return True
    return discord.utils.get(member.roles, name=config.ADMIN_ROLE_NAME) is not None
