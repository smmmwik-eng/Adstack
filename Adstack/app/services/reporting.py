import logging

import discord
from sqlalchemy import select

from app.models import AdDelivery, AdReport, MessageBlacklist, Restriction, User
from app.services.admin_logs import send_admin_log
from app.services.embeds import branded_embed, send_embed
from app.services.moderation import content_hash


LOG = logging.getLogger(__name__)


async def delete_reported_copies(bot, report_id: int) -> tuple[int, list[str]]:
    async with bot.database.sessions() as session:
        report = await session.scalar(select(AdReport).where(AdReport.id == report_id))
        if report is None:
            return 0, ["Report no longer exists."]
        deliveries = await session.execute(
            select(AdDelivery).where(
                AdDelivery.advertiser_id == report.advertiser_id,
                AdDelivery.content_hash == content_hash(report.content),
                AdDelivery.status == "sent",
            )
        )
        delivery_rows = [
            (row.id, row.guild_id, row.channel_id, row.message_id)
            for row in deliveries.scalars()
        ]
        source = (report.guild_id, report.channel_id, report.message_id)

    deleted = 0
    errors: list[str] = []
    for delivery_id, guild_id, channel_id, message_id in delivery_rows:
        if message_id is None:
            continue
        try:
            channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
            message = await channel.fetch_message(message_id)
            await message.delete()
            deleted += 1
            status, error = "deleted", None
        except discord.NotFound:
            status, error = "deleted", None
        except (discord.Forbidden, discord.HTTPException) as exc:
            status, error = "error", str(exc)
            errors.append(f"Guild {guild_id}: {type(exc).__name__}")
        async with bot.database.sessions() as session:
            delivery = await session.get(AdDelivery, delivery_id)
            if delivery:
                delivery.status = status
                delivery.error = error
                await session.commit()

    try:
        channel = bot.get_channel(source[1]) or await bot.fetch_channel(source[1])
        message = await channel.fetch_message(source[2])
        await message.delete()
        deleted += 1
    except discord.NotFound:
        pass
    except (discord.Forbidden, discord.HTTPException) as exc:
        errors.append(f"Reported message: {type(exc).__name__}")
        LOG.warning(
            "Could not delete reported source message",
            extra={"report_id": report_id, "error": str(exc)},
        )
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
        if interaction.user.id != bot.settings.owner_id:
            await send_embed(
                interaction,
                "Only the AdStack owner can use report moderation buttons.",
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
        image_asset="advertisement_report",
    )
    embed.add_field(name="Reported message", value=report.content[:1024] or "(empty)")
    return embed


async def register_pending_report_views(bot) -> None:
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
