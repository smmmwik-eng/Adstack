import logging

import discord
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.models import (
    AdDelivery,
    AdReport,
    Advertisement,
    MessageBlacklist,
    ModerationLog,
    Restriction,
    ScheduledAdvertisement,
    ServerConfiguration,
    User,
)
from app.services.admin_logs import send_admin_log
from app.services.embeds import branded_embed, send_embed
from app.services.moderation import content_hash
from app.services.membership import ensure_user


LOG = logging.getLogger(__name__)


def _embed_fields(interaction: discord.Interaction) -> dict[str, str] | None:
    if not interaction.message or not interaction.message.embeds:
        return None
    return {
        field.name: field.value
        for field in interaction.message.embeds[0].fields
    }


async def _load_verified_ad(bot, fields: dict[str, str]):
    try:
        guild_id = int(fields["Origin server ID"])
        channel_id = int(fields["Origin channel ID"])
        message_id = int(fields["Source message ID"])
        advertiser_id = int(fields["Advertiser ID"])
        digest = fields["Content hash"]
        advertisement_id = int(fields["Advertisement ID"]) if fields.get("Advertisement ID") else None
        scheduled_ad_id = int(fields["Scheduled ad ID"]) if fields.get("Scheduled ad ID") else None
    except (KeyError, ValueError):
        return None
    async with bot.database.sessions() as session:
        if advertisement_id is not None:
            row = await session.scalar(
                select(Advertisement).where(
                    Advertisement.id == advertisement_id,
                    Advertisement.guild_id == guild_id,
                    Advertisement.channel_id == channel_id,
                    Advertisement.message_id == message_id,
                    Advertisement.advertiser_id == advertiser_id,
                    Advertisement.content_hash == digest,
                )
            )
            if row is None:
                return None
            return {
                "advertisement_id": row.id,
                "guild_id": row.guild_id,
                "channel_id": row.channel_id,
                "message_id": row.message_id,
                "advertiser_id": row.advertiser_id,
                "content": row.content,
                "content_hash": row.content_hash,
                "scheduled_ad_id": None,
            }
        if scheduled_ad_id is None:
            return None
        result = await session.execute(
            select(AdDelivery, ScheduledAdvertisement.content)
            .join(
                ScheduledAdvertisement,
                ScheduledAdvertisement.id == AdDelivery.scheduled_ad_id,
            )
            .where(
                AdDelivery.scheduled_ad_id == scheduled_ad_id,
                AdDelivery.guild_id == guild_id,
                AdDelivery.channel_id == channel_id,
                AdDelivery.message_id == message_id,
                AdDelivery.advertiser_id == advertiser_id,
                AdDelivery.content_hash == digest,
                AdDelivery.status == "sent",
            )
        )
        row_and_content = result.first()
        if row_and_content is None:
            return None
        row, ad_content = row_and_content
        return {
            "advertisement_id": None,
            "delivery_id": row.id,
            "guild_id": row.guild_id,
            "channel_id": row.channel_id,
            "message_id": row.message_id,
            "advertiser_id": row.advertiser_id,
            "content": ad_content,
            "content_hash": row.content_hash,
            "scheduled_ad_id": row.scheduled_ad_id,
        }


