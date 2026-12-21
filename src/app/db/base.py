from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base. Models will inherit from this.

    Alembic reads ``Base.metadata`` to autogenerate migrations, so every
    model module must be imported before autogenerate runs.
    """
