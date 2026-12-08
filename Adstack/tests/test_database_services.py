from datetime import datetime, timedelta, timezone
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
import discord
from discord.ext import commands
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Advertisement,
    Base,
    InvitationIndex,
    Membership,
    MessageBlacklist,
    RateLimit,
    ServerConfiguration,
    User,
)
from app.services.membership import active_membership, ensure_user, remove_plus, set_plus
from app.services.permissions import Permissions
from app.services.rate_limit import cooldown_remaining, recent_submission_count
from app.services.advertising import submit_advertisement
from app.services.moderation import content_hash


@pytest_asyncio.fixture
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_membership_gifting_extension_and_removal(session_factory):
    async with session_factory() as session:
        granted = await set_plus(session, 10001, "member", 30, "gift")
        await session.commit()
        active = await active_membership(session, 10001)
        assert active is not None
        assert active.id == granted.id

        extended = await set_plus(
            session,
            10001,
            "member",
            10,
            "modify",
            extend_existing=True,
        )
        await session.commit()
        assert extended.expires_at == granted.expires_at + timedelta(days=10)
        assert (await active_membership(session, 10001)).id == extended.id

        await remove_plus(session, 10001, "revoked")
        await session.commit()
        assert await active_membership(session, 10001) is None


@pytest.mark.asyncio
async def test_indefinite_membership_remains_indefinite_when_extended(session_factory):
    async with session_factory() as session:
        await ensure_user(session, 10003, "lifetime")
        original = Membership(
            user_id=10003,
            plan="plus",
            starts_at=datetime.now(timezone.utc),
            expires_at=None,
            source="administrator",
        )
        session.add(original)
        await session.commit()
        extension = await set_plus(
            session,
            10003,
            "lifetime",
            30,
            "modify",
            extend_existing=True,
        )
        await session.commit()
        assert extension.expires_at is None
        assert await active_membership(session, 10003) is not None


@pytest.mark.asyncio
async def test_set_plus_without_duration_creates_indefinite_membership(session_factory):
    async with session_factory() as session:
        membership = await set_plus(
            session,
            10005,
            "lifetime",
            None,
            "modify",
        )
        await session.commit()

        assert membership.expires_at is None
        assert await active_membership(session, 10005) is not None


@pytest.mark.asyncio
async def test_ensure_user_is_idempotent_and_preserves_restrictions(session_factory):
    async with session_factory() as session:
        user = await ensure_user(session, 10004, "old-name")
        user.globally_blacklisted = True
        await session.commit()
        updated = await ensure_user(session, 10004, "new-name")
        await session.commit()
        assert updated.username == "new-name"
        assert updated.globally_blacklisted is True
        assert await session.scalar(
            select(func.count()).select_from(User).where(User.discord_id == 10004)
        ) == 1


@pytest.mark.asyncio
async def test_expired_membership_does_not_grant_plus(session_factory):
    async with session_factory() as session:
        await ensure_user(session, 10002, "expired")
        session.add(
            Membership(
                user_id=10002,
                plan="plus",
                starts_at=datetime.now(timezone.utc) - timedelta(days=10),
                expires_at=datetime.now(timezone.utc) - timedelta(days=1),
                source="test",
            )
        )
        await session.commit()
        assert await active_membership(session, 10002) is None


@pytest.mark.asyncio
async def test_guild_configuration_isolation(session_factory):
    async with session_factory() as session:
        session.add_all(
            [
                ServerConfiguration(guild_id=20001, cooldown_seconds=10),
                ServerConfiguration(guild_id=20002, cooldown_seconds=90),
            ]
        )
        await session.commit()
        first = await session.scalar(
            select(ServerConfiguration).where(
                ServerConfiguration.guild_id == 20001
            )
        )
        second = await session.scalar(
            select(ServerConfiguration).where(
                ServerConfiguration.guild_id == 20002
            )
        )
        assert first.cooldown_seconds == 10
        assert second.cooldown_seconds == 90


@pytest.mark.asyncio
async def test_rate_limit_count_uses_only_recent_guild_activity(session_factory):
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        session.add_all(
            [
                RateLimit(
                    guild_id=30001,
                    advertiser_id=9,
                    event_type="submission",
                    created_at=now - timedelta(minutes=5),
                ),
                RateLimit(
                    guild_id=30001,
                    advertiser_id=9,
                    event_type="submission",
                    created_at=now - timedelta(seconds=15),
                ),
                RateLimit(
                    guild_id=30001,
                    advertiser_id=9,
                    event_type="submission",
                    created_at=now - timedelta(hours=2),
                ),
                RateLimit(
                    guild_id=30002,
                    advertiser_id=9,
                    event_type="submission",
                    created_at=now - timedelta(minutes=5),
                ),
            ]
        )
        await session.commit()
        count = await recent_submission_count(
            session,
            guild_id=30001,
            window_seconds=3600,
            now=now,
        )
        remaining = await cooldown_remaining(
            session,
            guild_id=30001,
            cooldown_seconds=30,
            now=now,
        )
        assert count == 2
        assert remaining == 15


def test_owner_check_uses_exact_user_id_not_admin_flags():
    permissions = Permissions(owner_id=1234)
    forged_admin = SimpleNamespace(
        user=SimpleNamespace(
            id=9999,
            guild_permissions=SimpleNamespace(administrator=True),
            roles=[SimpleNamespace(name="AdStack Owner")],
        )
    )
    actual_owner = SimpleNamespace(user=SimpleNamespace(id=1234))
    assert permissions.is_owner(actual_owner)
    assert not permissions.is_owner(forged_admin)


