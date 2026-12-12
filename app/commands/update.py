import discord
import structlog
from discord import app_commands
from discord.ext import commands

from app.commands.access import require_adstack_moderator
from app.services.embeds import branded_embed, edit_embed, send_embed


class UpdateConfirmationView(discord.ui.View):
    def __init__(self, bot, embed: discord.Embed):
        super().__init__(timeout=300)
        self.bot = bot
        self.embed = embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.bot.permissions.is_adstack_moderator(interaction):
            return True
        await send_embed(interaction, "Only the AdStack moderation team can send updates.", ephemeral=True)
        return False

    @discord.ui.button(label="DM participating server owners", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        owner_ids = {guild.owner_id for guild in self.bot.guilds}
        sent = 0
        failed = 0
        for owner_id in owner_ids:
            try:
                user = self.bot.get_user(owner_id) or await self.bot.fetch_user(owner_id)
                await user.send(embed=self.embed)
                sent += 1
            except (discord.Forbidden, discord.HTTPException):
                failed += 1
                structlog.get_logger().warning(
                    "owner_update_dm_failed",
                    user_id=owner_id,
                )
        if interaction.message:
            try:
                await interaction.message.edit(view=None)
            except discord.NotFound:
                structlog.get_logger().info(
                    "update_confirmation_message_missing",
                    user_id=interaction.user.id,
                )
        await send_embed(
            interaction,
            f"Update sent to {sent} server owner(s); {failed} DM(s) failed.",
            ephemeral=True,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await edit_embed(interaction, content="Update cancelled.", view=None)


class Update(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="update", description="Prepare an update DM for all server owners")
    @app_commands.describe(
        title="Update title",
        message="Update message",
        image_url="Optional HTTPS image URL",
    )
    @app_commands.check(require_adstack_moderator)
    async def update(
        self,
        interaction: discord.Interaction,
        title: str,
        message: str,
        image_url: str | None = None,
    ) -> None:
        title = title.strip()
        message = message.strip()
        if not title or len(title) > 200 or not message or len(message) > 4000:
            await send_embed(
                interaction,
                "Title must be 1–200 characters and message must be 1–4000 characters.",
                ephemeral=True,
            )
            return
        embed = branded_embed(message, title=title, interaction=interaction)
        if image_url:
            if not image_url.startswith("https://"):
                await send_embed(interaction, "Image URLs must use HTTPS.", ephemeral=True)
                return
            embed.set_image(url=image_url)
        await send_embed(
            interaction,
            "Review this update. It will be sent by DM to the owners of every server AdStack is in.",
            embed=embed,
            view=UpdateConfirmationView(self.bot, embed),
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Update(bot))
