# Import every model module here so Alembic autogenerate can see its table.
from infrastructure.db.models.message import MessageModel
from infrastructure.db.models.user import UserModel

__all__ = ["MessageModel", "UserModel"]
