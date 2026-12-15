# AdStack Discord Bot

A production-oriented Discord-only advertising and server discovery network built with Python 3.12, discord.py, PostgreSQL, SQLAlchemy, Alembic, and Redis support.

## What is implemented

- Discord slash commands for public users, local moderators, local administrators, and the exact `ADSTACK_OWNER_ID` owner.
- Consistent dark AdStack embeds for command, component, error, and announcement replies.
- PostgreSQL models for users, servers, memberships, profile badges, Plus ad schedules and delivery history, reports, message blacklists, invite index entries, rate limits, restrictions, appeals, moderation logs, server configuration, roles, audit logs, notifications, and bot events.
- Automatic database schema initialization plus Alembic migration support.
- Interactive channel configuration for `/setchannels`.
- Automatic ad screening and rule enforcement in each server's configured advertising channel. Rejected posts are deleted, the author is notified by DM, and moderation logs are sent to the configured server and AdStack channels.
- AdStack Plus recurring ads (`/plusad_setup`, `/plusad_stop`) for active Plus members. Delivery is restricted to servers that explicitly configure an advertising channel; each delivery gets a durable status record and the advertiser receives a DM summary.
- Owner-granted Moderation, Support, and AdStack Plus profile badges. Badges are shown in `/profile`; active Plus membership displays its badge automatically.
- Message-link reports with persistent owner-only actions to globally blacklist the author, blacklist the ad text, or delete its tracked copies.
- Configurable admin-server warning/error, AdPass, badge, external-event, blacklist, and report channels.
- An owner-confirmed `/update` preview that DMs the owners of servers the bot is in.
- Fixed `Watching Ads..` Discord activity.
- Real Discord invite indexing and validation through Discord API calls.
- Network and local anti-spam checks, duplicate detection, moderation review, membership expiry, audit logging, and owner actions.
- Docker and Docker Compose deployment.

## Existing-source integration

The commands shown in the setup recording are implemented as follows:

| Command | Description |
| --- | --- |
| `/botinfo` | Show AdStack network information and basic bot statistics. |
| `/cinvite` | Create and index a verified invite for the current server. |
| `/find name` | Find the closest verified server-name match and return its invite. |
| `/gift user days reason` | Grant a user AdStack Plus for a specified number of days. |
| `/modify user status` | Set a user's AdStack Plus membership to active (no expiry) or inactive. |
| `/perms` | Check whether the bot has the permissions it needs in the current server. |
| `/ping` | Measure bot reply time and Discord gateway latency. |
| `/profile [user]` | View your profile or another user's AdStack profile and membership. |
| `/screen id` | Inspect a stored advertisement and its status by database ID. |
| `/search query` | Find verified server invites by server name or invite code. |
| `/servers` | List servers registered with the AdStack network. |
| `/setchannels` | Choose the current server's advertising and logging channels. |
| `/status activity` | Set the bot's displayed watching activity until it restarts. |
| `/update` | Preview an announcement and, after owner confirmation, DM server owners. |

`/gift`, `/modify`, `/screen`, `/servers`, `/status`, and `/update` are owner-only commands. `/update` sends announcements only to owners of servers the bot is in.

## Discord application setup

1. Create an application and bot at the Discord Developer Portal.
2. Enable the **Message Content Intent** and **Server Members Intent** in the Discord Developer Portal. The first lets the bot check posts in configured advertising channels; the second lets it welcome new members by DM.
3. Invite the bot with:
   - `bot`
   - `applications.commands`
   - View Channels
   - Send Messages
   - Embed Links
   - Read Message History
   - Manage Messages
   - Create Instant Invite
4. The bot DMs a welcome embed to members who join participating servers after it is running. It does not message existing members, and it skips the configured AdStack admin server. Members who have DMs closed may not receive the message.
5. Set `DISCORD_BOT_TOKEN` and `ADSTACK_OWNER_ID` in `.env`.
6. Set the AdStack admin server, moderator role, and channel IDs described below.
7. Set the database credentials and start PostgreSQL.

### Admin server channels and owner commands

Set `ADSTACK_ADMIN_GUILD_ID` and `ADSTACK_ADMIN_MODERATOR_ROLE_IDS` (comma-separated role IDs) to scope owner commands to the private AdStack admin server and allow those moderator roles to use `/blacklists`. The owner remains authorized by the exact `ADSTACK_OWNER_ID`; admin-server membership or roles never grant owner access. If the admin guild ID is unset, owner commands remain global and are still protected by the owner check.

Configure these text-channel IDs in `.env`:

| Environment variable | Purpose |
| --- | --- |
| `ADSTACK_WARNINGS_CHANNEL_ID` | Bot warning and error logs |
| `ADSTACK_ADPASS_CHANNEL_ID` | AdStack Plus grants, renewals, and removals |
| `ADSTACK_BADGES_CHANNEL_ID` | Badge grants and removals |
| `ADSTACK_EXTERNAL_LOGS_CHANNEL_ID` | Other informational bot logs |
| `ADSTACK_BLACKLIST_CHANNEL_ID` | Global user and ad-message blacklist actions |
| `ADSTACK_REPORTS_CHANNEL_ID` | User reports and moderation action panels |

Use `/setchannels` in each participating server to choose its advertising and local logging channels. Scheduled Plus ads are delivered only to configured advertising channels, not to arbitrary channels in every guild.

The configured admin channels must belong to the admin server and allow the bot to view the channel, send messages, and embed links. The bot needs Manage Messages in monitored channels to delete violations. Keep `DATABASE_URL` credentials in sync with `POSTGRES_PASSWORD`.

The bot can DM owners of guilds it currently belongs to. Discord does not provide bots an API to enumerate all users who installed an application as a user-installed app, so `/update` cannot DM that separate population. Users must share a server with the bot or explicitly opt in through a future subscription feature.

### Embed artwork

No image files or image attachments are present in this workspace. The bot uses its existing branded embed style and does not require artwork. Optional artwork can be added later for: profile/badge header, bot info, advertisement moderation log, report panel, membership/AdStack Plus, and update announcement. For embeds, prepare a square profile/badge asset and wide banner images for the other cards; exact dimensions depend on whether the artwork is used as a thumbnail or full embed image.

## Configuration

```bash
cp .env.example .env
# Edit .env and set the bot token and numeric owner Discord ID.
docker compose up -d --build
docker compose logs -f bot
```

The bot synchronises slash commands automatically at startup; `/sync` remains available to the owner for manual refreshes. Global command updates may take time to propagate in Discord.

## Local development

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
alembic upgrade head
python -m app.bot
```

Set `DATABASE_URL` to a reachable PostgreSQL instance. The container runs `alembic upgrade head` before starting the bot. The bot also initializes missing tables at startup; Alembic handles forward schema migrations for existing tables.

## Backups

Create a backup:

```bash
docker compose exec postgres pg_dump -U adstack -d adstack -Fc > backups/adstack.dump
```

Restore:

```bash
docker compose exec -T postgres pg_restore -U adstack -d adstack --clean --if-exists < backups/adstack.dump
```

Test restores into a separate database before using them for recovery.

## Permissions

Owner commands use the exact numeric `ADSTACK_OWNER_ID` and do not accept Discord Administrator permission as owner evidence.

Server administrators require Discord Administrator permission or a role configured with `/setadminrole`.

Moderators require Discord permissions or a role configured with `/setmodrole`.

Server administrators cannot access global owner commands or another server's records. Owner and administrative actions are written to `audit_logs`.

## Testing

```bash
python -m pytest -q
```
#   A d s t a c k  
 