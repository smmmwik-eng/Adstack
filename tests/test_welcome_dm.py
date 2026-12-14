from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.ext import commands

from app.bot import BOT_INVITE_URL, SUPPORT_SERVER_URL, AdStackBot


def test_bot_enables_member_intent(monkeypatch):
    received = {}
    monkeypatch.setattr(
        commands.AutoShardedBot,
        "__init__",
        lambda self, **kwargs: received.update(kwargs),
    )
    monkeypatch.setattr("app.bot.Database", lambda database_url: object())

    AdStackBot(
        SimpleNamespace(
            database_url="postgresql://unused",
            owner_id=7,
            admin_guild_id=99,
            admin_moderator_role_ids=(),
        )
    )

    assert received["intents"].members is True
    assert received["intents"].message_content is True


@pytest.mark.asyncio
async def test_member_join_sends_welcome_embed_with_server_footer_and_links():
    guild = SimpleNamespace(
        id=1,
        name="Example Server",
        icon=SimpleNamespace(url="https://cdn.example.com/server-icon.png"),
    )
    member = SimpleNamespace(guild=guild, id=42, send=AsyncMock())
    bot = SimpleNamespace(settings=SimpleNamespace(admin_guild_id=99))

    await AdStackBot.on_member_join(bot, member)

    member.send.assert_awaited_once()
    sent = member.send.await_args.kwargs
    embed = sent["embed"]
    assert embed.title == "Welcome to Example Server!"
    assert "monitor its ads channel" in embed.description
    assert embed.footer.text == "This message was sent from Example Server"
    assert embed.footer.icon_url == guild.icon.url
    buttons = sent["view"].children
    assert [button.label for button in buttons] == ["Support Server", "Invite AdStack"]
    assert [button.url for button in buttons] == [SUPPORT_SERVER_URL, BOT_INVITE_URL]


@pytest.mark.asyncio
async def test_member_join_does_not_dm_members_of_admin_server():
    guild = SimpleNamespace(id=99, name="AdStack Admin", icon=None)
    member = SimpleNamespace(guild=guild, id=42, send=AsyncMock())
    bot = SimpleNamespace(settings=SimpleNamespace(admin_guild_id=99))

    await AdStackBot.on_member_join(bot, member)

    member.send.assert_not_awaited()
