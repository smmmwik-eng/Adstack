import time

import discord
from discord import app_commands
from discord.ext import commands

from app.services.embeds import branded_embed, send_embed


class Ping(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ping", description="Measure AdStack response time")
    async def ping(self, interaction: discord.Interaction) -> None:
        started = time.perf_counter()
        await interaction.response.defer(ephemeral=True)
        reply = await send_embed(interaction, "Pong!", ephemeral=True, wait=True)
        elapsed_ms = (time.perf_counter() - started) * 1000
        await reply.edit(
            embed=branded_embed(
                f"Reply round trip: **{elapsed_ms:.1f} ms**\n"
                f"Gateway: **{round(self.bot.latency * 1000)} ms**",
                title="Ping",
                interaction=interaction,
            )
        )


async def setup(bot):
    await bot.add_cog(Ping(bot))
