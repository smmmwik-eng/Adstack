import logging
from typing import Any

import discord

from app.services.embeds import branded_embed


LOG = logging.getLogger("adstack.admin_logs")


async def send_admin_log(
    bot,
    category: str,
    title: str,
    description: str,
    *,
    fields: dict[str, Any] | None = None,
) -> None:
    setting = {
        "warnings": "admin_warning_channel_id",
        "adpass": "admin_adpass_channel_id",
        "badges": "admin_badges_channel_id",
        "external": "admin_external_channel_id",
        "blacklist": "admin_blacklist_channel_id",
        "reports": "admin_reports_channel_id",
    }.get(category)
    channel_id = getattr(bot.settings, setting, None) if setting else None
    if not channel_id:
        LOG.error("Admin log channel is not configured", extra={"category": category})
        return

    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            LOG.error(
                "Could not resolve admin log channel",
                extra={"category": category, "channel_id": channel_id, "error": str(exc)},
            )
            return

    embed = branded_embed(
        description,
        title=title,
        image_asset="admin_logs",
    )
    for name, value in (fields or {}).items():
        embed.add_field(name=name[:256], value=str(value)[:1024] or "-", inline=False)
    try:
        await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.Forbidden, discord.HTTPException) as exc:
        LOG.error(
            "Could not deliver admin log",
            extra={"category": category, "channel_id": channel_id, "error": str(exc)},
        )


class AdminLogHandler(logging.Handler):
    def __init__(self, bot):
        super().__init__(level=logging.INFO)
        self.bot = bot

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("adstack.admin_logs"):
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
