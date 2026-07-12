#!/usr/bin/env python3
"""
Netflix Account Checker — clean rewrite for testing YOUR own account cookies.

Only use cookies from accounts you own or are authorized to access.
"""

from __future__ import annotations

import os
import sys

from checker.config import load_config, print_config_summary
from checker.runner import BANNER, check_cookies, create_base_folders
from checker.utils import clear_screen


def main() -> None:
    create_base_folders()
    config, config_source = load_config()

    clear_screen()
    print(BANNER)
    print("-" * 72)
    print("  Personal use only: put YOUR Netflix cookie files into cookies/")
    print("  Supported formats: Netscape .txt  |  JSON .json  |  raw NetflixId=...")
    print("-" * 72)
    print("")
    print_config_summary(config, config_source)

    cookies_folder = "cookies"
    initial = [
        f
        for f in os.listdir(cookies_folder)
        if not f.startswith(".") and f.lower().endswith((".txt", ".json"))
    ]
    if not initial:
        print("No cookies found in cookies/")
        print("")
        print("How to export your own cookies (examples):")
        print("  1. Log into netflix.com in your browser")
        print("  2. Use a cookie export extension (EditThisCookie / Cookie-Editor)")
        print("  3. Export as Netscape or JSON and save under cookies/")
        print("  4. Required cookie name: NetflixId  (SecureNetflixId optional)")
        print("")
        input("Press Enter to exit...")
        return

    print(f"Found {len(initial)} cookie file(s) in cookies/")
    print("Press Enter to start checking...")
    input()

    try:
        raw = input("Threads (default 10, max 100): ").strip()
        num_threads = int(raw) if raw else 10
        if num_threads < 1 or num_threads > 100:
            raise ValueError
    except ValueError:
        print("Invalid input, using 10 threads")
        num_threads = 10

    check_cookies(num_threads, config)
    input("\nPress Enter to exit...\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped by user.")
        sys.exit(0)
