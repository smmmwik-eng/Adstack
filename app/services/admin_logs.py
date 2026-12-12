import logging
from typing import Any

import discord

from app.services.embeds import branded_embed


LOG = logging.getLogger("adstack.admin_logs")
ADMIN_LOG_PING_ROLE_ID = 1581279168937852990
PINGED_LOG_CATEGORIES = {"adpass", "blacklist", "reports"}


async def send_admin_log(
    bot,
    category: str,
    title: str,
    description: str,
    *,
    fields: dict[str, Any] | None = None,
    repeat_count: int = 1,
    existing_message: discord.Message | None = None,
) -> discord.Message | None:
    setting = {
        "warnings": "admin_warning_channel_id",
        "adpass": "admin_adpass_channel_id",
        "ads": "admin_ads_channel_id",
        "external": "admin_external_channel_id",
        "blacklist": "admin_blacklist_channel_id",
        "reports": "admin_reports_channel_id",
    }.get(category)
    channel_id = getattr(bot.settings, setting, None) if setting else None
    if not channel_id:
        LOG.error("Admin log channel is not configured", extra={"category": category})
        return None

    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            LOG.error(
                "Could not resolve admin log channel",
                extra={"category": category, "channel_id": channel_id, "error": str(exc)},
            )
            return None

    embed = branded_embed(description, title=title)
    for name, value in (fields or {}).items():
        embed.add_field(name=name[:256], value=str(value)[:1024] or "-", inline=False)
    if repeat_count > 1:
        embed.set_footer(
            text=f"This error has happened {repeat_count} times",
            icon_url=embed.footer.icon_url,
        )
    try:
        if existing_message:
            await existing_message.edit(embed=embed)
            return existing_message
        if category in PINGED_LOG_CATEGORIES:
            return await channel.send(
                content=f"<@&{ADMIN_LOG_PING_ROLE_ID}>",
                embed=embed,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False,
                    users=False,
                    roles=[discord.Object(id=ADMIN_LOG_PING_ROLE_ID)],
                    replied_user=False,
                ),
            )
        return await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.Forbidden, discord.HTTPException) as exc:
        LOG.error(
            "Could not deliver admin log",
            extra={"category": category, "channel_id": channel_id, "error": str(exc)},
        )
        return None


class AdminLogHandler(logging.Handler):
    def __init__(self, bot):
        super().__init__(level=logging.INFO)
        self.bot = bot

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(("adstack.admin_logs", "discord.http", "discord.gateway")):
            return
        try:
            message = self.format(record)
            for secret in (
                self.bot.settings.discord_token,
                self.bot.settings.database_url,
                self.bot.settings.redis_url,
            ):
                if secret:
                    message = message.replace(secret, "[REDACTED]")
            category = "warnings" if record.levelno >= logging.WARNING else "external"
            self.bot.loop.call_soon_threadsafe(
                self.bot.queue_admin_log,
                category,
                record.levelname,
                record.name,
                message,
            )
        except Exception:
            self.handleError(record)
