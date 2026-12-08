import discord
import structlog
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.models import (
    Advertisement, AdminRole, ModerationLog, Restriction,
    ServerConfiguration, Server,
)
from app.services.admin_logs import send_admin_log
from app.services.embeds import edit_embed, embed_image_url, send_embed
from app.services.moderation import (
    domain_is_blocked,
    extract_invite,
    find_external_domains,
)

CONFIG_TOGGLES = (
    "require_invite",
    "require_valid_invite",
    "require_specific_invite",
    "block_inappropriate",
    "block_external_links",
    "duplicate_detection",
    "spam_protection",
    "automatic_deletion",
    "moderator_review",
)


class ConfigurationModal(discord.ui.Modal, title="AdStack Server Configuration"):
    blocked_words = discord.ui.TextInput(
        label="Blocked words (comma separated)", required=False, max_length=500
    )
    blocked_domains = discord.ui.TextInput(
        label="Blocked domains (comma separated)", required=False, max_length=500
    )
    cooldown = discord.ui.TextInput(
        label="Local cooldown seconds", required=True, default="30", max_length=5
    )
    settings = discord.ui.TextInput(
        label="Toggle name=on/off; separate with semicolons",
        required=False,
        max_length=600,
        default="require_invite=on; require_valid_invite=on",
    )
    specific_invite = discord.ui.TextInput(
        label="Required invite code (if specific invite is ON)",
        required=False,
        max_length=100,
    )

    def __init__(self, setup_view):
        super().__init__()
        self.setup_view = setup_view
        self.blocked_words.default = ", ".join(setup_view.blocked_words)
        self.blocked_domains.default = ", ".join(setup_view.blocked_domains)
        self.cooldown.default = str(setup_view.cooldown_seconds)
        self.settings.default = "; ".join(
            f"{name}={'on' if setup_view.toggles[name] else 'off'}"
            for name in CONFIG_TOGGLES
        )
        self.specific_invite.default = setup_view.required_invite_code or ""

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            cooldown = max(0, min(int(str(self.cooldown)), 86400))
        except ValueError:
            await send_embed(interaction, "Cooldown must be a whole number.", ephemeral=True)
            return
        words = [value.strip() for value in str(self.blocked_words).split(",") if value.strip()]
        domains = [value.strip().lower() for value in str(self.blocked_domains).split(",") if value.strip()]
        toggles = dict(self.setup_view.toggles)
        for assignment in str(self.settings).replace(",", ";").split(";"):
            assignment = assignment.strip()
            if not assignment:
                continue
            if "=" not in assignment:
                await send_embed(interaction,
                    f"Invalid setting `{assignment}`; use name=on or name=off.",
                    ephemeral=True,
                )
                return
            key, value = (part.strip().lower() for part in assignment.split("=", 1))
            if key not in toggles or value not in {"on", "off", "true", "false"}:
                await send_embed(interaction,
                    f"Invalid setting `{assignment}`; use one of the listed names with on/off.",
                    ephemeral=True,
                )
                return
            toggles[key] = value in {"on", "true"}

        self.setup_view.blocked_words = words
        self.setup_view.blocked_domains = domains
        self.setup_view.cooldown_seconds = cooldown
        self.setup_view.required_invite_code = str(self.specific_invite).strip() or None
        self.setup_view.toggles = toggles
        await send_embed(interaction,
            "Settings staged. Review them and press **Save configuration** to persist.",
            ephemeral=True,
        )