@pytest.mark.asyncio
async def test_all_cogs_register_without_duplicate_slash_commands():
    bot = commands.Bot(
        command_prefix=commands.when_mentioned,
        intents=discord.Intents.none(),
        help_command=None,
    )
    bot.settings = SimpleNamespace(owner_id=1234)
    bot.database = SimpleNamespace()
    bot.permissions = Permissions(owner_id=1234)
    try:
        await bot.load_extension("app.cogs.public")
        await bot.load_extension("app.cogs.administration")
        await bot.load_extension("app.cogs.owner")
        registered = [command.name for command in bot.tree.get_commands()]
        assert len(registered) == len(set(registered))
        assert {
            "ping",
            "serverinfo",
            "globalstats",
            "gift",
            "badge",
            "blacklists",
            "update",
        } <= set(registered)
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_owner_commands_are_scoped_to_the_configured_admin_guild():
    from app.bot import AdStackBot

    bot = AdStackBot(
        SimpleNamespace(
            discord_token="test",
            owner_id=1234,
            database_url="postgresql+asyncpg://test:test@localhost/test",
            admin_guild_id=60001,
        )
    )
    try:
        await bot.load_extension("app.cogs.owner")
        bot._scope_owner_commands()
        global_names = {command.name for command in bot.tree.get_commands()}
        admin_names = {
            command.name
            for command in bot.tree.get_commands(guild=discord.Object(id=60001))
        }
        assert "badge" not in global_names
        assert {"badge", "blacklists", "update"} <= admin_names
    finally:
        await bot.remove_cog("Owner")
        await bot.database.close()


@pytest.mark.asyncio
async def test_indexed_advertisement_query_is_guild_scoped(session_factory):
    async with session_factory() as session:
        session.add_all(
            [
                Advertisement(
                    guild_id=40001,
                    advertiser_id=7,
                    content="a",
                    content_hash="same-hash",
                    status="pending",
                ),
                Advertisement(
                    guild_id=40002,
                    advertiser_id=7,
                    content="b",
                    content_hash="same-hash",
                    status="pending",
                ),
            ]
        )
        await session.commit()
        row = await session.scalar(
            select(Advertisement).where(
                Advertisement.guild_id == 40001,
                Advertisement.content_hash == "same-hash",
            )
        )
        assert row.content == "a"


@pytest.mark.asyncio
async def test_network_blacklisted_ad_is_rejected_before_it_is_recorded(session_factory):
    content = "Join our server https://discord.gg/example"
    async with session_factory() as session:
        session.add(
            MessageBlacklist(
                content_hash=content_hash(content),
                content=content,
                reason="reported",
                added_by=1,
                active=True,
            )
        )
        await session.commit()

    bot = SimpleNamespace(
        database=SimpleNamespace(sessions=session_factory),
        settings=SimpleNamespace(
            global_ad_limit=3,
            global_ad_window_seconds=3600,
        ),
    )
    result = await submit_advertisement(
        bot,
        guild_id=70001,
        advertiser_id=70002,
        username="blocked advertiser",
        content=content,
        member_role_ids=set(),
    )

    assert result.accepted is False
    assert "blocked across the AdStack network" in result.message
    async with session_factory() as session:
        assert await session.scalar(
            select(func.count())
            .select_from(Advertisement)
            .where(Advertisement.guild_id == 70001)
        ) == 0


@pytest.mark.asyncio
async def test_large_invite_index_and_rate_limit_dataset(session_factory):
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        await session.execute(
            InvitationIndex.__table__.insert(),
            [
                {
                    "guild_id": 50000 + index,
                    "invite_code": f"code{index:05d}",
                    "server_name": (
                        f"AdStack Community {index:05d}"
                        if index == 9999
                        else f"Community {index:05d}"
                    ),
                    "member_count": index,
                    "valid": True,
                    "last_verified_at": now - timedelta(seconds=index),
                    "created_at": now - timedelta(seconds=index),
                }
                for index in range(10_000)
            ],
        )
        await session.execute(
            RateLimit.__table__.insert(),
            [
                {
                    "guild_id": 77 if index % 4 else 78,
                    "advertiser_id": index % 100,
                    "event_type": "submission",
                    "created_at": now - timedelta(seconds=index % 3600),
                }
                for index in range(50_000)
            ],
        )
        await session.commit()

        started = time.perf_counter()
        match = await session.scalar(
            select(InvitationIndex)
            .where(
                InvitationIndex.valid.is_(True),
                InvitationIndex.server_name.ilike("%AdStack Community%"),
            )
            .order_by(InvitationIndex.last_verified_at.desc())
            .limit(1)
        )
        index_lookup_ms = (time.perf_counter() - started) * 1000
        assert match is not None
        assert match.server_name == "AdStack Community 09999"

        started = time.perf_counter()
        recent_count = await session.scalar(
            select(func.count())
            .select_from(RateLimit)
            .where(
                RateLimit.guild_id == 77,
                RateLimit.created_at >= now - timedelta(minutes=5),
            )
        )
        rate_count_ms = (time.perf_counter() - started) * 1000
        assert recent_count > 0
        print(
            f"10k invite lookup: {index_lookup_ms:.2f}ms; "
            f"50k-row rate count: {rate_count_ms:.2f}ms"
        )
