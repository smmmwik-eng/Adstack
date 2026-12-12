from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from app.commands.update import UpdateConfirmationView


@pytest.mark.asyncio
async def test_confirm_completes_when_preview_message_was_deleted():
    not_found = discord.NotFound(
        SimpleNamespace(status=404, reason="Not Found", headers={}),
        {"message": "Unknown Message", "code": 10008},
    )
    owner = SimpleNamespace(send=AsyncMock())
    bot = SimpleNamespace(
        guilds=[SimpleNamespace(owner_id=1234)],
        get_user=Mock(return_value=owner),
        fetch_user=AsyncMock(),
    )
    interaction = SimpleNamespace(
        response=SimpleNamespace(
            defer=AsyncMock(),
            is_done=Mock(return_value=True),
        ),
        message=SimpleNamespace(edit=AsyncMock(side_effect=not_found)),
        followup=SimpleNamespace(send=AsyncMock()),
        client=SimpleNamespace(user=None),
        user=SimpleNamespace(id=5678),
    )
    view = UpdateConfirmationView(bot, discord.Embed(title="Update"))
    confirm_button = view.children[0]

    await confirm_button.callback(interaction)

    owner.send.assert_awaited_once()
    interaction.message.edit.assert_awaited_once_with(view=None)
    interaction.followup.send.assert_awaited_once()
    assert (
        interaction.followup.send.await_args.kwargs["embed"].description
        == "Update sent to 1 server owner(s); 0 DM(s) failed."
    )
