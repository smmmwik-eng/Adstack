from types import SimpleNamespace

import pytest

from app.bot import AdStackBot


class CommandTreeStub:
    def __init__(self):
        self.synced_guild_ids = []

    async def sync(self, guild=None):
        guild_id = guild.id if guild else None
        self.synced_guild_ids.append(guild_id)
        return []


@pytest.mark.asyncio
async def test_sync_clears_old_guild_overrides_but_preserves_admin_guild_commands():
    bot = object.__new__(AdStackBot)
    bot._BotBase__tree = CommandTreeStub()
    bot._connection = SimpleNamespace(
        guilds=[
            SimpleNamespace(id=10),
            SimpleNamespace(id=42),
            SimpleNamespace(id=20),
        ],
    )
    bot.settings = SimpleNamespace(admin_guild_id=42)
    bot.commands_synced = False
    bot._guild_command_overrides_cleared = False

    await bot.sync_application_commands()

    assert bot.tree.synced_guild_ids == [None, 42, 10, 20]
    assert bot.commands_synced is True
    assert bot._guild_command_overrides_cleared is True
