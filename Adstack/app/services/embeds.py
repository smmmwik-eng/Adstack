import discord


EMBED_COLOR = 0x2B2D31


def _avatar_url(interaction: discord.Interaction) -> str | None:
    user = interaction.client.user
    return user.display_avatar.url if user is not None else None


def branded_embed(
    description: str | None = None,
    *,
    title: str = "AdStack",
    interaction: discord.Interaction | None = None,
) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=description,
        color=EMBED_COLOR,
    )
    embed.set_footer(
        text="AdStack",
        icon_url=_avatar_url(interaction) if interaction is not None else None,
    )
    return embed


def _styled_embed(
    interaction: discord.Interaction,
    description: str | None,
    embed: discord.Embed | None,
) -> discord.Embed:
    if embed is None:
        if description is None:
            raise ValueError("An embed or reply description is required")
        return branded_embed(description, interaction=interaction)

    embed.color = EMBED_COLOR
    if not embed.footer.text:
        embed.set_footer(text="AdStack", icon_url=_avatar_url(interaction))
    return embed


async def send_embed(
    interaction: discord.Interaction,
    description: str | None = None,
    *,
    embed: discord.Embed | None = None,
    content: str | None = None,
    **kwargs,
):
    if description is not None and content is not None:
        raise ValueError("Provide either description or content, not both")
    description = description if description is not None else content
    styled = _styled_embed(interaction, description, embed)
    if interaction.response.is_done():
        return await interaction.followup.send(embed=styled, **kwargs)
    return await interaction.response.send_message(embed=styled, **kwargs)


async def edit_embed(
    interaction: discord.Interaction,
    description: str | None = None,
    *,
    embed: discord.Embed | None = None,
    content: str | None = None,
    **kwargs,
):
    if description is not None and content is not None:
        raise ValueError("Provide either description or content, not both")
    description = description if description is not None else content
    styled = _styled_embed(interaction, description, embed)
    return await interaction.response.edit_message(embed=styled, **kwargs)
