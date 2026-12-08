from app.models import AuditLog


async def log_owner_action(
    session,
    owner_id: int,
    command: str,
    target: str | None = None,
    reason: str | None = None,
    previous: str | None = None,
    new: str | None = None,
) -> None:
    session.add(
        AuditLog(
            owner_id=owner_id,
            command=command,
            target=target,
            reason=reason,
            previous_value=previous,
            new_value=new,
        )
    )
