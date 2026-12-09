import asyncio
import hashlib
import re
from urllib.parse import urlparse

import aiohttp
import discord
import structlog

DISCORD_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord(?:\.gg|app\.com/invite)/)([\w-]+)",
    re.I,
)
URL_RE = re.compile(r"https?://[^\s]+", re.I)


def extract_invite(code: str) -> str | None:
    match = DISCORD_INVITE_RE.search(code)
    return match.group(1) if match else None


def normalize_ad(content: str) -> str:
    content = content.lower()
    content = re.sub(
        r"https?://(?!cdn\.discordapp\.com/attachments/)\S+",
        "",
        content,
    )
    content = re.sub(r"\s+", " ", content)
    return content.strip()


def content_hash(content: str) -> str:
    return hashlib.sha256(normalize_ad(content).encode("utf-8")).hexdigest()


def find_external_domains(content: str) -> set[str]:
    domains: set[str] = set()
    for url in URL_RE.findall(content):
        try:
            host = urlparse(url if "://" in url else "https://" + url).hostname
            if host:
                domains.add(host.lower())
        except ValueError:
            continue
    return domains


async def validate_invite(client, invite_code: str) -> tuple[bool | None, str | None]:
    try:
        invite = await client.fetch_invite(invite_code)
        return True, getattr(getattr(invite, "guild", None), "name", None)
    except discord.NotFound:
        return False, "Invite was not found or has expired"
    except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError) as exc:
        structlog.get_logger().warning(
            "invite_validation_uncertain",
            error_type=type(exc).__name__,
            status=getattr(exc, "status", None),
        )
        return None, "Discord invite validation is temporarily unavailable"


def domain_is_blocked(host: str, blocked_domains: list[str]) -> bool:
    host = host.lower().strip(".")
    return any(
        host == domain.lower().strip(".")
        or host.endswith("." + domain.lower().strip("."))
        for domain in blocked_domains
        if domain.strip()
    )
