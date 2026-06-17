"""Tests for cross-platform config-file location helpers."""

from __future__ import annotations

from pathlib import Path

from meta_ads import paths


def test_env_file_candidates_ordered_user_first() -> None:
    candidates = paths.env_file_candidates()
    assert candidates[0] == paths.user_env_file()
    # The repo-root .env is the lowest-priority fallback.
    assert candidates[-1] == paths.project_root() / ".env"
    assert all(isinstance(c, Path) for c in candidates)


def test_accounts_file_candidates_mirror_env_search() -> None:
    candidates = paths.accounts_file_candidates()
    assert candidates[0].name == paths.ACCOUNTS_FILE_NAME
    assert candidates[-1] == paths.project_root() / paths.ACCOUNTS_FILE_NAME


def test_user_config_dir_includes_app_name() -> None:
    assert paths.APP_DIR_NAME in str(paths.user_config_dir())


def test_claude_desktop_config_path_points_at_claude() -> None:
    assert "Claude" in str(paths.claude_desktop_config_path())
