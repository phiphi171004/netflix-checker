#!/usr/bin/env python3
"""
Generate Netflix login links (NFToken) from YOUR cookie file.

Usage:
  python make_login_link.py cookies/my_account.txt
  python make_login_link.py cookies/my_account.txt --mode both
  python make_login_link.py cookies/my_account.txt --mode pc
  python make_login_link.py cookies/my_account.txt --mode mobile

Only use cookies from accounts you own.
"""

from __future__ import annotations

import argparse
import os
import sys

from checker.cookies import extract_cookie_bundles
from checker.nftoken import build_nftoken_links, create_nftoken


def main() -> int:
    parser = argparse.ArgumentParser(description="Create Netflix login links from cookie")
    parser.add_argument("cookie_file", help="Path to .txt / .json cookie file")
    parser.add_argument(
        "--mode",
        choices=("pc", "mobile", "both"),
        default="both",
        help="Which login link type to print (default: both)",
    )
    parser.add_argument(
        "--attempts",
        type=int,
        default=3,
        help="API retry attempts (default: 3)",
    )
    args = parser.parse_args()

    path = args.cookie_file
    if not os.path.isfile(path):
        print(f"File not found: {path}")
        return 1

    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        content = fh.read()

    bundles = extract_cookie_bundles(content)
    if not bundles:
        print("No valid Netflix cookies found (need NetflixId).")
        return 1

    print(f"Found {len(bundles)} cookie set(s) in {path}\n")

    any_ok = False
    for bundle in bundles:
        idx = bundle.get("index", 1)
        cookies = bundle["cookies"]
        print(f"=== Bundle {idx}/{bundle.get('total', 1)} ===")
        if "NetflixId" not in cookies:
            print("  Missing NetflixId — skip")
            continue

        data, err = create_nftoken(cookies, attempts=args.attempts)
        if not data:
            print(f"  Failed: {err}")
            continue

        any_ok = True
        print(f"  NFToken: {data['token']}")
        if data.get("expires_at_utc"):
            print(f"  Valid till (UTC): {data['expires_at_utc']}")
        for label, link in build_nftoken_links(data["token"], args.mode):
            print(f"  {label}: {link}")
        print("")

    if not any_ok:
        print("Could not create login link.")
        print("Tips:")
        print("  - Cookie must still be logged-in (not expired)")
        print("  - Export fresh cookies from browser while on netflix.com")
        print("  - Account must allow session / NFToken API access")
        return 2

    print("Open a link in browser (incognito recommended) to log in with this session.")
    print("Links expire — generate again if login fails.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nStopped.")
        raise SystemExit(130)
