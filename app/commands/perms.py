import discord
from discord import app_commands
from discord.ext import commands

from app.commands.access import require_server_administrator
from app.services.embeds import send_embed


class Perms(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="perms", description="Check AdStack's permissions in this server")
    @app_commands.check(require_server_administrator)
    async def perms(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        bot_member = guild.me if guild else None
        if bot_member is None:
            await send_embed(interaction, "I couldn't inspect my permissions in this server.", ephemeral=True)
            return
        required = (
            "view_channel",
            "send_messages",
            "embed_links",
            "manage_messages",
            "create_instant_invite",
        )
        missing = [name for name in required if not getattr(bot_member.guild_permissions, name)]
        if missing:
            await send_embed(
                interaction,
                "Missing permissions: " + ", ".join(missing),
                ephemeral=True,
            )
        else:
            await send_embed(interaction, "All required AdStack permissions are present.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Perms(bot))
