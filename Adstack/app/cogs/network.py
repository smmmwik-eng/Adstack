import asyncio
import math
from datetime import datetime, timedelta, timezone

import discord
import structlog
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.models import (
    AdDelivery,
    AdReport,
    MessageBlacklist,
    RateLimit,
    Restriction,
    ScheduledAdvertisement,
    Server,
    ServerConfiguration,
    User,
)
from app.services.embeds import branded_embed, send_embed
from app.services.membership import active_membership
from app.services.moderation import (
    content_hash,
    domain_is_blocked,
    extract_invite,
    find_external_domains,
    validate_invite,
)
from app.services.reporting import publish_report, register_pending_report_views


class Network(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._dispatch_lock = asyncio.Lock()
        self._report_views_registered = False

    async def cog_load(self) -> None:
        try:
            await register_pending_report_views(self.bot)
            self._report_views_registered = True
        except SQLAlchemyError:
            structlog.get_logger().exception("report_view_registration_failed")
        self.dispatch_due_ads.start()
        self.retry_pending_reports.start()

    def cog_unload(self) -> None:
        self.dispatch_due_ads.cancel()
        self.retry_pending_reports.cancel()

    @app_commands.command(name="plusad_setup", description="Schedule your AdStack Plus advertisement")
    @app_commands.describe(
        content="Advertisement text",
        interval_hours="How often to post (5 to 24 hours)",
    )
    async def plusad_setup(
        self,
        interaction: discord.Interaction,
        content: str,
        interval_hours: app_commands.Range[int, 5, 24],
    ) -> None:
        content = content.strip()
        if not content or len(content) > 1800:
            await send_embed(
                interaction,
                "Advertisement text must contain 1 to 1800 characters.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            membership = await active_membership(session, interaction.user.id)
            if membership is None:
                await send_embed(
                    interaction,
                    "An active AdStack Plus membership is required to schedule network ads.",
                    ephemeral=True,
                )
                return
            existing = await session.scalar(
                select(ScheduledAdvertisement).where(
                    ScheduledAdvertisement.user_id == interaction.user.id,
                    ScheduledAdvertisement.enabled.is_(True),
                )
            )
            if existing is None:
                scheduled = ScheduledAdvertisement(
                    user_id=interaction.user.id,
                    content=content,
                    content_hash=content_hash(content),
                    interval_hours=interval_hours,
                    next_run_at=datetime.now(timezone.utc)
                    + timedelta(hours=interval_hours),
                )
                session.add(scheduled)
            else:
                existing.content = content.strip()
                existing.content_hash = content_hash(content)
                existing.interval_hours = interval_hours
                existing.next_run_at = datetime.now(timezone.utc) + timedelta(
                    hours=interval_hours
                )
                existing.updated_at = datetime.now(timezone.utc)
                scheduled = existing
            await session.commit()
            scheduled_id = scheduled.id
        structlog.get_logger().info(
            "plus_ad_schedule_saved",
            scheduled_ad_id=scheduled_id,
            user_id=interaction.user.id,
            interval_hours=interval_hours,
        )
        await send_embed(
            interaction,
            f"Your AdStack Plus ad is scheduled every {interval_hours} hours. It will only be posted to servers with a configured advertising channel.",
            ephemeral=True,
        )

    @app_commands.command(name="plusad_stop", description="Stop your scheduled AdStack Plus ad")
    async def plusad_stop(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(ScheduledAdvertisement).where(
                    ScheduledAdvertisement.user_id == interaction.user.id,
                    ScheduledAdvertisement.enabled.is_(True),
                )
            )
            ads = list(result.scalars())
            for ad in ads:
                ad.enabled = False
            await session.commit()
        structlog.get_logger().info(
            "plus_ad_schedule_stopped",
            user_id=interaction.user.id,
            schedules=len(ads),
        )
        await send_embed(
            interaction,
            "Your scheduled AdStack Plus advertisement was stopped."
            if ads
            else "You do not have an active scheduled advertisement.",
            ephemeral=True,
        )

    @tasks.loop(minutes=1)
    async def dispatch_due_ads(self) -> None:
        try:
            await self._dispatch_due_ads()
        except SQLAlchemyError:
            structlog.get_logger().exception("plus_ad_scheduler_database_error")

    async def _dispatch_due_ads(self) -> None:
        if self._dispatch_lock.locked():
            return
        async with self._dispatch_lock:
            now = datetime.now(timezone.utc)
            async with self.bot.database.sessions() as session:
                due_result = await session.execute(
                    select(ScheduledAdvertisement)
                    .where(
                        ScheduledAdvertisement.enabled.is_(True),
                        ScheduledAdvertisement.next_run_at <= now,
                    )
                    .order_by(ScheduledAdvertisement.next_run_at.asc())
                    .limit(25)
                )
                due_ads = list(due_result.scalars())
                work = {}
                for ad in due_ads:
                    work[(ad.id, ad.next_run_at)] = (
                        ad.id,
                        ad.user_id,
                        ad.content,
                        ad.content_hash,
                        ad.next_run_at,
                        ad.interval_hours,
                    )
                pending_result = await session.execute(
                    select(ScheduledAdvertisement, AdDelivery.run_at)
                    .join(
                        AdDelivery,
                        AdDelivery.scheduled_ad_id == ScheduledAdvertisement.id,
                    )
                    .where(
                        ScheduledAdvertisement.enabled.is_(True),
                        AdDelivery.status == "pending",
                    )
                    .limit(100)
                )
                for ad, run_at in pending_result:
                    work.setdefault(
                        (ad.id, run_at),
                        (
                            ad.id,
                            ad.user_id,
                            ad.content,
                            ad.content_hash,
                            run_at,
                            ad.interval_hours,
                        ),
                    )
                await session.commit()
            for scheduled_id, user_id, content, digest, run_at, interval_hours in work.values():
                await self._deliver(scheduled_id, user_id, content, digest, run_at)
                await self._advance_schedule(
                    scheduled_id,
                    run_at,
                    interval_hours,
                )

    @dispatch_due_ads.before_loop
    async def before_dispatch(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=2)
    async def retry_pending_reports(self) -> None:
        if not self._report_views_registered:
            try:
                await register_pending_report_views(self.bot)
                self._report_views_registered = True
            except SQLAlchemyError:
                structlog.get_logger().exception("report_view_registration_retry_failed")
                return
        try:
            async with self.bot.database.sessions() as session:
                result = await session.execute(
                    select(AdReport.id)
                    .where(
                        AdReport.status == "pending",
                        AdReport.admin_message_id.is_(None),
                    )
                    .order_by(AdReport.created_at.asc())
                    .limit(25)
                )
                report_ids = list(result.scalars())
        except SQLAlchemyError:
            structlog.get_logger().exception("pending_report_query_failed")
            return
        for report_id in report_ids:
            try:
                await publish_report(self.bot, report_id)
            except (
                discord.Forbidden,
                discord.HTTPException,
                RuntimeError,
                TypeError,
                LookupError,
                SQLAlchemyError,
            ):
                structlog.get_logger().exception(
                    "pending_report_delivery_retry_failed",
                    report_id=report_id,
                )

    @retry_pending_reports.before_loop
    async def before_report_retry(self) -> None:
        await self.bot.wait_until_ready()

    async def _deliver(
        self,
        scheduled_id: int,
        user_id: int,
        content: str,
        digest: str,
        run_at: datetime,
    ) -> None:
        policy_errors: list[str] = []
        async with self.bot.database.sessions() as session:
            membership = await active_membership(session, user_id)
            if membership is None:
                scheduled_ad = await session.get(
                    ScheduledAdvertisement,
                    scheduled_id,
                )
                if scheduled_ad:
                    scheduled_ad.enabled = False
                    await session.commit()
                structlog.get_logger().info(
                    "plus_ad_disabled_after_membership_expiry",
                    scheduled_ad_id=scheduled_id,
                    user_id=user_id,
                )
                return
            user = await session.scalar(select(User).where(User.discord_id == user_id))
            blocked_message = await session.scalar(
                select(MessageBlacklist).where(
                    MessageBlacklist.content_hash == digest,
                    MessageBlacklist.active.is_(True),
                )
            )
            global_restriction = await session.scalar(
                select(Restriction).where(
                    Restriction.user_id == user_id,
                    Restriction.restriction_type == "global_user",
                    Restriction.active.is_(True),
                )
            )
            if (user and user.globally_blacklisted) or global_restriction or blocked_message:
                structlog.get_logger().warning(
                    "plus_ad_skipped_for_network_restriction",
                    scheduled_ad_id=scheduled_id,
                    user_id=user_id,
                )
                return
            configs_result = await session.execute(
                select(ServerConfiguration).where(
                    ServerConfiguration.advertising_channel_id.is_not(None)
                )
            )
            configs = list(configs_result.scalars())
            guild_ids = [config.guild_id for config in configs]
            servers_result = await session.execute(
                select(Server).where(Server.guild_id.in_(guild_ids))
            )
            servers = {server.guild_id: server for server in servers_result.scalars()}
            local_restrictions_result = await session.execute(
                select(Restriction).where(
                    Restriction.guild_id.in_(guild_ids),
                    Restriction.user_id == user_id,
                    Restriction.restriction_type.in_(
                        ["local_blacklist", "whitelist"]
                    ),
                    Restriction.active.is_(True),
                )
            )
            local_restrictions: dict[int, set[str]] = {}
            for restriction in local_restrictions_result.scalars():
                local_restrictions.setdefault(restriction.guild_id, set()).add(
                    restriction.restriction_type
                )
            now = datetime.now(timezone.utc)
            rate_stats: dict[int, tuple[int, datetime | None]] = {}
            if guild_ids:
                global_window_start = now - timedelta(
                    seconds=self.bot.settings.global_ad_window_seconds
                )
                max_cooldown = max(
                    (config.cooldown_seconds for config in configs),
                    default=0,
                )
                latest_needed_from = now - timedelta(
                    seconds=max(
                        self.bot.settings.global_ad_window_seconds,
                        max_cooldown,
                    )
                )
                rate_result = await session.execute(
                    select(
                        RateLimit.guild_id,
                        func.count(RateLimit.id).filter(
                            RateLimit.created_at >= global_window_start
                        ),
                        func.max(RateLimit.created_at),
                    )
                    .where(
                        RateLimit.guild_id.in_(guild_ids),
                        RateLimit.created_at >= latest_needed_from,
                    )
                    .group_by(RateLimit.guild_id)
                )
                rate_stats = {
                    guild_id: (count, latest)
                    for guild_id, count, latest in rate_result
                }
            delivery_result = await session.execute(
                select(AdDelivery).where(
                    AdDelivery.scheduled_ad_id == scheduled_id,
                    AdDelivery.run_at == run_at,
                )
            )
            existing_deliveries = {
                row.guild_id: row for row in delivery_result.scalars()
            }
            targets = []
            for config in configs:
                server = servers.get(config.guild_id)
                if self.bot.get_guild(config.guild_id) is None:
                    policy_errors.append(
                        f"{config.guild_id}: AdStack is no longer in this server."
                    )
                    continue
                if server is None or server.restricted or not server.eligible:
                    policy_errors.append(
                        f"{config.guild_id}: Server is restricted or ineligible."
                    )
                    continue
                restrictions = local_restrictions.get(config.guild_id, set())
                if "local_blacklist" in restrictions and "whitelist" not in restrictions:
                    policy_errors.append(
                        f"{config.guild_id}: Advertiser is locally blacklisted."
                    )
                    continue
                existing = existing_deliveries.get(config.guild_id)
                if existing:
                    if existing.status == "pending":
                        targets.append(
                            (config.guild_id, existing.channel_id, config)
                        )
                    continue
                if config.spam_protection and config.cooldown_seconds > 0:
                    _, latest = rate_stats.get(config.guild_id, (0, None))
                    if latest is not None and latest.tzinfo is None:
                        latest = latest.replace(tzinfo=timezone.utc)
                    remaining = (
                        max(
                            0,
                            math.ceil(
                                config.cooldown_seconds
                                - (now - latest).total_seconds()
                            ),
                        )
                        if latest is not None
                        else 0
                    )
                    if remaining:
                        policy_errors.append(
                            f"{config.guild_id}: Server cooldown ({remaining}s remaining)."
                        )
                        continue
                recent_count, _ = rate_stats.get(config.guild_id, (0, None))
                if recent_count >= self.bot.settings.global_ad_limit:
                    policy_errors.append(
                        f"{config.guild_id}: Network advertising rate limit reached."
                    )
                    continue
                targets.append((config.guild_id, config.advertising_channel_id, config))
                session.add(
                    AdDelivery(
                        scheduled_ad_id=scheduled_id,
                        advertiser_id=user_id,
                        content_hash=digest,
                        guild_id=config.guild_id,
                        channel_id=config.advertising_channel_id,
                        run_at=run_at,
                        status="pending",
                    )
                )
                session.add(
                    RateLimit(
                        guild_id=config.guild_id,
                        advertiser_id=user_id,
                        event_type="plus_delivery",
                    )
                )
            await session.commit()

        sent_servers = [
            (
                self.bot.get_guild(row.guild_id).name
                if self.bot.get_guild(row.guild_id)
                else str(row.guild_id)
            )
            for row in existing_deliveries.values()
            if row.status == "sent"
        ]
        errors = policy_errors + [
            f"{row.guild_id}: {row.error or row.status}"
            for row in existing_deliveries.values()
            if row.status in {"rejected", "error"}
        ]
        invite_code = extract_invite(content)
        invite_valid: bool | None = None
        for guild_id, channel_id, config in targets:
            reason = await self._rejection_reason(content, invite_code, config, invite_valid)
            if reason == "invite_valid":
                invite_valid = True
                reason = await self._rejection_reason(content, invite_code, config, invite_valid)
            elif reason == "invite_invalid":
                invite_valid = False
                reason = "The Discord invite is invalid or unavailable."
            if reason:
                await self._update_delivery(
                    scheduled_id, guild_id, run_at, "rejected", reason
                )
                errors.append(f"{guild_id}: {reason}")
                continue
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                    await self._update_delivery(
                        scheduled_id, guild_id, run_at, "error", str(exc)
                    )
                    errors.append(f"{guild_id}: {type(exc).__name__}")
                    continue
            try:
                sent = await channel.send(
                    content,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await self._update_delivery(
                    scheduled_id, guild_id, run_at, "sent", None, sent.id
                )
                guild = self.bot.get_guild(guild_id)
                sent_servers.append(guild.name if guild else str(guild_id))
                await self._send_guild_delivery_log(
                    config,
                    user_id,
                    sent.jump_url,
                    content,
                )
            except (discord.Forbidden, discord.HTTPException) as exc:
                await self._update_delivery(
                    scheduled_id, guild_id, run_at, "error", str(exc)
                )
                errors.append(f"{guild_id}: {type(exc).__name__}")

        if not targets:
            errors.append("No eligible servers have an advertising channel configured.")
        structlog.get_logger().info(
            "plus_ad_dispatch_complete",
            scheduled_ad_id=scheduled_id,
            user_id=user_id,
            sent=len(sent_servers),
            errors=len(errors),
        )
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            report_lines = ["**Sent to:**"]
            report_lines.extend(f"• {name}" for name in sent_servers or ["No servers"])
            report_lines.append("\n**Errors:**")
            report_lines.extend(f"• {error[:300]}" for error in errors or ["None"])
            chunks: list[str] = []
            current = ""
            for line in report_lines:
                if current and len(current) + len(line) + 1 > 3500:
                    chunks.append(current)
                    current = ""
                current = f"{current}\n{line}".strip()
            if current:
                chunks.append(current)
            for index, chunk in enumerate(chunks, start=1):
                embed = branded_embed(
                    chunk,
                    title=(
                        "AdStack Plus delivery report"
                        if len(chunks) == 1
                        else f"AdStack Plus delivery report ({index}/{len(chunks)})"
                    ),
                    image_asset="plus_delivery",
                )
                await user.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException) as exc:
            structlog.get_logger().warning(
                "plus_ad_delivery_dm_failed",
                user_id=user_id,
                error=str(exc),
            )

    async def _rejection_reason(
        self,
        content: str,
        invite_code: str | None,
        config: ServerConfiguration,
        invite_valid: bool | None,
    ) -> str | None:
        if not content.strip():
            return "The advertisement is empty."
        if config.require_invite and not invite_code:
            return "A Discord invite is required."
        if config.require_valid_invite and invite_code:
            if invite_valid is False:
                return "The Discord invite is invalid or expired."
            if invite_valid is None:
                valid, _ = await validate_invite(self.bot, invite_code)
                if valid is None:
                    return "Discord invite validation is temporarily unavailable."
                return "invite_valid" if valid else "invite_invalid"
        if config.require_specific_invite and (
            not config.required_invite_code
            or invite_code != config.required_invite_code
        ):
            return "The configured server invite is required."
        domains = find_external_domains(content)
        if config.block_external_links and any(
            not domain_is_blocked(
                domain,
                ["discord.gg", "discord.com", "discordapp.com"],
            )
            for domain in domains
        ):
            return "External links are not allowed."
        if any(
            domain_is_blocked(domain, config.blocked_domains or [])
            for domain in domains
        ):
            return "The advertisement contains a blocked domain."
        if config.blocked_words and any(
            word.lower() in content.lower() for word in config.blocked_words
        ):
            return "The advertisement contains a blocked word."
        return None

    async def _update_delivery(
        self,
        scheduled_id: int,
        guild_id: int,
        run_at: datetime,
        status: str,
        error: str | None,
        message_id: int | None = None,
    ) -> None:
        async with self.bot.database.sessions() as session:
            row = await session.scalar(
                select(AdDelivery).where(
                    AdDelivery.scheduled_ad_id == scheduled_id,
                    AdDelivery.guild_id == guild_id,
                    AdDelivery.run_at == run_at,
                )
            )
            if row is None:
                raise LookupError(
                    f"Delivery record missing for ad {scheduled_id} in guild {guild_id}"
                )
            row.status = status
            row.error = error
            row.message_id = message_id
            await session.commit()

    async def _advance_schedule(
        self,
        scheduled_id: int,
        run_at: datetime,
        interval_hours: int,
    ) -> None:
        async with self.bot.database.sessions() as session:
            row = await session.get(ScheduledAdvertisement, scheduled_id)
            if row and row.enabled and row.next_run_at == run_at:
                row.next_run_at = datetime.now(timezone.utc) + timedelta(
                    hours=interval_hours
                )
                await session.commit()

    async def _send_guild_delivery_log(
        self,
        config: ServerConfiguration,
        user_id: int,
        message_url: str,
        content: str,
    ) -> None:
        if not config.logging_channel_id:
            return
        channel = self.bot.get_channel(config.logging_channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(config.logging_channel_id)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                structlog.get_logger().warning(
                    "plus_ad_guild_log_channel_unavailable",
                    guild_id=config.guild_id,
                    channel_id=config.logging_channel_id,
                    error=str(exc),
                )
                return
        try:
            await channel.send(
                embed=branded_embed(
                    f"Advertiser: <@{user_id}> (`{user_id}`)\n"
                    f"Posted message: {message_url}\n\n{content[:1500]}",
                    title="AdStack Plus advertisement delivered",
                    image_asset="plus_delivery",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            structlog.get_logger().warning(
                "plus_ad_guild_log_delivery_failed",
                guild_id=config.guild_id,
                channel_id=config.logging_channel_id,
                error=str(exc),
            )


async def setup(bot):
    await bot.add_cog(Network(bot))
