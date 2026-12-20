"""One fact the assistant knows about a user. The only store of memory."""

import dataclasses
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from stk.extensions import Base


@dataclasses.dataclass
class Memory(Base):
    __tablename__ = "memory"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id"), nullable=False, index=True)
    content = Column(Text, nullable=False)
    # True once the user wrote, edited or confirmed it; False while it is only
    # the assistant's own note.
    verified = Column(Boolean, default=False, server_default="0", nullable=False)
    # Where it came from ("chat", "user", an event type), so everything learned
    # from one source can be listed and removed together.
    source = Column(String(64), default="chat", server_default="chat", nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.now, onupdate=datetime.now, nullable=False
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "content": self.content,
            "verified": self.verified,
            "source": self.source,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    async def from_dict(self, data: dict) -> "Memory":
        self.content = data.get("content", self.content)
        self.verified = bool(data.get("verified", self.verified))
        return self

    def __repr__(self) -> str:
        return f"<Memory {self.id}>"
