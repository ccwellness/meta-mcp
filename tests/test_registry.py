"""Tests for the canonical-name account registry and resolution rules."""

from __future__ import annotations

import pytest

from meta_ads.errors import MetaAdsServiceError
from meta_ads.registry import build_registry


def _manifest() -> dict:
    return {
        "acme": {
            "account_id": "act_1234567890",
            "token_env": "META_ACME_TOKEN",
            "conversion_action": "offsite_conversion.fb_pixel_purchase",
            "label": "Acme Storefront",
        }
    }


def test_build_registry_resolves_token_and_fields() -> None:
    registry = build_registry(_manifest(), {"META_ACME_TOKEN": "tok"})
    acct = registry.accounts["acme"]
    assert acct.account_id == "act_1234567890"
    assert acct.access_token == "tok"
    assert acct.conversion_action == "offsite_conversion.fb_pixel_purchase"
    assert acct.label == "Acme Storefront"


def test_build_registry_normalizes_bare_digit_account_id() -> None:
    manifest = {"acme": {"account_id": "1234567890", "token_env": "T"}}
    registry = build_registry(manifest, {"T": "tok"})
    assert registry.accounts["acme"].account_id == "act_1234567890"


def test_build_registry_label_defaults_to_name() -> None:
    manifest = {"acme": {"account_id": "act_1", "token_env": "T"}}
    registry = build_registry(manifest, {"T": "tok"})
    assert registry.accounts["acme"].label == "acme"
    assert registry.accounts["acme"].conversion_action is None


def test_build_registry_rejects_missing_account_id() -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        build_registry({"acme": {"token_env": "T"}}, {"T": "tok"})
    assert exc.value.code == "CONFIG_ERROR"


def test_build_registry_rejects_bad_account_id() -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        build_registry({"acme": {"account_id": "abc", "token_env": "T"}}, {"T": "tok"})
    assert exc.value.code == "CONFIG_ERROR"


def test_build_registry_rejects_missing_token_env() -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        build_registry({"acme": {"account_id": "act_1"}}, {})
    assert exc.value.code == "CONFIG_ERROR"


def test_build_registry_rejects_unset_token() -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        build_registry({"acme": {"account_id": "act_1", "token_env": "MISSING"}}, {})
    assert exc.value.code == "CONFIG_ERROR"


def test_build_registry_rejects_invalid_name() -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        build_registry({"bad name": {"account_id": "act_1", "token_env": "T"}}, {"T": "tok"})
    assert exc.value.code == "CONFIG_ERROR"


def test_labels_expose_only_name_and_label(multi_account_registry) -> None:
    labels = multi_account_registry.labels()
    assert labels == [
        {"name": "acme", "label": "Acme Storefront"},
        {"name": "beta", "label": "Beta Shop"},
    ]
    # No token or account_id material in the listing surface.
    flat = str(labels)
    assert "act_" not in flat
    assert "EAAG" not in flat


def test_resolve_default_single_account(single_account_registry) -> None:
    acct = single_account_registry.resolve(None)
    assert acct.name == "acme"


def test_resolve_default_multi_account_is_ambiguous(multi_account_registry) -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        multi_account_registry.resolve(None)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert exc.value.details == {"available_accounts": ["acme", "beta"]}


def test_resolve_default_empty_is_config_error(empty_registry) -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        empty_registry.resolve(None)
    assert exc.value.code == "CONFIG_ERROR"


def test_resolve_unknown_name_lists_available(multi_account_registry) -> None:
    with pytest.raises(MetaAdsServiceError) as exc:
        multi_account_registry.resolve("ghost")
    assert exc.value.code == "UNKNOWN_ACCOUNT"
    assert exc.value.details == {"available_accounts": ["acme", "beta"]}


def test_resolve_named_account(multi_account_registry) -> None:
    assert multi_account_registry.resolve("beta").name == "beta"
