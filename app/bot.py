import asyncio
import logging
import traceback
from datetime import datetime, timezone

import discord
import structlog
from discord.ext import commands, tasks
from sqlalchemy import select

from app.cogs.advertising_listener import SUPPORT_SERVER_URL
from app.config import Settings
from app.db import Database
from app.models import BotEvent, Membership, Server
from app.services.admin_logs import AdminLogHandler, send_admin_log
from app.services.embeds import branded_embed, send_embed
from app.services.permissions import Permissions


BOT_INVITE_URL = (
    "https://discord.com/oauth2/authorize"
    "?client_id=1579432722072600759"
    "&scope=bot%20applications.commands"
    "&permissions=27649"
)


class AdStackBot(commands.AutoShardedBot):
    def __init__(self, settings: Settings):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
        )
        self.settings = settings
        self.database = Database(settings.database_url)
        self.permissions = Permissions(
            settings.owner_id,
            getattr(settings, "admin_guild_id", None),
            getattr(settings, "admin_moderator_role_ids", ()),
        )
        self.maintenance = False
        self.activity_text = "Ads.."
        self._activity_restored = False
        self.started_at = datetime.now(timezone.utc)
        self.database_healthy = False
        self._closed = False
        self._extension_tasks: set[asyncio.Task] = set()
        self._admin_log_queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._admin_log_handler: AdminLogHandler | None = None
        self._admin_log_task: asyncio.Task | None = None
        self.commands_synced = False
        self._guild_command_overrides_cleared = False

    async def setup_hook(self) -> None:
        self._admin_log_handler = AdminLogHandler(self)
        logging.getLogger().addHandler(self._admin_log_handler)
        self._admin_log_task = asyncio.create_task(self._run_admin_log_queue())
        self._extension_tasks.add(self._admin_log_task)
        self._admin_log_task.add_done_callback(self._extension_tasks.discard)
        await self._initialize_database_with_retry()
        for extension in (
            "app.cogs.advertising_listener",
            "app.cogs.network",
        ):
            try:
                await self.load_extension(extension)
                structlog.get_logger().info("extension_loaded", extension=extension)
            except Exception as exc:
                structlog.get_logger().exception(
                    "extension_load_failed",
                    extension=extension,
                    error=str(exc),
                )
        self._clear_registered_application_commands()
        for extension in (
            "app.commands.botinfo",
            "app.commands.ping",
            "app.commands.profile",
            "app.commands.search",
            "app.commands.find",
            "app.commands.perms",
            "app.commands.setchannel",
            "app.commands.setting",
            "app.commands.schedule",
            "app.commands.status",
            "app.commands.servers",
            "app.commands.screen",
            "app.commands.modify",
            "app.commands.cinvite",
            "app.commands.update",
        ):
            try:
                await self.load_extension(extension)
            except Exception:
                structlog.get_logger().exception(
                    "command_module_load_failed",
                    extension=extension,
                )
                raise
        self._scope_admin_commands()
        await self.sync_application_commands()
        self.command_sync_retry.start()
        self.membership_expiry.start()
        self.database_health.start()
        self.guild_health.start()

    def _clear_registered_application_commands(self) -> None:
        self.tree.clear_commands(guild=None)
        if self.settings.admin_guild_id:
            self.tree.clear_commands(
                guild=discord.Object(id=self.settings.admin_guild_id)
            )

    async def _initialize_database_with_retry(self) -> None:
        for attempt in range(1, 4):
            try:
                await self.database.initialize()
                self.database_healthy = True
                structlog.get_logger().info(
                    "database_ready",
                    attempt=attempt,
                )
                return
            except Exception as exc:
                self.database_healthy = False
                structlog.get_logger().exception(
                    "database_connection_failed",
                    attempt=attempt,
                    retry_in_seconds=attempt,
                    error=str(exc),
                )
                await asyncio.sleep(attempt)
        structlog.get_logger().error(
            "database_initialization_exhausted",
            message="Running with degraded database availability; automatic retry task enabled",
        )

    async def on_ready(self) -> None:
        structlog.get_logger().info("bot_ready", user=str(self.user), guilds=len(self.guilds))
        if not self._guild_command_overrides_cleared:
            await self.sync_application_commands()
        if not self._activity_restored:
            try:
                async with self.database.sessions() as session:
                    result = await session.execute(
                        select(BotEvent)
                        .where(BotEvent.event_type == "bot_status")
                        .order_by(BotEvent.created_at.desc(), BotEvent.id.desc())
                        .limit(1)
                    )
                    last_status = result.scalar_one_or_none()
                if last_status:
                    self.activity_text = str(
                        last_status.payload.get("activity_text", "Ads..")
                    )[:100]
            except Exception:
                structlog.get_logger().exception("bot_status_restore_failed")
            self._activity_restored = True
        await self.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name=self.activity_text,
            )
        )
        try:
            await self._ensure_guild_records()
        except Exception as exc:
            structlog.get_logger().exception(
                "guild_record_sync_failed",
                error=str(exc),
            )

    async def sync_application_commands(self) -> None:
        try:
            commands_synced = await self.tree.sync()
            scoped_count = 0
            if self.settings.admin_guild_id:
                scoped = await self.tree.sync(
                    guild=discord.Object(id=self.settings.admin_guild_id)
                )
                scoped_count = len(scoped)
            overrides_cleared = False
            if self.guilds:
                admin_guild_id = self.settings.admin_guild_id
                for guild in self.guilds:
                    if guild.id == admin_guild_id:
                        continue
                    await self.tree.sync(guild=discord.Object(id=guild.id))
                overrides_cleared = True
            self.commands_synced = True
            self._guild_command_overrides_cleared = overrides_cleared
            structlog.get_logger().info(
                "application_commands_synced",
                count=len(commands_synced),
                admin_guild_count=scoped_count,
                guild_overrides_cleared=overrides_cleared,
            )
        except discord.HTTPException as exc:
            self.commands_synced = False
            structlog.get_logger().exception(
                "application_command_sync_failed",
                status=exc.status,
                error=str(exc),
            )

    def _scope_admin_commands(self) -> None:
        guild_id = self.settings.admin_guild_id
        admin_only_commands = {
            "update",
            "status",
            "servers",
            "screen",
            "modify",
            "cinvite",
        }
        for command in tuple(self.tree.get_commands()):
            if command.name not in admin_only_commands:
                continue
            if not guild_id:
                self.tree.remove_command(command.name)
                structlog.get_logger().warning(
                    "admin_guild_command_unavailable",
                    command=command.name,
                    message="Set ADSTACK_ADMIN_GUILD_ID to register this command",
                )
                continue
            self.tree.remove_command(command.name)
            self.tree.add_command(command, guild=discord.Object(id=guild_id))

    def queue_admin_log(
        self, category: str, level: str, logger_name: str, message: str
    ) -> None:
        try:
            self._admin_log_queue.put_nowait(
                (category, level, logger_name, message)
            )
        except asyncio.QueueFull:
            try:
                self._admin_log_queue.get_nowait()
                self._admin_log_queue.task_done()
                self._admin_log_queue.put_nowait(
                    (category, level, logger_name, message)
                )
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                return

    async def _run_admin_log_queue(self) -> None:
        aggregates: dict[
            tuple[str, str, str, str],
            dict[str, object],
        ] = {}
        edit_interval = 5.0
        retention_seconds = 24 * 60 * 60
        while True:
            try:
                try:
                    item = await asyncio.wait_for(
                        self._admin_log_queue.get(),
                        timeout=edit_interval,
                    )
                except asyncio.TimeoutError:
                    item = None
                now = asyncio.get_running_loop().time()
                if item is not None:
                    category, level, logger_name, message = item
                    key = (category, level, logger_name, message)
                    entry = aggregates.get(key)
                    if entry is None or now - float(entry["last_seen"]) > retention_seconds:
                        if len(aggregates) >= 5000:
                            oldest = min(
                                aggregates,
                                key=lambda aggregate_key: float(
                                    aggregates[aggregate_key]["last_seen"]
                                ),
                            )
                            del aggregates[oldest]
                        sent = await send_admin_log(
                            self,
                            category,
                            f"{level}: {logger_name}"[:256],
                            message[:4000],
                        )
                        if sent is not None:
                            aggregates[key] = {
                                "message": sent,
                                "count": 1,
                                "last_edit": now,
                                "last_seen": now,
                                "category": category,
                                "level": level,
                                "logger_name": logger_name,
                                "body": message,
                            }
                    else:
                        entry["count"] = int(entry["count"]) + 1
                        entry["last_seen"] = now

                for key, entry in tuple(aggregates.items()):
                    if now - float(entry["last_seen"]) > retention_seconds:
                        del aggregates[key]
                        continue
                    if int(entry["count"]) < 2:
                        continue
                    if now - float(entry["last_edit"]) < edit_interval:
                        continue
                    updated = await send_admin_log(
                        self,
                        str(entry["category"]),
                        f"{entry['level']}: {entry['logger_name']}"[:256],
                        str(entry["body"])[:4000],
                        repeat_count=int(entry["count"]),
                        existing_message=entry["message"],
                    )
                    if updated is None:
                        del aggregates[key]
                    else:
                        entry["last_edit"] = now
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("adstack.admin_logs").exception(
                    "Admin log worker failed"
                )
            finally:
                if "item" in locals() and item is not None:
                    self._admin_log_queue.task_done()
                if "item" in locals():
                    del item

    @tasks.loop(minutes=5)
    async def command_sync_retry(self) -> None:
        if not self.commands_synced:
            await self.sync_application_commands()

    async def on_error(self, event_method: str, *args, **kwargs) -> None:
        structlog.get_logger().exception(
            "discord_event_error",
            event=event_method,
            traceback=traceback.format_exc(),
        )

    async def on_resumed(self) -> None:
        structlog.get_logger().info("gateway_resumed")

    async def on_disconnect(self) -> None:
        structlog.get_logger().warning("gateway_disconnected")

    async def on_member_join(self, member: discord.Member) -> None:
        guild = member.guild
        if guild.id == self.settings.admin_guild_id:
            return

        embed = branded_embed(
            "This server uses AdStack to monitor its ads channel and help keep "
            "advertising safe.",
            title=f"Welcome to {guild.name}!",
        )
        embed.set_footer(
            text=f"This message was sent from {guild.name}",
            icon_url=guild.icon.url if guild.icon else None,
        )

        view = discord.ui.View(timeout=None)
        view.add_item(
            discord.ui.Button(
                label="Support Server",
                style=discord.ButtonStyle.link,
                url=SUPPORT_SERVER_URL,
            )
        )
        view.add_item(
            discord.ui.Button(
                label="Invite AdStack",
                style=discord.ButtonStyle.link,
                url=BOT_INVITE_URL,
            )
        )
        try:
            await member.send(embed=embed, view=view)
        except discord.Forbidden as exc:
            structlog.get_logger().warning(
                "member_welcome_dm_forbidden",
                guild_id=guild.id,
                member_id=member.id,
                error=str(exc),
            )
        except discord.HTTPException as exc:
            structlog.get_logger().exception(
                "member_welcome_dm_failed",
                guild_id=guild.id,
                member_id=member.id,
                error=str(exc),
            )

    async def on_guild_join(self, guild: discord.Guild) -> None:
        try:
            async with self.database.sessions() as session:
                server = await session.scalar(
                    select(Server).where(Server.guild_id == guild.id)
                )
                if server is None:
                    session.add(Server(guild_id=guild.id, name=guild.name))
                else:
                    server.name = guild.name
                await session.commit()
        except Exception as exc:
            structlog.get_logger().exception(
                "guild_join_record_failed",
                guild_id=guild.id,
                guild_name=guild.name,
                error=str(exc),
            )
        from app.services.server_setup import SetupPanelService

        await SetupPanelService(self).send_setup_panel(guild)

    async def _ensure_guild_records(self) -> None:
        if not self.guilds:
            return
        guilds = {guild.id: guild for guild in self.guilds}
        async with self.database.sessions() as session:
            result = await session.execute(
                select(Server).where(Server.guild_id.in_(list(guilds)))
            )
            existing = {server.guild_id: server for server in result.scalars()}
            for guild_id, guild in guilds.items():
                server = existing.get(guild_id)
                if server is None:
                    session.add(Server(guild_id=guild_id, name=guild.name))
                elif server.name != guild.name:
                    server.name = guild.name
            await session.commit()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task_name in (
            "membership_expiry",
            "database_health",
            "guild_health",
            "command_sync_retry",
        ):
            task = getattr(self, task_name, None)
            if task:
                task.cancel()
        if self._admin_log_handler:
            logging.getLogger().removeHandler(self._admin_log_handler)
            self._admin_log_handler = None
        try:
            await asyncio.wait_for(self._admin_log_queue.join(), timeout=5)
        except asyncio.TimeoutError:
            logging.getLogger("adstack.admin_logs").error(
                "Timed out draining admin log queue during shutdown"
            )
        if self._admin_log_task and not self._admin_log_task.done():
            self._admin_log_task.cancel()
        await asyncio.gather(
            *(task for task in self._extension_tasks if not task.done()),
            return_exceptions=True,
        )
        try:
            await self.database.close()
        except Exception as exc:
            structlog.get_logger().exception(
                "database_close_failed",
                error=str(exc),
            )
        await super().close()

    @tasks.loop(hours=1)
    async def membership_expiry(self) -> None:
        try:
            now = datetime.now(timezone.utc)
            async with self.database.sessions() as session:
                result = await session.execute(
                    select(Membership).where(
                        Membership.plan == "plus",
                        Membership.expires_at.is_not(None),
                        Membership.expires_at <= now,
                    )
                )
                expired = list(result.scalars())
                for membership in expired:
                    membership.plan = "expired"
                await session.commit()
            if expired:
                structlog.get_logger().info(
                    "memberships_expired",
                    count=len(expired),
                )
                for membership in expired:
                    await send_admin_log(
                        self,
                        "adpass",
                        "AdPlus expired",
                        f"User ID: {membership.user_id}\nMembership ID: {membership.id}",
                    )
        except Exception as exc:
            structlog.get_logger().exception(
                "membership_expiry_task_failed",
                error=str(exc),
            )

    @tasks.loop(seconds=30)
    async def database_health(self) -> None:
        try:
            if not self.database_healthy:
                await self.database.initialize()
            else:
                async with self.database.sessions() as session:
                    await session.execute(select(Membership.id).limit(1))
            if not self.database_healthy:
                structlog.get_logger().info("database_recovered")
            self.database_healthy = True
        except Exception as exc:
            was_healthy = self.database_healthy
            self.database_healthy = False
            if was_healthy:
                structlog.get_logger().warning(
                    "database_health_check_failed",
                    error=str(exc),
                )

    @tasks.loop(hours=24)
    async def guild_health(self) -> None:
        try:
            await self._ensure_guild_records()
        except Exception as exc:
            structlog.get_logger().exception(
                "guild_health_sync_failed",
                error=str(exc),
            )


