import discord
from discord import app_commands
from discord.ext import commands

from app.commands.access import require_adstack_moderator
from app.models import BotEvent
from app.services.embeds import send_embed


class Status(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="status", description="Set the AdStack bot's watching status")
    @app_commands.describe(activity="Activity after 'Watching' (up to 100 characters)")
    @app_commands.check(require_adstack_moderator)
    async def status(self, interaction: discord.Interaction, activity: str) -> None:
        activity = activity.strip()
        if not 1 <= len(activity) <= 100:
            await send_embed(interaction, "Status must contain 1 to 100 characters.", ephemeral=True)
            return
        async with self.bot.database.sessions() as session:
            session.add(
                BotEvent(
                    event_type="bot_status",
                    payload={"activity_text": activity},
                )
            )
            await session.commit()
        self.bot.activity_text = activity
        await self.bot.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name=activity,
            ),
        )
        await send_embed(interaction, f"Bot status set to **Watching {activity}**.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Status(bot))
