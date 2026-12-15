import time

import discord
import structlog
from discord.ext import commands
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.models import AdReport, ServerConfiguration
from app.services.advertising import submit_advertisement
from app.services.embeds import branded_embed
from app.services.reporting import publish_advertisement_log, publish_report


SUPPORT_SERVER_URL = "https://discord.gg/tKtcnEpB79"


class SupportServerView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Button(
                label="Support Server",
                style=discord.ButtonStyle.link,
                url=SUPPORT_SERVER_URL,
            )
        )


class AdvertisingListener(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._advertising_channel_cache: dict[int, tuple[int | None, float]] = {}

    def invalidate_advertising_channel_cache(self, guild_id: int) -> None:
        self._advertising_channel_cache.pop(guild_id, None)

    async def _configured_advertising_channel(self, guild_id: int) -> int | None:
        cached = self._advertising_channel_cache.get(guild_id)
        if cached and time.monotonic() - cached[1] < 30:
            return cached[0]
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == guild_id
                )
            )
        channel_id = config.advertising_channel_id if config else None
        self._advertising_channel_cache[guild_id] = (
            channel_id,
            time.monotonic(),
        )
        return channel_id

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self._review_message(message)

    @commands.Cog.listener()
    async def on_message_edit(
        self,
        before: discord.Message,
        after: discord.Message,
    ) -> None:
        if self._ad_content(before) == self._ad_content(after):
            return
        await self._review_message(after)

    @staticmethod
    def _ad_content(message: discord.Message) -> str:
        return "\n".join(
            part
            for part in (
                message.content.strip(),
                *(attachment.url for attachment in message.attachments),
            )
            if part
        )

    async def _review_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        if await self._configured_advertising_channel(message.guild.id) != message.channel.id:
            return
        if self.bot.maintenance:
            return

        role_ids = (
            {role.id for role in message.author.roles}
            if isinstance(message.author, discord.Member)
            else set()
        )
        ad_content = self._ad_content(message)
        try:
            result = await submit_advertisement(
                self.bot,
                guild_id=message.guild.id,
                advertiser_id=message.author.id,
                username=str(message.author),
                content=ad_content,
                member_role_ids=role_ids,
                channel_id=message.channel.id,
                message_id=message.id,
            )
        except SQLAlchemyError:
            structlog.get_logger().exception(
                "channel_advertisement_submission_failed",
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                user_id=message.author.id,
            )
            await self._delete_and_notify(
                message,
                "Adflux couldn't verify this advertisement because its database is unavailable. Try again later.",
            )
            return

        if not result.accepted:
            reason = result.message
            if reason.startswith("Advertisement rejected:\n"):
                reason = reason.split("\n", 1)[1]
            await self._delete_and_notify(message, reason)
        elif result.advertisement_id is not None:
            await publish_advertisement_log(
                self.bot,
                message,
                result.advertisement_id,
            )
        else:
            structlog.get_logger().error(
                "accepted_advertisement_missing_id",
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                user_id=message.author.id,
            )

    async def _delete_and_notify(self, message: discord.Message, reason: str) -> None:
        try:
            await message.delete()
        except discord.NotFound:
            return
        except discord.Forbidden:
            structlog.get_logger().error(
                "channel_advertisement_delete_forbidden",
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                user_id=message.author.id,
            )
            try:
                await self._send_advertisement_log(message, reason, deleted=False)
            finally:
                await self._send_advertisement_dm(
                    message,
                    "I couldn't remove your advertisement because Adflux is missing Manage Messages permission. A moderator has been notified.",
                    title="Ad moderation failed",
                )
            return
        except discord.HTTPException:
            structlog.get_logger().exception(
                "channel_advertisement_delete_failed",
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                user_id=message.author.id,
            )
            return
        try:
            await self._send_advertisement_log(message, reason, deleted=True)
        finally:
            await self._send_advertisement_dm(message, reason)

    async def _send_advertisement_log(
        self,
        message: discord.Message,
        reason: str,
        *,
        deleted: bool,
    ) -> None:
        title = "Advertisement deleted" if deleted else "Advertisement could not be deleted"
        try:
            async with self.bot.database.sessions() as session:
                config = await session.scalar(
                    select(ServerConfiguration).where(
                        ServerConfiguration.guild_id == message.guild.id
                    )
                )
            if config and config.logging_channel_id:
                channel = self.bot.get_channel(config.logging_channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(config.logging_channel_id)
                await channel.send(
                    embed=branded_embed(
                        f"Author: {message.author} (`{message.author.id}`)\nReason: {reason}",
                        title=title,
                    ),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except (discord.Forbidden, discord.HTTPException, SQLAlchemyError):
            structlog.get_logger().exception(
                "guild_advertisement_log_failed",
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                user_id=message.author.id,
            )

        try:
            async with self.bot.database.sessions() as session:
                report = AdReport(
                    reporter_id=message.author.id,
                    advertiser_id=message.author.id,
                    guild_id=message.guild.id,
                    channel_id=message.channel.id,
                    message_id=message.id,
                    message_url=message.jump_url,
                    content=message.content,
                    reason=reason,
                )
                session.add(report)
                await session.commit()
                report_id = report.id
            await publish_report(self.bot, report_id)
        except (
            discord.Forbidden,
            discord.HTTPException,
            RuntimeError,
            TypeError,
            SQLAlchemyError,
        ):
            structlog.get_logger().exception(
                "admin_advertisement_log_failed",
                guild_id=message.guild.id,
                channel_id=message.channel.id,
                user_id=message.author.id,
            )

    async def _send_advertisement_dm(
        self,
        message: discord.Message,
        reason: str,
        *,
        title: str = "Your advertisement was deleted",
    ) -> None:
        try:
            is_network_blacklist = "restricted from the Adflux network" in reason
            if is_network_blacklist:
                title = "You are blacklisted from Adflux"
                reason = (
                    "You are blacklisted from posting ads across Adflux. "
                    "Contact Adflux support if you believe this is a mistake."
                )
            embed = branded_embed(
                f"Your advertisement was removed from the server.\n\nReason: {reason}",
                title=title,
            )
            if is_network_blacklist:
                await message.author.send(embed=embed, view=SupportServerView())
            else:
                await message.author.send(embed=embed)
        except discord.Forbidden:
            structlog.get_logger().warning(
                "channel_advertisement_dm_forbidden",
                guild_id=message.guild.id,
                user_id=message.author.id,
            )
        except discord.HTTPException:
            structlog.get_logger().exception(
                "channel_advertisement_dm_failed",
                guild_id=message.guild.id,
                user_id=message.author.id,
            )


async def setup(bot):
    await bot.add_cog(AdvertisingListener(bot))