class SetupView(discord.ui.View):
    def __init__(self, bot, guild_id: int, config: ServerConfiguration | None):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild_id = guild_id
        self.advertising_channel_id = config.advertising_channel_id if config else None
        self.logging_channel_id = config.logging_channel_id if config else None
        self.moderation_channel_id = config.moderation_channel_id if config else None
        self.blocked_words = list(config.blocked_words or []) if config else []
        self.blocked_domains = list(config.blocked_domains or []) if config else []
        self.cooldown_seconds = config.cooldown_seconds if config else 30
        self.required_invite_code = config.required_invite_code if config else None
        self.toggles = {
            name: bool(getattr(config, name)) if config else name in {
                "require_invite",
                "require_valid_invite",
                "block_inappropriate",
                "duplicate_detection",
                "spam_protection",
                "moderator_review",
            }
            for name in CONFIG_TOGGLES
        }
        self.add_item(ChannelSelect(self, "advertising"))
        self.add_item(ChannelSelect(self, "logging"))
        self.add_item(ChannelSelect(self, "moderation"))

    @discord.ui.button(label="Edit moderation text", style=discord.ButtonStyle.primary)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ConfigurationModal(self))

    @discord.ui.button(label="Review changes", style=discord.ButtonStyle.primary)
    async def review(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await send_embed(interaction,
            self.summary(),
            view=SaveConfigurationView(self),
            ephemeral=True,
        )

    @discord.ui.button(label="Clear moderation channel", style=discord.ButtonStyle.secondary)
    async def clear_moderation(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.moderation_channel_id = None
        await send_embed(interaction,
            "Optional moderation channel cleared. Review changes before saving.",
            ephemeral=True,
        )

    def summary(self) -> str:
        channel = lambda channel_id: f"<#{channel_id}>" if channel_id else "Not set"
        toggles = "\n".join(
            f"{name.replace('_', ' ').title()}: {'ON' if value else 'OFF'}"
            for name, value in self.toggles.items()
        )
        return (
            "**Review configuration before saving**\n"
            f"Advertising: {channel(self.advertising_channel_id)}\n"
            f"Logging: {channel(self.logging_channel_id)}\n"
            f"Moderation: {channel(self.moderation_channel_id)}\n"
            f"Cooldown: {self.cooldown_seconds}s\n"
            f"Required invite: {self.required_invite_code or 'Not set'}\n"
            f"Blocked words: {', '.join(self.blocked_words) or 'None'}\n"
            f"Blocked domains: {', '.join(self.blocked_domains) or 'None'}\n"
            f"{toggles}"
        )


class ChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, setup_view, kind: str):
        super().__init__(placeholder=f"Select {kind} channel", channel_types=[discord.ChannelType.text])
        self.setup_view = setup_view
        self.kind = kind

    async def callback(self, interaction: discord.Interaction) -> None:
        channel = self.values[0]
        setattr(self.setup_view, f"{self.kind}_channel_id", channel.id)
        await send_embed(interaction,
            f"{self.kind.title()} channel staged as {channel.mention}. Press **Review changes** before saving.",
            ephemeral=True,
        )


class SaveConfigurationView(discord.ui.View):
    def __init__(self, setup_view: SetupView):
        super().__init__(timeout=300)
        self.setup_view = setup_view

    @discord.ui.button(label="Save configuration", style=discord.ButtonStyle.success)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = self.setup_view
        async with view.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == view.guild_id
                )
            )
            if config is None:
                config = ServerConfiguration(guild_id=view.guild_id)
                session.add(config)
            config.advertising_channel_id = view.advertising_channel_id
            config.logging_channel_id = view.logging_channel_id
            config.moderation_channel_id = view.moderation_channel_id
            config.blocked_words = view.blocked_words
            config.blocked_domains = view.blocked_domains
            config.cooldown_seconds = view.cooldown_seconds
            config.required_invite_code = view.required_invite_code
            for name, enabled in view.toggles.items():
                setattr(config, name, enabled)
            await session.commit()
        public_cog = view.bot.get_cog("Public")
        if public_cog is not None:
            public_cog.invalidate_advertising_channel_cache(view.guild_id)
        await send_admin_log(
            view.bot,
            "external",
            "Server advertising configuration saved",
            f"Guild: {view.guild_id}\n"
            f"Advertising channel: {view.advertising_channel_id or 'unset'}\n"
            f"Logging channel: {view.logging_channel_id or 'unset'}\n"
            f"Moderator channel: {view.moderation_channel_id or 'unset'}",
        )
        await edit_embed(interaction,
            content="AdStack server configuration saved.",
            view=None,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await edit_embed(interaction,
            content="Configuration changes were not saved.",
            view=None,
        )


class Administration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_app_command_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.command
            and interaction.command.name == "serverinfo"
            and self.bot.permissions.is_owner(interaction)
        ):
            return True
        async with self.bot.database.sessions() as session:
            if interaction.command and interaction.command.name in {
                "adrules", "adlogs", "testad", "review", "approve", "reject", "warn"
            }:
                permitted = await self.bot.permissions.is_moderator(interaction, session)
            else:
                permitted = await self.bot.permissions.is_server_administrator(
                    interaction,
                    session,
                )
        if permitted:
            structlog.get_logger().info(
                "server_administration_command",
                command=interaction.command.name if interaction.command else "unknown",
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
            )
        return permitted

    @app_commands.command(
        name="setchannels",
        description="Choose this server's advertising and logging channels",
    )
    async def setchannels(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await send_embed(interaction, "This command must be used in a server.", ephemeral=True)
            return
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == interaction.guild_id
                )
            )
        view = SetupView(self.bot, interaction.guild_id, config)
        await send_embed(interaction,
            "Choose channels, optionally edit moderation settings, then review and save.\n"
            + view.summary(),
            view=view,
            ephemeral=True,
        )

    @app_commands.command(name="serverconfig", description="View this server's AdStack configuration")
    async def serverconfig(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(ServerConfiguration.guild_id == interaction.guild_id)
            )
        if config is None:
            await send_embed(interaction, "No configuration has been saved.", ephemeral=True)
            return
        embed = discord.Embed(title="AdStack Server Configuration")
        embed.set_image(url=embed_image_url("server_configuration"))
        embed.add_field(name="Advertising", value=f"<#{config.advertising_channel_id}>" if config.advertising_channel_id else "Not set")
        embed.add_field(name="Logging", value=f"<#{config.logging_channel_id}>" if config.logging_channel_id else "Not set")
        embed.add_field(name="Moderation", value=f"<#{config.moderation_channel_id}>" if config.moderation_channel_id else "Not set")
        embed.add_field(name="Cooldown", value=f"{config.cooldown_seconds}s")
        await send_embed(interaction, embed=embed, ephemeral=True)

    @app_commands.command(name="serverinfo", description="View this server's AdStack information")
    @app_commands.describe(guild_id="Owner-only: inspect a target guild ID")
    async def serverinfo(
        self,
        interaction: discord.Interaction,
        guild_id: str | None = None,
    ) -> None:
        if guild_id is not None and not self.bot.permissions.is_owner(interaction):
            await send_embed(interaction,
                "Only the AdStack owner may inspect another server.",
                ephemeral=True,
            )
            return
        if guild_id is None and interaction.guild_id is None:
            await send_embed(interaction,
                "Server administrators must run this command inside their server.",
                ephemeral=True,
            )
            return
        target_guild_id = int(guild_id) if guild_id is not None else interaction.guild_id
        async with self.bot.database.sessions() as session:
            server = await session.scalar(select(Server).where(Server.guild_id == target_guild_id))
            ads = await session.execute(
                select(Advertisement).where(Advertisement.guild_id == target_guild_id)
            )
            rows = list(ads.scalars())
        embed = discord.Embed(
            title=server.name if server else f"Guild {target_guild_id}"
        )
        embed.set_image(url=embed_image_url("server_info"))
        embed.add_field(name="Guild ID", value=str(target_guild_id), inline=True)
        embed.add_field(name="Restricted", value=str(server.restricted if server else False), inline=True)
        embed.add_field(name="Advertisements", value=str(len(rows)), inline=True)
        await send_embed(interaction, embed=embed, ephemeral=True)

    @app_commands.command(name="setadminrole", description="Configure an authorised server administrator role")
    @app_commands.describe(role="Administrator role")
    async def setadminrole(self, interaction: discord.Interaction, role: discord.Role) -> None:
        async with self.bot.database.sessions() as session:
            existing = await session.scalar(
                select(AdminRole).where(
                    AdminRole.guild_id == interaction.guild_id,
                    AdminRole.role_id == role.id,
                    AdminRole.role_type == "administrator",
                )
            )
            if existing is None:
                session.add(AdminRole(
                    guild_id=interaction.guild_id,
                    role_id=role.id,
                    role_type="administrator",
                ))
            await session.commit()
        await send_admin_log(
            self.bot,
            "external",
            "AdStack administrator role configured",
            f"Guild: {interaction.guild_id}\nRole: {role.id}\nConfigured by: {interaction.user.id}",
        )
        await send_embed(interaction, f"{role.mention} is now an authorised administrator role.", ephemeral=True)

    @app_commands.command(name="setmodrole", description="Configure an authorised moderator role")
    @app_commands.describe(role="Moderator role")
    async def setmodrole(self, interaction: discord.Interaction, role: discord.Role) -> None:
        async with self.bot.database.sessions() as session:
            existing = await session.scalar(
                select(AdminRole).where(
                    AdminRole.guild_id == interaction.guild_id,
                    AdminRole.role_id == role.id,
                    AdminRole.role_type == "moderator",
                )
            )
            if existing is None:
                session.add(AdminRole(
                    guild_id=interaction.guild_id,
                    role_id=role.id,
                    role_type="moderator",
                ))
            await session.commit()
        await send_admin_log(
            self.bot,
            "external",
            "AdStack moderator role configured",
            f"Guild: {interaction.guild_id}\nRole: {role.id}\nConfigured by: {interaction.user.id}",
        )
        await send_embed(interaction, f"{role.mention} is now an authorised moderator role.", ephemeral=True)

    @app_commands.command(name="editconfig", description="Edit this server's moderation configuration")
    async def editconfig(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ConfigurationModal(self.bot, interaction.guild_id))

    @app_commands.command(name="resetconfig", description="Reset this server's configuration")
    async def resetconfig(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(ServerConfiguration.guild_id == interaction.guild_id)
            )
            if config:
                await session.delete(config)
            await session.commit()
        public_cog = self.bot.get_cog("Public")
        if public_cog is not None:
            public_cog.invalidate_advertising_channel_cache(interaction.guild_id)
        await send_embed(interaction, "This server's AdStack configuration was reset.", ephemeral=True)

    @app_commands.command(name="serverstats", description="View advertising statistics for this server")
    async def serverstats(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            ads = await session.execute(
                select(Advertisement).where(Advertisement.guild_id == interaction.guild_id)
            )
            rows = list(ads.scalars())
        counts = {}
        for row in rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        await send_embed(interaction,
            f"Advertisements for this server: {len(rows)}. " + ", ".join(f"{key}={value}" for key, value in counts.items()),
            ephemeral=True,
        )

    @app_commands.command(
        name="perms",
        description="Check whether the bot has the permissions it needs here",
    )
    async def perms(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not interaction.guild.me:
            await send_embed(interaction, "This command must be used in a server.", ephemeral=True)
            return
        permissions = interaction.guild.me.guild_permissions
        required = ("view_channel", "send_messages", "embed_links", "manage_messages", "create_instant_invite")
        missing = [name for name in required if not getattr(permissions, name, False)]
        text = "All required permissions are present." if not missing else "Missing: " + ", ".join(missing)
        await send_embed(interaction, text, ephemeral=True)

    @app_commands.command(name="adrules", description="View this server's advertising rules")
    async def adrules(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(ServerConfiguration.guild_id == interaction.guild_id)
            )
        if config is None:
            await send_embed(interaction, "No local rules are configured. Network anti-spam rules still apply.", ephemeral=True)
            return
        await send_embed(interaction,
            f"Invite required: {config.require_invite}\nValid invite: {config.require_valid_invite}\n"
            f"Duplicate detection: {config.duplicate_detection}\nSpam protection: {config.spam_protection}\n"
            f"Cooldown: {config.cooldown_seconds}s",
            ephemeral=True,
        )

    @app_commands.command(name="testad", description="Test advertisement content without publishing it")
    @app_commands.describe(content="Advertisement content to test")
    async def testad(self, interaction: discord.Interaction, content: str) -> None:
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(ServerConfiguration.guild_id == interaction.guild_id)
            )
        reasons = []
        if not content.strip():
            reasons.append("Empty advertisement")
        if config:
            words = [word.lower() for word in (config.blocked_words or [])]
            if words and any(word in content.lower() for word in words):
                reasons.append("Blocked word")
            if config.require_invite and not extract_invite(content):
                reasons.append("Missing Discord invite")
            invite_code = extract_invite(content)
            if config.require_specific_invite and (
                not config.required_invite_code
                or invite_code != config.required_invite_code
            ):
                reasons.append("The configured server invite is required")
            domains = find_external_domains(content)
            if config.block_external_links and domains:
                reasons.append("External link")
            if any(
                domain_is_blocked(domain, config.blocked_domains or [])
                for domain in domains
            ):
                reasons.append("Blocked domain")
        await send_embed(interaction,
            "Test result: likely to pass." if not reasons else "Test result: review required — " + "; ".join(reasons),
            ephemeral=True,
        )

    @app_commands.command(name="adlogs", description="View local advertising moderation logs")
    async def adlogs(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(ModerationLog)
                .where(ModerationLog.guild_id == interaction.guild_id)
                .order_by(ModerationLog.created_at.desc())
                .limit(10)
            )
            rows = result.scalars().all()
        if not rows:
            await send_embed(interaction, "No local moderation logs.", ephemeral=True)
            return
        text = "\n".join(f"{row.created_at.strftime('%Y-%m-%d %H:%M')} — {row.action}: {row.reason}" for row in rows)
        await send_embed(interaction, text[:1900], ephemeral=True)

    @app_commands.command(name="review", description="Review advertisements awaiting moderation")
    async def review(self, interaction: discord.Interaction) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(Advertisement)
                .where(Advertisement.guild_id == interaction.guild_id, Advertisement.status == "review")
                .order_by(Advertisement.created_at.desc())
                .limit(10)
            )
            rows = result.scalars().all()
        if not rows:
            await send_embed(interaction, "No advertisements are awaiting review.", ephemeral=True)
            return
        text = "\n".join(f"#{row.id}: {row.content[:120]}" for row in rows)
        await send_embed(interaction, text[:1900], ephemeral=True)

    @app_commands.command(name="approve", description="Approve an advertisement")
    @app_commands.describe(advertisement_id="Advertisement database ID")
    async def approve(self, interaction: discord.Interaction, advertisement_id: int) -> None:
        await self._moderate(interaction, advertisement_id, "approved")

    @app_commands.command(name="reject", description="Reject an advertisement")
    @app_commands.describe(advertisement_id="Advertisement database ID", reason="Rejection reason")
    async def reject(self, interaction: discord.Interaction, advertisement_id: int, reason: str) -> None:
        await self._moderate(interaction, advertisement_id, "rejected", reason)

    async def _moderate(self, interaction, advertisement_id: int, status: str, reason: str = "") -> None:
        async with self.bot.database.sessions() as session:
            row = await session.scalar(
                select(Advertisement).where(
                    Advertisement.id == advertisement_id,
                    Advertisement.guild_id == interaction.guild_id,
                )
            )
            if row is None:
                await send_embed(interaction, "Advertisement not found in this server.", ephemeral=True)
                return
            row.status = status
            session.add(ModerationLog(
                guild_id=interaction.guild_id,
                moderator_id=interaction.user.id,
                advertisement_id=row.id,
                action=status,
                reason=reason or f"Marked {status}",
            ))
            await session.commit()
        await send_admin_log(
            self.bot,
            "external",
            f"Advertisement {status}",
            f"Guild: {interaction.guild_id}\nAd ID: {advertisement_id}\n"
            f"Moderator: {interaction.user.id}\nReason: {reason or '-'}",
        )
        await send_embed(interaction, f"Advertisement #{advertisement_id} marked {status}.", ephemeral=True)

    @app_commands.command(name="warn", description="Warn a user about an advertising violation")
    @app_commands.describe(user="User to warn", reason="Warning reason")
    async def warn(self, interaction: discord.Interaction, user: discord.User, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            session.add(ModerationLog(
                guild_id=interaction.guild_id,
                moderator_id=interaction.user.id,
                action="warning",
                reason=f"{user.id}: {reason}",
            ))
            await session.commit()
        await send_admin_log(
            self.bot,
            "external",
            "AdStack user warned",
            f"Guild: {interaction.guild_id}\nUser: {user.id}\n"
            f"Moderator: {interaction.user.id}\nReason: {reason}",
        )
        await send_embed(interaction, f"Warning recorded for {user.mention}.", ephemeral=True)

    @app_commands.command(name="whitelist", description="Exempt a user or role locally")
    @app_commands.describe(user="Optional user", role="Optional role")
    async def whitelist(self, interaction: discord.Interaction, user: discord.User | None = None, role: discord.Role | None = None) -> None:
        if user is None and role is None:
            await send_embed(interaction, "Provide a user or role.", ephemeral=True)
            return
        async with self.bot.database.sessions() as session:
            if role:
                session.add(Restriction(
                    guild_id=interaction.guild_id,
                    user_id=role.id,
                    restriction_type="local_role_whitelist",
                    reason="Local role whitelist",
                    active=True,
                ))
            if user:
                session.add(Restriction(guild_id=interaction.guild_id, user_id=user.id, restriction_type="whitelist", reason="Local whitelist", active=True))
            await session.commit()
        await send_embed(interaction, "Local whitelist updated.", ephemeral=True)

    @app_commands.command(name="unwhitelist", description="Remove a local exemption")
    @app_commands.describe(user="Optional user", role="Optional role")
    async def unwhitelist(self, interaction: discord.Interaction, user: discord.User | None = None, role: discord.Role | None = None) -> None:
        async with self.bot.database.sessions() as session:
            if role:
                result = await session.execute(select(Restriction).where(
                    Restriction.guild_id == interaction.guild_id,
                    Restriction.user_id == role.id,
                    Restriction.restriction_type == "local_role_whitelist",
                    Restriction.active.is_(True),
                ))
                for row in result.scalars():
                    row.active = False
            if user:
                rows = await session.execute(select(Restriction).where(Restriction.guild_id == interaction.guild_id, Restriction.user_id == user.id, Restriction.restriction_type == "whitelist"))
                for row in rows.scalars():
                    await session.delete(row)
            await session.commit()
        await send_embed(interaction, "Local exemption removed.", ephemeral=True)

    @app_commands.command(name="blacklist", description="Prevent a user from advertising locally")
    @app_commands.describe(user="User to restrict", reason="Restriction reason")
    async def blacklist(self, interaction: discord.Interaction, user: discord.User, reason: str) -> None:
        async with self.bot.database.sessions() as session:
            session.add(Restriction(guild_id=interaction.guild_id, user_id=user.id, restriction_type="local_blacklist", reason=reason, active=True))
            await session.commit()
        await send_admin_log(
            self.bot,
            "blacklist",
            "User locally blacklisted",
            f"Guild: {interaction.guild_id}\nUser: {user.id}\n"
            f"Moderator: {interaction.user.id}\nReason: {reason}",
        )
        await send_embed(interaction, f"{user.mention} was restricted locally.", ephemeral=True)

    @app_commands.command(name="unblacklist", description="Remove a local advertising restriction")
    @app_commands.describe(user="User to unrestrict")
    async def unblacklist(self, interaction: discord.Interaction, user: discord.User) -> None:
        async with self.bot.database.sessions() as session:
            result = await session.execute(select(Restriction).where(Restriction.guild_id == interaction.guild_id, Restriction.user_id == user.id, Restriction.restriction_type == "local_blacklist", Restriction.active.is_(True)))
            for row in result.scalars():
                row.active = False
            await session.commit()
        await send_admin_log(
            self.bot,
            "blacklist",
            "User locally unblacklisted",
            f"Guild: {interaction.guild_id}\nUser: {user.id}\nModerator: {interaction.user.id}",
        )
        await send_embed(interaction, f"{user.mention} was unrestricted locally.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Administration(bot))
