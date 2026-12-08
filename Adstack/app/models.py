from datetime import datetime, timezone
from sqlalchemy import (
    BigInteger, Boolean, DateTime, Integer, JSON, String, Text, Index,
    ForeignKey, UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


SERIAL_ID = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    discord_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(100))
    globally_blacklisted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Membership(Base):
    __tablename__ = "memberships"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.discord_id"), index=True)
    plan: Mapped[str] = mapped_column(String(20), default="free")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(30), default="system")
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Server(Base):
    __tablename__ = "servers"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100))
    invite_code: Mapped[str | None] = mapped_column(String(100))
    eligible: Mapped[bool] = mapped_column(Boolean, default=True)
    restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ServerConfiguration(Base):
    __tablename__ = "server_configurations"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    advertising_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    logging_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    moderation_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    require_invite: Mapped[bool] = mapped_column(Boolean, default=True)
    require_valid_invite: Mapped[bool] = mapped_column(Boolean, default=True)
    require_specific_invite: Mapped[bool] = mapped_column(Boolean, default=False)
    required_invite_code: Mapped[str | None] = mapped_column(String(100))
    block_inappropriate: Mapped[bool] = mapped_column(Boolean, default=True)
    block_external_links: Mapped[bool] = mapped_column(Boolean, default=False)
    duplicate_detection: Mapped[bool] = mapped_column(Boolean, default=True)
    spam_protection: Mapped[bool] = mapped_column(Boolean, default=True)
    automatic_deletion: Mapped[bool] = mapped_column(Boolean, default=False)
    moderator_review: Mapped[bool] = mapped_column(Boolean, default=True)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=30)
    blocked_words: Mapped[list] = mapped_column(JSON, default=list)
    blocked_domains: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AdminRole(Base):
    __tablename__ = "admin_roles"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    role_id: Mapped[int] = mapped_column(BigInteger)
    role_type: Mapped[str] = mapped_column(String(20))  # administrator or moderator
    __table_args__ = (UniqueConstraint("guild_id", "role_id", "role_type"),)


class InvitationIndex(Base):
    __tablename__ = "invite_index"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    invite_code: Mapped[str] = mapped_column(String(100), unique=True)
    server_name: Mapped[str] = mapped_column(String(100))
    member_count: Mapped[int | None] = mapped_column(Integer)
    valid: Mapped[bool] = mapped_column(Boolean, default=True)
    last_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        Index("ix_invite_index_valid_verified", "valid", "last_verified_at"),
    )


class Advertisement(Base):
    __tablename__ = "advertisements"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    advertiser_id: Mapped[int] = mapped_column(BigInteger, index=True)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    invite_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        Index("ix_advertisements_guild_hash", "guild_id", "content_hash"),
    )


class RateLimit(Base):
    __tablename__ = "rate_limits"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    advertiser_id: Mapped[int] = mapped_column(BigInteger, index=True)
    event_type: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        Index("ix_rate_limits_guild_created", "guild_id", "created_at"),
    )


class Restriction(Base):
    __tablename__ = "restrictions"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    restriction_type: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Appeal(Base):
    __tablename__ = "appeals"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    requester_id: Mapped[int] = mapped_column(BigInteger, index=True)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    resolution: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ModerationLog(Base):
    __tablename__ = "moderation_logs"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    moderator_id: Mapped[int | None] = mapped_column(BigInteger)
    advertisement_id: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger)
    command: Mapped[str] = mapped_column(String(100))
    target: Mapped[str | None] = mapped_column(String(200))
    reason: Mapped[str | None] = mapped_column(Text)
    previous_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    guild_id: Mapped[int | None] = mapped_column(BigInteger)
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    channel_id: Mapped[int | None] = mapped_column(BigInteger)
    message: Mapped[str] = mapped_column(Text)
    delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BotEvent(Base):
    __tablename__ = "bot_events"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(50), index=True)
    guild_id: Mapped[int | None] = mapped_column(BigInteger)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Badge(Base):
    __tablename__ = "badges"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    badge_type: Mapped[str] = mapped_column(String(30))
    granted_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("user_id", "badge_type"),)


class ScheduledAdvertisement(Base):
    __tablename__ = "scheduled_advertisements"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    interval_hours: Mapped[int] = mapped_column(Integer)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AdDelivery(Base):
    __tablename__ = "ad_deliveries"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    scheduled_ad_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("scheduled_advertisements.id"), index=True
    )
    advertiser_id: Mapped[int] = mapped_column(BigInteger, index=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    channel_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("scheduled_ad_id", "guild_id", "run_at"),
        Index("ix_ad_deliveries_hash_status", "content_hash", "status"),
    )


class MessageBlacklist(Base):
    __tablename__ = "message_blacklists"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    content: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    added_by: Mapped[int] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdReport(Base):
    __tablename__ = "ad_reports"
    id: Mapped[int] = mapped_column(SERIAL_ID, primary_key=True)
    reporter_id: Mapped[int] = mapped_column(BigInteger, index=True)
    advertiser_id: Mapped[int] = mapped_column(BigInteger, index=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    channel_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    message_url: Mapped[str] = mapped_column(String(500))
    content: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    admin_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