def register_command_error_handler(bot: AdStackBot) -> None:
    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: discord.app_commands.AppCommandError
    ) -> None:
        command_name = interaction.command.name if interaction.command else "unknown"
        structlog.get_logger().error(
            "command_error",
            command=command_name,
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            error=str(error),
            error_type=type(error).__name__,
            traceback=traceback.format_exc(),
        )
        message = "The command could not be completed."
        if isinstance(error, discord.app_commands.CheckFailure):
            message = "You do not have permission to use this command."
        try:
            await send_embed(interaction, message, ephemeral=True)
        except Exception as response_error:
            structlog.get_logger().exception(
                "command_error_response_failed",
                command=command_name,
                error=str(response_error),
            )


async def main() -> None:
    settings = Settings.from_env()
    logging.basicConfig(level=settings.log_level)
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    while True:
        bot = AdStackBot(settings)
        register_command_error_handler(bot)
        try:
            await bot.start(settings.discord_token, reconnect=True)
        except discord.LoginFailure:
            structlog.get_logger().critical(
                "discord_login_failed",
                message="Invalid bot token or revoked application credentials",
            )
            await bot.close()
            return
        except asyncio.CancelledError:
            await bot.close()
            raise
        except Exception as exc:
            structlog.get_logger().exception(
                "bot_connection_failed",
                error=str(exc),
            )
            await bot.close()
            await asyncio.sleep(5)
        else:
            return


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
