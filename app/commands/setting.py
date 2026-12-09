import discord
from discord import app_commands
from discord.ext import commands

from app.commands.access import require_server_administrator
from app.services.embeds import send_embed
from app.services.server_setup import SetupPanelService


class Setting(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="setting",
        description="DM this server owner the AdStack rules setup panel",
    )
    @app_commands.check(require_server_administrator)
    async def setting(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await send_embed(
                interaction,
                "The server settings panel is unavailable. Please contact AdStack support.",
                ephemeral=True,
            )
            return
        sent = await SetupPanelService(self.bot).send_setup_panel(interaction.guild)
        await send_embed(
            interaction,
            (
                f"The rules and settings panel was sent to <@{interaction.guild.owner_id}>."
                if sent
                else "I couldn't DM the server owner. Ask them to enable DMs from server members and try /setting again."
            ),
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Setting(bot))
