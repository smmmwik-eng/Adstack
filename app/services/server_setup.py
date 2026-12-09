import discord
import structlog
from sqlalchemy import select

from app.models import AdminRole, ServerConfiguration
from app.services.admin_logs import send_admin_log
from app.services.embeds import edit_embed, send_embed

CONFIG_TOGGLES = (
    "require_invite",
    "require_valid_invite",
    "require_specific_invite",
    "block_inappropriate",
    "block_external_links",
    "duplicate_detection",
    "spam_protection",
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

    def __init__(self, setup_view, wizard=None):
        super().__init__()
        self.setup_view = setup_view
        self.wizard = wizard
        self.blocked_words.default = ", ".join(setup_view.blocked_words)
        self.blocked_domains.default = ", ".join(setup_view.blocked_domains)
        self.cooldown.default = str(setup_view.cooldown_seconds)
        self.settings.default = "; ".join(
            f"{name}={'on' if setup_view.toggles[name] else 'off'}"
            for name in CONFIG_TOGGLES
        )
        self.specific_invite.default = setup_view.required_invite_code or ""

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.wizard and interaction.user.id != self.wizard.owner_id:
            await send_embed(interaction, "Only this server's owner can use this setup panel.", ephemeral=True)
            return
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
            view=self.wizard or SaveConfigurationView(self.setup_view),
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
        self.administrator_role_ids = None
        self.moderator_role_ids = None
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
            f"Administrator roles: {self._role_summary(self.administrator_role_ids)}\n"
            f"Moderator roles: {self._role_summary(self.moderator_role_ids)}\n"
            f"Cooldown: {self.cooldown_seconds}s\n"
            f"Required invite: {self.required_invite_code or 'Not set'}\n"
            f"Blocked words: {', '.join(self.blocked_words) or 'None'}\n"
            f"Blocked domains: {', '.join(self.blocked_domains) or 'None'}\n"
            f"{toggles}"
        )

    @staticmethod
    def _role_summary(role_ids: list[int] | None) -> str:
        if role_ids is None:
            return "Not changed"
        return ", ".join(f"<@&{role_id}>" for role_id in role_ids) or "None"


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


