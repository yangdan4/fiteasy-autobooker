"""Environment-backed configuration (secrets + static defaults).

Runtime-editable *preferences* live in preferences.json (see bot/github_state.py);
this module only holds credentials and the target shop.
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()


class Config:
    # --- target site / credentials ---
    BASE_URL: str = os.getenv("FITEASY_BASE_URL", "https://join.fiteasy.jp").rstrip("/")
    EMAIL: str = os.getenv("FITEASY_EMAIL", "")
    PASSWORD: str = os.getenv("FITEASY_PASSWORD", "")
    SHOP_SLUG: str = os.getenv("FITEASY_SHOP_SLUG", "sauna60-room")
    SHOP_ID: str = os.getenv("FITEASY_SHOP_ID", "230")

    # --- selector overrides (optional) ---
    SLOT_FORM_SELECTOR: str = os.getenv("SLOT_FORM_SELECTOR", "").strip()
    CANCEL_FORM_SELECTOR: str = os.getenv("CANCEL_FORM_SELECTOR", "").strip()


config = Config()