class LocalAdvertisementView(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Report advertisement",
        style=discord.ButtonStyle.secondary,
        custom_id="adstack:local_ad:report",
    )
    async def report(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        fields = _embed_fields(interaction)
        if not fields or not interaction.guild or interaction.user.id != interaction.guild.owner_id:
            await send_embed(interaction, "Only this server's owner can report an ad from this log.", ephemeral=True)
            return
        record = await _load_verified_ad(self.bot, fields)
        if record is None or record["guild_id"] != interaction.guild_id:
            await send_embed(interaction, "This advertisement record could not be verified.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with self.bot.database.sessions() as session:
            report = AdReport(
                reporter_id=interaction.user.id,
                advertiser_id=record["advertiser_id"],
                guild_id=record["guild_id"],
                channel_id=record["channel_id"],
                message_id=record["message_id"],
                message_url=(
                    f"https://discord.com/channels/{record['guild_id']}/"
                    f"{record['channel_id']}/{record['message_id']}"
                ),
                content=record["content"],
                reason="Reported by the server owner from the AdStack moderation log.",
            )
            session.add(report)
            await session.commit()
            report_id = report.id
        try:
            await publish_report(self.bot, report_id)
        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, SQLAlchemyError):
            LOG.exception("Could not publish owner advertisement report", extra={"report_id": report_id})
            await send_embed(interaction, "The report was saved, but AdStack couldn't send it to the report channel.", ephemeral=True)
            return
        await send_embed(interaction, "The advertisement was sent to the AdStack report channel.", ephemeral=True)


class NetworkAdvertisementView(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot
        self.add_item(NetworkAdvertisementButton(bot, "Blacklist user", "user", "danger", "adstack:network_ad:user"))
        self.add_item(NetworkAdvertisementButton(bot, "Blacklist ad", "ad", "danger", "adstack:network_ad:content"))
        self.add_item(NetworkAdvertisementButton(bot, "Remove across network", "remove", "secondary", "adstack:network_ad:remove"))


class NetworkAdvertisementButton(discord.ui.Button):
    def __init__(self, bot, label: str, action: str, style: str, custom_id: str):
        super().__init__(
            label=label,
            style=getattr(discord.ButtonStyle, style),
            custom_id=custom_id,
        )
        self.bot = bot
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        if not self.bot.permissions.is_adstack_moderator(interaction):
            await send_embed(interaction, "Only the AdStack moderation team can use these controls.", ephemeral=True)
            return
        fields = _embed_fields(interaction)
        if not fields:
            await send_embed(interaction, "Advertisement details are missing.", ephemeral=True)
            return
        try:
            record = await _load_verified_ad(self.bot, fields)
        except SQLAlchemyError:
            LOG.exception("Could not verify network ad action")
            await send_embed(interaction, "AdStack couldn't verify this ad in the database.", ephemeral=True)
            return
        if record is None:
            await send_embed(interaction, "This ad is no longer available or its log is invalid.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        if self.action == "user":
            await self._blacklist_user(interaction, record)
            status = f"User {record['advertiser_id']} was blacklisted network-wide."
        elif self.action == "ad":
            await self._blacklist_content(interaction, record)
            status = f"Ad content `{record['content_hash'][:12]}` was blacklisted network-wide."
        else:
            deleted, failed = await self._remove_copies(interaction, record)
            status = f"Removed {deleted} copy/copies across the network; {failed} could not be deleted."
        await self._update_log_message(interaction, status)
        await send_embed(interaction, status, ephemeral=True)

    async def _blacklist_user(self, interaction, record) -> None:
        async with self.bot.database.sessions() as session:
            user = await ensure_user(
                session,
                record["advertiser_id"],
                None,
            )
            user.globally_blacklisted = True
            restriction = await session.scalar(
                select(Restriction).where(
                    Restriction.user_id == record["advertiser_id"],
                    Restriction.restriction_type == "global_user",
                    Restriction.active.is_(True),
                )
            )
            if restriction is None:
                session.add(
                    Restriction(
                        user_id=record["advertiser_id"],
                        restriction_type="global_user",
                        reason=f"Blacklisted from AdStack ad {record['content_hash'][:12]}",
                        active=True,
                    )
                )
            await session.commit()
        await send_admin_log(
            self.bot,
            "blacklist",
            "AdStack user globally blacklisted",
            f"User ID: {record['advertiser_id']}\n"
            f"Ad content: `{record['content_hash']}`\n"
            f"Action by: {interaction.user.id}",
        )

    async def _blacklist_content(self, interaction, record) -> None:
        async with self.bot.database.sessions() as session:
            entry = await session.scalar(
                select(MessageBlacklist).where(
                    MessageBlacklist.content_hash == record["content_hash"]
                )
            )
            if entry is None:
                session.add(
                    MessageBlacklist(
                        content_hash=record["content_hash"],
                        content=record["content"],
                        reason="Blacklisted by the AdStack moderation team.",
                        added_by=interaction.user.id,
                        active=True,
                    )
                )
            else:
                entry.active = True
                entry.reason = "Blacklisted by the AdStack moderation team."
                entry.added_by = interaction.user.id
            await session.commit()
        await send_admin_log(
            self.bot,
            "blacklist",
            "AdStack advertisement content blacklisted",
            f"Ad content: `{record['content_hash']}`\n"
            f"Action by: {interaction.user.id}",
        )

    async def _remove_copies(self, interaction, record) -> tuple[int, int]:
        targets = set()
        ad_ids = []
        delivery_ids = []
        async with self.bot.database.sessions() as session:
            ads = await session.execute(
                select(Advertisement).where(
                    Advertisement.content_hash == record["content_hash"],
                    Advertisement.channel_id.is_not(None),
                    Advertisement.message_id.is_not(None),
                )
            )
            for ad in ads.scalars():
                targets.add((ad.guild_id, ad.channel_id, ad.message_id))
                ad_ids.append(ad.id)
            deliveries = await session.execute(
                select(AdDelivery).where(
                    AdDelivery.content_hash == record["content_hash"],
                    AdDelivery.status == "sent",
                    AdDelivery.message_id.is_not(None),
                )
            )
            for delivery in deliveries.scalars():
                targets.add(
                    (delivery.guild_id, delivery.channel_id, delivery.message_id)
                )
                delivery_ids.append(delivery.id)
        deleted = 0
        failed = 0
        failed_targets = set()
        for guild_id, channel_id, message_id in targets:
            try:
                channel = self.bot.get_channel(channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(channel_id)
                if getattr(getattr(channel, "guild", None), "id", None) != guild_id:
                    failed += 1
                    failed_targets.add((guild_id, channel_id, message_id))
                    continue
                message = await channel.fetch_message(message_id)
                await message.delete()
                deleted += 1
            except discord.NotFound:
                deleted += 1
            except (discord.Forbidden, discord.HTTPException):
                failed += 1
                failed_targets.add((guild_id, channel_id, message_id))
                LOG.exception(
                    "Could not remove network ad copy",
                    extra={"guild_id": guild_id, "channel_id": channel_id, "message_id": message_id},
                )
        async with self.bot.database.sessions() as session:
            for ad_id in ad_ids:
                ad = await session.get(Advertisement, ad_id)
                if ad and (ad.guild_id, ad.channel_id, ad.message_id) not in failed_targets:
                    ad.status = "removed"
            for delivery_id in delivery_ids:
                delivery = await session.get(AdDelivery, delivery_id)
                if delivery:
                    target = (
                        delivery.guild_id,
                        delivery.channel_id,
                        delivery.message_id,
                    )
                    delivery.status = (
                        "error" if target in failed_targets else "deleted"
                    )
                    delivery.error = (
                        "Could not delete message during network moderation."
                        if target in failed_targets
                        else None
                    )
            await session.commit()
        await send_admin_log(
            self.bot,
            "external",
            "AdStack network ad removed",
            f"Content hash: `{record['content_hash']}`\n"
            f"Deleted: {deleted}\nFailed: {failed}\n"
            f"Action by: {interaction.user.id}",
        )
        return deleted, failed

    async def _update_log_message(self, interaction, status: str) -> None:
        if not interaction.message or not interaction.message.embeds:
            return
        try:
            embed = interaction.message.embeds[0]
            embed.add_field(name="Action", value=status[:1024], inline=False)
            await interaction.message.edit(embed=embed)
        except discord.HTTPException:
            LOG.exception("Could not update network ad log message")


async def publish_advertisement_log(
    bot,
    message: discord.Message,
    advertisement_id: int,
) -> None:
    try:
        async with bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == message.guild.id
                )
            )
    except SQLAlchemyError:
        LOG.exception(
            "Could not load server config for advertisement logging",
            extra={"guild_id": message.guild.id, "advertisement_id": advertisement_id},
        )
        config = None
    local_channel_id = (
        config.moderation_channel_id or config.logging_channel_id
        if config
        else None
    )
    central_channel_id = (
        getattr(bot.settings, "admin_ads_channel_id", None)
        or getattr(bot.settings, "admin_external_channel_id", None)
    )
    advertisement_content = "\n".join(
        part
        for part in (
            message.content.strip(),
            *(attachment.url for attachment in message.attachments),
        )
        if part
    )
    destinations = [
        ("server_moderation", local_channel_id, LocalAdvertisementView(bot)),
        ("adstack_ads", central_channel_id, NetworkAdvertisementView(bot)),
    ]
    embed = branded_embed(
        f"Advertiser: <@{message.author.id}> (`{message.author.id}`)\n"
        f"Advertisement: {message.jump_url}\n\n{advertisement_content[:1000]}",
        title="Advertisement accepted",
    )
    for label, value in (
        ("Advertisement ID", advertisement_id),
        ("Origin server ID", message.guild.id),
        ("Origin channel ID", message.channel.id),
        ("Source message ID", message.id),
        ("Advertiser ID", message.author.id),
        ("Content hash", content_hash(advertisement_content)),
    ):
        embed.add_field(name=label, value=str(value), inline=True)
    embed.set_footer(
        text=f"Ad ID: #{advertisement_id}",
        icon_url=embed.footer.icon_url,
    )
    image = next(
        (
            attachment.url
            for attachment in message.attachments
            if attachment.content_type and attachment.content_type.startswith("image/")
        ),
        None,
    )
    if image:
        embed.set_image(url=image)

    for destination, channel_id, view in destinations:
        if not channel_id:
            LOG.warning(
                "Advertisement accepted but moderation log destination is not configured",
                extra={"destination": destination, "guild_id": message.guild.id},
            )
            continue
        try:
            channel = bot.get_channel(channel_id)
            if channel is None:
                channel = await bot.fetch_channel(channel_id)
            await channel.send(
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            LOG.exception(
                "Could not publish accepted advertisement moderation log",
                extra={
                    "destination": destination,
                    "channel_id": channel_id,
                    "advertisement_id": advertisement_id,
                    "error": str(exc),
                },
            )


async def publish_network_delivery_log(
    bot,
    *,
    advertiser_id: int,
    content: str,
    content_digest: str,
    scheduled_ad_id: int,
    guild_id: int,
    channel_id: int,
    message_id: int,
    message_url: str,
    image_url: str | None = None,
) -> None:
    try:
        async with bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == guild_id
                )
            )
    except SQLAlchemyError:
        LOG.exception(
            "Could not load server config for AdPlus log",
            extra={"guild_id": guild_id, "scheduled_ad_id": scheduled_ad_id},
        )
        config = None
    central_channel_id = (
        getattr(bot.settings, "admin_ads_channel_id", None)
        or getattr(bot.settings, "admin_external_channel_id", None)
    )
    embed = branded_embed(
        f"Advertiser: <@{advertiser_id}> (`{advertiser_id}`)\n"
        f"Posted message: {message_url}\n\n{content[:1000]}",
        title="AdPlus network advertisement",
    )
    for label, value in (
        ("Origin server ID", guild_id),
        ("Origin channel ID", channel_id),
        ("Source message ID", message_id),
        ("Advertiser ID", advertiser_id),
        ("Content hash", content_digest),
        ("Scheduled ad ID", scheduled_ad_id),
    ):
        embed.add_field(name=label, value=str(value), inline=True)
    embed.set_footer(
        text=f"AdPlus scheduled ID: #{scheduled_ad_id}",
        icon_url=embed.footer.icon_url,
    )
    if image_url:
        embed.set_image(url=image_url)
    destinations = (
        (
            "server_logs",
            config.logging_channel_id if config else None,
            LocalAdvertisementView(bot),
        ),
        ("adstack_ads", central_channel_id, NetworkAdvertisementView(bot)),
    )
    for destination, destination_id, view in destinations:
        if not destination_id:
            LOG.error(
                "AdPlus delivery log destination is not configured",
                extra={
                    "destination": destination,
                    "guild_id": guild_id,
                    "scheduled_ad_id": scheduled_ad_id,
                },
            )
            continue
        try:
            channel = bot.get_channel(destination_id)
            if channel is None:
                channel = await bot.fetch_channel(destination_id)
            await channel.send(
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            LOG.exception(
                "Could not publish AdPlus delivery log",
                extra={
                    "destination": destination,
                    "scheduled_ad_id": scheduled_ad_id,
                    "channel_id": destination_id,
                },
            )


async def delete_reported_copies(bot, report_id: int) -> tuple[int, list[str]]:
    async with bot.database.sessions() as session:
        report = await session.scalar(select(AdReport).where(AdReport.id == report_id))
        if report is None:
            return 0, ["Report no longer exists."]
        digest = content_hash(report.content)
        advertisements = await session.execute(
            select(Advertisement).where(
                Advertisement.content_hash == digest,
                Advertisement.channel_id.is_not(None),
                Advertisement.message_id.is_not(None),
            )
        )
        ad_rows = [
            (row.id, row.guild_id, row.channel_id, row.message_id)
            for row in advertisements.scalars()
        ]
        deliveries = await session.execute(
            select(AdDelivery).where(
                AdDelivery.content_hash == digest,
                AdDelivery.status == "sent",
            )
        )
        delivery_rows = [
            (row.id, row.guild_id, row.channel_id, row.message_id)
            for row in deliveries.scalars()
        ]

    deleted = 0
    errors: list[str] = []
    targets = {
        (guild_id, channel_id, message_id)
        for _, guild_id, channel_id, message_id in ad_rows + delivery_rows
        if channel_id is not None and message_id is not None
    }
    targets.add((report.guild_id, report.channel_id, report.message_id))
    failed_targets = set()
    for guild_id, channel_id, message_id in targets:
        try:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            if getattr(getattr(channel, "guild", None), "id", None) != guild_id:
                raise ValueError("Stored channel does not match the recorded guild.")
            message = await channel.fetch_message(message_id)
            await message.delete()
            deleted += 1
        except discord.NotFound:
            deleted += 1
        except (discord.Forbidden, discord.HTTPException, ValueError) as exc:
            failed_targets.add((guild_id, channel_id, message_id))
            errors.append(f"Guild {guild_id}: {type(exc).__name__}")
            LOG.warning(
                "Could not delete reported advertisement copy",
                extra={
                    "report_id": report_id,
                    "guild_id": guild_id,
                    "channel_id": channel_id,
                    "error": str(exc),
                },
            )
    async with bot.database.sessions() as session:
        report = await session.get(AdReport, report_id)
        if report is None:
            return deleted, errors + ["Report no longer exists."]
        for ad_id, guild_id, channel_id, message_id in ad_rows:
            ad = await session.get(Advertisement, ad_id)
            if ad and (guild_id, channel_id, message_id) not in failed_targets:
                ad.status = "removed"
        for delivery_id, guild_id, channel_id, message_id in delivery_rows:
            delivery = await session.get(AdDelivery, delivery_id)
            if delivery:
                target = (guild_id, channel_id, message_id)
                delivery.status = "error" if target in failed_targets else "deleted"
                delivery.error = (
                    "Could not delete message during report moderation."
                    if target in failed_targets
                    else None
                )
        report.status = "copies_deleted" if not failed_targets else "partial_delete"
        await session.commit()
    return deleted, errors


class ReportActionView(discord.ui.View):
    def __init__(self, bot, report_id: int):
        super().__init__(timeout=None)
        self.bot = bot
        self.report_id = report_id
        self.add_item(
            ReportActionButton(
                "Blacklist user",
                "danger",
                f"adstack:report:user:{report_id}",
                self,
                "user",
            )
        )
        self.add_item(
            ReportActionButton(
                "Blacklist message",
                "danger",
                f"adstack:report:message:{report_id}",
                self,
                "message",
            )
        )
        self.add_item(
            ReportActionButton(
                "Delete all copies",
                "secondary",
                f"adstack:report:delete:{report_id}",
                self,
                "delete",
            )
        )


class ReportActionButton(discord.ui.Button):
    def __init__(self, label, style, custom_id, view, action):
        super().__init__(
            label=label,
            style=getattr(discord.ButtonStyle, style),
            custom_id=custom_id,
        )
        self.report_view = view
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = self.report_view.bot
        if not bot.permissions.is_adstack_moderator(interaction):
            await send_embed(
                interaction,
                "Only the AdStack moderation team can use report moderation buttons.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        async with bot.database.sessions() as session:
            report = await session.scalar(
                select(AdReport).where(AdReport.id == self.report_view.report_id)
            )
            if report is None:
                await send_embed(interaction, "This report no longer exists.", ephemeral=True)
                return

            if self.action == "user":
                user = await session.scalar(
                    select(User).where(User.discord_id == report.advertiser_id)
                )
                if user is None:
                    user = User(discord_id=report.advertiser_id)
                    session.add(user)
                user.globally_blacklisted = True
                restriction = await session.scalar(
                    select(Restriction).where(
                        Restriction.user_id == report.advertiser_id,
                        Restriction.restriction_type == "global_user",
                        Restriction.active.is_(True),
                    )
                )
                if restriction is None:
                    session.add(
                        Restriction(
                            user_id=report.advertiser_id,
                            restriction_type="global_user",
                            reason=f"Blacklisted from report #{report.id}",
                        )
                    )
                report.status = "user_blacklisted"
                event = (
                    "User blacklisted from report",
                    f"User ID: {report.advertiser_id}\nReport ID: {report.id}",
                )
            elif self.action == "message":
                digest = content_hash(report.content)
                row = await session.scalar(
                    select(MessageBlacklist).where(
                        MessageBlacklist.content_hash == digest
                    )
                )
                if row is None:
                    session.add(
                        MessageBlacklist(
                            content_hash=digest,
                            content=report.content,
                            reason=f"Blacklisted from report #{report.id}",
                            added_by=interaction.user.id,
                        )
                    )
                else:
                    row.active = True
                    row.reason = f"Blacklisted from report #{report.id}"
                    row.added_by = interaction.user.id
                report.status = "message_blacklisted"
                event = (
                    "Advertisement message blacklisted",
                    f"Report ID: {report.id}\nContent hash: `{digest}`",
                )
            else:
                report.status = "copies_deleted"
                event = (
                    "Reported advertisement copies deleted",
                    f"Report ID: {report.id}\nUser ID: {report.advertiser_id}",
                )
            await session.commit()
            report_status = report.status

        if self.action in {"message", "delete"}:
            deleted, errors = await delete_reported_copies(bot, self.report_view.report_id)
            event = (event[0], event[1] + f"\nMessages deleted: {deleted}")
            if errors:
                event = (event[0], event[1] + "\nErrors: " + ", ".join(errors)[:800])
            if self.action in {"message", "delete"}:
                async with bot.database.sessions() as session:
                    report = await session.get(
                        AdReport,
                        self.report_view.report_id,
                    )
                    report_status = report.status if report else "unknown"
        category = "reports" if self.action == "delete" else "blacklist"
        await send_admin_log(bot, category, event[0], event[1])
        if interaction.message:
            embed = interaction.message.embeds[0] if interaction.message.embeds else branded_embed()
            embed.add_field(name="Status", value=report_status.replace("_", " ").title())
            await interaction.message.edit(embed=embed, view=None)
        await send_embed(
            interaction,
            f"Report #{self.report_view.report_id} updated: {report_status.replace('_', ' ')}.",
            ephemeral=True,
        )


def report_embed(report: AdReport, username: str) -> discord.Embed:
    embed = branded_embed(
        f"**Report #{report.id}**\n"
        f"Reporter: <@{report.reporter_id}> (`{report.reporter_id}`)\n"
        f"Advertiser: {username} (`{report.advertiser_id}`)\n"
        f"Server: `{report.guild_id}` • Channel: <#{report.channel_id}>\n"
        f"Reason: {report.reason}\n"
        f"Message: {report.message_url}",
        title="Advertisement report",
    )
    embed.add_field(name="Reported message", value=report.content[:1024] or "(empty)")
    image_url = next(
        (
            part.strip(" <>")
            for part in report.content.split()
            if part.startswith("https://cdn.discordapp.com/attachments/")
        ),
        None,
    )
    if image_url:
        embed.set_image(url=image_url)
    return embed


async def register_pending_report_views(bot) -> None:
    if not getattr(bot, "_advertisement_moderation_views_registered", False):
        bot.add_view(LocalAdvertisementView(bot))
        bot.add_view(NetworkAdvertisementView(bot))
        bot._advertisement_moderation_views_registered = True
    async with bot.database.sessions() as session:
        result = await session.execute(
            select(AdReport.id, AdReport.admin_message_id).where(
                AdReport.status == "pending",
                AdReport.admin_message_id.is_not(None),
            )
        )
        rows = result.all()
    for report_id, message_id in rows:
        bot.add_view(
            ReportActionView(bot, report_id),
            message_id=message_id,
        )


async def publish_report(bot, report_id: int) -> int:
    channel_id = bot.settings.admin_reports_channel_id
    if not channel_id:
        raise RuntimeError("ADSTACK_REPORTS_CHANNEL_ID is not configured")
    async with bot.database.sessions() as session:
        report = await session.get(AdReport, report_id)
        if report is None:
            raise LookupError(f"Report {report_id} does not exist")
        embed = report_embed(report, str(report.advertiser_id))
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    if not hasattr(channel, "send"):
        raise TypeError("Configured reports destination is not a message channel")
    message = await channel.send(
        embed=embed,
        view=ReportActionView(bot, report_id),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    async with bot.database.sessions() as session:
        report = await session.get(AdReport, report_id)
        if report is None:
            raise LookupError(f"Report {report_id} disappeared before it could be linked")
        report.admin_message_id = message.id
        await session.commit()
    bot.add_view(ReportActionView(bot, report_id), message_id=message.id)
    return message.id
