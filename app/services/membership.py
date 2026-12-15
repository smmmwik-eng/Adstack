from datetime import datetime, timedelta, timezone
from sqlalchemy import func, select
from app.models import Membership, Restriction, User


async def _lock_membership_updates(session, discord_id: int) -> None:
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(select(func.pg_advisory_xact_lock(discord_id)))


async def ensure_user(session, discord_id: int, username: str | None = None) -> User:
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        result = await session.execute(
            select(User).where(User.discord_id == discord_id)
        )
        user = result.scalar_one_or_none()
        if user is None:
            user = User(discord_id=discord_id, username=username)
            session.add(user)
            await session.flush()
        elif username and user.username != username:
            user.username = username
        return user

    statement = insert(User).values(discord_id=discord_id, username=username)
    statement = statement.on_conflict_do_update(
        index_elements=[User.discord_id],
        set_={"username": func.coalesce(statement.excluded.username, User.username)},
    ).returning(User).execution_options(populate_existing=True)
    return await session.scalar(statement)


async def active_membership(session, discord_id: int) -> Membership | None:
    now = datetime.now(timezone.utc)
    result = await session.execute(
        select(Membership)
        .where(Membership.user_id == discord_id)
        .order_by(Membership.created_at.desc(), Membership.id.desc())
        .limit(1)
    )
    membership = result.scalars().first()
    if membership and membership.plan == "plus":
        expires_at = membership.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at is None or expires_at > now:
            return membership
    return None


async def set_plus(
    session,
    discord_id: int,
    username: str | None,
    days: int | None,
    source: str,
    reason: str | None = None,
    extend_existing: bool = False,
) -> Membership:
    if days is not None and (days < 1 or days > 3650):
        raise ValueError("Membership duration must be between 1 and 3650 days")
    await _lock_membership_updates(session, discord_id)
    await ensure_user(session, discord_id, username)
    active = await active_membership(session, discord_id)
    now = datetime.now(timezone.utc)
    if extend_existing and active:
        starts = active.starts_at
        expires = (
            active.expires_at + timedelta(days=days)
            if active.expires_at is not None and days is not None
            else None
        )
    else:
        starts = now
        expires = now + timedelta(days=days) if days is not None else None
    membership = Membership(
        user_id=discord_id,
        plan="plus",
        starts_at=starts,
        expires_at=expires,
        source=source,
        reason=reason,
    )
    session.add(membership)
    await session.flush()
    return membership


async def remove_plus(session, discord_id: int, reason: str) -> Membership:
    await _lock_membership_updates(session, discord_id)
    await ensure_user(session, discord_id)
    now = datetime.now(timezone.utc)
    membership = Membership(
        user_id=discord_id,
        plan="free",
        starts_at=now,
        expires_at=now,
        source="administrator",
        reason=reason,
    )
    session.add(membership)
    await session.flush()
    return membership


async def set_global_blacklist_status(
    session,
    discord_id: int,
    username: str | None,
    blacklisted: bool,
    reason: str,
) -> tuple[bool, bool]:
    user = await ensure_user(session, discord_id, username)
    active_restrictions = list(
        (
            await session.scalars(
                select(Restriction).where(
                    Restriction.user_id == discord_id,
                    Restriction.restriction_type == "global_user",
                    Restriction.active.is_(True),
                )
            )
        ).all()
    )
    was_blacklisted = user.globally_blacklisted or bool(active_restrictions)

    if blacklisted:
        changed = not user.globally_blacklisted or not active_restrictions
        user.globally_blacklisted = True
        if not active_restrictions:
            session.add(
                Restriction(
                    user_id=discord_id,
                    restriction_type="global_user",
                    reason=reason,
                    active=True,
                )
            )
    else:
        changed = user.globally_blacklisted or bool(active_restrictions)
        user.globally_blacklisted = False
        for restriction in active_restrictions:
            restriction.active = False

    return was_blacklisted, changed
