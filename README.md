# Agent-verified code pipeline

Status: work in progress. A pipeline that checks code written by agents. I write Gherkin scenarios
and run the pipeline. It works in four steps:

1. **Models:** an agent checks that the database has the tables and fields the scenarios need.
2. **Tests:** an agent writes the tests. Each new test must fail first.
3. **Code:** another agent writes the code until all tests pass.
4. **Quality:** ruff, all tests and mutation testing run. If the tests are weak, an agent makes them
   stronger.

If a check fails and the agents cannot fix it, the pipeline stops and tells me why. If a rule is
missing from the scenarios, it asks me instead of inventing one. It never pushes; I review the commits myself. See
[Agent pipeline](#agent-pipeline) for the details.

The pipeline is the main part of this repo, in `agent_pipeline/`. The app is a small example to
test it on. Its feature is not built yet.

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
    B -- yes --> STOP0(["STOP"])
    B -- no --> PG["start PostgreSQL (docker compose)"]
    PG --> C["create the branch x_datetime_agent-pipeline,<br/>or stay on it if it is for the same feature"]
    C --> E

    subgraph S1["Stage 1: Models"]
        E{"run behave: does any scenario<br/>in x.feature have a missing step?"}
        E -- yes --> M["MODELS AGENT checks the scenarios against<br/>the existing tables and fields"]
        M --> MC{"did it change a file<br/>or make a commit?"}
        MC -- yes --> STOP1(["STOP"])
        MC -- no --> X{"what did it decide?"}
        X -- "missing_models or missing_fields:<br/>print what each scenario needs" --> STOP1
        X -- "no clear decision" --> STOP1
    end

    subgraph S2["Stage 2: Tests"]
        G["TEST AGENT writes / fixes<br/>step definitions + NotImplementedError stubs"]
        G --> W{"run behave: does each new test<br/>fail with NotImplementedError?"}
        W -- "no, fixes left (max 3)" --> G
        W -- "no, out of fixes" --> STOP2(["STOP"])
        W -- yes --> H{"did it change existing src code<br/>or a .feature file?"}
        H -- yes --> STOP2
        H -- no --> I["commit tests + stubs"]
    end

    subgraph S3["Stage 3: Code"]
        V{"do behave + pytest<br/>pass already?"}
        V -- no --> J["CODE AGENT gets the failing tests<br/>and writes the code"]
        J --> K{"did a .feature file or a<br/>src function signature change?"}
        K -- yes --> STOP3(["STOP"])
        K -- no --> L{"do behave + pytest pass?"}
        L -- "no, attempts left (max 3)" --> J
        L -- "no, out of attempts" --> STOP3
        L -- yes --> N["commit code"]
    end

    subgraph S4["Stage 4: Quality"]
        O{"do ruff, behave<br/>and pytest pass?"}
        O -- no --> STOP4(["STOP"])
        O -- yes --> Y{"did the branch change<br/>any src file?"}
        Y -- yes --> Z["run mutmut on all src files<br/>changed in the branch"]
        Z --> P{"did any mutant survive?"}
        P -- "yes, on the 3rd check" --> STOP4
        P -- "yes, on check 1 or 2" --> Q["MUTANT AGENT reviews each survivor<br/>and strengthens weak tests"]
        Q --> QF{"did a .feature file change?"}
        QF -- yes --> STOP4
        QF -- no --> R{"is any survivor's rule<br/>in no scenario?"}
        R -- "yes: print a question for you,<br/>invent nothing" --> STOP4
        R -- no --> T["commit the stronger tests"]
        T -- "check again" --> O
    end

    E -- no --> V
    X -- buildable --> G
    I --> V
    V -- "yes: nothing to write" --> O
    N --> O
    Y -- no --> F["commit x.feature<br/>if it is not committed yet"]
    P -- no --> F
    F --> DONE(["Finish: print a short message + desktop notification<br/>NO push, NO pull request"])
```

Every STOP prints the reason and sends a desktop notification.

> behave decides what each scenario needs. A **missing step** goes to the MODELS AGENT, then
> to the TEST AGENT. A
> scenario that reaches `NotImplementedError`, or fails with any other error, goes to the
> CODE AGENT. A scenario that passes needs nothing, so a re-run skips finished work.

If the pipeline stops in the models stage, add the missing models or fields and a migration, commit
them, and run the same command again. If it stops in any stage, your feature file stays as it is.

Scenarios in other feature files that are not built yet are ignored. The ones that are built must
still pass.
