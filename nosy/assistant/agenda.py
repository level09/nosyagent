"""Read a day from the user's calendar, given as a private iCal link."""

import asyncio
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import recurring_ical_events
from stk.utils.netguard import fetch

MAX_BYTES = 10 * 1024 * 1024
PARSE_SECONDS = 15


def events(ics: bytes, day: date, zone: ZoneInfo) -> list[str]:
    """The day's events in the user's zone, all-day first, then by start."""
    start = datetime.combine(day, time.min, tzinfo=zone)
    found = []
    for event in recurring_ical_events.of(ics, skip_bad_series=True).between(
        start, start + timedelta(days=1)
    ):
        title = str(event.get("SUMMARY") or "Busy")
        if place := event.get("LOCATION"):
            title += f" ({place})"
        begins = event["DTSTART"].dt
        if not isinstance(begins, datetime):
            found.append((time.min, f"All day: {title}"))
            continue
        begins = _in(begins, zone)
        ends = event.get("DTEND")
        until = f"-{_in(ends.dt, zone):%H:%M}" if ends else ""
        # One that began on an earlier day sorts first and shows its real start.
        found.append(
            (
                begins.time() if begins.date() == day else time.min,
                f"{begins:%H:%M}{until} {title}",
            )
        )
    return [line for _, line in sorted(found)]


def _in(when: datetime, zone: ZoneInfo) -> datetime:
    # A time with no zone is "floating": it means that clock time wherever
    # the user is, not the server's.
    return when.replace(tzinfo=zone) if when.tzinfo is None else when.astimezone(zone)


async def day_of(url: str, day: date, zone: ZoneInfo) -> list[str]:
    # Calendar apps hand the link out as webcal://, which is https.
    if url.startswith("webcal://"):
        url = "https://" + url.removeprefix("webcal://")
    response, _ = await fetch(url, max_bytes=MAX_BYTES)
    if response.is_error:
        # Not raise_for_status: its message carries the private link.
        raise OSError(f"calendar answered {response.status_code}")
    # Off the event loop and bounded: a calendar with a pathological repeat
    # rule can take very long to expand.
    # Limit: the thread itself runs on after a timeout; move to a process
    # with a hard limit if untrusted users can set calendar links.
    return await asyncio.wait_for(
        asyncio.to_thread(events, response.content, day, zone), PARSE_SECONDS
    )
