from dataclasses import dataclass
from datetime import datetime


@dataclass(kw_only=True)
class User:
    """A person who can donate units and send messages."""

    id: int | None = None  # None until the user is saved.
    firstname: str
    lastname: str
    created_at: datetime
    updated_at: datetime
