"""Telegram: the webhook that receives messages and the calls that answer."""

import hmac
import logging
import secrets

import httpx2
import stk.extensions as ext
from chatgpt_md_converter import telegram_format
from quart import Blueprint, current_app, request
from sqlalchemy import select
from stk.security import csrf_exempt
from stk.tasks import job, run_in_background

from nosy.assistant import commitments
from nosy.assistant.agent import reply
from nosy.assistant.models import Commitment, Profile, is_active
from nosy.assistant.tools import LABELS

log = logging.getLogger(__name__)

bp_telegram = Blueprint("telegram", __name__)

API = "https://api.telegram.org"
LIMIT = 4000  # Telegram refuses messages over 4096 characters
DRAFT_STEP = 40  # characters between draft updates, to stay under rate limits


class TelegramError(Exception):
    pass


async def call(method, **params):
    """One Bot API call. Raises TelegramError with Telegram's own reason."""
    token = current_app.config["TELEGRAM_BOT_TOKEN"]
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.post(f"{API}/bot{token}/{method}", json=params)
    data = response.json()
    if not data.get("ok"):
        raise TelegramError(f"{method}: {data.get('description')}")
    return data["result"]


async def download(file_id) -> bytes:
    token = current_app.config["TELEGRAM_BOT_TOKEN"]
    file = await call("getFile", file_id=file_id)
    async with httpx2.AsyncClient(timeout=60) as http:
        response = await http.get(f"{API}/file/bot{token}/{file['file_path']}")
    if response.is_error:
        # Not raise_for_status: its message carries the URL, and so the token.
        raise TelegramError(f"file download failed: {response.status_code}")
    return response.content


def chunks(text, limit=LIMIT):
    """Split on paragraphs so no piece passes Telegram's size limit."""
    pieces, current = [], ""
    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            pieces.append(current)
        while len(block) > limit:
            pieces.append(block[:limit])
            block = block[limit:]
        current = block
    if current:
        pieces.append(current)
    return pieces


async def send(chat_id, text):
    """Send as formatted text; a piece Telegram cannot parse goes as plain text."""
    for piece in chunks(text):
        try:
            await call(
                "sendMessage",
                chat_id=chat_id,
                text=telegram_format(piece),
                parse_mode="HTML",
            )
        except TelegramError as exc:
            log.warning("formatted send refused (%s); sending plain text", exc)
            await call("sendMessage", chat_id=chat_id, text=piece)


@job
async def deliver(session, user_id, text):
    """Send `text` to the user's chat. Its own job, so a Telegram outage
    retries the delivery alone and not the work that produced the text."""
    if not await is_active(session, user_id):
        return
    profile = await session.get(Profile, user_id)
    if profile is None or profile.telegram_chat_id is None:
        raise RuntimeError(f"user {user_id} has no linked Telegram chat")
    await send(profile.telegram_chat_id, text)


def _private(chat) -> bool:
    # In a group every member could talk to the owner's assistant.
    return (chat or {}).get("type") == "private"


async def _linked(session, chat_id):
    """The profile linked to this chat, if its account is still active."""
    profile = await session.scalar(
        select(Profile).where(Profile.telegram_chat_id == chat_id)
    )
    if profile and await is_active(session, profile.user_id):
        return profile
    return None


async def handle(app, user_id, chat_id, message):
    """Answer one Telegram message. Runs after the webhook has returned."""
    async with app.app_context():
        text = message.get("text") or message.get("caption") or ""
        image = None
        if photo := message.get("photo"):
            image = await download(photo[-1]["file_id"])  # last is the largest
            text = text or "What is in this image?"
        if not text:
            return

        draft_id = secrets.randbelow(2**31 - 1) + 1
        shown = 0

        async def draft(body):
            # Drafts are a progress display; one that fails must not cost the answer.
            try:
                await call(
                    "sendMessageDraft", chat_id=chat_id, draft_id=draft_id, text=body
                )
            except (TelegramError, httpx2.HTTPError) as exc:
                log.debug("draft skipped: %s", exc)

        async def on_text(so_far):
            nonlocal shown
            if len(so_far) - shown >= DRAFT_STEP or len(so_far) < shown:
                shown = len(so_far)
                await draft(so_far[:LIMIT])

        async def on_tool(name):
            await draft(LABELS.get(name, name) + "...")

        try:
            answer = await reply(
                user_id, text, image=image, on_text=on_text, on_tool=on_tool
            )
        except Exception:
            log.exception("reply failed for user %s", user_id)
            answer = "Something went wrong on my side. Please send that again."
        await send(chat_id, answer)


@bp_telegram.post("/telegram/webhook")
@csrf_exempt
async def webhook():
    secret = current_app.config["TELEGRAM_WEBHOOK_SECRET"]
    given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
        return "", 403

    update = (await request.get_json()) or {}
    if tap := update.get("callback_query"):
        await _tapped(tap)
        return ""
    message = update.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    if chat_id is None or not _private(message.get("chat")):
        return ""

    async with ext.async_session_factory() as session:
        profile = await _linked(session, chat_id)
    app = current_app._get_current_object()
    if profile is None:
        # A chat nobody linked gets its id and nothing else, whatever it sent:
        # someone returning to an old bot chat has no Start button to press.
        log.info("message from unlinked chat %s", chat_id)
        await run_in_background(_greet(app, chat_id))
        return ""

    # Answer after returning: Telegram resends an update that is not
    # acknowledged quickly, and a reply can take a minute.
    await run_in_background(handle(app, profile.user_id, chat_id, message))
    return ""


async def _tapped(tap):
    """A button under a commitment check: apply it for the chat's own user."""
    chat = (tap.get("message") or {}).get("chat")
    chat_id = (chat or {}).get("id")
    kind, _, rest = (tap.get("data") or "").partition(":")
    commitment_id, _, choice = rest.partition(":")
    line = None
    known = kind == "c" and commitment_id.isdigit() and choice in commitments.ANSWERS
    if known and _private(chat):
        async with ext.async_session_factory() as session:
            owner = await _linked(session, chat_id)
            row = owner and await session.scalar(
                select(Commitment).where(
                    Commitment.id == int(commitment_id),
                    Commitment.status == "open",
                    Commitment.user_id == owner.user_id,
                )
            )
            if row:
                line = commitments.answer(session, row, choice)
                await session.commit()
    # Always answer the tap, or Telegram leaves the button spinning.
    await call("answerCallbackQuery", callback_query_id=tap["id"])
    if line:
        await call(
            "editMessageText",
            chat_id=chat_id,
            message_id=tap["message"]["message_id"],
            text=line,
        )


async def _greet(app, chat_id):
    async with app.app_context():
        await call(
            "sendMessage",
            chat_id=chat_id,
            text=f"This chat is not linked yet. Its id is {chat_id}.\n"
            f"Link it on the server with: stk link <your email> {chat_id}",
        )
