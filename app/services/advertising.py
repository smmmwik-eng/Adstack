from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

from app.models import (
    Advertisement,
    MessageBlacklist,
    RateLimit,
    Restriction,
    Server,
    ServerConfiguration,
    User,
)
from app.services.membership import ensure_user
from app.services.moderation import (
    content_hash,
    domain_is_blocked,
    extract_invite,
    find_external_domains,
    validate_invite,
)
from app.services.rate_limit import (
    cooldown_remaining,
    lock_guild_submissions,
    recent_submission_count,
)


@dataclass(frozen=True)
class AdvertisementSubmission:
    accepted: bool
    status: str | None
    message: str
    advertisement_id: int | None = None


async def submit_advertisement(
    bot,
    *,
    guild_id: int,
    advertiser_id: int,
    username: str,
    content: str,
    member_role_ids: set[int],
    channel_id: int | None = None,
    message_id: int | None = None,
) -> AdvertisementSubmission:
    digest = content_hash(content)
    async with bot.database.sessions() as session:
        existing_ad = None
        if channel_id is not None and message_id is not None:
            existing_ad = await session.scalar(
                select(Advertisement).where(
                    Advertisement.guild_id == guild_id,
                    Advertisement.channel_id == channel_id,
                    Advertisement.message_id == message_id,
                    Advertisement.advertiser_id == advertiser_id,
                )
            )

        async def reject(reason: str) -> AdvertisementSubmission:
            if existing_ad is not None:
                existing_ad.content = content
                existing_ad.content_hash = digest
                existing_ad.status = "rejected"
                existing_ad.invite_code = extract_invite(content)
                await session.commit()
            return AdvertisementSubmission(
                False,
                "rejected" if existing_ad is not None else None,
                reason,
                existing_ad.id if existing_ad is not None else None,
            )

        user = await ensure_user(session, advertiser_id, username)
        if user.globally_blacklisted:
            return await reject("You are restricted from the Adflux network.")

        blacklisted_message = await session.scalar(
            select(MessageBlacklist).where(
                MessageBlacklist.content_hash == digest,
                MessageBlacklist.active.is_(True),
            )
        )
        if blacklisted_message:
            return await reject(
                "This advertisement is blocked across the Adflux network."
            )

        active = await session.scalar(
            select(Restriction).where(
                Restriction.guild_id == guild_id,
                Restriction.active.is_(True),
                Restriction.restriction_type == "network_server",
            )
        )
        if active:
            return await reject(f"Advertising is restricted: {active.reason}")

        server = await session.scalar(select(Server).where(Server.guild_id == guild_id))
        if server and server.restricted:
            return await reject("This server is restricted from the Adflux network.")
        if server and not server.eligible:
            return await reject(
                "This server does not currently meet Adflux eligibility requirements."
            )

        local_blacklist = await session.scalar(
            select(Restriction).where(
                Restriction.guild_id == guild_id,
                Restriction.user_id == advertiser_id,
                Restriction.restriction_type == "local_blacklist",
                Restriction.active.is_(True),
            )
        )
        if local_blacklist:
            user_exemption = await session.scalar(
                select(Restriction).where(
                    Restriction.guild_id == guild_id,
                    Restriction.user_id == advertiser_id,
                    Restriction.restriction_type == "whitelist",
                    Restriction.active.is_(True),
                )
            )
            role_exemption = (
                await session.scalar(
                    select(Restriction).where(
                        Restriction.guild_id == guild_id,
                        Restriction.restriction_type == "local_role_whitelist",
                        Restriction.active.is_(True),
                        Restriction.user_id.in_(member_role_ids),
                    )
                )
                if member_role_ids
                else None
            )
            if user_exemption is None and role_exemption is None:
                return await reject(
                    f"Local advertising is restricted: {local_blacklist.reason}"
                )

        config = await session.scalar(
            select(ServerConfiguration).where(
                ServerConfiguration.guild_id == guild_id
            )
        )
        await session.commit()

        reasons: list[str] = []
        invite_code = extract_invite(content)
        if not content.strip():
            reasons.append("The advertisement is empty.")
        if config:
            if config.require_invite and not invite_code:
                reasons.append("A Discord invite is required.")
            if config.require_valid_invite and invite_code:
                valid, _ = await validate_invite(bot, invite_code)
                if valid is False:
                    reasons.append("The Discord invite is invalid or expired.")
                elif valid is None:
                    reasons.append(
                        "Discord invite validation is temporarily unavailable; try again shortly."
                    )
            if config.require_specific_invite and (
                not config.required_invite_code
                or invite_code != config.required_invite_code
            ):
                reasons.append("The configured server invite is required.")

            domains = find_external_domains(content)
            if config.block_external_links:
                external_domains = {
                    domain
                    for domain in domains
                    if not domain_is_blocked(
                        domain,
                        [
                            "discord.gg",
                            "discord.com",
                            "discordapp.com",
                            "cdn.discordapp.com",
                        ],
                    )
                }
                if external_domains:
                    reasons.append("External links are not allowed.")
            if any(
                domain_is_blocked(domain, config.blocked_domains or [])
                for domain in domains
            ):
                reasons.append("The advertisement contains a blocked domain.")
            if config.block_inappropriate and config.blocked_words and any(
                word.lower() in content.lower() for word in config.blocked_words
            ):
                reasons.append("The advertisement contains a blocked word.")

        await lock_guild_submissions(session, guild_id)
        latest_user = await session.scalar(
            select(User).where(User.discord_id == advertiser_id)
        )
        if latest_user is not None and latest_user.globally_blacklisted:
            reasons.append("You are restricted from the Adflux network.")

        current_network_restriction = await session.scalar(
            select(Restriction).where(
                Restriction.guild_id == guild_id,
                Restriction.active.is_(True),
                Restriction.restriction_type == "network_server",
            )
        )
        if current_network_restriction is not None:
            reasons.append(
                f"Advertising is restricted: {current_network_restriction.reason}"
            )

        current_server = await session.scalar(
            select(Server).where(Server.guild_id == guild_id)
        )
        if current_server and current_server.restricted:
            reasons.append("This server is restricted from the Adflux network.")
        elif current_server and not current_server.eligible:
            reasons.append(
                "This server does not currently meet Adflux eligibility requirements."
            )

        current_config = await session.scalar(
            select(ServerConfiguration).where(
                ServerConfiguration.guild_id == guild_id
            )
        )
        if (config is None and current_config is not None) or (
            config is not None
            and (
                current_config is None
                or config.updated_at != current_config.updated_at
            )
        ):
            reasons.append(
                "Server advertising rules changed while your submission was being checked. Please retry."
            )

        latest_local_blacklist = await session.scalar(
            select(Restriction).where(
                Restriction.guild_id == guild_id,
                Restriction.user_id == advertiser_id,
                Restriction.restriction_type == "local_blacklist",
                Restriction.active.is_(True),
            )
        )
        if latest_local_blacklist is not None:
            latest_user_exemption = await session.scalar(
                select(Restriction).where(
                    Restriction.guild_id == guild_id,
                    Restriction.user_id == advertiser_id,
                    Restriction.restriction_type == "whitelist",
                    Restriction.active.is_(True),
                )
            )
            role_exemption = (
                await session.scalar(
                    select(Restriction).where(
                        Restriction.guild_id == guild_id,
                        Restriction.user_id.in_(member_role_ids),
                        Restriction.restriction_type == "local_role_whitelist",
                        Restriction.active.is_(True),
                    )
                )
                if member_role_ids
                else None
            )
            if latest_user_exemption is None and role_exemption is None:
                reasons.append(
                    f"Local advertising is restricted: {latest_local_blacklist.reason}"
                )

        now = datetime.now(timezone.utc)
        if existing_ad is None:
            if config and config.spam_protection and config.cooldown_seconds > 0:
                remaining = await cooldown_remaining(
                    session,
                    guild_id,
                    config.cooldown_seconds,
                    now,
                )
                if remaining > 0:
                    reasons.append(
                        f"Please wait {remaining} seconds before advertising again."
                    )

            recent_count = await recent_submission_count(
                session,
                guild_id,
                bot.settings.global_ad_window_seconds,
                now,
            )
            if recent_count >= bot.settings.global_ad_limit:
                reasons.append(
                    "The server has reached the network advertising rate limit."
                )

        if config and config.duplicate_detection:
            duplicate_query = select(Advertisement).where(
                Advertisement.guild_id == guild_id,
                Advertisement.content_hash == digest,
            )
            if existing_ad is not None:
                duplicate_query = duplicate_query.where(
                    Advertisement.id != existing_ad.id
                )
            duplicate = await session.scalar(duplicate_query)
            if duplicate:
                reasons.append("This advertisement duplicates a recent submission.")

        status = "rejected" if reasons else "approved"

        advertisement = existing_ad or Advertisement(
            guild_id=guild_id,
            advertiser_id=advertiser_id,
            channel_id=channel_id,
            message_id=message_id,
            content=content,
            content_hash=digest,
            status=status,
            invite_code=invite_code,
        )
        advertisement.content = content
        advertisement.content_hash = digest
        advertisement.status = status
        advertisement.invite_code = invite_code
        if existing_ad is None:
            session.add(advertisement)
        await session.flush()
        if not reasons and existing_ad is None:
            session.add(
                RateLimit(
                    guild_id=guild_id,
                    advertiser_id=advertiser_id,
                    event_type="submission",
                )
            )
        await session.commit()

    if reasons:
        return AdvertisementSubmission(
            False,
            status,
            "Advertisement rejected:\n- " + "\n- ".join(reasons),
            advertisement_id=advertisement.id,
        )
    return AdvertisementSubmission(
        True,
        status,
        "Advertisement approved and submitted to the network.",
        advertisement.id,
    )
