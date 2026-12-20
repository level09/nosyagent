"""Assistant: the agent, its tools, the Telegram webhook and its commands."""

import logging

from nosy.assistant import cli
from nosy.assistant.events import bp_events
from nosy.assistant.telegram import bp_telegram
from nosy.assistant.views import bp_usage


def init_app(app):
    # Its INFO lines print every request URL, and Telegram's carry the bot token.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    app.register_blueprint(bp_telegram)
    app.register_blueprint(bp_usage)
    app.register_blueprint(bp_events)
    app.navigation.append(
        {"title": "Commitments", "icon": "ti ti-checklist", "to": "/commitments/"}
    )
    app.navigation.append(
        {"title": "Assistant", "icon": "ti ti-settings", "to": "/assistant/"}
    )
    app.navigation.append({"title": "Usage", "icon": "ti ti-coin", "to": "/usage/"})
    for command in (cli.chat, cli.link, cli.telegram_webhook):
        app.cli.add_command(command)
