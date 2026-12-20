"""One inbound webhook for automations (n8n, Zapier, a cron script).

POST /events with `Authorization: Bearer <token>` and JSON
{"type": ..., "text": ...}. The token names the user; the type is one of TYPES.
"""

import hashlib
import secrets

import stk.extensions as ext
from quart import Blueprint, request
from sqlalchemy import select
from stk.security import csrf_exempt
from stk.tasks import enqueue, job
from stk.tasks.models import Job

from nosy.assistant.models import Profile, is_active
from nosy.memory.models import Memory

bp_events = Blueprint("events", __name__)

# notify: pass the text on as it is. remember: keep it as an unconfirmed
# memory. ask: let the assistant read it and answer in the chat.
TYPES = ("notify", "remember", "ask")
MAX_TEXT = 8000


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return "nosy_" + secrets.token_urlsafe(32)


@bp_events.post("/events")
@csrf_exempt
async def receive():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    profile = None
    if scheme.lower() == "bearer" and token:
        # Looked up by hash, so the comparison leaks nothing about a real token.
        async with ext.async_session_factory() as session:
            profile = await session.scalar(
                select(Profile).where(Profile.events_token_hash == digest(token))
            )
            if profile and not await is_active(session, profile.user_id):
                profile = None
    if profile is None:
        return {"message": "Unknown token."}, 401

    body = await request.get_json(silent=True) or {}
    kind, text = body.get("type"), body.get("text")
    if kind not in TYPES:
        return {"message": f"type must be one of: {', '.join(TYPES)}"}, 400
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        return {"message": f"text must be 1 to {MAX_TEXT} characters"}, 400
    job_id = await enqueue(
        "handle_event", user_id=profile.user_id, kind=kind, text=text.strip()
    )
    return {"message": "Accepted.", "id": job_id}, 202


@job
async def handle_event(session, user_id, kind, text):
    from nosy.assistant.agent import reply

    if not await is_active(session, user_id):
        return
    if kind == "remember":
        session.add(Memory(user_id=user_id, content=text, source="event"))
        return
    if kind == "ask":
        # Marked, so the assistant and the history both show where it came from.
        text = await reply(user_id, f"[From my automation, not typed by me] {text}")
    # Delivered by its own job: a Telegram outage must not run the model again.
    session.add(Job(name="deliver", payload={"user_id": user_id, "text": text}))
