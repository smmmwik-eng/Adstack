import re
from datetime import datetime, timedelta, timezone

import discord
import structlog
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.commands.access import require_adplus
from app.models import ScheduledAdvertisement
from app.services.embeds import send_embed
from app.services.moderation import content_hash


MESSAGE_LINK = re.compile(
    r"^https?://(?:canary\.|ptb\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?$",
    re.IGNORECASE,
)


class Schedule(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="schedule",
        description="Schedule your own AdPlus ad message across participating servers",
    )
    @app_commands.describe(
        message_link="Link to your ad message in a server channel",
        interval_hours="Post every 5 or 24 hours",
    )
    @app_commands.choices(
        interval_hours=[
            app_commands.Choice(name="Every 5 hours", value=5),
            app_commands.Choice(name="Every 24 hours", value=24),
        ]
    )
    @app_commands.check(require_adplus)
    async def schedule(
        self,
        interaction: discord.Interaction,
        message_link: str,
        interval_hours: app_commands.Choice[int],
    ) -> None:
        match = MESSAGE_LINK.fullmatch(message_link.strip())
        if match is None:
            await send_embed(
                interaction,
                "Provide a Discord message link in the form https://discord.com/channels/server/channel/message.",
                ephemeral=True,
            )
            return
        guild_id, channel_id, message_id = map(int, match.groups())
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            await send_embed(interaction, "The linked server is not available to AdStack.", ephemeral=True)
            return
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if getattr(getattr(channel, "guild", None), "id", None) != guild_id:
                raise ValueError("The linked channel does not belong to the linked server.")
            message = await channel.fetch_message(message_id)
        except ValueError as exc:
            await send_embed(interaction, str(exc), ephemeral=True)
            return
        except discord.NotFound:
            await send_embed(interaction, "The linked message could not be found.", ephemeral=True)
            return
        except (discord.Forbidden, discord.HTTPException):
            await send_embed(interaction, "I couldn't access the linked message.", ephemeral=True)
            return
        if message.author.id != interaction.user.id:
            await send_embed(interaction, "You can only schedule a message you sent.", ephemeral=True)
            return

        parts = [message.content.strip()] if message.content.strip() else []
        parts.extend(attachment.url for attachment in message.attachments)
        for embed in message.embeds:
            if embed.image and embed.image.url:
                parts.append(embed.image.url)
            elif embed.thumbnail and embed.thumbnail.url:
                parts.append(embed.thumbnail.url)
        content = "\n".join(parts).strip()
        if not content or len(content) > 1800:
            await send_embed(
                interaction,
                "The linked ad must contain text or an image and fit within 1,800 characters after copying.",
                ephemeral=True,
            )
            return

        now = datetime.now(timezone.utc)
        interval = interval_hours.value
        async with self.bot.database.sessions() as session:
            existing = await session.scalar(
                select(ScheduledAdvertisement).where(
                    ScheduledAdvertisement.user_id == interaction.user.id,
                    ScheduledAdvertisement.enabled.is_(True),
                )
            )
            if existing is None:
                existing = ScheduledAdvertisement(
                    user_id=interaction.user.id,
                    content=content,
                    content_hash=content_hash(content),
                    interval_hours=interval,
                    next_run_at=now + timedelta(hours=interval),
                )
                session.add(existing)
            else:
                existing.content = content
                existing.content_hash = content_hash(content)
                existing.interval_hours = interval
                existing.next_run_at = now + timedelta(hours=interval)
                existing.updated_at = now
            await session.commit()
            schedule_id = existing.id
        structlog.get_logger().info(
            "adplus_schedule_saved",
            scheduled_ad_id=schedule_id,
            user_id=interaction.user.id,
            interval_hours=interval,
        )
        await send_embed(
            interaction,
            f"Your ad is scheduled every {interval} hours. AdStack will check each server's rules before posting and DM you a delivery report.",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Schedule(bot))
