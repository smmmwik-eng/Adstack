from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.models import AdDelivery, ScheduledAdvertisement


async def set_schedule_enabled(
    session,
    user_id: int,
    enabled: bool,
    now: datetime | None = None,
) -> tuple[ScheduledAdvertisement | None, bool]:
    query = select(ScheduledAdvertisement).where(
        ScheduledAdvertisement.user_id == user_id
    )
    if not enabled:
        active_schedule = await session.scalar(
            query.where(ScheduledAdvertisement.enabled.is_(True))
            .order_by(ScheduledAdvertisement.id.desc())
            .limit(1)
        )
        if active_schedule is not None:
            schedule = active_schedule
        else:
            schedule = await session.scalar(
                query.order_by(ScheduledAdvertisement.id.desc()).limit(1)
            )
    else:
        active_schedule = await session.scalar(
            query.where(ScheduledAdvertisement.enabled.is_(True))
            .order_by(ScheduledAdvertisement.id.desc())
            .limit(1)
        )
        if active_schedule is not None:
            return active_schedule, False
        schedule = await session.scalar(
            query.order_by(ScheduledAdvertisement.id.desc()).limit(1)
        )
    if schedule is None or schedule.enabled == enabled:
        return schedule, False

    current_time = now or datetime.now(timezone.utc)
    schedule.enabled = enabled
    schedule.updated_at = current_time
    if enabled:
        schedule.next_run_at = current_time + timedelta(
            hours=schedule.interval_hours
        )
    else:
        await session.execute(
            update(AdDelivery)
            .where(
                AdDelivery.scheduled_ad_id == schedule.id,
                AdDelivery.status == "pending",
            )
            .values(
                status="cancelled",
                error="Delivery cancelled because the schedule was paused.",
            )
        )
    await session.commit()
    return schedule, True
