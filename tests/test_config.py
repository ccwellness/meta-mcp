"""Tests for environment configuration loading and fail-fast validation."""

from __future__ import annotations

import pytest

from meta_ads.config import load_config, validate_config
from meta_ads.errors import MetaAdsServiceError


def test_load_config_defaults_when_env_empty() -> None:
    cfg = load_config(env={})
    assert cfg.graph_version == "v23.0"
    assert cfg.base_url == "https://graph.facebook.com"
    assert cfg.rest_host == "127.0.0.1"
    assert cfg.rest_port == 8080
    assert cfg.max_retries == 3
    assert cfg.async_poll_attempts == 20
    assert cfg.rest_api_key is None
    # accounts_file is discovered from disk (env-independent), so it is either unset or the
    # auto-discovered manifest — not asserted here; registry tests cover manifest handling.


def test_load_config_reads_overrides() -> None:
    cfg = load_config(
        env={
            "META_GRAPH_VERSION": "v24.0",
            "META_BASE_URL": "https://graph.example.com/",
            "REST_API_KEY": "secret",
            "REST_PORT": "9000",
            "META_MAX_RETRIES": "5",
            "META_ASYNC_POLL_ATTEMPTS": "7",
        }
    )
    assert cfg.graph_version == "v24.0"
    # base_url has its trailing slash stripped so the client can join paths cleanly.
    assert cfg.base_url == "https://graph.example.com"
    assert cfg.rest_api_key == "secret"
    assert cfg.rest_port == 9000
    assert cfg.max_retries == 5
    assert cfg.async_poll_attempts == 7


def test_load_config_rejects_non_integer() -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        load_config(env={"REST_PORT": "not-a-number"})
    assert exc.value.code == "CONFIG_ERROR"


def test_validate_config_passes_for_valid(fake_cfg) -> None:
    # Should not raise.
    validate_config(fake_cfg)


def test_validate_config_requires_rest_key_when_asked(fake_cfg) -> None:
    cfg = load_config(env={})  # rest_api_key is None
    with pytest.raises(MetaAdsServiceError) as exc:
        validate_config(cfg, require_rest=True)
    assert exc.value.code == "CONFIG_ERROR"


def test_validate_config_rejects_negative_retries() -> None:
    cfg = load_config(env={"META_MAX_RETRIES": "-1"})
    with pytest.raises(MetaAdsServiceError) as exc:
        validate_config(cfg)
    assert exc.value.code == "CONFIG_ERROR"


def test_validate_config_rejects_zero_poll_attempts() -> None:
    cfg = load_config(env={"META_ASYNC_POLL_ATTEMPTS": "0"})
    with pytest.raises(MetaAdsServiceError) as exc:
        validate_config(cfg)
    assert exc.value.code == "CONFIG_ERROR"
