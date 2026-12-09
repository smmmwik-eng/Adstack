import discord
from discord import app_commands
from discord.ext import commands

from app.services.embeds import send_embed


class BotInfo(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="botinfo",
        description="Show AdStack network information and bot statistics",
    )
    async def botinfo(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="Bot Info",
            description=(
                "This bot is an extension of the AdStack network. AdStack is a "
                "free Discord server discovery and advertising network."
            ),
        )
        embed.add_field(name="AdStack", value="Server discovery and advertising network.")
        embed.add_field(name="Servers", value=str(len(self.bot.guilds)))
        embed.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)} ms")
        await send_embed(interaction, embed=embed)


async def setup(bot):
    await bot.add_cog(BotInfo(bot))
