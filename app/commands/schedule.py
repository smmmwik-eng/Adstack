import re
from datetime import datetime, timedelta, timezone

import discord
import structlog
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select, update

from app.models import AdDelivery, ScheduledAdvertisement
from app.services.embeds import send_embed
from app.services.membership import active_membership
from app.services.moderation import content_hash
from app.services.scheduling import set_schedule_enabled


MESSAGE_LINK = re.compile(
    r"^https?://(?:canary\.|ptb\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?$",
    re.IGNORECASE,
)


class Schedule(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="schedule",
        description="Schedule your own Adflux+ ad message across participating servers",
    )
    @app_commands.describe(
        message_link="Link to your ad message in a server channel",
        interval_hours="Post every 5 or 24 hours",
        action="Create/update your schedule, or pause/resume it",
    )
    @app_commands.choices(
        interval_hours=[
            app_commands.Choice(name="Every 5 hours", value=5),
            app_commands.Choice(name="Every 24 hours", value=24),
        ],
        action=[
            app_commands.Choice(name="Create or update", value="set"),
            app_commands.Choice(name="Pause", value="pause"),
            app_commands.Choice(name="Resume", value="resume"),
        ],
    )
    async def schedule(
        self,
        interaction: discord.Interaction,
        message_link: str | None = None,
        interval_hours: int | None = None,
        action: str = "set",
    ) -> None:
        if action == "pause":
            async with self.bot.database.sessions() as session:
                schedule, changed = await set_schedule_enabled(
                    session,
                    interaction.user.id,
                    False,
                )
            if schedule is None:
                await send_embed(
                    interaction,
                    "You don't have an Adflux+ schedule to pause.",
                    ephemeral=True,
                )
            else:
                await send_embed(
                    interaction,
                    "Your Adflux+ schedule is paused."
                    if changed
                    else "Your Adflux+ schedule is already paused.",
                    ephemeral=True,
                )
            return

        async with self.bot.database.sessions() as session:
            membership = await active_membership(session, interaction.user.id)
        if membership is None:
            await send_embed(
                interaction,
                "An active Adflux+ membership is required to create or resume a schedule.",
                ephemeral=True,
            )
            return

        if action == "resume":
            async with self.bot.database.sessions() as session:
                schedule, changed = await set_schedule_enabled(
                    session,
                    interaction.user.id,
                    True,
                )
            if schedule is None:
                await send_embed(
                    interaction,
                    "You don't have an Adflux+ schedule to resume. Create one with a message link and interval.",
                    ephemeral=True,
                )
            else:
                await send_embed(
                    interaction,
                    f"Your Adflux+ schedule resumed. The next delivery is in {schedule.interval_hours} hours."
                    if changed
                    else "Your Adflux+ schedule is already active.",
                    ephemeral=True,
                )
            return

        if not message_link or interval_hours not in {5, 24}:
            await send_embed(
                interaction,
                "To create or update a schedule, provide your message link and choose a 5- or 24-hour interval.",
                ephemeral=True,
            )
            return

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
            await send_embed(interaction, "The linked server is not available to Adflux.", ephemeral=True)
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
        interval = interval_hours
        async with self.bot.database.sessions() as session:
            existing = await session.scalar(
                select(ScheduledAdvertisement)
                .where(ScheduledAdvertisement.user_id == interaction.user.id)
                .order_by(ScheduledAdvertisement.id.desc())
                .limit(1)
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
                existing.enabled = True
                existing.updated_at = now
                await session.execute(
                    update(AdDelivery)
                    .where(
                        AdDelivery.scheduled_ad_id == existing.id,
                        AdDelivery.status == "pending",
                    )
                    .values(
                        status="cancelled",
                        error="Delivery cancelled because the schedule was updated.",
                    )
                )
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
            f"Your ad is scheduled every {interval} hours. Adflux will check each server's rules before posting and DM you a delivery report.",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Schedule(bot))
