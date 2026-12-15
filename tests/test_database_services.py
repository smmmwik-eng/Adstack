from datetime import datetime, timedelta, timezone
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
import discord
from discord.ext import commands
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    Advertisement,
    AdDelivery,
    AdReport,
    Base,
    InvitationIndex,
    Membership,
    MessageBlacklist,
    RateLimit,
    Restriction,
    ScheduledAdvertisement,
    ServerConfiguration,
    User,
)
from app.services.membership import (
    active_membership,
    ensure_user,
    remove_plus,
    set_global_blacklist_status,
    set_plus,
)
from app.services.permissions import Permissions
from app.services.rate_limit import cooldown_remaining, recent_submission_count
from app.services.advertising import submit_advertisement
from app.services.moderation import content_hash
from app.services.discovery import validate_indexed_invite
from app.services.reporting import delete_reported_copies
from app.services.scheduling import set_schedule_enabled
from app.cogs.network import Network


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
async def test_global_blacklist_status_updates_flag_and_active_restrictions(
    session_factory,
):
    async with session_factory() as session:
        user = await ensure_user(session, 10006, "blacklisted")
        user.globally_blacklisted = True
        restriction = Restriction(
            user_id=10006,
            restriction_type="global_user",
            reason="Moderation action",
            active=True,
        )
        session.add(restriction)
        await session.commit()

        was_blacklisted, changed = await set_global_blacklist_status(
            session,
            10006,
            "blacklisted",
            False,
            "Admin action",
        )
        assert was_blacklisted and changed
        assert user.globally_blacklisted is False
        assert restriction.active is False
        await session.commit()

        was_blacklisted, changed = await set_global_blacklist_status(
            session,
            10006,
            "blacklisted",
            False,
            "Admin action",
        )
        assert not was_blacklisted and not changed

        was_blacklisted, changed = await set_global_blacklist_status(
            session,
            10006,
            "blacklisted",
            True,
            "Admin action",
        )
        assert not was_blacklisted and changed
        assert user.globally_blacklisted is True
        assert await session.scalar(
            select(func.count()).select_from(Restriction).where(
                Restriction.user_id == 10006,
                Restriction.restriction_type == "global_user",
                Restriction.active.is_(True),
            )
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
            roles=[SimpleNamespace(name="Adflux Owner")],
        )
    )
    actual_owner = SimpleNamespace(user=SimpleNamespace(id=1234))
    assert permissions.is_owner(actual_owner)
    assert not permissions.is_owner(forged_admin)


@pytest.mark.asyncio
async def test_release_command_modules_register_without_removed_commands():
    bot = commands.Bot(
        command_prefix=commands.when_mentioned,
        intents=discord.Intents.none(),
        help_command=None,
    )
    bot.settings = SimpleNamespace(
        owner_id=1234,
        admin_guild_id=60001,
        admin_moderator_role_ids=(60002,),
    )
    bot.database = SimpleNamespace()
    bot.permissions = Permissions(
        owner_id=1234,
        admin_guild_id=60001,
        admin_moderator_role_ids=(60002,),
    )
    extensions = (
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
    )
    try:
        from app.services.server_setup import (
            CONFIG_TOGGLES,
            ConfigurationModal,
            RuleDetailsModal,
            RulesConfigurationView,
            SetupView,
        )

        setup_view = SetupView(bot, 12345, None)
        toggle_view = RulesConfigurationView(setup_view)
        modal = RuleDetailsModal(setup_view, set(CONFIG_TOGGLES))
        assert len(toggle_view.children) == 1
        assert modal.title == "Configure enabled rules"
        configuration_modal = ConfigurationModal()
        assert configuration_modal.title == "Adflux Server Configuration"
        for extension in extensions:
            await bot.load_extension(extension)
        registered = [command.name for command in bot.tree.get_commands()]
        modify = bot.tree.get_command("modify")
        assert len(registered) == len(set(registered))
        assert {
            choice.value
            for choice in modify._params["status"].choices
        } == {"active", "inactive", "blacklist", "unblacklist"}
        assert set(registered) == {
            "ping",
            "setting",
            "botinfo",
            "profile",
            "search",
            "find",
            "perms",
            "setchannel",
            "schedule",
            "update",
            "status",
            "servers",
            "screen",
            "modify",
            "cinvite",
        }
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_only_adstack_admin_commands_are_scoped_to_the_configured_guild():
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
            await bot.load_extension(extension)
        bot._scope_admin_commands()
        global_names = {command.name for command in bot.tree.get_commands()}
        admin_names = {
            command.name
            for command in bot.tree.get_commands(guild=discord.Object(id=60001))
        }
        assert {
            "botinfo",
            "ping",
            "profile",
            "search",
            "find",
            "perms",
            "setchannel",
            "setting",
            "schedule",
        } == global_names
        assert not {"update", "status", "servers", "screen", "modify", "cinvite"} & global_names
        assert {"update", "status", "servers", "screen", "modify", "cinvite"} == admin_names
    finally:
        for name in tuple(bot.cogs):
            await bot.remove_cog(name)
        await bot.database.close()


