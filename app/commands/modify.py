import discord
from discord import app_commands
from discord.ext import commands

from app.commands.access import require_adstack_moderator
from app.services.admin_logs import send_admin_log
from app.services.audit import log_owner_action
from app.services.embeds import send_embed
from app.services.membership import (
    active_membership,
    remove_plus,
    set_global_blacklist_status,
    set_plus,
)


class Modify(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="modify",
        description="Change a user's AdPlus or network blacklist status",
    )
    @app_commands.describe(
        user="User to change",
        status="Set AdPlus membership or network blacklist status",
    )
    @app_commands.choices(
        status=[
            app_commands.Choice(name="AdPlus active", value="active"),
            app_commands.Choice(name="AdPlus inactive", value="inactive"),
            app_commands.Choice(name="Network blacklist", value="blacklist"),
            app_commands.Choice(
                name="Remove network blacklist",
                value="unblacklist",
            ),
        ]
    )
    @app_commands.check(require_adstack_moderator)
    async def modify(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        status: app_commands.Choice[str],
    ) -> None:
        if status.value in {"active", "inactive"}:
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
                    detail = (
                        "no expiry"
                        if membership.expires_at is None
                        else str(membership.expires_at)
                    )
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
            return

        blacklisted = status.value == "blacklist"
        desired_status = "blacklisted" if blacklisted else "unblacklisted"
        async with self.bot.database.sessions() as session:
            was_blacklisted, changed = await set_global_blacklist_status(
                session,
                user.id,
                str(user),
                blacklisted,
                f"Globally blacklisted by AdStack moderator {interaction.user.id} via /modify.",
            )
            previous_status = "blacklisted" if was_blacklisted else "clear"
            new_status = "blacklisted" if blacklisted else "clear"
            await log_owner_action(
                session,
                interaction.user.id,
                "modify",
                str(user.id),
                f"Set network blacklist status to {desired_status}",
                previous_status,
                new_status,
            )
            await session.commit()
        await send_admin_log(
            self.bot,
            "blacklist",
            f"AdStack user {desired_status}",
            f"User: {user} (`{user.id}`)\n"
            f"Previous status: {previous_status}\n"
            f"New status: {new_status}\n"
            f"Action by: {interaction.user.id}",
        )
        if not changed:
            response = f"{user.mention} already has network blacklist status: {desired_status}."
        elif blacklisted:
            response = f"{user.mention} was added to the AdStack network blacklist."
        else:
            response = f"{user.mention} was removed from the AdStack network blacklist."
        await send_embed(
            interaction,
            response,
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Modify(bot))
