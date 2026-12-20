"""Commands: talk to the assistant in a terminal, link Telegram, set the webhook."""

import click
import stk.extensions as ext
from sqlalchemy import select
from stk.cli.base import cli_app, run_async
from stk.user.models import User

from nosy.assistant.models import Profile


async def _user(session, email):
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        raise click.ClickException(f"No user with email {email}")
    return user


async def _profile(session, user_id):
    profile = await session.get(Profile, user_id)
    if profile is None:
        profile = Profile(user_id=user_id)
        session.add(profile)
    return profile


@click.command("chat")
@click.argument("email")
@click.argument("message", required=False)
def chat(email, message):
    """Talk to the assistant as EMAIL. One MESSAGE, or a prompt without it."""
    from nosy.assistant.agent import reply

    app = cli_app()

    async def _run():
        async with app.app_context():
            async with ext.async_session_factory() as session:
                user_id = (await _user(session, email)).id

            async def on_tool(name):
                click.secho(f"  [{name}]", dim=True)

            if message:
                click.echo(await reply(user_id, message, on_tool=on_tool))
                return
            while True:
                try:
                    text = input("you> ").strip()
                except (EOFError, KeyboardInterrupt):
                    return
                if text:
                    click.echo(await reply(user_id, text, on_tool=on_tool))

    run_async(_run())


@click.command("link")
@click.argument("email")
@click.argument("chat_id", type=int)
@click.option("--timezone", help="IANA zone, e.g. Europe/Berlin.")
def link(email, chat_id, timezone):
    """Let Telegram chat CHAT_ID talk to the assistant as EMAIL."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    if timezone:
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise click.BadParameter(f"unknown time zone {timezone}") from exc
    if chat_id <= 0:
        # Group ids are negative; in a group every member could use the assistant.
        raise click.BadParameter(
            "only a private chat can be linked", param_hint="CHAT_ID"
        )
    app = cli_app()

    async def _run():
        async with app.app_context(), ext.async_session_factory() as session:
            profile = await _profile(session, (await _user(session, email)).id)
            profile.telegram_chat_id = chat_id
            if timezone:
                profile.timezone = timezone
            await session.commit()

    run_async(_run())
    click.echo(f"Linked chat {chat_id} to {email}.")


@click.command("telegram-webhook")
@click.argument("url")
def telegram_webhook(url):
    """Tell Telegram to deliver updates to URL (https://host/telegram/webhook)."""
    from nosy.assistant.telegram import call

    app = cli_app()
    if not app.config["TELEGRAM_WEBHOOK_SECRET"]:
        raise click.ClickException("Set TELEGRAM_WEBHOOK_SECRET in .env first.")

    async def _run():
        async with app.app_context():
            await call(
                "setWebhook",
                url=url,
                secret_token=app.config["TELEGRAM_WEBHOOK_SECRET"],
                allowed_updates=["message", "callback_query"],
            )

    run_async(_run())
    click.echo(f"Telegram now delivers to {url}")
