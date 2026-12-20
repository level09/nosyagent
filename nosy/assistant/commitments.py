"""Commitments: what the user said they would do, and the check when one is due."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from stk.tasks import job, job_at

from nosy.assistant.models import Commitment, Profile, is_active, utcnow

# Button label -> what a tap does. The key travels in Telegram's callback data.
ANSWERS = {"done": "Done", "later": "Tomorrow", "dropped": "Drop it"}


def schedule_check(session, commitment_id: int, at: datetime):
    """Queue the due-time check for the naive UTC time `at`. The caller commits."""
    session.add(
        job_at(at.replace(tzinfo=UTC), "check_commitment", commitment_id=commitment_id)
    )


async def open_for(session, user_id: int) -> list[Commitment]:
    rows = await session.scalars(
        select(Commitment)
        .where(Commitment.user_id == user_id, Commitment.status == "open")
        .order_by(Commitment.id)
    )
    return rows.all()


def answer(session, commitment: Commitment, choice: str) -> str:
    """Apply a button tap and return the line shown in its place."""
    if choice == "later":
        commitment.due_at = utcnow() + timedelta(days=1)
        schedule_check(session, commitment.id, commitment.due_at)
        return f"Tomorrow then: {commitment.text}"
    commitment.status = choice
    commitment.closed_at = utcnow()
    return f"{'Done' if choice == 'done' else 'Dropped'}: {commitment.text}"


@job
async def check_commitment(session, commitment_id):
    from nosy.assistant.telegram import call

    commitment = await session.get(Commitment, commitment_id)
    # Closed meanwhile, or moved to a later time that has its own check.
    if commitment is None or commitment.status != "open":
        return
    if commitment.due_at and commitment.due_at > utcnow():
        return
    if not await is_active(session, commitment.user_id):
        return
    profile = await session.get(Profile, commitment.user_id)
    if profile is None or profile.telegram_chat_id is None:
        raise RuntimeError(f"user {commitment.user_id} has no linked Telegram chat")
    await call(
        "sendMessage",
        chat_id=profile.telegram_chat_id,
        text=f"You said you would: {commitment.text}",
        reply_markup={
            "inline_keyboard": [
                [
                    {"text": label, "callback_data": f"c:{commitment.id}:{key}"}
                    for key, label in ANSWERS.items()
                ]
            ]
        },
    )
