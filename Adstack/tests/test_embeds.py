from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from app.services.embeds import EMBED_COLOR, branded_embed, edit_embed, send_embed


def interaction_stub(response_done: bool = False):
    response = SimpleNamespace(
        is_done=Mock(return_value=response_done),
        send_message=AsyncMock(),
        edit_message=AsyncMock(),
    )
    followup = SimpleNamespace(send=AsyncMock())
    return SimpleNamespace(
        response=response,
        followup=followup,
        client=SimpleNamespace(user=None),
    )


def test_branded_embed_can_include_asset_image():
    embed = branded_embed("Details", image_asset="profile")

    assert embed.image.url.endswith("/profile.png")


@pytest.mark.asyncio
async def test_send_embed_wraps_text_in_adstack_style_and_keeps_ephemeral_flag():
    interaction = interaction_stub()

    await send_embed(interaction, "Reply text", ephemeral=True)

    sent_embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert sent_embed.description == "Reply text"
    assert sent_embed.color.value == EMBED_COLOR
    assert sent_embed.footer.text is None
    assert sent_embed.footer.icon_url is None
    assert interaction.response.send_message.await_args.kwargs["ephemeral"] is True
    interaction.followup.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_deferred_reply_uses_followup_and_component_edits_are_embeds():
    deferred_interaction = interaction_stub(response_done=True)
    await send_embed(deferred_interaction, "Deferred", wait=True)
    assert deferred_interaction.followup.send.await_args.kwargs["embed"].description == "Deferred"
    assert deferred_interaction.followup.send.await_args.kwargs["wait"] is True

    component_interaction = interaction_stub()
    await edit_embed(component_interaction, content="Saved", view=None)
    edited_embed = component_interaction.response.edit_message.await_args.kwargs["embed"]
    assert edited_embed.description == "Saved"
    assert edited_embed.footer.text is None


@pytest.mark.asyncio
async def test_existing_embed_gets_brand_style_without_losing_its_content():
    interaction = interaction_stub()
    embed = discord.Embed(title="Results", description="Details")
    embed.set_footer(text="Custom footer")

    await send_embed(interaction, embed=embed)

    sent_embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert sent_embed.title == "Results"
    assert sent_embed.description == "Details"
    assert sent_embed.color.value == EMBED_COLOR
    assert sent_embed.footer.text == "Custom footer"
