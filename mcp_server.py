"""MCP server entrypoint: `uv run python mcp_server.py [--account ID]`.

Serves exactly one account. Two accounts mean two processes with two entries
in the MCP client's config: a single server would put finances belonging to
different people in one tool namespace.
"""

from __future__ import annotations

import argparse
import logging
import sys

import anyio

from myfinance.accounts import load_accounts
from myfinance.config import get_settings
from myfinance.presentation.mcp import run_stdio
from myfinance.presentation.telegram.composition import build_finance_registry


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Serve one account's finance tools over MCP (stdio)."
    )
    parser.add_argument(
        "--account",
        help=(
            "Account id from accounts.toml. Defaults to the first one. "
            "Omit accounts.toml entirely to use the plain .env settings."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # stdio is the protocol channel: logs must never touch stdout.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

    args = _parse_args(argv)
    settings = get_settings()
    if settings.accounts_file.exists():
        profiles = load_accounts(settings)
        if args.account is None:
            profile = profiles[0]
        else:
            matches = [item for item in profiles if item.id == args.account]
            if not matches:
                known = ", ".join(item.id for item in profiles)
                print(
                    f"Unknown account {args.account!r}. Known ids: {known}.",
                    file=sys.stderr,
                )
                return 2
            profile = matches[0]
        settings = profile.settings
        print(f"Serving account {profile.id}.", file=sys.stderr)
    elif args.account is not None:
        print(
            f"Missing {settings.accounts_file}, so --account cannot be used.",
            file=sys.stderr,
        )
        return 2

    anyio.run(run_stdio, build_finance_registry(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
