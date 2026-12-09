import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.models import InvitationIndex, ServerConfiguration
from app.services.discovery import validate_indexed_invite
from app.services.embeds import send_embed


class Search(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="search",
        description="Search participating servers and their verified invites",
    )
    @app_commands.describe(name="Server name to search for")
    async def search(self, interaction: discord.Interaction, name: str) -> None:
        name = name.strip()
        if not 2 <= len(name) <= 100:
            await send_embed(
                interaction,
                "Server name must contain between 2 and 100 characters.",
                ephemeral=True,
            )
            return
        escaped_name = (
            name.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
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
                    InvitationIndex.server_name.ilike(
                        f"%{escaped_name}%",
                        escape="\\",
                    ),
                )
                .order_by(InvitationIndex.last_verified_at.desc())
                .limit(10)
            )
            rows = result.scalars().all()
        if not rows:
            await send_embed(interaction, "No participating servers with verified invites were found.")
            return
        valid_rows = []
        for row in rows:
            if await validate_indexed_invite(
                self.bot,
                row.invite_code,
                row.guild_id,
            ):
                valid_rows.append(row)
        if not valid_rows:
            await send_embed(interaction, "No participating servers with a currently valid invite were found.")
            return
        embed = discord.Embed(title="AdStack Server Search")
        for row in valid_rows:
            embed.add_field(
                name=row.server_name[:256],
                value=f"https://discord.gg/{row.invite_code}",
                inline=False,
            )
        await send_embed(interaction, embed=embed)


async def setup(bot):
    await bot.add_cog(Search(bot))
