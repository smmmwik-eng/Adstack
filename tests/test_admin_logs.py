import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import Mock

from app.bot import AdStackBot
from app.services.admin_logs import AdminLogHandler


def test_admin_log_handler_ignores_discord_transport_and_own_logs():
    bot = SimpleNamespace(
        settings=SimpleNamespace(
            discord_token="discord-secret",
            database_url="database-secret",
            redis_url="redis-secret",
        ),
        loop=SimpleNamespace(call_soon_threadsafe=Mock()),
        queue_admin_log=Mock(),
    )
    handler = AdminLogHandler(bot)

    for name in ("discord.http", "discord.gateway", "adstack.admin_logs"):
        handler.emit(logging.LogRecord(name, logging.WARNING, __file__, 1, "429", (), None))

    bot.loop.call_soon_threadsafe.assert_not_called()


def test_admin_log_handler_redacts_secrets_and_queues_application_logs():
    bot = SimpleNamespace(
        settings=SimpleNamespace(
            discord_token="discord-secret",
            database_url="database-secret",
            redis_url="redis-secret",
        ),
        loop=SimpleNamespace(call_soon_threadsafe=Mock()),
        queue_admin_log=Mock(),
    )
    handler = AdminLogHandler(bot)
    record = logging.LogRecord(
        "app.test",
        logging.ERROR,
        __file__,
        1,
        "failed with discord-secret database-secret redis-secret",
        (),
        None,
    )

    handler.emit(record)

    bot.loop.call_soon_threadsafe.assert_called_once()
    args = bot.loop.call_soon_threadsafe.call_args.args
    assert args[0] == bot.queue_admin_log
    assert "[REDACTED]" in args[4]


def test_admin_log_queue_overflow_keeps_newest_record():
    bot = object.__new__(AdStackBot)
    bot._admin_log_queue = asyncio.Queue(maxsize=1)
    bot._admin_log_queue.put_nowait(("warnings", "WARNING", "old", "old record"))

    bot.queue_admin_log("external", "ERROR", "new", "new record")

    assert bot._admin_log_queue.get_nowait() == (
        "external",
        "ERROR",
        "new",
        "new record",
    )
