import logging
from datetime import datetime, timezone

import discord
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.models import InvitationIndex


LOG = logging.getLogger(__name__)


async def validate_indexed_invite(
    bot,
    invite_code: str,
    expected_guild_id: int,
) -> bool | None:
    try:
        invite = await bot.fetch_invite(invite_code)
    except discord.NotFound:
        try:
            async with bot.database.sessions() as session:
                row = await session.scalar(
                    select(InvitationIndex).where(
                        InvitationIndex.invite_code == invite_code
                    )
                )
                if row:
                    row.valid = False
                    await session.commit()
        except SQLAlchemyError:
            LOG.exception(
                "Could not mark invalid invite",
                extra={"invite_code": invite_code},
            )
        return False
    except (discord.Forbidden, discord.HTTPException):
        LOG.exception(
            "Could not verify invite with Discord",
            extra={"invite_code": invite_code},
        )
        return None

    if getattr(getattr(invite, "guild", None), "id", None) != expected_guild_id:
        try:
            async with bot.database.sessions() as session:
                row = await session.scalar(
                    select(InvitationIndex).where(
                        InvitationIndex.invite_code == invite_code
                    )
                )
                if row:
                    row.valid = False
                    await session.commit()
        except SQLAlchemyError:
            LOG.exception(
                "Could not mark invite with mismatched guild invalid",
                extra={
                    "invite_code": invite_code,
                    "expected_guild_id": expected_guild_id,
                },
            )
        return False

    try:
        async with bot.database.sessions() as session:
            row = await session.scalar(
                select(InvitationIndex).where(
                    InvitationIndex.invite_code == invite_code
                )
            )
            if row:
                row.valid = True
                row.last_verified_at = datetime.now(timezone.utc)
                await session.commit()
    except SQLAlchemyError:
        LOG.exception(
            "Could not update invite verification timestamp",
            extra={"invite_code": invite_code},
        )
    return True
