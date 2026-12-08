from app.services.moderation import (
    domain_is_blocked,
    normalize_ad,
    content_hash,
    extract_invite,
    find_external_domains,
)
from app.cogs.network import Network
from app.cogs.public import DISCORD_MESSAGE_LINK


def test_normalized_duplicate_detection():
    first = "JOIN https://discord.gg/example My New Server"
    second = "join   My New Server"
    assert content_hash(first) == content_hash(second)


def test_extract_invite():
    assert extract_invite("Join https://discord.gg/adstack-test") == "adstack-test"
    assert extract_invite("No invite here") is None


def test_normalize_ad():
    assert normalize_ad("  Hello\nWORLD  ") == "hello world"


def test_external_domain_detection():
    domains = find_external_domains(
        "Join us: https://Example.COM/community and https://discord.gg/adstack"
    )
    assert "example.com" in domains
    assert "discord.gg" in domains


def test_invite_urls_are_not_fake_validated():
    assert extract_invite("This server has no actual invite") is None


def test_blocked_domain_matches_subdomains_not_lookalikes():
    assert domain_is_blocked("cdn.example.com", ["example.com"])
    assert not domain_is_blocked("example.com.attacker.test", ["example.com"])


def test_report_link_must_be_a_discord_message_url():
    assert DISCORD_MESSAGE_LINK.fullmatch(
        "https://discord.com/channels/123/456/789"
    )
    assert not DISCORD_MESSAGE_LINK.fullmatch("https://example.com/123/456/789")


def test_plus_ad_commands_are_registered_on_network_cog():
    command_names = {command.name for command in Network.__cog_app_commands__}
    assert {"plusad_setup", "plusad_stop"} <= command_names
