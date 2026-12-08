from datetime import datetime, timezone
import asyncio
import difflib
import re
import time
from pathlib import Path

import discord
import structlog
from discord import app_commands
from discord.ext import commands
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.models import (
    AdReport,
    Badge,
    InvitationIndex,
    Server,
    ServerConfiguration,
    User,
    Membership,
)
from app.services.advertising import submit_advertisement
from app.services.admin_logs import send_admin_log
from app.services.embeds import branded_embed, embed_image_url, send_embed
from app.services.membership import ensure_user, active_membership
from app.services.reporting import publish_report


DISCORD_MESSAGE_LINK = re.compile(
    r"^https?://(?:canary\.|ptb\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?$",
    re.I,
)


class Public(commands.Cog):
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
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return

        channel_id = await self._configured_advertising_channel(message.guild.id)
        if channel_id != message.channel.id:
            return
        if self.bot.maintenance:
            return

        member_role_ids = (
            {role.id for role in message.author.roles}
            if isinstance(message.author, discord.Member)
            else set()
        )
        try:
            result = await submit_advertisement(
                self.bot,
                guild_id=message.guild.id,
                advertiser_id=message.author.id,
                username=str(message.author),
                content=message.content,
                member_role_ids=member_role_ids,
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
                "I could not verify this advertisement because the AdStack database is unavailable. Please try again later.",
            )
            return

        if not result.accepted:
            reason = result.message
            if reason.startswith("Advertisement rejected:\n"):
                reason = reason.split("\n", 1)[1]
            await self._delete_and_notify(message, reason)

    async def _delete_and_notify(
        self,
        message: discord.Message,
        reason: str,
    ) -> None:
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
                await self._send_advertisement_log(
                    message,
                    reason,
                    deleted=False,
                )
            finally:
                await self._send_advertisement_dm(
                    message,
                    "I could not remove your advertisement because AdStack is missing the Manage Messages permission. A moderator has been notified.",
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
        description = (
            f"Author: {message.author} (`{message.author.id}`)\n"
            f"Reason: {reason}"
        )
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
                        description,
                        title=title,
                        image_asset="ad_moderation",
                    ),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except (
            discord.Forbidden,
            discord.HTTPException,
            SQLAlchemyError,
        ):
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
            admin_message_id = await publish_report(self.bot, report_id)
            structlog.get_logger().info(
                "advertisement_moderation_logged",
                report_id=report_id,
                guild_id=message.guild.id,
                user_id=message.author.id,
                deleted=deleted,
                admin_message_id=admin_message_id,
            )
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
            if "restricted from the AdStack network" in reason:
                title = "You are blacklisted from AdStack"
                reason = "You are blacklisted from posting ads across AdStack. Please contact AdStack support if you believe this is a mistake."
            await message.author.send(
                embed=branded_embed(
                    f"Your advertisement was removed from the server.\n\nReason: {reason}",
                    title=title,
                    image_asset="ad_moderation",
                )
            )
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

    @app_commands.command(
        name="profile",
        description="View your AdStack profile or another user's profile",
    )
    @app_commands.describe(user="Optional profile to view")
    async def profile(
        self,
        interaction: discord.Interaction,
        user: discord.User | None = None,
    ) -> None:
        profile_user = user or interaction.user
        async with self.bot.database.sessions() as session:
            profile_record = await ensure_user(
                session,
                profile_user.id,
                str(profile_user),
            )
            plus = await active_membership(session, profile_user.id)
            result = await session.execute(
                select(Badge.badge_type)
                .where(Badge.user_id == profile_user.id)
                .order_by(Badge.created_at.asc())
            )
            badge_types = list(result.scalars())
            await session.commit()
        badge_icons = {
            "moderation": "<:moderation:1579897987897884705>",
            "support": "<:support:1579892903210258574>",
        }
        icon_title = " ".join(
            badge_icons[value]
            for value in badge_types
            if value in badge_icons
        )
        embed = branded_embed(
            (
                "You have an active AdStack Plus membership."
                if plus
                else "You don't have an active membership."
            ),
            title=f"{profile_user.display_name} {icon_title}".strip(),
            image_asset="profile",
        )
        embed.add_field(name="User ID", value=str(profile_record.discord_id), inline=True)
        embed.add_field(
            name="Membership Status",
            value="AdStack Plus" if plus else "Not found",
            inline=True,
        )
        embed.set_thumbnail(url=profile_user.display_avatar.url)
        embed.set_footer(text="Profile")
        await send_embed(interaction, embed=embed, ephemeral=True)

    @app_commands.command(name="membership", description="View your AdStack membership")
    async def membership(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            plus = await active_membership(session, interaction.user.id)
        if plus:
            expires = plus.expires_at.strftime("%Y-%m-%d %H:%M UTC") if plus.expires_at else "No expiry"
            await send_embed(interaction,
                f"Your membership: **AdStack Plus** (expires: {expires}).", ephemeral=True
            )
        else:
            await send_embed(interaction,
                "Your membership: **Free**. You can use the standard AdStack network.",
                ephemeral=True,
            )

    @app_commands.command(name="plus", description="View AdStack Plus benefits")
    async def plus(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="AdStack Plus",
            description="Premium benefits remain subject to all network limits and anti-spam rules.",
        )
        embed.set_image(url=embed_image_url("adstack_plus"))
        embed.add_field(
            name="Benefits",
            value="Recurring ads in configured AdStack channels • AdStack Plus profile badge • Enhanced network insights",
        )
        await send_embed(interaction, embed=embed, ephemeral=True)

    @app_commands.command(
        name="search",
        description="Find verified server invites by server name or invite code",
    )
    @app_commands.describe(query="Server name or invite code")
    async def search(self, interaction: discord.Interaction, query: str) -> None:
        query = query.strip()
        if not 2 <= len(query) <= 100:
            await send_embed(interaction,
                "Search text must be between 2 and 100 characters.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(InvitationIndex)
                .where(
                    InvitationIndex.valid.is_(True),
                    or_(
                        InvitationIndex.server_name.ilike(f"%{query}%"),
                        InvitationIndex.invite_code.ilike(f"{query}%"),
                    ),
                )
                .order_by(InvitationIndex.last_verified_at.desc())
                .limit(500)
            )
            rows = result.scalars().all()
            if not rows:
                result = await session.execute(
                    select(InvitationIndex)
                    .where(InvitationIndex.valid.is_(True))
                    .order_by(InvitationIndex.last_verified_at.desc())
                    .limit(500)
                )
                rows = result.scalars().all()
        def rank_matches():
            query_lower = query.lower()
            return sorted(
                rows,
                key=lambda row: max(
                    difflib.SequenceMatcher(
                        None, query_lower, row.server_name.lower()
                    ).ratio(),
                    1.0 if row.invite_code.lower().startswith(query_lower) else 0.0,
                ),
                reverse=True,
            )[:10]
        matches = await asyncio.to_thread(rank_matches)
        if not matches:
            await send_embed(interaction, "No verified server matches were found.", ephemeral=True)
            return
        embed = discord.Embed(title="Server Search")
        embed.set_image(url=embed_image_url("server_search"))
        for row in matches[:10]:
            embed.add_field(
                name=row.server_name,
                value=f"Invite: https://discord.gg/{row.invite_code}",
                inline=False,
            )
        await send_embed(interaction, embed=embed)

    @app_commands.command(
        name="find",
        description="Find the closest verified server-name match and its invite",
    )
    @app_commands.describe(name="Server name")
    async def find(self, interaction: discord.Interaction, name: str) -> None:
        name = name.strip()
        if not 2 <= len(name) <= 100:
            await send_embed(interaction,
                "Server name must be between 2 and 100 characters.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(InvitationIndex)
                .where(InvitationIndex.valid.is_(True))
                .order_by(InvitationIndex.last_verified_at.desc())
                .limit(500)
            )
            rows = result.scalars().all()
        if not rows:
            await send_embed(interaction, "The verified invite index is currently empty.", ephemeral=True)
            return
        def rank_name():
            return sorted(
                rows,
                key=lambda row: difflib.SequenceMatcher(
                    None, name.lower(), row.server_name.lower()
                ).ratio(),
                reverse=True,
            )
        ranked = await asyncio.to_thread(rank_name)
        row = ranked[0]
        await send_embed(interaction,
            f"Closest verified match: **{row.server_name}** — https://discord.gg/{row.invite_code}"
        )

    @app_commands.command(
        name="botinfo",
        description="Show AdStack network information and bot statistics",
    )
    async def botinfo(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="Bot Info",
            description=(
                "This bot is an extension of the AdStack network. AdStack is a "
                "free Discord server discovery and advertising network."
            ),
        )
        embed.add_field(name="AdStack", value="Server discovery and advertising network.")
        embed.add_field(name="Servers", value=str(len(self.bot.guilds)))
        embed.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)} ms")
        embed.set_image(url="attachment://bot_info.png")
        image_path = Path(__file__).resolve().parents[1] / "assets" / "bot_info.png"
        with image_path.open("rb") as image_file:
            await send_embed(
                interaction,
                embed=embed,
                file=discord.File(image_file, filename="bot_info.png"),
            )

    @app_commands.command(
        name="ping",
        description="Measure the bot's reply and Discord gateway latency",
    )
    async def ping(self, interaction: discord.Interaction) -> None:
        started = time.perf_counter()
        await interaction.response.defer(ephemeral=True)
        reply = await send_embed(interaction,
            "Pong! 🏓",
            ephemeral=True,
            wait=True,
        )
        elapsed = (time.perf_counter() - started) * 1000
        await reply.edit(
            embed=branded_embed(
                (
                    f"Pong! 🏓\n"
                    f"Reply round trip: **{elapsed:.1f} ms**\n"
                    f"Gateway: **{round(self.bot.latency * 1000)} ms**"
                ),
                title="Ping",
                image_asset="ping",
            ),
        )

    @app_commands.command(name="help", description="View available AdStack commands")
    async def help_command(self, interaction: discord.Interaction) -> None:
        await send_embed(interaction,
            "**Public commands:** /profile /search /find /botinfo /ping /membership /plus /appeal /report /help\n"
            "**AdStack Plus:** /plusad_setup /plusad_stop\n"
            "**Moderation:** /adrules /adlogs /testad /review /approve /reject /warn\n"
            "**Server administration:** /setchannels /serverconfig /editconfig /serverstats /appeal",
            ephemeral=True,
        )

    @app_commands.command(name="appeal", description="Submit an appeal")
    @app_commands.describe(reason="Explain why the restriction should be reviewed")
    async def appeal(self, interaction: discord.Interaction, reason: str) -> None:
        if not interaction.guild:
            await send_embed(interaction, "Appeals must be submitted in a Discord server.", ephemeral=True)
            return
        from app.models import Appeal
        async with self.bot.database.sessions() as session:
            session.add(Appeal(guild_id=interaction.guild_id, requester_id=interaction.user.id, reason=reason))
            await session.commit()
        await send_embed(interaction, "Your appeal was submitted.", ephemeral=True)

    @app_commands.command(
        name="cinvite",
        description="Create and index a verified invite for this server",
    )
    @app_commands.checks.cooldown(1, 60)
    async def cinvite(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await send_embed(interaction, "This command must be used in a server.", ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await send_embed(interaction, "This command requires a text channel.", ephemeral=True)
            return
        try:
            invite = await interaction.channel.create_invite(reason="AdStack invite indexing")
        except discord.Forbidden:
            await send_embed(interaction, "I do not have permission to create invites.", ephemeral=True)
            return
        async with self.bot.database.sessions() as session:
            existing = await session.scalar(select(InvitationIndex).where(InvitationIndex.invite_code == invite.code))
            if existing:
                existing.valid = True
                existing.last_verified_at = datetime.now(timezone.utc)
            else:
                session.add(InvitationIndex(
                    guild_id=interaction.guild_id,
                    invite_code=invite.code,
                    server_name=interaction.guild.name,
                    member_count=interaction.guild.member_count,
                    valid=True,
                ))
            await session.commit()
        await send_embed(interaction, f"Verified invite indexed: {invite.url}", ephemeral=True)

    @app_commands.command(name="advertise", description="Submit an advertisement to the AdStack network")
    @app_commands.describe(content="Your server advertisement")
    async def advertise(self, interaction: discord.Interaction, content: str) -> None:
        if self.bot.maintenance:
            await send_embed(interaction, "The network is temporarily in maintenance mode.", ephemeral=True)
            return
        if not interaction.guild:
            await send_embed(interaction, "Advertisements must be submitted from a Discord server.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        member_role_ids = (
            {role.id for role in interaction.user.roles}
            if isinstance(interaction.user, discord.Member)
            else set()
        )
        result = await submit_advertisement(
            self.bot,
            guild_id=interaction.guild.id,
            advertiser_id=interaction.user.id,
            username=str(interaction.user),
            content=content,
            member_role_ids=member_role_ids,
        )
        await send_embed(interaction, result.message, ephemeral=True)

    @app_commands.command(name="report", description="Report an advertisement by its message link")
    @app_commands.describe(message_link="Discord link to the advertisement", reason="Why it breaks the rules")
    async def report(
        self,
        interaction: discord.Interaction,
        message_link: str,
        reason: str,
    ) -> None:
        reason = reason.strip()
        if not reason:
            await send_embed(
                interaction,
                "Include a short reason for the report.",
                ephemeral=True,
            )
            return
        match = DISCORD_MESSAGE_LINK.fullmatch(message_link.strip())
        if not match:
            await send_embed(
                interaction,
                "Provide a valid Discord message link.",
                ephemeral=True,
            )
            return
        guild_id, channel_id, message_id = map(int, match.groups())
        if not self.bot.get_guild(guild_id):
            await send_embed(
                interaction,
                "That message is not in a server where AdStack is installed.",
                ephemeral=True,
            )
            return
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                await send_embed(
                    interaction,
                    "That link does not point to a text message.",
                    ephemeral=True,
                )
                return
            target = await channel.fetch_message(message_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            await send_embed(
                interaction,
                "I could not access that message. Check the link and try again.",
                ephemeral=True,
            )
            return
        if target.guild is None or target.guild.id != guild_id or target.author.bot:
            await send_embed(
                interaction,
                "That link does not point to a user advertisement in an AdStack server.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            report = AdReport(
                reporter_id=interaction.user.id,
                advertiser_id=target.author.id,
                guild_id=guild_id,
                channel_id=channel_id,
                message_id=message_id,
                message_url=target.jump_url,
                content=target.content,
                reason=reason[:1000],
            )
            session.add(report)
            await session.commit()
            report_id = report.id
        try:
            admin_message_id = await publish_report(self.bot, report_id)
        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError) as exc:
            structlog.get_logger().exception(
                "advertisement_report_publish_failed",
                report_id=report_id,
                error=str(exc),
            )
            await send_embed(
                interaction,
                "The report was saved, but AdStack could not deliver it to the report team. Please try again later.",
                ephemeral=True,
            )
            return
        await send_admin_log(
            self.bot,
            "reports",
            "New advertisement report",
            f"Report ID: {report_id}\nReporter: {interaction.user.id}\nAdmin message: {admin_message_id}",
        )
        await send_embed(
            interaction,
            f"Report #{report_id} was sent to the AdStack moderation team.",
            ephemeral=True,
        )

async def setup(bot):
    await bot.add_cog(Public(bot))
