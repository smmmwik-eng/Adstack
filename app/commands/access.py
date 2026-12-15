import discord
from discord import app_commands


async def require_server_administrator(
    interaction: discord.Interaction,
) -> bool:
    if interaction.guild is None:
        raise app_commands.CheckFailure("This command must be used in a server.")
    async with interaction.client.database.sessions() as session:
        permitted = await interaction.client.permissions.is_server_administrator(
            interaction,
            session,
        )
    if not permitted:
        raise app_commands.CheckFailure(
            "Only this server's owner or an authorized administrator can use this command."
        )
    return True


async def require_adstack_moderator(
    interaction: discord.Interaction,
) -> bool:
    if not interaction.client.permissions.is_adstack_moderator(interaction):
        raise app_commands.CheckFailure(
            "Only the Adflux moderation team can use this command in the admin server."
        )
    return True


async def require_adplus(
    interaction: discord.Interaction,
) -> bool:
    if interaction.user.bot:
        raise app_commands.CheckFailure("Bots cannot use Adflux+ commands.")
    async with interaction.client.database.sessions() as session:
        from app.services.membership import active_membership

        membership = await active_membership(session, interaction.user.id)
    if membership is None:
        raise app_commands.CheckFailure("An active Adflux+ membership is required.")
    return True


def admin_server_only() -> app_commands.guild_only:
    return app_commands.guild_only()
