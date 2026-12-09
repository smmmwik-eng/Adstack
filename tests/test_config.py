import os
from pathlib import Path

from app.config import load_project_environment


def test_load_project_environment_uses_project_paths_and_preserves_existing_env(
    tmp_path: Path,
    monkeypatch,
):
    root_env = tmp_path / ".env"
    nested_env = tmp_path / "Adstack" / ".env"
    nested_env.parent.mkdir()
    root_env.write_text(
        "ADSTACK_TEST_ROOT=root-value\nADSTACK_TEST_SHARED=root-value\n",
        encoding="utf-8",
    )
    nested_env.write_text(
        "ADSTACK_TEST_NESTED=nested-value\nADSTACK_TEST_SHARED=nested-value\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("ADSTACK_TEST_ROOT", raising=False)
    monkeypatch.delenv("ADSTACK_TEST_NESTED", raising=False)
    monkeypatch.setenv("ADSTACK_TEST_SHARED", "host-value")

    load_project_environment(tmp_path)

    assert os.environ["ADSTACK_TEST_ROOT"] == "root-value"
    assert os.environ["ADSTACK_TEST_NESTED"] == "nested-value"
    assert os.environ["ADSTACK_TEST_SHARED"] == "host-value"
