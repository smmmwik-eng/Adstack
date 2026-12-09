import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.commands.access import require_adstack_moderator
from app.models import InvitationIndex, Server, ServerConfiguration
from app.services.embeds import send_embed


class CInvite(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="cinvite",
        description="Create a verified invite for a participating server",
    )
    @app_commands.describe(server_id="ID of a server AdStack is in")
    @app_commands.check(require_adstack_moderator)
    async def cinvite(self, interaction: discord.Interaction, server_id: str) -> None:
        if not server_id.isdigit():
            await send_embed(interaction, "Server ID must be numeric.", ephemeral=True)
            return
        guild_id = int(server_id)
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            await send_embed(interaction, "AdStack is not in that server.", ephemeral=True)
            return
        async with self.bot.database.sessions() as session:
            server = await session.scalar(
                select(Server).where(Server.guild_id == guild_id)
            )
            previous_invite_code = server.invite_code if server else None
        if previous_invite_code:
            try:
                invite = await self.bot.fetch_invite(previous_invite_code)
            except discord.NotFound:
                invite = None
            except (discord.Forbidden, discord.HTTPException):
                await send_embed(
                    interaction,
                    "I couldn't verify the stored invite right now. Try again shortly.",
                    ephemeral=True,
                )
                return
            if (
                invite is not None
                and getattr(getattr(invite, "guild", None), "id", None) == guild_id
            ):
                await send_embed(
                    interaction,
                    f"Verified invite for **{guild.name}**: {invite.url}",
                    ephemeral=True,
                )
                return
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == guild_id,
                    ServerConfiguration.advertising_channel_id.is_not(None),
                )
            )
        if config is None:
            await send_embed(
                interaction,
                "That server has not configured an AdStack advertising channel.",
                ephemeral=True,
            )
            return
        channel = guild.get_channel(config.advertising_channel_id)
        if not isinstance(channel, discord.TextChannel):
            await send_embed(
                interaction,
                "The configured advertising channel is unavailable.",
                ephemeral=True,
            )
            return
        try:
            invite = await channel.create_invite(
                max_age=0,
                max_uses=0,
                unique=False,
                reason="AdStack server invite indexing",
            )
        except discord.Forbidden:
            await send_embed(
                interaction,
                "I need Create Invite permission in that server's advertising channel.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            server = await session.scalar(
                select(Server).where(Server.guild_id == guild_id)
            )
            if server is None:
                server = Server(id=guild_id, guild_id=guild_id, name=guild.name)
                session.add(server)
            server.name = guild.name
            server.invite_code = invite.code
            existing = await session.scalar(
                select(InvitationIndex).where(
                    InvitationIndex.invite_code == invite.code
                )
            )
            if existing is None:
                session.add(
                    InvitationIndex(
                        guild_id=guild_id,
                        invite_code=invite.code,
                        server_name=guild.name,
                        member_count=guild.member_count,
                        valid=True,
                    )
                )
            else:
                existing.guild_id = guild_id
                existing.server_name = guild.name
                existing.member_count = guild.member_count
                existing.valid = True
            await session.commit()
        await send_embed(
            interaction,
            f"Verified invite for **{guild.name}**: {invite.url}",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(CInvite(bot))