@pytest.mark.asyncio
async def test_bot_clears_global_and_admin_guild_commands_with_explicit_scopes():
    from app.bot import AdStackBot

    bot = AdStackBot(
        SimpleNamespace(
            discord_token="test",
            owner_id=1234,
            database_url="postgresql+asyncpg://test:test@localhost/test",
            admin_guild_id=60001,
            admin_moderator_role_ids=(),
        )
    )
    try:
        with patch.object(bot.tree, "clear_commands") as clear_commands:
            bot._clear_registered_application_commands()

        assert clear_commands.call_count == 2
        assert clear_commands.call_args_list[0].kwargs == {"guild": None}
        assert clear_commands.call_args_list[1].kwargs["guild"].id == 60001
    finally:
        await bot.database.close()


@pytest.mark.asyncio
async def test_invite_discovery_rejects_an_invite_from_another_guild(session_factory):
    async with session_factory() as session:
        row = InvitationIndex(
            guild_id=80001,
            invite_code="wrong-guild",
            server_name="Expected server",
            valid=True,
        )
        session.add(row)
        await session.commit()

    class InviteBot:
        database = SimpleNamespace(sessions=session_factory)

        async def fetch_invite(self, invite_code):
            return SimpleNamespace(guild=SimpleNamespace(id=80002))

    assert await validate_indexed_invite(
        InviteBot(),
        "wrong-guild",
        expected_guild_id=80001,
    ) is False
    async with session_factory() as session:
        saved = await session.scalar(
            select(InvitationIndex).where(
                InvitationIndex.invite_code == "wrong-guild"
            )
        )
        assert saved.valid is False


@pytest.mark.asyncio
async def test_reported_copy_deletion_persists_partial_failure_status(session_factory):
    digest = content_hash("A reported ad")
    async with session_factory() as session:
        report = AdReport(
            reporter_id=70001,
            advertiser_id=70002,
            guild_id=80001,
            channel_id=81001,
            message_id=82001,
            message_url="https://discord.com/channels/80001/81001/82001",
            content="A reported ad",
            reason="Reported by server owner",
        )
        session.add(report)
        session.add_all(
            [
                Advertisement(
                    guild_id=80001,
                    advertiser_id=70002,
                    channel_id=81001,
                    message_id=82001,
                    content="A reported ad",
                    content_hash=digest,
                    status="approved",
                ),
                Advertisement(
                    guild_id=80002,
                    advertiser_id=70002,
                    channel_id=81002,
                    message_id=82002,
                    content="A reported ad",
                    content_hash=digest,
                    status="approved",
                ),
            ]
        )
        await session.commit()
        report_id = report.id

    class Message:
        async def delete(self):
            return None

    class Channel:
        def __init__(self, guild_id):
            self.guild = SimpleNamespace(id=guild_id)

        async def fetch_message(self, message_id):
            return Message()

    class ReportBot:
        database = SimpleNamespace(sessions=session_factory)

        def get_channel(self, channel_id):
            return None

        async def fetch_channel(self, channel_id):
            guild_id = 80001 if channel_id == 81001 else 89999
            return Channel(guild_id)

    deleted, errors = await delete_reported_copies(ReportBot(), report_id)
    assert deleted == 1
    assert errors == ["Guild 80002: ValueError"]
    async with session_factory() as session:
        saved_report = await session.get(AdReport, report_id)
        assert saved_report.status == "partial_delete"


