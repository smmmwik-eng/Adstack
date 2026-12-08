from __future__ import annotations
import discord
from sqlalchemy import select
from app.models import AdminRole


class Permissions:
    def __init__(self, owner_id: int):
        self.owner_id = owner_id

    def is_owner(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    async def is_server_administrator(
        self, interaction: discord.Interaction, session
    ) -> bool:
        if not interaction.guild:
            return False
        if isinstance(interaction.user, discord.Member):
            if interaction.user.guild_permissions.administrator:
                return True
            role_ids = {role.id for role in interaction.user.roles}
        else:
            return False
        result = await session.execute(
            select(AdminRole.role_id).where(
                AdminRole.guild_id == interaction.guild_id,
                AdminRole.role_type == "administrator",
            )
        )
        return bool(role_ids.intersection(result.scalars().all()))

    async def is_moderator(self, interaction: discord.Interaction, session) -> bool:
        if await self.is_server_administrator(interaction, session):
            return True
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        role_ids = {role.id for role in interaction.user.roles}
        result = await session.execute(
            select(AdminRole.role_id).where(
                AdminRole.guild_id == interaction.guild_id,
                AdminRole.role_type == "moderator",
            )
        )
        return bool(role_ids.intersection(result.scalars().all()))

