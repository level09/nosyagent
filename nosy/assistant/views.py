"""The signed-in user's own pages: assistant settings and what it costs."""

from datetime import time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from quart import Blueprint, current_app, g, render_template, request
from quart_security import auth_required, current_user
from sqlalchemy import func, select, update

from nosy.assistant import brief, commitments, events
from nosy.assistant.models import Commitment, Exchange, Profile, local, utcnow

bp_usage = Blueprint("usage", __name__)

DAYS = 30


@bp_usage.before_request
@auth_required("session")
async def before_request():
    pass


def cost(row, prices) -> float:
    """USD for a row of token sums. input_tokens excludes cached and written."""
    return (
        row.input * prices["input"]
        + row.cache_write * prices["cache_write"]
        + row.cached * prices["cached"]
        + row.output * prices["output"]
    ) / 1_000_000 + row.searches * prices["search"]


@bp_usage.get("/usage/")
async def usage_page():
    return await render_template("assistant/usage.html")


@bp_usage.get("/api/usage")
async def api_usage():
    day = func.date(Exchange.created_at)
    rows = (
        await g.db_session.execute(
            select(
                day.label("day"),
                func.count().label("messages"),
                func.sum(Exchange.input_tokens).label("input"),
                func.sum(Exchange.cache_write_tokens).label("cache_write"),
                func.sum(Exchange.cached_tokens).label("cached"),
                func.sum(Exchange.output_tokens).label("output"),
                func.sum(Exchange.searches).label("searches"),
            )
            .where(
                Exchange.user_id == current_user.id,
                Exchange.created_at >= utcnow() - timedelta(days=DAYS),
            )
            .group_by(day)
            .order_by(day.desc())
        )
    ).all()
    prices = current_app.config["NOSY_PRICES"]
    days = [
        {
            "day": str(r.day),
            "messages": r.messages,
            "input": r.input + r.cache_write,
            "cached": r.cached,
            "output": r.output,
            "searches": r.searches,
            "cost": round(cost(r, prices), 4),
        }
        for r in rows
    ]
    return {
        "days": days,
        "messages": sum(d["messages"] for d in days),
        "cost": round(sum(d["cost"] for d in days), 4),
        "window": DAYS,
        "model": current_app.config["NOSY_MODEL"],
    }


async def _profile():
    profile = await g.db_session.get(Profile, current_user.id)
    if profile is None:
        profile = Profile(user_id=current_user.id)
        g.db_session.add(profile)
    return profile


def _settings(profile):
    return {
        "timezone": profile.timezone if profile else "UTC",
        "brief_at": (profile.brief_at if profile else None) or "",
        "calendar_url": (profile.calendar_url if profile else None) or "",
        "telegram_linked": bool(profile and profile.telegram_chat_id),
        "events_token_set": bool(profile and profile.events_token_hash),
    }


@bp_usage.get("/assistant/")
async def assistant_page():
    return await render_template("assistant/settings.html")


@bp_usage.get("/api/assistant")
async def api_assistant():
    return _settings(await g.db_session.get(Profile, current_user.id))


@bp_usage.post("/api/assistant")
async def api_assistant_save():
    item = ((await request.get_json()) or {}).get("item") or {}
    zone = str(item.get("timezone") or "").strip()
    at = str(item.get("brief_at") or "").strip()
    url = str(item.get("calendar_url") or "").strip()
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        return {"message": "Unknown time zone. Use a name like Europe/Berlin."}, 400
    if at:
        try:
            at = time.fromisoformat(at).strftime("%H:%M")
        except ValueError:
            return {"message": "Brief time must look like 07:30."}, 400
    if url and not url.startswith(("https://", "webcal://")):
        return {"message": "The calendar link must start with https://"}, 400

    profile = await _profile()
    profile.timezone, profile.brief_at, profile.calendar_url = (
        zone,
        at or None,
        url or None,
    )
    await brief.schedule(g.db_session, profile)
    await g.db_session.commit()
    return {"message": "Saved.", "item": _settings(profile)}


@bp_usage.post("/api/assistant/token")
async def api_assistant_token():
    """Make a new automation token, replacing any old one. Shown this once."""
    profile = await _profile()
    token = events.new_token()
    profile.events_token_hash = events.digest(token)
    await g.db_session.commit()
    return {"token": token}


@bp_usage.delete("/api/assistant/token")
async def api_assistant_token_revoke():
    profile = await _profile()
    profile.events_token_hash = None
    await g.db_session.commit()
    return {"message": "Token revoked."}


@bp_usage.get("/commitments/")
async def commitments_page():
    return await render_template("assistant/commitments.html")


@bp_usage.get("/api/commitments")
async def api_commitments():
    profile = await g.db_session.get(Profile, current_user.id)
    zone = ZoneInfo(profile.timezone if profile else "UTC")
    rows = await g.db_session.scalars(
        select(Commitment)
        .where(Commitment.user_id == current_user.id)
        # Open ones first, then the latest closed.
        .order_by(Commitment.status != "open", Commitment.id.desc())
        .limit(100)
    )
    return {
        "items": [
            {
                "id": c.id,
                "text": c.text,
                "status": c.status,
                "due": f"{local(c.due_at, zone):%a %Y-%m-%d %H:%M}" if c.due_at else "",
            }
            for c in rows
        ]
    }


@bp_usage.post("/api/commitment/<int:id>")
async def api_commitment_close(id):
    choice = ((await request.get_json()) or {}).get("status")
    if choice not in ("done", "dropped"):
        return {"message": "status must be done or dropped"}, 400
    row = await g.db_session.get(Commitment, id)
    if row is None or row.user_id != current_user.id or row.status != "open":
        return {"message": "Not found"}, 404
    commitments.answer(g.db_session, row, choice)
    await g.db_session.commit()
    return {"message": "Closed."}


@bp_usage.post("/api/assistant/history/clear")
async def api_assistant_history_clear():
    """Blank the stored conversation, so nothing said earlier reaches the model
    again. Token counts stay for the usage page."""
    await g.db_session.execute(
        update(Exchange)
        .where(Exchange.user_id == current_user.id)
        .values(user_text="", reply="")
    )
    await g.db_session.commit()
    return {"message": "Conversation history cleared."}
