import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.commands.access import require_server_administrator
from app.models import ServerConfiguration
from app.services.embeds import send_embed


class SetChannel(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="setchannel",
        description="Set the server's advertising and logging channels",
    )
    @app_commands.describe(ads="Where members post advertisements", logs="Where AdStack logs activity")
    @app_commands.check(require_server_administrator)
    async def setchannel(
        self,
        interaction: discord.Interaction,
        ads: discord.TextChannel,
        logs: discord.TextChannel,
    ) -> None:
        guild_id = interaction.guild_id
        if guild_id is None or ads.guild.id != guild_id or logs.guild.id != guild_id:
            await send_embed(
                interaction,
                "Both channels must belong to this server.",
                ephemeral=True,
            )
            return
        async with self.bot.database.sessions() as session:
            config = await session.scalar(
                select(ServerConfiguration).where(
                    ServerConfiguration.guild_id == guild_id
                )
            )
            if config is None:
                config = ServerConfiguration(guild_id=guild_id)
                session.add(config)
            config.advertising_channel_id = ads.id
            config.logging_channel_id = logs.id
            await session.commit()
        listener = self.bot.get_cog("AdvertisingListener")
        if listener is not None:
            listener.invalidate_advertising_channel_cache(guild_id)
        await send_embed(
            interaction,
            f"Advertising channel: {ads.mention}\nLogging channel: {logs.mention}",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(SetChannel(bot))
