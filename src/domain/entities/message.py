from dataclasses import dataclass
from datetime import datetime


@dataclass(kw_only=True)
class Message:
    """A message sent by a user."""

    id: int | None = None  # None until the message is saved.
    user_id: int
    content: str
    created_at: datetime
    updated_at: datetime
