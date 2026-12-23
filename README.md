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
src/                application code (import root)
  config.py         settings (env-driven)
  main.py           FastAPI app factory (health check only)
  domain/           business core, imports no other layer
    entities/       User, Message (plain dataclasses)
    repositories/   repository interfaces
  application/      imports domain only
    use_cases/      one class per action
    ports/          interfaces for outside things, e.g. the clock
  infrastructure/   implements the interfaces
    db/base.py      SQLAlchemy declarative Base
    db/session.py   engine + session factory
    db/models/      ORM models (UserModel, MessageModel)
    db/repositories/  SQLAlchemy repositories
  presentation/     HTTP layer
    routes/         FastAPI routers
    schemas/        request / response bodies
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

Add models under `src/infrastructure/db/models/`, import them in its `__init__.py`,
then:

```bash
pipenv run alembic revision --autogenerate -m "describe change"
pipenv run migrate
```

## Agent pipeline

A git **post-commit hook** runs `agent_pipeline/pipeline.py` in your terminal whenever a
commit adds a `features/*.feature` file or adds lines to one. Deleting a file or a
scenario does not start it. It drives two headless Claude Code agents
(a *test* agent and a *code* agent) and gates them with real checks against a real
PostgreSQL. `git commit` returns when the pipeline ends. You see the live log in the
terminal, and a copy is saved in `.pipeline/run.log`. The result is
printed at the end. Each agent stage retries at most **3** times. The pipeline
**never pushes and never opens a pull request**.

```mermaid
flowchart TD
    A["git commit adds to a features/*.feature file"] --> B{"post-commit hook:<br/>did a .feature file<br/>get new lines?"}
    B -- no --> Z["do nothing"]
    B -- yes --> C["run agent_pipeline/pipeline.py in the terminal<br/>copy of the log in .pipeline/run.log"]

    C --> D["run behave on all scenarios"]
    D --> E{"is any scenario<br/>missing a test?"}
    E -- no --> V{"do behave + pytest<br/>pass already?"}
    E -- yes --> G["TEST AGENT writes / fixes<br/>step definitions + NotImplementedError stubs<br/>only ADD, never touch existing code"]
    G --> W{"does each new test fail<br/>with NotImplementedError?"}
    W -- "no, fixes left (max 3)" --> G
    W -- "no, out of fixes" --> STOP["STOP and print the reason"]
    W -- yes --> H{"did the test agent modify or<br/>remove existing src code?"}
    H -- yes --> STOP
    H -- no --> I["commit tests + stubs"]

    I --> V
    V -- "yes: nothing to write" --> O
    V -- no --> J["CODE AGENT gets the failing tests<br/>and writes the code"]
    J --> K{"a .feature or a test-facing<br/>signature changed?"}
    K -- yes --> STOP
    K -- no --> L{"full behave + pytest green?"}
    L -- "no, retries left (max 3)" --> J
    L -- "no, out of retries" --> STOP
    L -- yes --> N["commit code"]

    N --> O["quality gate: ruff + behave + pytest<br/>+ mutmut on the changed src files"]
    O --> P{"did any mutant survive?"}
    P -- no --> DONE["Finish: print the summary + desktop notification<br/>NO push, NO pull request"]
    P -- yes --> Q["MUTANT AGENT reviews each survivor"]
    Q --> R{"is the rule covered<br/>by a scenario?"}
    R -- "yes: test too weak" --> S["strengthen the test"]
    S --> O
    R -- "no: rule in no scenario" --> T["print a question for you,<br/>invent nothing"]
    T --> DONE
```

> behave decides what each scenario needs. A **missing step** goes to the TEST AGENT. A
> scenario that reaches `NotImplementedError`, or fails with any other error, goes to the
> CODE AGENT. A scenario that passes needs nothing, so a re-run skips finished work.

### Setup

```bash
scripts/install_hooks.sh        # point git at .githooks (one time)
```

Then commit a new scenario in a `.feature` file and watch the log in your terminal. Your commit
is saved before the pipeline starts, so Ctrl+C stops only the pipeline.
