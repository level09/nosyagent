"""The morning brief: today's calendar, what is still open, today's reminders."""

import logging
from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select
from stk.tasks import job, job_at
from stk.tasks.models import Job

from nosy.assistant import agenda, commitments, reminders
from nosy.assistant.models import Profile, is_active, local

log = logging.getLogger(__name__)


async def compose(session, profile: Profile, now: datetime) -> str:
    """The brief for the aware local time `now`."""
    zone, today = now.tzinfo, now.date()
    parts = [f"Good morning. {now:%A, %-d %B}."]

    if profile.calendar_url:
        try:
            lines = await agenda.day_of(profile.calendar_url, today, zone)
        except Exception as exc:
            # One unreadable calendar must not cost the user the rest. Only
            # the error's type is logged: its text can carry the private link.
            log.warning(
                "calendar read failed for user %s: %s",
                profile.user_id,
                type(exc).__name__,
            )
            lines = ["Your calendar could not be read today."]
        parts.append("Today\n" + "\n".join(lines or ["Nothing on the calendar."]))

    promised = await commitments.open_for(session, profile.user_id)
    if promised:
        rows = []
        for c in promised:
            due = c.due_at and local(c.due_at, zone)
            when = ""
            if due:
                when = (
                    f" (overdue since {due:%a %-d %b})"
                    if due.date() < today
                    else f" (due {due:%a %-d %b %H:%M})"
                )
            rows.append(f"- {c.text}{when}")
        parts.append("Still open\n" + "\n".join(rows))

    due_today = []
    for row in await reminders.pending(session, profile.user_id):
        at = datetime.fromisoformat(row.payload["at"]).astimezone(zone)
        if at.date() == today:
            due_today.append(f"- {at:%H:%M} {row.payload['message']}")
    if due_today:
        parts.append("Reminders\n" + "\n".join(due_today))

    return "\n\n".join(parts)


async def schedule(session, profile: Profile):
    """Make the queue match the profile: one queued brief, or none. The caller
    commits."""
    rows = await session.scalars(
        select(Job).where(Job.name == "morning_brief", Job.status == "queued")
    )
    for row in rows:
        if row.payload["user_id"] == profile.user_id:
            await session.delete(row)
    if not profile.brief_at:
        return
    zone = ZoneInfo(profile.timezone)
    now = datetime.now(zone)
    at = datetime.combine(now.date(), time.fromisoformat(profile.brief_at), zone)
    if at <= now:
        at = reminders.next_run(at, "daily", now)
    _queue(session, profile.user_id, at)


def _queue(session, user_id, at):
    session.add(job_at(at, "morning_brief", user_id=user_id, at=at.isoformat()))


@job
async def morning_brief(session, user_id, at):
    profile = await session.get(Profile, user_id)
    # Turned off since this run was queued: stop without queueing another.
    if profile is None or not profile.brief_at:
        return
    if not await is_active(session, user_id):
        return
    now = datetime.now(ZoneInfo(profile.timezone))
    session.add(
        Job(
            name="deliver",
            payload={"user_id": user_id, "text": await compose(session, profile, now)},
        )
    )
    # From the profile, not from `at`: a time changed while this ran wins,
    # and the clock time survives a daylight-saving change.
    await schedule(session, profile)