class ChannelConfigurationModal(discord.ui.Modal, title="AdStack Channels"):
    advertising_channel = discord.ui.TextInput(
        label="Advertising channel ID",
        required=True,
        max_length=25,
    )
    logging_channel = discord.ui.TextInput(
        label="Logging channel ID",
        required=True,
        max_length=25,
    )
    moderation_channel = discord.ui.TextInput(
        label="Optional moderation channel ID",
        required=False,
        max_length=25,
    )

    def __init__(self, wizard):
        super().__init__()
        self.wizard = wizard
        view = wizard.setup_view
        self.advertising_channel.default = (
            str(view.advertising_channel_id) if view.advertising_channel_id else None
        )
        self.logging_channel.default = (
            str(view.logging_channel_id) if view.logging_channel_id else None
        )
        self.moderation_channel.default = (
            str(view.moderation_channel_id) if view.moderation_channel_id else None
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.wizard.owner_id:
            await send_embed(interaction, "Only this server's owner can use this setup panel.", ephemeral=True)
            return
        guild = self.wizard.bot.get_guild(self.wizard.guild_id)
        if guild is None:
            await send_embed(interaction, "I can no longer access that server.", ephemeral=True)
            return

        channel_values = (
            ("Advertising", str(self.advertising_channel), True),
            ("Logging", str(self.logging_channel), True),
            ("Moderation", str(self.moderation_channel), False),
        )
        selected = {}
        for label, raw_id, required in channel_values:
            value = raw_id.strip()
            if not value:
                if required:
                    await send_embed(interaction, f"{label} channel ID is required.", ephemeral=True)
                    return
                selected[label.lower()] = None
                continue
            if not value.isdigit():
                await send_embed(interaction, f"{label} channel ID must be numeric.", ephemeral=True)
                return
            channel = guild.get_channel(int(value))
            if not isinstance(channel, discord.TextChannel):
                await send_embed(
                    interaction,
                    f"Channel `{value}` is not a text channel in {guild.name}.",
                    ephemeral=True,
                )
                return
            selected[label.lower()] = channel.id

        view = self.wizard.setup_view
        view.advertising_channel_id = selected["advertising"]
        view.logging_channel_id = selected["logging"]
        view.moderation_channel_id = selected["moderation"]
        await send_embed(
            interaction,
            "Channel settings staged. Continue with **Rules** and **Permissions**, then review and save.",
            view=self.wizard,
            ephemeral=True,
        )


class PermissionConfigurationModal(discord.ui.Modal, title="AdStack Server Roles"):
    administrator_roles = discord.ui.TextInput(
        label="Administrator role IDs (comma separated)",
        required=False,
        max_length=500,
    )
    moderator_roles = discord.ui.TextInput(
        label="Moderator role IDs (comma separated)",
        required=False,
        max_length=500,
    )

    def __init__(self, wizard):
        super().__init__()
        self.wizard = wizard
        view = wizard.setup_view
        if view.administrator_role_ids is not None:
            self.administrator_roles.default = ", ".join(
                str(role_id) for role_id in view.administrator_role_ids
            )
        if view.moderator_role_ids is not None:
            self.moderator_roles.default = ", ".join(
                str(role_id) for role_id in view.moderator_role_ids
            )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.wizard.owner_id:
            await send_embed(interaction, "Only this server's owner can use this setup panel.", ephemeral=True)
            return
        guild = self.wizard.bot.get_guild(self.wizard.guild_id)
        if guild is None:
            await send_embed(interaction, "I can no longer access that server.", ephemeral=True)
            return

        parsed_roles = {}
        for label, raw_roles in (
            ("Administrator", str(self.administrator_roles)),
            ("Moderator", str(self.moderator_roles)),
        ):
            role_ids = []
            for value in raw_roles.split(","):
                value = value.strip()
                if not value:
                    continue
                if not value.isdigit() or guild.get_role(int(value)) is None:
                    await send_embed(
                        interaction,
                        f"`{value}` is not a valid role ID in {guild.name}.",
                        ephemeral=True,
                    )
                    return
                role_ids.append(int(value))
            role_ids = list(dict.fromkeys(role_ids))
            parsed_roles[label.lower()] = role_ids

        view = self.wizard.setup_view
        view.administrator_role_ids = parsed_roles["administrator"]
        view.moderator_role_ids = parsed_roles["moderator"]
        await send_embed(
            interaction,
            "Role settings staged. Review all settings before saving.",
            view=self.wizard,
            ephemeral=True,
        )


class SetupDMView(discord.ui.View):
    def __init__(self, bot, guild: discord.Guild, setup_view: SetupView):
        super().__init__(timeout=900)
        self.bot = bot
        self.guild_id = guild.id
        self.owner_id = guild.owner_id
        self.setup_view = setup_view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await send_embed(
            interaction,
            "Only this server's owner can use its setup panel.",
            ephemeral=True,
        )
        return False

    @discord.ui.button(label="1 · Channels", style=discord.ButtonStyle.primary)
    async def channels(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ChannelConfigurationModal(self))

    @discord.ui.button(label="2 · Rules", style=discord.ButtonStyle.primary)
    async def rules(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(
            ConfigurationModal(self.setup_view, wizard=self)
        )

    @discord.ui.button(label="3 · Permissions", style=discord.ButtonStyle.primary)
    async def permissions(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(PermissionConfigurationModal(self))

    @discord.ui.button(label="Review & save", style=discord.ButtonStyle.success)
    async def review(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await send_embed(
            interaction,
            self.setup_view.summary(),
            view=SaveConfigurationView(self.setup_view, owner_id=self.owner_id),
            ephemeral=True,
        )

    @discord.ui.button(label="Reset to defaults", style=discord.ButtonStyle.secondary)
    async def reset_defaults(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        view = self.setup_view
        view.advertising_channel_id = None
        view.logging_channel_id = None
        view.moderation_channel_id = None
        view.administrator_role_ids = []
        view.moderator_role_ids = []
        view.blocked_words = []
        view.blocked_domains = []
        view.cooldown_seconds = 30
        view.required_invite_code = None
        view.toggles = {
            "require_invite": True,
            "require_valid_invite": True,
            "require_specific_invite": False,
            "block_inappropriate": True,
            "block_external_links": False,
            "duplicate_detection": True,
            "spam_protection": True,
        }
        await send_embed(
            interaction,
            "Defaults staged. Review and save to apply them; the current settings remain unchanged until then.\n\n"
            + view.summary(),
            view=SaveConfigurationView(view, owner_id=self.owner_id),
            ephemeral=True,
        )


class SaveConfigurationView(discord.ui.View):
    def __init__(self, setup_view: SetupView, owner_id: int | None = None):
        super().__init__(timeout=300)
        self.setup_view = setup_view
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.owner_id is None or interaction.user.id == self.owner_id:
            return True
        await send_embed(
            interaction,
            "Only this server's owner can use its setup panel.",
            ephemeral=True,
        )
        return False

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
            if view.administrator_role_ids is not None:
                roles = await session.execute(
                    select(AdminRole).where(
                        AdminRole.guild_id == view.guild_id,
                        AdminRole.role_type == "administrator",
                    )
                )
                for role in roles.scalars():
                    await session.delete(role)
                session.add_all(
                    AdminRole(
                        guild_id=view.guild_id,
                        role_id=role_id,
                        role_type="administrator",
                    )
                    for role_id in view.administrator_role_ids
                )
            if view.moderator_role_ids is not None:
                roles = await session.execute(
                    select(AdminRole).where(
                        AdminRole.guild_id == view.guild_id,
                        AdminRole.role_type == "moderator",
                    )
                )
                for role in roles.scalars():
                    await session.delete(role)
                session.add_all(
                    AdminRole(
                        guild_id=view.guild_id,
                        role_id=role_id,
                        role_type="moderator",
                    )
                    for role_id in view.moderator_role_ids
                )
            await session.commit()
        listener = view.bot.get_cog("AdvertisingListener")
        if listener is not None:
            listener.invalidate_advertising_channel_cache(view.guild_id)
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


class SetupPanelService:
    def __init__(self, bot):
        self.bot = bot

    async def send_setup_panel(self, guild: discord.Guild) -> bool:
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == guild.id
                )
            )
            result = await session.execute(
                select(AdminRole).where(AdminRole.guild_id == guild.id)
            )
            roles = result.scalars().all()
        setup_view = SetupView(self.bot, guild.id, config)
        setup_view.administrator_role_ids = [
            role.role_id for role in roles if role.role_type == "administrator"
        ]
        setup_view.moderator_role_ids = [
            role.role_id for role in roles if role.role_type == "moderator"
        ]
        wizard = SetupDMView(self.bot, guild, setup_view)
        bot_member = guild.me
        if bot_member is None:
            permission_status = "I couldn't inspect my server permissions; use `/perms` in the server."
        else:
            required_permissions = (
                "view_channel",
                "send_messages",
                "embed_links",
                "manage_messages",
                "create_instant_invite",
            )
            missing = [
                name
                for name in required_permissions
                if not getattr(bot_member.guild_permissions, name, False)
            ]
            permission_status = (
                "Bot permissions: all required permissions are present."
                if not missing
                else "Bot permissions missing: "
                + ", ".join(missing)
                + ". An administrator can update these in Server Settings → Roles."
            )
        owner = guild.owner
        if owner is None:
            try:
                owner = await self.bot.fetch_user(guild.owner_id)
            except discord.HTTPException:
                structlog.get_logger().exception(
                    "server_setup_owner_lookup_failed",
                    guild_id=guild.id,
                    owner_id=guild.owner_id,
                )
                return False
        try:
            await owner.send(
                f"Welcome to AdStack in **{guild.name}**. Use these setup pages to choose channels, "
                "advertising rules, and server roles. Channel and role IDs can be copied from Discord "
                "with Developer Mode enabled. Changes are staged until you press **Review & save**.\n\n"
                f"{permission_status}",
                view=wizard,
            )
            return True
        except discord.Forbidden:
            structlog.get_logger().warning(
                "server_setup_dm_blocked",
                guild_id=guild.id,
                owner_id=guild.owner_id,
            )
            return False
        except discord.HTTPException:
            structlog.get_logger().exception(
                "server_setup_dm_failed",
                guild_id=guild.id,
                owner_id=guild.owner_id,
            )
            return False
