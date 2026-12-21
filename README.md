# Suspended Messages

Backend service scaffold. No business logic yet — only the project skeleton.

## Stack

- **Python 3.13**, **FastAPI**, **SQLAlchemy 2.0**
- **PostgreSQL** with the `psycopg` driver
- **Alembic** for migrations
- **pipenv** for dependencies
- **Docker** + **docker-compose** to run it all
- **pytest** (unit), **behave** (BDD), **mutmut** (mutation testing), **ruff** (lint + format)

## Layout

```
src/app/            application package
  config.py         settings (env-driven)
  main.py           FastAPI app factory (health check only)
  db/base.py        SQLAlchemy declarative Base
  db/session.py     engine + session factory
  models/           ORM models (empty)
migrations/         Alembic environment
tests/              pytest tests
features/           behave feature files + steps
```

## Local setup (without Docker)

```bash
pipenv install --dev
cp .env.example .env          # point DATABASE_URL at a running Postgres
pipenv run dev                # start the API with reload
```

## Run with Docker

```bash
docker compose up --build     # API on http://localhost:8000, Postgres on 5432
```

Check it: `curl http://localhost:8000/health` → `{"status":"ok"}`

## Common commands

```bash
pipenv run lint               # ruff check
pipenv run format             # ruff format
pipenv run test               # pytest
pipenv run bdd                # behave
pipenv run migrate            # alembic upgrade head
mutmut run                    # mutation testing
```

## Migrations

Add models under `src/app/models/`, import them in `src/app/models/__init__.py`,
then:

```bash
pipenv run alembic revision --autogenerate -m "describe change"
pipenv run migrate
```
