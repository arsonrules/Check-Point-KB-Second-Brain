#!/usr/bin/env python3
"""Stand-in for auth_fetch.py: $FAKE_AUTH=expired -> exit 3 (no login window); otherwise behaves like fake_archive.py."""
import os
import runpy
import sys

if os.environ.get("FAKE_AUTH") == "expired":
    sys.exit(3)
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_archive.py"), run_name="__main__")