def test_adstack_moderator_requires_admin_server_and_configured_role():
    permissions = Permissions(
        owner_id=1234,
        admin_guild_id=60001,
        admin_moderator_role_ids=(70001,),
    )
    authorized = SimpleNamespace(
        user=SimpleNamespace(
            id=7000,
            roles=[SimpleNamespace(id=70001)],
        ),
        guild_id=60001,
    )
    wrong_guild = SimpleNamespace(
        user=authorized.user,
        guild_id=60002,
    )
    wrong_role = SimpleNamespace(
        user=SimpleNamespace(id=7000, roles=[SimpleNamespace(id=70002)]),
        guild_id=60001,
    )
    assert permissions.is_adstack_moderator(authorized)
    assert not permissions.is_adstack_moderator(wrong_guild)
    assert not permissions.is_adstack_moderator(wrong_role)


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
    assert "blocked across the Adflux network" in result.message
    async with session_factory() as session:
        assert await session.scalar(
            select(func.count())
            .select_from(Advertisement)
            .where(Advertisement.guild_id == 70001)
        ) == 0


@pytest.mark.asyncio
async def test_valid_ads_are_auto_approved_without_manual_review(session_factory):
    guild_id = 70011
    async with session_factory() as session:
        session.add(
            ServerConfiguration(
                guild_id=guild_id,
                require_invite=False,
                require_valid_invite=False,
                moderator_review=True,
                block_inappropriate=True,
                spam_protection=False,
                duplicate_detection=False,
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
        guild_id=guild_id,
        advertiser_id=70012,
        username="approved advertiser",
        content="A valid server advertisement",
        member_role_ids=set(),
    )

    assert result.accepted
    assert result.status == "approved"
    assert result.advertisement_id is not None
    async with session_factory() as session:
        saved = await session.get(Advertisement, result.advertisement_id)
        assert saved.status == "approved"


@pytest.mark.asyncio
async def test_configured_blocked_words_reject_ads(session_factory):
    guild_id = 70021
    async with session_factory() as session:
        session.add(
            ServerConfiguration(
                guild_id=guild_id,
                require_invite=False,
                require_valid_invite=False,
                block_inappropriate=True,
                blocked_words=["blockedphrase"],
                spam_protection=False,
                duplicate_detection=False,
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
        guild_id=guild_id,
        advertiser_id=70022,
        username="blocked advertiser",
        content="This contains blockedphrase.",
        member_role_ids=set(),
    )

    assert not result.accepted
    assert result.status == "rejected"
    assert "blocked word" in result.message


@pytest.mark.asyncio
async def test_editing_an_ad_rechecks_rules_and_updates_its_existing_record(session_factory):
    guild_id = 70031
    channel_id = 70032
    message_id = 70033
    advertiser_id = 70034
    async with session_factory() as session:
        session.add(
            ServerConfiguration(
                guild_id=guild_id,
                require_invite=False,
                require_valid_invite=False,
                block_inappropriate=True,
                blocked_words=[],
                spam_protection=True,
                cooldown_seconds=3600,
                duplicate_detection=True,
            )
        )
        await session.commit()

    bot = SimpleNamespace(
        database=SimpleNamespace(sessions=session_factory),
        settings=SimpleNamespace(
            global_ad_limit=1,
            global_ad_window_seconds=3600,
        ),
    )
    initial = await submit_advertisement(
        bot,
        guild_id=guild_id,
        advertiser_id=advertiser_id,
        username="editor",
        content="Original advertisement",
        member_role_ids=set(),
        channel_id=channel_id,
        message_id=message_id,
    )
    edited = await submit_advertisement(
        bot,
        guild_id=guild_id,
        advertiser_id=advertiser_id,
        username="editor",
        content="Updated advertisement",
        member_role_ids=set(),
        channel_id=channel_id,
        message_id=message_id,
    )
    assert initial.accepted
    assert edited.accepted
    assert edited.advertisement_id == initial.advertisement_id

    async with session_factory() as session:
        config = await session.scalar(
            select(ServerConfiguration).where(
                ServerConfiguration.guild_id == guild_id
            )
        )
        config.blocked_words = ["banned"]
        await session.commit()

    rejected_edit = await submit_advertisement(
        bot,
        guild_id=guild_id,
        advertiser_id=advertiser_id,
        username="editor",
        content="This updated ad is banned",
        member_role_ids=set(),
        channel_id=channel_id,
        message_id=message_id,
    )
    assert not rejected_edit.accepted
    assert rejected_edit.advertisement_id == initial.advertisement_id
    async with session_factory() as session:
        rows = list((await session.scalars(
            select(Advertisement).where(
                Advertisement.guild_id == guild_id,
                Advertisement.channel_id == channel_id,
                Advertisement.message_id == message_id,
            )
        )).all())
        assert len(rows) == 1
        assert rows[0].status == "rejected"
        assert rows[0].content == "This updated ad is banned"


@pytest.mark.asyncio
async def test_schedule_pause_cancels_pending_deliveries_and_resume_restarts_interval(
    session_factory,
):
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        schedule = ScheduledAdvertisement(
            user_id=71001,
            content="Scheduled ad",
            content_hash=content_hash("Scheduled ad"),
            interval_hours=5,
            next_run_at=now - timedelta(minutes=5),
            enabled=True,
        )
        session.add(schedule)
        await session.flush()
        delivery = AdDelivery(
            scheduled_ad_id=schedule.id,
            advertiser_id=71001,
            content_hash=schedule.content_hash,
            guild_id=71002,
            channel_id=71003,
            run_at=schedule.next_run_at,
            status="pending",
        )
        session.add(delivery)
        await session.commit()
        schedule_id = schedule.id

        paused, changed = await set_schedule_enabled(
            session,
            user_id=71001,
            enabled=False,
            now=now,
        )
        assert changed
        assert paused is not None and not paused.enabled
        saved_delivery = await session.get(AdDelivery, delivery.id)
        assert saved_delivery.status == "cancelled"

        resumed_at = now + timedelta(minutes=30)
        resumed, changed = await set_schedule_enabled(
            session,
            user_id=71001,
            enabled=True,
            now=resumed_at,
        )
        assert changed
        assert resumed is not None and resumed.enabled
        assert resumed.next_run_at == resumed_at + timedelta(hours=5)
        assert resumed.id == schedule_id


@pytest.mark.asyncio
async def test_periodic_invite_check_only_verifies_stale_valid_invites(session_factory):
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        session.add_all(
            [
                InvitationIndex(
                    guild_id=72001,
                    invite_code="stale-valid",
                    server_name="Stale server",
                    valid=True,
                    last_verified_at=now - timedelta(days=2),
                ),
                InvitationIndex(
                    guild_id=72002,
                    invite_code="fresh-valid",
                    server_name="Fresh server",
                    valid=True,
                    last_verified_at=now,
                ),
                InvitationIndex(
                    guild_id=72003,
                    invite_code="stale-invalid",
                    server_name="Already invalid server",
                    valid=False,
                    last_verified_at=now - timedelta(days=2),
                ),
            ]
        )
        await session.commit()

    bot = SimpleNamespace(database=SimpleNamespace(sessions=session_factory))
    network = Network(bot)
    with patch(
        "app.cogs.network.validate_indexed_invite",
        new=AsyncMock(return_value=False),
    ) as validate:
        await network._verify_stale_invites()

    validate.assert_awaited_once_with(bot, "stale-valid", 72001)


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
                        f"Adflux Community {index:05d}"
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
                InvitationIndex.server_name.ilike("%Adflux Community%"),
            )
            .order_by(InvitationIndex.last_verified_at.desc())
            .limit(1)
        )
        index_lookup_ms = (time.perf_counter() - started) * 1000
        assert match is not None
        assert match.server_name == "Adflux Community 09999"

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


@pytest.mark.asyncio
async def test_network_blacklist_dm_includes_support_server_button():
    from app.cogs.advertising_listener import AdvertisingListener

    send = AsyncMock()
    message = SimpleNamespace(
        author=SimpleNamespace(send=send),
        guild=SimpleNamespace(id=1),
    )
    listener = AdvertisingListener(SimpleNamespace())

    await listener._send_advertisement_dm(
        message,
        "User is restricted from the Adflux network.",
    )

    send.assert_awaited_once()
    call = send.await_args
    button = call.kwargs["view"].children[0]
    assert call.kwargs["embed"].title == "You are blacklisted from Adflux"
    assert button.label == "Support Server"
    assert button.url == "https://discord.gg/tKtcnEpB79"
