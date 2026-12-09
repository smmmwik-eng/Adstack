import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_project_environment(project_root: Path = PROJECT_ROOT) -> None:
    for env_file in (
        project_root / ".env",
        project_root / "Adstack" / ".env",
    ):
        if env_file.is_file():
            load_dotenv(dotenv_path=env_file, override=False)


load_project_environment()


@dataclass(frozen=True)
class Settings:
    discord_token: str
    owner_id: int
    database_url: str
    redis_url: str
    log_level: str
    global_ad_limit: int
    global_ad_window_seconds: int
    moderation_cooldown_seconds: int
    admin_guild_id: int
    admin_moderator_role_ids: tuple[int, ...]
    admin_warning_channel_id: int
    admin_adpass_channel_id: int | None
    admin_external_channel_id: int | None
    admin_ads_channel_id: int
    admin_blacklist_channel_id: int | None
    admin_reports_channel_id: int

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.getenv("DISCORD_BOT_TOKEN", "")
        owner = os.getenv("ADSTACK_OWNER_ID", "")
        if not token:
            raise RuntimeError("DISCORD_BOT_TOKEN is required")
        if not owner or not owner.isdigit():
            raise RuntimeError("ADSTACK_OWNER_ID must be set to one numeric Discord user ID")

        def optional_id(name: str) -> int | None:
            value = os.getenv(name, "").strip()
            if not value:
                return None
            if not value.isdigit():
                raise RuntimeError(f"{name} must be a numeric Discord ID")
            return int(value)

        def required_id(name: str) -> int:
            value = optional_id(name)
            if value is None:
                raise RuntimeError(f"{name} must be set to a numeric Discord ID")
            return value

        raw_roles = [
            value.strip()
            for value in os.getenv("ADSTACK_ADMIN_MODERATOR_ROLE_IDS", "").split(",")
            if value.strip()
        ]
        if any(not value.isdigit() for value in raw_roles):
            raise RuntimeError(
                "ADSTACK_ADMIN_MODERATOR_ROLE_IDS must be comma-separated numeric Discord IDs"
            )
        role_ids = tuple(int(value) for value in raw_roles)
        global_ad_limit = int(os.getenv("DEFAULT_GLOBAL_AD_LIMIT", "3"))
        global_ad_window_seconds = int(
            os.getenv("DEFAULT_GLOBAL_AD_WINDOW_SECONDS", "3600")
        )
        moderation_cooldown_seconds = int(
            os.getenv("DEFAULT_MODERATION_COOLDOWN_SECONDS", "30")
        )
        if global_ad_limit < 1 or global_ad_window_seconds < 1:
            raise RuntimeError("Default global ad limit and window must be positive")
        if moderation_cooldown_seconds < 0:
            raise RuntimeError("Default moderation cooldown cannot be negative")

        return cls(
            discord_token=token,
            owner_id=int(owner),
            database_url=os.getenv(
                "DATABASE_URL",
                "postgresql+asyncpg://adstack:adstack@localhost:5432/adstack",
            ),
            redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            global_ad_limit=global_ad_limit,
            global_ad_window_seconds=global_ad_window_seconds,
            moderation_cooldown_seconds=moderation_cooldown_seconds,
            admin_guild_id=required_id("ADSTACK_ADMIN_GUILD_ID"),
            admin_moderator_role_ids=role_ids,
            admin_warning_channel_id=required_id("ADSTACK_WARNINGS_CHANNEL_ID"),
            admin_adpass_channel_id=optional_id("ADSTACK_ADPASS_CHANNEL_ID"),
            admin_external_channel_id=optional_id("ADSTACK_EXTERNAL_LOGS_CHANNEL_ID"),
            admin_ads_channel_id=required_id("ADSTACK_ADS_CHANNEL_ID"),
            admin_blacklist_channel_id=optional_id("ADSTACK_BLACKLIST_CHANNEL_ID"),
            admin_reports_channel_id=required_id("ADSTACK_REPORTS_CHANNEL_ID"),
        )

