import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from app.commands.access import require_adstack_moderator
from app.models import Advertisement
from app.services.embeds import branded_embed, send_embed


class Screen(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="screen", description="Inspect an advertisement by its ID")
    @app_commands.describe(id="Advertisement database ID")
    @app_commands.check(require_adstack_moderator)
    async def screen(self, interaction: discord.Interaction, id: int) -> None:
        async with self.bot.database.sessions() as session:
            ad = await session.scalar(
                select(Advertisement).where(Advertisement.id == id)
            )
        if ad is None:
            await send_embed(interaction, f"Advertisement #{id} was not found.", ephemeral=True)
            return
        embed = branded_embed(
            ad.content[:4000],
            title=f"Advertisement #{ad.id}",
            interaction=interaction,
        )
        embed.add_field(name="Server ID", value=str(ad.guild_id))
        embed.add_field(name="Advertiser ID", value=str(ad.advertiser_id))
        embed.add_field(name="Status", value=ad.status)
        embed.add_field(
            name="Submitted",
            value=ad.created_at.strftime("%Y-%m-%d %H:%M UTC"),
        )
        await send_embed(interaction, embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Screen(bot))
