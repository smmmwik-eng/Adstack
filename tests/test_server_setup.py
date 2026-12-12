from types import SimpleNamespace

import pytest

from app.services.server_setup import CONFIG_TOGGLES, ConfigurationModal


@pytest.mark.asyncio
async def test_configuration_modal_labels_fit_discord_limit():
    setup_view = SimpleNamespace(
        blocked_words=[],
        blocked_domains=[],
        cooldown_seconds=30,
        toggles={name: True for name in CONFIG_TOGGLES},
        required_invite_code=None,
    )

    modal = ConfigurationModal(setup_view)

    assert all(1 <= len(item.label) <= 45 for item in modal.children)
