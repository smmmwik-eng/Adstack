import asyncio
import difflib

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.commands.access import require_adplus
from app.models import InvitationIndex, ServerConfiguration
from app.services.discovery import validate_indexed_invite
from app.services.embeds import send_embed


class Find(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="find",
        description="Find the closest matching server and its verified invite",
    )
    @app_commands.describe(name="Server name to match")
    @app_commands.check(require_adplus)
    async def find(self, interaction: discord.Interaction, name: str) -> None:
        name = name.strip()
        if not 2 <= len(name) <= 100:
            await send_embed(
                interaction,
                "Server name must contain between 2 and 100 characters.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(InvitationIndex)
                .join(
                    ServerConfiguration,
                    ServerConfiguration.guild_id == InvitationIndex.guild_id,
                )
                .where(
                    InvitationIndex.valid.is_(True),
                    ServerConfiguration.advertising_channel_id.is_not(None),
                )
                .order_by(InvitationIndex.last_verified_at.desc())
                .limit(1000)
            )
            rows = result.scalars().all()
        if not rows:
            await send_embed(interaction, "No participating servers with verified invites were found.")
            return
        ranked = await asyncio.to_thread(
            lambda: sorted(
                rows,
                key=lambda entry: difflib.SequenceMatcher(
                    None,
                    name.casefold(),
                    entry.server_name.casefold(),
                ).ratio(),
                reverse=True,
            )[:10]
        )
        for row in ranked:
            if await validate_indexed_invite(
                self.bot,
                row.invite_code,
                row.guild_id,
            ):
                await send_embed(
                    interaction,
                    f"Closest match: **{row.server_name}** — https://discord.gg/{row.invite_code}",
                )
                return
        await send_embed(interaction, "No participating servers with a currently valid invite were found.")


async def setup(bot):
    await bot.add_cog(Find(bot))
