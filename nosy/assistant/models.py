"""What the assistant keeps besides memories: the conversation and who is talking."""

import dataclasses
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    select,
)
from stk.extensions import Base
from stk.user.models import User


def utcnow():
    """Naive UTC. Conversation times are UTC so a user's zone can change freely."""
    return datetime.now(UTC).replace(tzinfo=None)


async def is_active(session, user_id) -> bool:
    """False once an admin disables the account: the assistant stops with it."""
    return bool(await session.scalar(select(User.active).where(User.id == user_id)))


def local(when, zone):
    """A stored naive UTC time, in the user's zone."""
    return when.replace(tzinfo=UTC).astimezone(zone)


@dataclasses.dataclass
class Profile(Base):
    """Per-user assistant settings. One row per user, made on first use."""

    __tablename__ = "profile"

    user_id = Column(Integer, ForeignKey("user.id"), primary_key=True)
    timezone = Column(String(64), default="UTC", server_default="UTC", nullable=False)
    telegram_chat_id = Column(BigInteger, unique=True, nullable=True)
    # A private iCal link (Google, Apple and Outlook all give one). Read only.
    calendar_url = Column(Text, nullable=True)
    # Local "HH:MM" for the morning brief; empty means no brief.
    brief_at = Column(String(5), nullable=True)
    # SHA-256 of the token that lets an automation post to /events as this
    # user. The token itself is shown once and never stored.
    events_token_hash = Column(String(64), unique=True, nullable=True)


@dataclasses.dataclass
class Exchange(Base):
    """One message from the user and the assistant's answer, with its token cost."""

    __tablename__ = "exchange"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id"), nullable=False, index=True)
    user_text = Column(Text, nullable=False)
    reply = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    input_tokens = Column(Integer, default=0, server_default="0", nullable=False)
    cached_tokens = Column(Integer, default=0, server_default="0", nullable=False)
    output_tokens = Column(Integer, default=0, server_default="0", nullable=False)
    cache_write_tokens = Column(Integer, default=0, server_default="0", nullable=False)
    searches = Column(Integer, default=0, server_default="0", nullable=False)


@dataclasses.dataclass
class Commitment(Base):
    """Something the user said they would do. Open until they close it."""

    __tablename__ = "commitment"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id"), nullable=False, index=True)
    text = Column(Text, nullable=False)
    due_at = Column(DateTime, nullable=True)  # naive UTC, like created_at
    status = Column(String(16), default="open", server_default="open", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    closed_at = Column(DateTime, nullable=True)
