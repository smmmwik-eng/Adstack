import discord
from discord import app_commands
from discord.ext import commands

from app.services.embeds import branded_embed, send_embed
from app.services.membership import active_membership, ensure_user


class Profile(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="profile", description="View your Adflux profile")
    async def profile(self, interaction: discord.Interaction) -> None:
        user = interaction.user
        async with self.bot.database.sessions() as session:
            profile_record = await ensure_user(session, user.id, str(user))
            membership = await active_membership(session, user.id)
            await session.commit()
        embed = branded_embed(
            "You have an active Adflux+ membership."
            if membership
            else "You don't have an active Adflux+ membership.",
            title=user.display_name,
            interaction=interaction,
        )
        embed.add_field(name="User ID", value=str(profile_record.discord_id), inline=True)
        embed.add_field(
            name="Membership Status",
            value="Adflux+" if membership else "Free",
            inline=True,
        )
        if membership:
            expires = (
                membership.expires_at.strftime("%Y-%m-%d %H:%M UTC")
                if membership.expires_at
                else "No expiry"
            )
            embed.add_field(name="Membership Expires", value=expires, inline=False)
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.set_footer(text="Profile")
        await send_embed(interaction, embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Profile(bot))
