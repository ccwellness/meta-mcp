"""Live connectivity smoke check against the real Meta Marketing API.

NOT a unit test — this makes real Graph API calls and requires a configured ``.env`` (access
tokens) plus ``accounts.toml``. Run it manually to confirm credentials, account access, and
Insights connectivity end to end:

    python live_smoke.py [account_name]

It lists configured accounts, then fetches a recent account-totals report for the chosen
account (or the single/default account). Prints a redacted summary; never prints tokens.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta

from meta_ads.config import load_config, validate_config
from meta_ads.errors import MetaAdsServiceError
from meta_ads.logging import configure_stderr_logging
from server import build_service


def _recent_range(days: int = 7) -> tuple[str, str]:
    """Return an inclusive (start, end) ISO range covering the last ``days`` days."""
    end = date.today()
    start = end - timedelta(days=days)
    return (start.isoformat(), end.isoformat())


def main() -> int:
    """Run the live smoke check; return a process exit code (0 ok, 1 failure)."""
    configure_stderr_logging()
    cfg = load_config()
    validate_config(cfg)
    service = build_service(cfg)

    accounts = service.list_accounts().to_dict()["data"]["accounts"]
    print(f"Configured accounts: {[a['name'] for a in accounts]}")
    if not accounts:
        print("No accounts configured; add an entry to accounts.toml.")
        return 1

    account = sys.argv[1] if len(sys.argv) > 1 else None
    start, end = _recent_range()
    print(f"Fetching account totals for {account or accounts[0]['name']} ({start}..{end}) ...")
    try:
        result = service.get_account_totals(account, start, end).to_dict()
    except MetaAdsServiceError as exc:
        print(f"FAILED [{exc.code}]: {exc.message}")
        return 1

    print(f"  currency : {result['metadata']['currency']}")
    print(f"  spend    : {result['data']['spend']}")
    print(f"  conversions: {result['data']['conversions']}  roas: {result['data']['roas']}")
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
