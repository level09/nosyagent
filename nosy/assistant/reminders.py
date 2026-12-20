"""Reminders and routines. Each is a durable stk job, so the queue is the only
record: no reminder table to drift from it."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from stk.tasks import job, job_at
from stk.tasks.models import Job

from nosy.assistant.models import Profile, is_active

REPEATS = ("none", "daily", "weekdays", "weekly")


def next_run(at: datetime, repeat: str, now: datetime) -> datetime:
    """The first run after `now`, stepping in local time so 09:00 stays 09:00
    across a clock change. A worker that was down skips the runs it missed."""
    step = timedelta(days=7 if repeat == "weekly" else 1)
    while True:
        at += step
        if at > now and not (repeat == "weekdays" and at.weekday() >= 5):
            return at


def schedule(session, user_id: int, message: str, at: datetime, repeat="none"):
    """Queue a reminder for the aware datetime `at`. The caller commits."""
    row = job_at(
        at,
        "send_reminder",
        user_id=user_id,
        message=message,
        at=at.isoformat(),
        repeat=repeat,
    )
    session.add(row)
    return row


async def pending(session, user_id: int) -> list[Job]:
    rows = await session.scalars(
        select(Job)
        .where(Job.name == "send_reminder", Job.status == "queued")
        .order_by(Job.run_after)
    )
    return [row for row in rows if row.payload["user_id"] == user_id]


@job
async def send_reminder(session, user_id, message, at, repeat="none"):
    profile = await session.get(Profile, user_id)
    if profile is None or not await is_active(session, user_id):
        return
    # Delivery is its own job and the next run is queued beside it, all in
    # this job's session: a Telegram outage retries the one message and
    # cannot end the routine, and a retried attempt cannot queue twice.
    session.add(
        Job(
            name="deliver", payload={"user_id": user_id, "text": f"Reminder: {message}"}
        )
    )
    if repeat != "none":
        zone = ZoneInfo(profile.timezone)
        due = datetime.fromisoformat(at).astimezone(zone)
        schedule(
            session, user_id, message, next_run(due, repeat, datetime.now(zone)), repeat
        )
