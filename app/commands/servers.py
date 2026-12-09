import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.commands.access import require_adstack_moderator
from app.models import InvitationIndex, Server, ServerConfiguration
from app.services.embeds import send_embed


class Servers(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="servers", description="List servers participating in AdStack")
    @app_commands.check(require_adstack_moderator)
    async def servers(self, interaction: discord.Interaction) -> None:
        invite = (
            select(InvitationIndex.invite_code)
            .where(
                InvitationIndex.guild_id == ServerConfiguration.guild_id,
                InvitationIndex.valid.is_(True),
            )
            .order_by(InvitationIndex.last_verified_at.desc())
            .limit(1)
            .scalar_subquery()
        )
        async with self.bot.database.sessions() as session:
            result = await session.execute(
                select(
                    ServerConfiguration.guild_id,
                    Server.name,
                    invite.label("invite_code"),
                )
                .join(Server, Server.guild_id == ServerConfiguration.guild_id)
                .where(ServerConfiguration.advertising_channel_id.is_not(None))
                .order_by(Server.name.asc())
                .limit(100)
            )
            rows = result.all()
        if not rows:
            await send_embed(interaction, "No servers currently have AdStack advertising enabled.", ephemeral=True)
            return
        lines = []
        for guild_id, name, invite_code in rows:
            invite_link = f"https://discord.gg/{invite_code}" if invite_code else "No verified invite"
            lines.append(f"**{name[:100]}** (`{guild_id}`) — {invite_link}")
        for index in range(0, len(lines), 15):
            await send_embed(interaction, "\n".join(lines[index:index + 15]), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Servers(bot))
