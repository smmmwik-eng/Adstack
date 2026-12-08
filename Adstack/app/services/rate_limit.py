import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.models import RateLimit


async def lock_guild_submissions(session, guild_id: int) -> None:
    """Serialize submissions from one guild across bot processes on PostgreSQL."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(select(func.pg_advisory_xact_lock(guild_id)))


async def recent_submission_count(
    session,
    guild_id: int,
    window_seconds: int,
    now: datetime | None = None,
) -> int:
    if window_seconds < 1:
        raise ValueError("Rate-limit window must be positive")
    current_time = now or datetime.now(timezone.utc)
    window_start = current_time - timedelta(seconds=window_seconds)
    count = await session.scalar(
        select(func.count())
        .select_from(RateLimit)
        .where(
            RateLimit.guild_id == guild_id,
            RateLimit.created_at >= window_start,
        )
    )
    return count or 0


async def cooldown_remaining(
    session,
    guild_id: int,
    cooldown_seconds: int,
    now: datetime | None = None,
) -> int:
    if cooldown_seconds < 1:
        return 0
    latest = await session.scalar(
        select(RateLimit.created_at)
        .where(RateLimit.guild_id == guild_id)
        .order_by(RateLimit.created_at.desc())
        .limit(1)
    )
    if latest is None:
        return 0
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    current_time = now or datetime.now(timezone.utc)
    remaining = cooldown_seconds - (current_time - latest).total_seconds()
    return max(0, math.ceil(remaining))
