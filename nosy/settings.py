import os

import stk


class Config(stk.Config):
    APP_NAME = os.environ.get("APP_NAME", "Nosy")
    APP_TAGLINE = os.environ.get("APP_TAGLINE", "The assistant that remembers.")
    APP_DESCRIPTION = os.environ.get(
        "APP_DESCRIPTION",
        "A personal assistant with a memory you can read, correct and delete.",
    )

    # The model that answers. Sonnet was the choice in the previous NosyAgent.
    NOSY_MODEL = os.environ.get("NOSY_MODEL", "claude-sonnet-5-5")
    TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    # Telegram echoes this in a header on every webhook call; it is how the
    # webhook knows the caller is Telegram.
    TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")

    # USD per million tokens for NOSY_MODEL, and per web search. Sonnet 5.5
    # rates with 5-minute cache writes, from
    # https://platform.claude.com/docs/en/about-claude/pricing
    # checked 2026-12-20. Change these together with NOSY_MODEL.
    NOSY_PRICES = {
        "input": 2.00,
        "cache_write": 2.50,
        "cached": 0.10,
        "output": 10.00,
        "search": 0.01,
    }
