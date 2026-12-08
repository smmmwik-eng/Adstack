from datetime import datetime, timezone
from dataclasses import replace
import os
import sys

import discord
import structlog
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select, func

from app.models import (
    Advertisement,
    Appeal,
    AuditLog,
    Badge,
    InvitationIndex,
    Membership,
    Restriction,
    Server,
    User,
)
from app.services.audit import log_owner_action
from app.services.admin_logs import send_admin_log
from app.services.embeds import branded_embed, send_embed
from app.services.membership import (
    active_membership,
    ensure_user,
    remove_plus,
    set_plus,
)


class UpdatePreviewView(discord.ui.View):
    def __init__(self, cog, embed: discord.Embed):
        super().__init__(timeout=300)
        self.cog = cog
        self.preview = embed

    @discord.ui.button(label="Send update to server owners", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.cog.bot.settings.owner_id:
            await send_embed(
                interaction,
                "Only the AdStack owner can send this update.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        sent, errors = await self.cog._send_update_to_guild_owners(self.preview)
        button.disabled = True
        await interaction.message.edit(view=self)
        await send_embed(
            interaction,
            f"Update sent to {sent} server owner(s). {errors} delivery error(s).",
            ephemeral=True,
        )


class BlacklistPagesView(discord.ui.View):
    def __init__(self, cog, page: int, total_pages: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.page = page
        self.total_pages = total_pages
        self.previous.disabled = page <= 1
        self.next.disabled = page >= total_pages

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if await self.cog._can_view_blacklists(interaction):
            return True
        await send_embed(
            interaction,
            "Only the AdStack owner and configured admin moderators can browse this list.",
            ephemeral=True,
        )
        return False

    async def _change_page(self, interaction: discord.Interaction, delta: int) -> None:
        self.page = max(1, min(self.total_pages, self.page + delta))
        embed, self.total_pages, self.page = await self.cog._blacklist_page(self.page)
        self.previous.disabled = self.page <= 1
        self.next.disabled = self.page >= self.total_pages
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._change_page(interaction, -1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._change_page(interaction, 1)


class Owner(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_app_command_check(self, interaction: discord.Interaction) -> bool:
        if interaction.command and interaction.command.name == "blacklists":
            permitted = await self._can_view_blacklists(interaction)
        else:
            permitted = interaction.user.id == self.bot.settings.owner_id
        if permitted:
            structlog.get_logger().info(
                "owner_command_invoked",
                command=interaction.command.name if interaction.command else "unknown",
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
            )
        else:
            structlog.get_logger().warning(
                "unauthorized_owner_command_attempt",
                command=interaction.command.name if interaction.command else "unknown",
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
            )
        return permitted

    async def _can_view_blacklists(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.bot.settings.owner_id:
            return True
        if (
            interaction.command
            and interaction.command.name == "blacklists"
            and interaction.guild_id == self.bot.settings.admin_guild_id
            and isinstance(interaction.user, discord.Member)
        ):
            allowed = set(self.bot.settings.admin_moderator_role_ids)
            return any(role.id in allowed for role in interaction.user.roles)
        return False

    @app_commands.command(name="badge", description="Grant or remove a profile badge")
    @app_commands.describe(user="Profile owner", badge="Badge to manage", action="Add or remove")
    @app_commands.choices(
        badge=[
            app_commands.Choice(name="Moderation", value="moderation"),
            app_commands.Choice(name="Support", value="support"),
            app_commands.Choice(name="AdStack Plus", value="adstack_plus"),
        ],
        action=[
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
        ],
    )
    async def badge(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        badge: str,
        action: str = "add",
    ) -> None:
        changed = False
        async with self.bot.database.sessions() as session:
            row = await session.scalar(
                select(Badge).where(
                    Badge.user_id == user.id,
                    Badge.badge_type == badge,
                )
            )
            if action == "add" and row is None:
                session.add(
                    Badge(
                        user_id=user.id,
                        badge_type=badge,
                        granted_by=interaction.user.id,
                    )
                )
                changed = True
            elif action == "remove" and row is not None:
                await session.delete(row)
                changed = True
            await log_owner_action(
                session,
                interaction.user.id,
                f"badge_{action}",
                str(user.id),
                badge,
                "present" if row else "absent",
                action,
            )
            await session.commit()
        if changed:
            await send_admin_log(
                self.bot,
                "badges",
                f"Badge {action}",
                f"Badge: {badge}\nUser: {user} (`{user.id}`)\nGranted by: {interaction.user.id}",
            )
        action_label = "added" if action == "add" else "removed"
        no_change = (
            f"{user.mention} already has the {badge.replace('_', ' ')} badge."
            if action == "add"
            else f"{user.mention} does not have the {badge.replace('_', ' ')} badge."
        )
        result = (
            f"{badge.replace('_', ' ').title()} badge {action_label} for {user.mention}."
            if changed
            else no_change
        )
        await send_embed(
            interaction,
            result,
            ephemeral=True,
        )

    @app_commands.command(
        name="blacklists",
        description="List globally blacklisted AdStack users",
    )
    @app_commands.describe(page="Page number (20 users per page)")
    async def blacklists(
        self,
        interaction: discord.Interaction,
        page: app_commands.Range[int, 1, 100000] = 1,
    ) -> None:
        embed, total_pages, page = await self._blacklist_page(page)
        await send_embed(
            interaction,
            embed=embed,
            view=BlacklistPagesView(self, page, total_pages),
            ephemeral=True,
        )

    async def _blacklist_page(
        self,
        page: int,
    ) -> tuple[discord.Embed, int, int]:
        per_page = 20
        async with self.bot.database.sessions() as session:
            total = await session.scalar(
                select(func.count()).select_from(User).where(
                    User.globally_blacklisted.is_(True)
                )
            )
            total_pages = max(1, ((total or 0) + per_page - 1) // per_page)
            page = max(1, min(page, total_pages))
            result = await session.execute(
                select(User)
                .where(User.globally_blacklisted.is_(True))
                .order_by(User.updated_at.desc())
                .offset((page - 1) * per_page)
                .limit(per_page)
            )
            users = result.scalars().all()
        embed = branded_embed(
            "\n".join(
                f"• {user.username or 'Unknown'} — `{user.discord_id}`"
                for user in users
            )
            or "No users are currently globally blacklisted.",
            title=f"AdStack blacklist ({total or 0})",
            image_asset="blacklist",
        )
        embed.set_footer(text=f"Page {page}/{total_pages} • {per_page} users per page")
        return embed, total_pages, page

    @app_commands.command(name="owner", description="Display AdStack owner controls")
    async def owner(self, interaction: discord.Interaction) -> None:
        await send_embed(interaction,
            "AdStack owner controls are active. Use `/help` for public commands; owner commands are restricted to this bot owner.",
            ephemeral=True,
        )

    @app_commands.command(name="globalstats", description="View network-wide statistics")
    async def globalstats(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            servers = await session.scalar(select(func.count()).select_from(Server))
            users = await session.scalar(select(func.count()).select_from(User))
            ads = await session.scalar(select(func.count()).select_from(Advertisement))
            appeals = await session.scalar(
                select(func.count()).select_from(Appeal).where(Appeal.status == "pending")
            )
        await send_embed(interaction,
            f"Servers: {servers or 0}\nUsers: {users or 0}\nAdvertisements: {ads or 0}\nPending appeals: {appeals or 0}",
            ephemeral=True,
        )

    @app_commands.command(name="globalservers", description="View participating servers")
    async def globalservers(self, interaction: discord.Interaction) -> None:
        await self._send_servers(interaction)

    @app_commands.command(
        name="servers",
        description="List servers registered with the AdStack network",
    )
    async def servers(self, interaction: discord.Interaction) -> None:
        await self._send_servers(interaction)

    async def _send_servers(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(Server).order_by(Server.updated_at.desc()).limit(20))
            rows = result.scalars().all()
        if not rows:
            await send_embed(interaction, "No indexed servers have been recorded.", ephemeral=True)
            return
        await send_embed(interaction,
            "\n".join(f"{row.guild_id} — {row.name} — {'restricted' if row.restricted else 'active'}" for row in rows),
            ephemeral=True,
        )

    @app_commands.command(
        name="screen",
        description="Inspect a stored advertisement by its ID",
    )
    @app_commands.describe(id="Database ID of the advertisement to inspect")
    async def screen(self, interaction: discord.Interaction, id: int) -> None:
        async with self.bot.database.sessions() as session:
            advertisement = await session.scalar(
                select(Advertisement).where(Advertisement.id == id)
            )
        if advertisement is None:
            await send_embed(
                interaction,
                f"Advertisement #{id} was not found.",
                ephemeral=True,
            )
            return

        embed = branded_embed(
            advertisement.content[:4000],
            title=f"Advertisement #{advertisement.id}",
        )
        embed.add_field(name="Server ID", value=str(advertisement.guild_id))
        embed.add_field(name="Advertiser ID", value=str(advertisement.advertiser_id))
        embed.add_field(name="Status", value=advertisement.status)
        embed.add_field(
            name="Submitted",
            value=advertisement.created_at.strftime("%Y-%m-%d %H:%M UTC"),
        )
        await send_embed(interaction, embed=embed, ephemeral=True)

    @app_commands.command(name="globalusers", description="View registered AdStack users")
    async def globalusers(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(User).order_by(User.updated_at.desc()).limit(20))
            rows = result.scalars().all()
        await send_embed(interaction,
            "\n".join(f"{row.discord_id} — {row.username or 'unknown'}" for row in rows) or "No users registered.",
            ephemeral=True,
        )

    @app_commands.command(name="globalconfig", description="View global bot configuration")
    async def globalconfig(self, interaction: discord.Interaction) -> None:
        await send_embed(interaction,
            f"Owner ID: {self.bot.settings.owner_id}\n"
            f"Network ad limit: {self.bot.settings.global_ad_limit}/{self.bot.settings.global_ad_window_seconds}s\n"
            f"Maintenance: {'on' if self.bot.maintenance else 'off'}",
            ephemeral=True,
        )

    @app_commands.command(name="maintenance", description="Enable or disable maintenance mode")
    @app_commands.describe(enabled="Maintenance mode state")
    async def maintenance(self, interaction: discord.Interaction, enabled: bool) -> None:
        previous = self.bot.maintenance
        self.bot.maintenance = enabled
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "maintenance", reason=f"Set maintenance to {enabled}", previous=str(previous), new=str(enabled))
            await session.commit()
        await send_embed(interaction, f"Maintenance mode is now {'enabled' if enabled else 'disabled'}.", ephemeral=True)

    @app_commands.command(name="shutdown", description="Safely shut down the bot")
    @app_commands.describe(reason="Reason for shutdown")
    async def shutdown(self, interaction: discord.Interaction, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "shutdown", reason=reason)
            await session.commit()
        await send_embed(interaction, "Shutting down safely.", ephemeral=True)
        await self.bot.close()

    @app_commands.command(name="restart", description="Restart through the process manager")
    @app_commands.describe(reason="Reason for restart")
    async def restart(self, interaction: discord.Interaction, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "restart", reason=reason)
            await session.commit()
        await send_embed(interaction, "Restart requested. This requires an external process manager.", ephemeral=True)
        await self.bot.close()

    @app_commands.command(name="sync", description="Synchronise slash commands")
    async def sync(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if interaction.guild:
            commands = await self.bot.tree.sync(guild=interaction.guild)
        else:
            commands = await self.bot.tree.sync()
        await send_embed(interaction, f"Synchronised {len(commands)} slash commands.", ephemeral=True)

    @app_commands.command(name="botstatus", description="View bot operational status")
    async def botstatus(self, interaction: discord.Interaction) -> None:
        uptime = datetime.now(timezone.utc) - self.bot.started_at
        async with self.bot.database.sessions() as session:
            await session.execute(select(User).limit(1))
            database = "connected"
        await send_embed(interaction,
            f"Status: {'maintenance' if self.bot.maintenance else 'online'}\nLatency: {round(self.bot.latency * 1000)} ms\n"
            f"Uptime: {uptime}\nGuilds: {len(self.bot.guilds)}\nDatabase: {database}",
            ephemeral=True,
        )

    @app_commands.command(
        name="status",
        description="Set the activity displayed on the AdStack bot profile",
    )
    @app_commands.describe(activity="Watching activity text (up to 128 characters)")
    async def status(self, interaction: discord.Interaction, activity: str) -> None:
        activity = activity.strip()
        if not activity or len(activity) > 128:
            await send_embed(
                interaction,
                "Activity text must contain between 1 and 128 characters.",
                ephemeral=True,
            )
            return
        previous = self.bot.activity_text
        self.bot.activity_text = activity
        await self.bot.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name=activity,
            ),
        )
        async with self.bot.database.sessions() as session:
            await log_owner_action(
                session,
                interaction.user.id,
                "status",
                reason="Changed the bot's watching activity",
                previous=previous,
                new=activity,
            )
            await session.commit()
        await send_embed(
            interaction,
            f"The bot is now watching **{activity}**.",
            ephemeral=True,
        )

    @app_commands.command(name="blacklistserver", description="Restrict a Discord server")
    @app_commands.describe(guild_id="Discord guild ID", reason="Restriction reason")
    async def blacklistserver(self, interaction: discord.Interaction, guild_id: str, reason: str) -> None:
        gid = int(guild_id)
        async with self.bot.database.sessions() as session:
            server = await session.scalar(select(Server).where(Server.guild_id == gid))
            if server:
                previous = str(server.restricted)
                server.restricted = True
            else:
                previous = "not indexed"
                server = Server(guild_id=gid, name=f"Guild {gid}", restricted=True)
                session.add(server)
            session.add(Restriction(guild_id=gid, restriction_type="network_server", reason=reason, active=True))
            await log_owner_action(session, interaction.user.id, "blacklistserver", str(gid), reason, previous, "restricted")
            await session.commit()
        await send_embed(interaction, f"Server {gid} is restricted.", ephemeral=True)

    @app_commands.command(name="unblacklistserver", description="Remove a server restriction")
    @app_commands.describe(guild_id="Discord guild ID", reason="Reason")
    async def unblacklistserver(self, interaction: discord.Interaction, guild_id: str, reason: str) -> None:
        gid = int(guild_id)
        async with self.bot.database.sessions() as session:
            server = await session.scalar(select(Server).where(Server.guild_id == gid))
            previous = str(server.restricted) if server else "not indexed"
            if server:
                server.restricted = False
            result = await session.execute(select(Restriction).where(Restriction.guild_id == gid, Restriction.restriction_type == "network_server", Restriction.active.is_(True)))
            for row in result.scalars():
                row.active = False
            await log_owner_action(session, interaction.user.id, "unblacklistserver", str(gid), reason, previous, "active")
            await session.commit()
        await send_embed(interaction, f"Server {gid} restriction removed.", ephemeral=True)

    @app_commands.command(name="serverhistory", description="View a server's advertising and restriction history")
    @app_commands.describe(guild_id="Discord guild ID")
    async def serverhistory(self, interaction: discord.Interaction, guild_id: str) -> None:
        gid = int(guild_id)
        async with self.bot.database.sessions() as session:
            ads = await session.execute(select(Advertisement).where(Advertisement.guild_id == gid).order_by(Advertisement.created_at.desc()).limit(10))
            restrictions = await session.execute(select(Restriction).where(Restriction.guild_id == gid).order_by(Restriction.created_at.desc()).limit(10))
            ads_text = "\n".join(f"{row.created_at:%Y-%m-%d} #{row.id} {row.status}" for row in ads.scalars())
            restriction_text = "\n".join(f"{row.created_at:%Y-%m-%d} {row.restriction_type}: {row.reason}" for row in restrictions.scalars())
        await send_embed(interaction,
            f"**Advertisements**\n{ads_text or 'None'}\n**Restrictions**\n{restriction_text or 'None'}",
            ephemeral=True,
        )

    @app_commands.command(name="restrictions", description="View active restrictions")
    async def restrictions(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(Restriction).where(Restriction.active.is_(True)).order_by(Restriction.created_at.desc()).limit(20))
            rows = result.scalars().all()
        await send_embed(interaction,
            "\n".join(f"{row.restriction_type}: guild={row.guild_id}, user={row.user_id}, reason={row.reason}" for row in rows)
            or "No active restrictions.",
            ephemeral=True,
        )

    @app_commands.command(name="networklimits", description="View global advertising limits")
    async def networklimits(self, interaction: discord.Interaction) -> None:
        await send_embed(interaction,
            f"{self.bot.settings.global_ad_limit} advertisements per {self.bot.settings.global_ad_window_seconds} seconds.",
            ephemeral=True,
        )

    @app_commands.command(name="setlimits", description="Configure global advertising limits")
    @app_commands.describe(limit="Maximum submissions", window_seconds="Time window in seconds", reason="Reason")
    async def setlimits(self, interaction: discord.Interaction, limit: int, window_seconds: int, reason: str) -> None:
        if limit < 1 or window_seconds < 1:
            await send_embed(interaction, "Limit and window must be positive.", ephemeral=True)
            return
        previous = f"{self.bot.settings.global_ad_limit}/{self.bot.settings.global_ad_window_seconds}s"
        self.bot.settings = replace(
            self.bot.settings,
            global_ad_limit=limit,
            global_ad_window_seconds=window_seconds,
        )
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "setlimits", reason=reason, previous=previous, new=f"{limit}/{window_seconds}s")
            await session.commit()
        await send_embed(interaction, "Global limits updated for this process.", ephemeral=True)

    @app_commands.command(name="overridelimit", description="Apply a server-specific limit override")
    @app_commands.describe(guild_id="Guild ID", limit="Maximum submissions", window_seconds="Window", reason="Audited reason")
    async def overridelimit(self, interaction: discord.Interaction, guild_id: str, limit: int, window_seconds: int, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "overridelimit", guild_id, reason, "default", f"{limit}/{window_seconds}s")
            await session.commit()
        await send_embed(interaction, "Server limit override recorded in the audit log.", ephemeral=True)

    @app_commands.command(
        name="gift",
        description="Grant a user AdStack Plus for a specified number of days",
    )
    @app_commands.describe(user="User to gift Plus", days="Duration in days", reason="Reason for the grant")
    async def gift(self, interaction: discord.Interaction, user: discord.User, days: int, reason: str) -> None:
        if days < 1 or days > 3650:
            await send_embed(interaction, "Days must be between 1 and 3650.", ephemeral=True)
            return
        async with self.bot.database.sessions() as session:
            membership = await set_plus(session, user.id, str(user), days, "gift", reason)
            await log_owner_action(session, interaction.user.id, "gift", str(user.id), reason, "free/previous", f"plus until {membership.expires_at}")
            await session.commit()
        await send_admin_log(
            self.bot,
            "adpass",
            "AdStack Plus added",
            f"User: {user} (`{user.id}`)\nDuration: {days} days\nSource: gift\nReason: {reason}",
        )
        await send_admin_log(
            self.bot,
            "badges",
            "AdStack Plus profile badge added",
            f"User: {user} (`{user.id}`)\nMembership source: gift",
        )
        await send_embed(interaction, f"AdStack Plus gifted to {user.mention} for {days} days.", ephemeral=True)

    @app_commands.command(
        name="modify",
        description="Set a user's AdStack Plus membership status",
    )
    @app_commands.describe(user="User whose membership to change", status="New membership status")
    @app_commands.choices(
        status=[
            app_commands.Choice(name="Active", value="active"),
            app_commands.Choice(name="Inactive", value="inactive"),
        ]
    )
    async def modify(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        status: str,
    ) -> None:
        async with self.bot.database.sessions() as session:
            previous = await active_membership(session, user.id)
            previous_status = "active" if previous else "inactive"
            if status == "active":
                membership = await set_plus(
                    session,
                    user.id,
                    str(user),
                    None,
                    "modify",
                    "Membership activated by the AdStack owner",
                )
                expires = "no expiry" if membership.expires_at is None else str(membership.expires_at)
            else:
                await remove_plus(
                    session,
                    user.id,
                    "Membership deactivated by the AdStack owner",
                )
                expires = "inactive"
            await log_owner_action(
                session,
                interaction.user.id,
                "modify",
                str(user.id),
                f"Set membership status to {status}",
                previous_status,
                status,
            )
            await session.commit()
        await send_admin_log(
            self.bot,
            "adpass",
            "AdStack Plus status modified",
            f"User: {user} (`{user.id}`)\nStatus: {status}\nExpiry: {expires}",
        )
        await send_admin_log(
            self.bot,
            "badges",
            f"AdStack Plus profile badge {'added' if status == 'active' else 'removed'}",
            f"User: {user} (`{user.id}`)\nMembership status: {status}",
        )
        await send_embed(
            interaction,
            f"AdStack Plus membership for {user.mention} is now {status}.",
            ephemeral=True,
        )

    @app_commands.command(name="removeplus", description="Remove a user's AdStack Plus membership")
    @app_commands.describe(user="User", reason="Reason")
    async def removeplus(self, interaction: discord.Interaction, user: discord.User, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            await remove_plus(session, user.id, reason)
            await log_owner_action(session, interaction.user.id, "removeplus", str(user.id), reason, "plus", "free")
            await session.commit()
        await send_admin_log(
            self.bot,
            "adpass",
            "AdStack Plus removed",
            f"User: {user} (`{user.id}`)\nReason: {reason}",
        )
        await send_admin_log(
            self.bot,
            "badges",
            "AdStack Plus profile badge removed",
            f"User: {user} (`{user.id}`)",
        )
        await send_embed(interaction, f"AdStack Plus removed from {user.mention}.", ephemeral=True)

    @app_commands.command(name="setplus", description="Grant or extend AdStack Plus")
    @app_commands.describe(user="User", days="Duration in days", reason="Reason")
    async def setplus(self, interaction: discord.Interaction, user: discord.User, days: int, reason: str) -> None:
        if days < 1 or days > 3650:
            await send_embed(interaction,
                "Days must be between 1 and 3650.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            membership = await set_plus(session, user.id, str(user), days, "administrator", reason, extend_existing=True)
            await log_owner_action(session, interaction.user.id, "setplus", str(user.id), reason, "existing", f"plus until {membership.expires_at}")
            await session.commit()
        await send_admin_log(
            self.bot,
            "adpass",
            "AdStack Plus added",
            f"User: {user} (`{user.id}`)\nDuration: {days} days\nSource: setplus\nReason: {reason}",
        )
        await send_admin_log(
            self.bot,
            "badges",
            "AdStack Plus profile badge added",
            f"User: {user} (`{user.id}`)\nMembership source: setplus",
        )
        await send_embed(interaction, f"AdStack Plus set for {user.mention}.", ephemeral=True)

    @app_commands.command(name="membershiphistory", description="View membership history")
    @app_commands.describe(user="User")
    async def membershiphistory(self, interaction: discord.Interaction, user: discord.User) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(Membership).where(Membership.user_id == user.id).order_by(Membership.created_at.desc()).limit(20))
            rows = result.scalars().all()
        text = "\n".join(
            f"{row.created_at:%Y-%m-%d} {row.plan} expires={row.expires_at:%Y-%m-%d %H:%M} source={row.source}"
            for row in rows
        )
        await send_embed(interaction, text or "No membership history.", ephemeral=True)

    @app_commands.command(name="userinfo", description="View an AdStack user")
    @app_commands.describe(user="User")
    async def userinfo(self, interaction: discord.Interaction, user: discord.User) -> None:
        async with self.bot.database.sessions() as session:
            row = await session.scalar(select(User).where(User.discord_id == user.id))
        await send_embed(interaction,
            f"User: {user.id}\nName: {row.username if row else user}\nGlobal blacklist: {row.globally_blacklisted if row else False}",
            ephemeral=True,
        )

    @app_commands.command(name="globalblacklist", description="Restrict a user globally")
    @app_commands.describe(user="User", reason="Reason")
    async def globalblacklist(self, interaction: discord.Interaction, user: discord.User, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            row = await ensure_user(session, user.id, str(user))
            row.globally_blacklisted = True
            restriction = await session.scalar(
                select(Restriction).where(
                    Restriction.user_id == user.id,
                    Restriction.restriction_type == "global_user",
                    Restriction.active.is_(True),
                )
            )
            if restriction is None:
                session.add(Restriction(user_id=user.id, restriction_type="global_user", reason=reason, active=True))
            await log_owner_action(session, interaction.user.id, "globalblacklist", str(user.id), reason, "active=false", "active=true")
            await session.commit()
        await send_admin_log(
            self.bot,
            "blacklist",
            "User globally blacklisted",
            f"User: {user} (`{user.id}`)\nReason: {reason}\nAction by: {interaction.user.id}",
        )
        await send_embed(interaction, f"{user.mention} is globally restricted.", ephemeral=True)

    @app_commands.command(name="globalunblacklist", description="Remove a global user restriction")
    @app_commands.describe(user="User", reason="Reason")
    async def globalunblacklist(self, interaction: discord.Interaction, user: discord.User, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            row = await session.scalar(select(User).where(User.discord_id == user.id))
            if row:
                row.globally_blacklisted = False
            result = await session.execute(select(Restriction).where(Restriction.user_id == user.id, Restriction.restriction_type == "global_user", Restriction.active.is_(True)))
            for restriction in result.scalars():
                restriction.active = False
            await log_owner_action(session, interaction.user.id, "globalunblacklist", str(user.id), reason, "restricted", "active")
            await session.commit()
        await send_embed(interaction, f"{user.mention} is no longer globally restricted.", ephemeral=True)

    @app_commands.command(name="appeals", description="View pending network appeals")
    async def appeals(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(Appeal).where(Appeal.status == "pending").order_by(Appeal.created_at.desc()).limit(20))
            rows = result.scalars().all()
        await send_embed(interaction,
            "\n".join(f"#{row.id} guild={row.guild_id} user={row.requester_id}: {row.reason[:100]}" for row in rows)
            or "No pending appeals.",
            ephemeral=True,
        )

    @app_commands.command(name="approveappeal", description="Approve a network appeal")
    @app_commands.describe(appeal_id="Appeal ID", resolution="Resolution")
    async def approveappeal(self, interaction: discord.Interaction, appeal_id: int, resolution: str) -> None:
        await self._resolve_appeal(interaction, appeal_id, "approved", resolution)

    @app_commands.command(name="rejectappeal", description="Reject a network appeal")
    @app_commands.describe(appeal_id="Appeal ID", resolution="Resolution")
    async def rejectappeal(self, interaction: discord.Interaction, appeal_id: int, resolution: str) -> None:
        await self._resolve_appeal(interaction, appeal_id, "rejected", resolution)

    async def _resolve_appeal(self, interaction, appeal_id: int, status: str, resolution: str) -> None:
        async with self.bot.database.sessions() as session:
            row = await session.scalar(select(Appeal).where(Appeal.id == appeal_id))
            if not row:
                await send_embed(interaction, "Appeal not found.", ephemeral=True)
                return
            row.status = status
            row.resolution = resolution
            row.resolved_at = datetime.now(timezone.utc)
            await log_owner_action(session, interaction.user.id, f"{status}appeal", str(appeal_id), resolution, "pending", status)
            await session.commit()
        await send_embed(interaction, f"Appeal #{appeal_id} {status}.", ephemeral=True)

    @app_commands.command(name="ownerlogs", description="View global administrative audit logs")
    async def ownerlogs(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(20))
            rows = result.scalars().all()
        text = "\n".join(
            f"{row.created_at:%Y-%m-%d %H:%M} {row.command} target={row.target or '-'} owner={row.owner_id}"
            for row in rows
        )
        await send_embed(interaction, text or "No owner actions logged.", ephemeral=True)

    @app_commands.command(name="broadcast", description="Send an authorised announcement")
    @app_commands.describe(channel="Destination channel", message="Announcement")
    async def broadcast(self, interaction: discord.Interaction, channel: discord.TextChannel, message: str) -> None:
        await channel.send(
            embed=branded_embed(
                message,
                title="AdStack Announcement",
                image_asset="announcements",
            )
        )
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "broadcast", str(channel.id), message)
            await session.commit()
        await send_embed(interaction, "Announcement delivered.", ephemeral=True)

    @app_commands.command(name="update", description="Preview an update for AdStack server owners")
    @app_commands.describe(
        title="Embed title",
        description="Embed description",
        footer="Embed footer",
        image_url="Optional HTTPS image URL",
    )
    async def update(
        self,
        interaction: discord.Interaction,
        title: str,
        description: str,
        footer: str,
        image_url: str | None = None,
    ) -> None:
        if not title.strip() or len(title) > 200:
            await send_embed(interaction, "Title must contain 1 to 200 characters.", ephemeral=True)
            return
        if not description.strip() or len(description) > 4000:
            await send_embed(interaction, "Description must contain 1 to 4000 characters.", ephemeral=True)
            return
        if not footer.strip() or len(footer) > 2000:
            await send_embed(interaction, "Footer must contain 1 to 2000 characters.", ephemeral=True)
            return
        embed = branded_embed(
            description,
            title=title,
            image_asset="announcements",
        )
        embed.set_footer(text=footer)
        if image_url:
            if not image_url.startswith("https://"):
                await send_embed(
                    interaction,
                    "Image URLs must use HTTPS.",
                    ephemeral=True,
                )
                return
            embed.set_image(url=image_url)
        await send_embed(
            interaction,
            embed=embed,
            view=UpdatePreviewView(self, embed),
            ephemeral=True,
        )

    async def _send_update_to_guild_owners(
        self, embed: discord.Embed
    ) -> tuple[int, int]:
        owner_ids = {guild.owner_id for guild in self.bot.guilds}
        sent = 0
        errors = 0
        for owner_id in owner_ids:
            try:
                user = self.bot.get_user(owner_id) or await self.bot.fetch_user(owner_id)
                await user.send(embed=embed)
                sent += 1
            except (discord.Forbidden, discord.HTTPException) as exc:
                errors += 1
                structlog.get_logger().warning(
                    "owner_update_dm_failed",
                    user_id=owner_id,
                    error=str(exc),
                )
        async with self.bot.database.sessions() as session:
            await log_owner_action(
                session,
                self.bot.settings.owner_id,
                "update",
                target="guild owners",
                reason="Owner-confirmed update announcement",
                new=f"sent={sent}, errors={errors}",
            )
            await session.commit()
        structlog.get_logger().info(
            "owner_update_broadcast_complete",
            sent=sent,
            errors=errors,
        )
        return sent, errors

    @app_commands.command(name="setlog", description="Configure a destination for owner logs")
    @app_commands.describe(channel="Logging destination")
    async def setlog(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        os.environ["ADSTACK_OWNER_LOG_CHANNEL_ID"] = str(channel.id)
        async with self.bot.database.sessions() as session:
            await log_owner_action(session, interaction.user.id, "setlog", str(channel.id))
            await session.commit()
        await send_embed(interaction, f"Owner log destination set to {channel.mention}.", ephemeral=True)

    @app_commands.command(name="database", description="Check database connectivity")
    async def database(self, interaction: discord.Interaction) -> None:
        try:
            async with self.bot.database.sessions() as session:
                await session.execute(select(User).limit(1))
            await send_embed(interaction, "Database: healthy and reachable.", ephemeral=True)
        except Exception as exc:
            await send_embed(interaction, f"Database: unhealthy — {exc}", ephemeral=True)

    @app_commands.command(name="health", description="Check bot and integration health")
    async def health(self, interaction: discord.Interaction) -> None:
        await send_embed(interaction,
            f"Bot: {'maintenance' if self.bot.maintenance else 'online'}\nGateway: {round(self.bot.latency * 1000)} ms\nGuilds: {len(self.bot.guilds)}",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Owner(bot))
