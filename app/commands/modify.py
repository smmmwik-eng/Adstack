import discord
from discord import app_commands
from discord.ext import commands

from app.commands.access import require_adstack_moderator
from app.services.admin_logs import send_admin_log
from app.services.audit import log_owner_action
from app.services.embeds import send_embed
from app.services.membership import active_membership, remove_plus, set_plus


class Modify(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="modify", description="Change a user's AdPlus membership status")
    @app_commands.describe(user="User to change", status="New membership status")
    @app_commands.choices(
        status=[
            app_commands.Choice(name="Active", value="active"),
            app_commands.Choice(name="Inactive", value="inactive"),
        ]
    )
    @app_commands.check(require_adstack_moderator)
    async def modify(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        status: app_commands.Choice[str],
    ) -> None:
        async with self.bot.database.sessions() as session:
            previous = await active_membership(session, user.id)
            previous_status = "active" if previous else "inactive"
            if status.value == "active":
                membership = await set_plus(
                    session,
                    user.id,
                    str(user),
                    None,
                    "modify",
                    "Membership activated by the AdStack administration team",
                )
                detail = "no expiry" if membership.expires_at is None else str(membership.expires_at)
            else:
                await remove_plus(
                    session,
                    user.id,
                    "Membership deactivated by the AdStack administration team",
                )
                detail = "inactive"
            await log_owner_action(
                session,
                interaction.user.id,
                "modify",
                str(user.id),
                f"Set AdPlus membership status to {status.value}",
                previous_status,
                status.value,
            )
            await session.commit()
        await send_admin_log(
            self.bot,
            "adpass",
            "AdPlus membership status modified",
            f"User: {user} (`{user.id}`)\nStatus: {status.value}\nExpiry: {detail}",
        )
        await send_embed(
            interaction,
            f"AdPlus membership for {user.mention} is now {status.value}.",
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Modify(bot))
