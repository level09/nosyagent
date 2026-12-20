"""The tools the model may call. Each is one function: its signature and
docstring are the schema the model sees.

Add a tool by writing a function in `tools_for` and listing it in the return.
"""

import logging
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

import stk.extensions as ext
from anthropic import beta_async_tool
from sqlalchemy import select

from nosy.assistant import agenda, commitments, reminders
from nosy.assistant.models import Commitment, Profile, utcnow
from nosy.memory.models import Memory

# Run on Anthropic's servers; nothing to implement here.
SERVER_TOOLS = [
    {"type": "web_search_20260318", "name": "web_search", "max_uses": 8},
    {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 5},
]

# What the user sees while a tool runs.
log = logging.getLogger(__name__)

LABELS = {
    "remember": "saving to memory",
    "update_memory": "updating memory",
    "forget": "forgetting",
    "commit": "noting a commitment",
    "close_commitment": "closing a commitment",
    "calendar": "checking your calendar",
    "remind": "setting a reminder",
    "list_reminders": "checking reminders",
    "cancel_reminder": "cancelling a reminder",
    "web_search": "searching the web",
    "web_fetch": "reading a page",
    "code_execution": "sifting the results",
}


def tools_for(user_id: int) -> list:
    """The tools for one user. Every query is scoped to `user_id` here, so the
    model cannot reach another user's rows whatever id it passes."""

    async def _own(session, memory_id):
        return await session.scalar(
            select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
        )

    @beta_async_tool
    async def remember(content: str) -> str:
        """Save one durable fact about the user: a preference, a goal, a
        person, a health or money detail, a decision. One fact per call, in a
        full sentence that will still make sense in a year. Do not save small
        talk or anything already listed in <memories>.

        Args:
            content: The fact, as one self-contained sentence.
        """
        async with ext.async_session_factory() as session:
            memory = Memory(user_id=user_id, content=content.strip())
            session.add(memory)
            await session.commit()
            return f"Saved as memory {memory.id}."

    @beta_async_tool
    async def update_memory(memory_id: int, content: str) -> str:
        """Replace the text of an existing memory when the fact changed or was
        wrong. Use the id shown in <memories>.

        Args:
            memory_id: The id of the memory to change.
            content: The corrected fact, as one self-contained sentence.
        """
        async with ext.async_session_factory() as session:
            memory = await _own(session, memory_id)
            if memory is None:
                return f"No memory {memory_id}."
            memory.content = content.strip()
            # The model's rewrite is not the user's confirmation.
            memory.verified = False
            await session.commit()
            return f"Memory {memory_id} updated."

    @beta_async_tool
    async def forget(memory_id: int) -> str:
        """Delete a memory for good, when the user asks to forget it or it is
        no longer true. Use the id shown in <memories>.

        Args:
            memory_id: The id of the memory to delete.
        """
        async with ext.async_session_factory() as session:
            memory = await _own(session, memory_id)
            if memory is None:
                return f"No memory {memory_id}."
            await session.delete(memory)
            await session.commit()
            return f"Memory {memory_id} forgotten."

    async def _zone(session):
        profile = await session.get(Profile, user_id)
        return ZoneInfo(profile.timezone if profile else "UTC")

    def _line(row, zone):
        at = datetime.fromisoformat(row.payload["at"]).astimezone(zone)
        repeat = row.payload["repeat"]
        every = "" if repeat == "none" else f", repeats {repeat}"
        return f"[{row.id}] {at:%a %Y-%m-%d %H:%M}{every}: {row.payload['message']}"

    @beta_async_tool
    async def remind(
        message: str,
        when: str,
        repeat: Literal["none", "daily", "weekdays", "weekly"] = "none",
    ) -> str:
        """Send the user a message at a set time, once or on a schedule. Work
        the time out from the timestamp on their message.

        Args:
            message: What to tell them, written to be read on its own later.
            when: First delivery in their local time, as YYYY-MM-DDTHH:MM.
            repeat: "none" for once, or how often to repeat from that time.
        """
        try:
            at = datetime.fromisoformat(when)
        except ValueError:
            return f"Could not read {when!r}; use YYYY-MM-DDTHH:MM."
        async with ext.async_session_factory() as session:
            zone = await _zone(session)
            at = at.replace(tzinfo=zone) if at.tzinfo is None else at.astimezone(zone)
            if at <= datetime.now(zone):
                return f"{at:%Y-%m-%d %H:%M} is already past; pick a later time."
            row = reminders.schedule(session, user_id, message.strip(), at, repeat)
            await session.commit()
            return "Set: " + _line(row, zone)

    @beta_async_tool
    async def list_reminders() -> str:
        """List the user's pending reminders and routines with their ids."""
        async with ext.async_session_factory() as session:
            zone = await _zone(session)
            rows = await reminders.pending(session, user_id)
            return "\n".join(_line(row, zone) for row in rows) or "None pending."

    @beta_async_tool
    async def cancel_reminder(reminder_id: int) -> str:
        """Cancel a pending reminder or stop a routine. Use an id from
        list_reminders.

        Args:
            reminder_id: The id of the reminder to cancel.
        """
        async with ext.async_session_factory() as session:
            rows = await reminders.pending(session, user_id)
            row = next((r for r in rows if r.id == reminder_id), None)
            if row is None:
                return f"No pending reminder {reminder_id}."
            await session.delete(row)
            await session.commit()
            return f"Reminder {reminder_id} cancelled."

    @beta_async_tool
    async def commit(text: str, due: str = "") -> str:
        """Record something the user said they will do, so it can be followed
        up. Only for a clear statement of intent ("I'll send the invoice
        Friday"), never for a wish, an idea or something you suggested.

        Args:
            text: What they will do, as a short phrase starting with a verb.
            due: When, in their local time as YYYY-MM-DDTHH:MM, or empty if
                they gave no time.
        """
        async with ext.async_session_factory() as session:
            due_at = None
            if due:
                try:
                    at = datetime.fromisoformat(due)
                except ValueError:
                    return f"Could not read {due!r}; use YYYY-MM-DDTHH:MM."
                zone = await _zone(session)
                at = at.replace(tzinfo=zone) if at.tzinfo is None else at
                due_at = at.astimezone(UTC).replace(tzinfo=None)
                if due_at <= utcnow():
                    return f"{due} is already past; pick a later time."
            row = Commitment(user_id=user_id, text=text.strip(), due_at=due_at)
            session.add(row)
            await session.flush()
            if due_at:
                commitments.schedule_check(session, row.id, due_at)
            await session.commit()
            return f"Noted as commitment {row.id}."

    @beta_async_tool
    async def close_commitment(
        commitment_id: int, outcome: Literal["done", "dropped"]
    ) -> str:
        """Close a commitment listed in <commitments> when the user says it is
        done or that they are dropping it.

        Args:
            commitment_id: The id shown in <commitments>.
            outcome: "done" if they did it, "dropped" if they gave it up.
        """
        async with ext.async_session_factory() as session:
            row = await session.scalar(
                select(Commitment).where(
                    Commitment.id == commitment_id,
                    Commitment.user_id == user_id,
                    Commitment.status == "open",
                )
            )
            if row is None:
                return f"No open commitment {commitment_id}."
            commitments.answer(session, row, outcome)
            await session.commit()
            return f"Commitment {commitment_id} closed as {outcome}."

    @beta_async_tool
    async def calendar(day: str = "") -> str:
        """Read the user's calendar for one day. Read only: it cannot add or
        change events.

        Args:
            day: The date as YYYY-MM-DD in their local time, or empty for today.
        """
        async with ext.async_session_factory() as session:
            profile = await session.get(Profile, user_id)
        if profile is None or not profile.calendar_url:
            return "No calendar is connected. They can add one on the Assistant page."
        zone = ZoneInfo(profile.timezone)
        try:
            on = date.fromisoformat(day) if day else datetime.now(zone).date()
        except ValueError:
            return f"Could not read {day!r}; use YYYY-MM-DD."
        try:
            lines = await agenda.day_of(profile.calendar_url, on, zone)
        except Exception as exc:
            # The type only: the error text can carry the private link.
            log.warning(
                "calendar read failed for user %s: %s", user_id, type(exc).__name__
            )
            return "The calendar could not be read just now."
        return "\n".join(lines) or f"Nothing on {on}."

    return [
        remember,
        update_memory,
        forget,
        remind,
        list_reminders,
        cancel_reminder,
        commit,
        close_commitment,
        calendar,
    ]
