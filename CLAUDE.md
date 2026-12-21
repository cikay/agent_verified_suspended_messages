# Project rules

- Never change files in features/*.feature. If a scenario looks wrong, stop and ask me.
- Write the step tests first. Run them. They must all fail before you write any code.
- Tests run against a real PostgreSQL, not SQLite.
- Store money and pool values as NUMERIC / Decimal. Never use float.
- Do not read the current time directly. Use a clock that tests can control.
- Taking from the pool and lowering a user's quota must happen in one atomic database operation.
- Before writing code, write a short plan: which files change and where new code goes. Wait for my approval.