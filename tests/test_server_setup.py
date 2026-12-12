from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.services.server_setup as server_setup
from app.services.server_setup import (
    CONFIG_TOGGLES,
    RuleDetailsModal,
    RulesConfigurationView,
)


def setup_view():
    return SimpleNamespace(
        blocked_words=["spam"],
        blocked_domains=["example.com"],
        cooldown_seconds=30,
        toggles={name: True for name in CONFIG_TOGGLES},
        required_invite_code="invite123",
    )


@pytest.mark.asyncio
async def test_rules_menu_shows_current_toggles_and_details_only_for_enabled_rules():
    config = setup_view()
    view = RulesConfigurationView(config)
    selector = view.children[0]

    assert selector.min_values == 0
    assert selector.max_values == len(CONFIG_TOGGLES)
    assert all(option.default for option in selector.options)

    modal = RuleDetailsModal(
        config,
        {"require_specific_invite", "spam_protection"},
    )

    assert set(modal.inputs) == {"required_invite_code", "cooldown_seconds"}
    assert all(1 <= len(item.label) <= 45 for item in modal.children)


@pytest.mark.asyncio
async def test_rules_menu_prompts_for_details_after_enabling_dependent_settings():
    config = setup_view()
    view = RulesConfigurationView(config)
    selector = view.children[0]
    selector._values = ["require_specific_invite", "block_inappropriate"]
    interaction = SimpleNamespace(
        response=SimpleNamespace(send_modal=AsyncMock())
    )

    await selector.callback(interaction)

    interaction.response.send_modal.assert_awaited_once()
    modal = interaction.response.send_modal.await_args.args[0]
    assert set(modal.inputs) == {"required_invite_code", "blocked_words"}
    assert config.toggles == {name: True for name in CONFIG_TOGGLES}


@pytest.mark.asyncio
async def test_rules_menu_can_disable_all_settings_without_extra_inputs(monkeypatch):
    config = setup_view()
    view = RulesConfigurationView(config)
    view.children[0]._values = []
    interaction = SimpleNamespace()
    send_embed = AsyncMock()
    monkeypatch.setattr(server_setup, "send_embed", send_embed)

    await view.children[0].callback(interaction)

    assert config.toggles == {name: False for name in CONFIG_TOGGLES}
    send_embed.assert_awaited_once()


@pytest.mark.asyncio
async def test_rule_details_submit_stages_inputs_and_selected_toggles(monkeypatch):
    config = setup_view()
    enabled = {"require_specific_invite", "spam_protection", "block_external_links"}
    modal = RuleDetailsModal(config, enabled)
    modal.inputs["required_invite_code"]._value = "newcode"
    modal.inputs["cooldown_seconds"]._value = "45"
    modal.inputs["blocked_domains"]._value = "ads.example, links.example"
    send_embed = AsyncMock()
    monkeypatch.setattr(server_setup, "send_embed", send_embed)
    interaction = SimpleNamespace(user=SimpleNamespace(id=1))

    await modal.on_submit(interaction)

    assert config.toggles == {
        name: name in enabled for name in CONFIG_TOGGLES
    }
    assert config.required_invite_code == "newcode"
    assert config.cooldown_seconds == 45
    assert config.blocked_domains == ["ads.example", "links.example"]
    send_embed.assert_awaited_once()
