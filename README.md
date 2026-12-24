# Suspended Messages

Status: work in progress. A pipeline that checks code written by agents. I write Gherkin scenarios
and run the pipeline. It works in four steps:

1. **Models:** an agent checks that the database has the tables and fields the scenarios need.
2. **Tests:** an agent writes the tests. Each new test must fail first.
3. **Code:** another agent writes the code until all tests pass.
4. **Quality:** ruff, all tests and mutation testing run. If the tests are weak, an agent makes them
   stronger.

If a check fails and the agents cannot fix it, the pipeline stops and tells me why. It never pushes;
I review the commits myself. See [Agent pipeline](#agent-pipeline) for the details.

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

You start the pipeline by hand, for one feature file:

```bash
pipenv run pipeline features/suspended_messages.feature
```

The feature file can be committed or not. The pipeline builds the scenarios in it that are not
built yet. If all stages pass, it also commits the feature file, as the last commit.

Only this feature file may have uncommitted changes. If any other file has, the pipeline does not
start and lists those files.

It works on a new branch, `{file_name}_{datetime}_agent-pipeline`, for example
`suspended_messages_20261223_153000_agent-pipeline`. It starts from the commit you are on. If your
current branch is already such a branch for the same feature file, the pipeline stays on it. For
another feature file it creates a new branch. So after a stopped
run, stay on the branch and run the command again. An agent may have left unfinished files there:
commit or discard them first.

It drives headless Claude Code agents (a *models* agent, a *test* agent and a *code* agent) and
gates them with real checks against a real PostgreSQL. The terminal shows one short line per step.
If the pipeline stops, it prints the reason and the output of the failed check. No log file is
written. Each agent stage retries at most **3** times. The pipeline **never pushes and never opens
a pull request**.

```mermaid
flowchart TD
    A["pipenv run pipeline features/x.feature"] --> B{"any uncommitted change<br/>outside x.feature?"}
    B -- yes --> STOP
    B -- no --> C["create the branch x_datetime_agent-pipeline,<br/>or stay on it if it is for the same feature"]
    C --> D["run behave"]
    D --> E{"is any scenario in x.feature<br/>missing a test?"}
    E -- no --> V{"do behave + pytest<br/>pass already?"}
    E -- yes --> M["MODELS AGENT checks the scenarios against<br/>the existing tables and fields, changes nothing"]
    M --> X{"which state?"}
    X -- "missing_models or missing_fields:<br/>print what each scenario needs" --> STOP
    X -- buildable --> G["TEST AGENT writes / fixes<br/>step definitions + NotImplementedError stubs<br/>only ADD, never touch existing code"]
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

    N --> O["quality gate: ruff + behave + pytest<br/>+ mutmut on all src files changed in the branch"]
    O --> P{"did any mutant survive?"}
    P -- no --> F["commit x.feature<br/>if it is not committed yet"]
    F --> DONE["Finish: print a short message + desktop notification<br/>NO push, NO pull request"]
    P -- yes --> Q["MUTANT AGENT reviews each survivor"]
    Q --> R{"is the rule covered<br/>by a scenario?"}
    R -- "yes: test too weak" --> S["strengthen the test"]
    S --> O
    R -- "no: rule in no scenario" --> T["print a question for you,<br/>invent nothing"]
    T --> STOP
```

> behave decides what each scenario needs. A **missing step** goes to the MODELS AGENT, then
> to the TEST AGENT. A
> scenario that reaches `NotImplementedError`, or fails with any other error, goes to the
> CODE AGENT. A scenario that passes needs nothing, so a re-run skips finished work.

If the pipeline stops in the models stage, add the missing models or fields and a migration, commit
them, and run the same command again. If it stops in any stage, your feature file stays as it is.

Scenarios in other feature files that are not built yet are ignored. The ones that are built must
still pass.
