# Contributing to Speakr

Thank you for your interest in contributing to Speakr! We appreciate your time and effort in helping improve this project.

## Ways to Contribute

There are many ways to contribute to Speakr:

- **Report Bugs**: [Open an issue](https://github.com/murtaza-nasir/speakr/issues) describing the problem
- **Suggest Features**: [Start a discussion](https://github.com/murtaza-nasir/speakr/discussions) about your idea
- **Improve Documentation**: Help us make our docs clearer and more comprehensive
- **Translate**: Help translate Speakr into more languages
- **Sponsor**: Support the project financially to enable continued development

## Code Contributions

We welcome code contributions! However, due to the dual-licensing nature of Speakr (AGPLv3 and Commercial), all code contributions are subject to our Contributor License Agreement (CLA).

### Contributor License Agreement (CLA)

Speakr is dual-licensed under:
1. **AGPLv3** - Open source license for the community
2. **Commercial License** - For organizations that cannot comply with AGPLv3

The CLA allows us to:
- Accept your valuable contributions
- Include them in both the open source and commercial versions
- Maintain flexibility to update licenses if needed in the future
- Protect the project from legal issues

**Important**: You retain copyright ownership of your contribution. The CLA simply grants us permission to use it.

### Accepting the CLA

**By submitting a pull request to this repository, you agree to the terms of our [Contributor License Agreement](CLA.md).**

Please review the [CLA document](CLA.md) before submitting your contribution. The statement is also in the template for the description of a pull request, and a reminder about the CLA terms is posted on every open PR within about an hour.

### Contribution Process

1. **Fork** the repository
2. **Create a branch** for your feature: `git checkout -b feature/my-awesome-feature`
3. **Make your changes** following our coding standards
4. **Test your changes** thoroughly
5. **Commit** with clear, descriptive messages (see our commit policy below)
6. **Push** to your fork: `git push origin feature/my-awesome-feature`
7. **Open a Pull Request** with a clear description of your changes
8. **Respond to feedback** from maintainers

### Coding Standards

- Follow the existing code style (Python PEP 8 for backend, Vue 3 conventions for frontend)
- Write clear, descriptive commit messages (see below)
- Include comments for complex logic
- Test your changes before submitting
- Keep PRs focused on a single feature or fix

### Database Migrations

Speakr has no migration framework. Schema changes are hand-written in
`src/init_db.py` and run on every startup, against SQLite (the shipped default) and
PostgreSQL (common in larger deployments). Both have to keep working, and a migration
that misbehaves runs on databases full of other people's recordings, so this area has
stricter rules than the rest of the codebase.

**Use the helpers in `src/utils/database.py`, never raw DDL.** Each one alters a single
thing and handles the differences between the two backends, including boolean defaults,
type names and quoting of reserved words such as `user`.

| Need | Helper |
|---|---|
| Add a column | `add_column_if_not_exists()` |
| Relax `NOT NULL` | `drop_not_null()` |
| Change a column type | `migrate_column_type()` |
| Add an index | `create_index_if_not_exists()` |

**Never rebuild a table from a written-out schema.** A migration that does
`CREATE TABLE x_new (...)`, copies the rows, drops the original and renames has frozen
that column list at the moment it was written. Every column added afterwards is
silently destroyed the day the migration runs. Change the one column you care about
instead, which is what the helpers do.

**Make it idempotent.** Migrations run several times per container start, some of them
concurrently: from the entrypoint, from the admin user script, and once per worker
process. A `migration_lock()` keeps them from interleaving, but it fails open after a
timeout rather than holding the container down, so every migration must still recognise
that its work is already done and return without acting.

**Register genuinely one-shot work instead of re-detecting it.** A data fix that can
only ever be needed once, or whose "has this run?" check would scan a whole table on
every boot, belongs in the ledger:

```python
run_once(engine, '0002_short_description_of_the_change', my_migration, logger=app.logger)
```

It runs the callable the first time only and records the id in `schema_migrations`. A
failure is left unrecorded, so it is retried on the next startup. Number ids in
sequence and never reuse or renumber one, since existing installations have the old id
recorded.

**Make failure recoverable.** pysqlite does not open a transaction for DDL, so a bare
`CREATE TABLE` or `ALTER TABLE` commits immediately even inside a
`with engine.connect()` block, and a failure later in the sequence leaves it behind
permanently. If a migration writes more than one statement, drive the transaction
yourself; `drop_not_null()` shows the pattern.

Migrations run in named `_migration_section(...)` groups, so one failure aborts only
its own group and the rest still apply; every failed section is named in an error
banner and recorded in `app.config['MIGRATION_FAILED']`. Put a new migration inside
the section it belongs to (or add a section), never outside all of them.

**Add a column before anything reads it.** Migrations execute top to bottom in one
function, so referencing a column that is added further down fails on precisely the
upgrade path the migration exists for.

**Test the upgrade, not just the result.** `tests/test_upgrade_path.py` takes real
schemas from older releases, seeds them, runs the current migrations over them, and
asserts that no column, index or value was lost and that the schema ends up matching
today's models. Every other test in the suite runs against a database built fresh from
current models, which is the one shape no upgrading user ever has.

The fixtures live in `tests/fixtures/schemas/` as plain SQL, dumped from each tag's own
models, so the tests need no old dependencies and no network. Add a version with:

```bash
python scripts/generate_schema_fixtures.py v0.9.0-alpha
```

Verify with:

```bash
python -m pytest -q tests/test_migration_compatibility.py tests/test_upgrade_path.py \
    tests/test_migration_drop_not_null.py tests/test_migration_infrastructure.py

# and against a real PostgreSQL, which the tests skip without one
docker compose -f docker-compose.postgres.yml up -d postgres
TEST_DATABASE_URI=postgresql://speakr:speakr@localhost:5432/speakr python -m pytest -q \
    tests/test_postgres_migrations.py tests/test_migration_drop_not_null.py
```

The whole suite also runs on PostgreSQL in CI (`python-tests-postgres`). To run it locally,
create an empty database used only by the tests and pass it in `PYTEST_DATABASE_URI`:

```bash
docker compose -f docker-compose.postgres.yml exec postgres createdb -U speakr speakr_suite
PYTEST_DATABASE_URI=postgresql://speakr:speakr@localhost:5432/speakr_suite python -m pytest -q tests/
```

`TEST_DATABASE_URI` is read only by the migration tests, which drop every table when they
finish, so the two variables point at different databases. PostgreSQL enforces what SQLite
does not: test data has to fit the columns (a username holds at most 20 characters), and
a test that cleans up deletes the rows that refer to a recording, tag or user before it.

These run in CI, and the pre-commit hook runs them whenever you touch `src/init_db.py`,
`src/utils/database.py` or `src/models/`.

A migration needs a test asserting on what a bad one would take away, meaning the other
columns, the indexes and the row values, not merely that the intended change happened.
Values matter as much as schema: when the #379 migration destroyed 27 columns, the
`add_column_if_not_exists()` calls further down the same function immediately put the
names back, so only the emptied values revealed the damage.

### Background Work at Startup

`src/app.py` calls `run_startup_tasks()` at module scope, so **every process that
imports the app runs it**: the entrypoint's schema check, `docker_create_admin.py`, and
each gunicorn worker. The shipped image runs three workers, so anything started there
runs about five times per container, several of them concurrently.

A `global _x_started` flag does not help. Each process has its own copy, so it guards a
second start inside one process and nothing else.

This is not a hypothetical risk. In #384 the job queue's orphan recovery ran in every
booting process, and because it resets every row in `processing` back to `queued` with
no way to tell a job abandoned by a crash from one a sibling is transcribing right now,
a worker starting up un-claimed live work and the same audio went to the ASR service
once per worker. It shipped for nine months.

**Anything that starts a thread, watches a directory, or sweeps a table goes through
`start_single_instance()` in `src/config/startup.py`,** with a lock name registered in
`SINGLE_INSTANCE_LOCKS`:

```python
start_single_instance(
    app, MY_TASK_OWNER_LOCK,
    lambda: initialize_my_task(app), 'my task')
```

The election uses a file lock held for the life of the process, so leadership ends on
process death, including a crash, and the replacement worker wins the next one. It fails
open: if the election cannot run, the process takes ownership rather than leaving the
work undone.

Two things stay outside the election. Work every process genuinely needs, such as
binding the job queue so any worker can accept an upload and enqueue it. And work with
nothing to duplicate, such as creating a directory.

`tests/test_startup_single_instance.py` enforces this, and the enforcing test is
structural rather than a list: it neutralises `start_single_instance` and asserts that
`run_startup_tasks` then starts no threads at all, so a new task that skips the election
fails it without anyone remembering to add a case.

### Testing Concurrency

Test cross-process behaviour **with processes**. The suite already had
`tests/test_job_queue_race_condition.py` when #384 was reported, written specifically to
prove that two workers cannot claim the same job. It passes, and it is correct. It also
could not have caught the bug: it uses a `ThreadPoolExecutor` inside one process, and
its own docstring notes that it never calls `start()`. Claiming was never broken. Several
*processes* running the queue was.

A test near a bug that structurally cannot observe it is worse than no test, because it
makes the area feel covered.

Prefer real subprocesses over `fork` for these. A gunicorn worker without `--preload`
imports the app fresh, so a new interpreter is the honest simulation, and forking a
process that already has background threads holding locks can deadlock the child.

Assert on the duplication itself, not on the lock's return value, and keep the workers
alive at the same time. Started one after another, each wins every election and the test
passes while proving nothing.

### Routes and Their Callers

A route can be called by a browser session, an API token with some scopes, an SSO
client, a person a recording is shared with, or nobody at all. No request may give its
caller more than the caller already has, and no caller may change a row that is outside
the scope of the token or the level of the share.

`tests/test_route_rules.py` asks every registered route as each kind of caller and
compares the database before and after. A new route is included without any change to the
test. The test fails with the name of the route until `tests/route_rules_requests.py` has
a request that succeeds. If a new route has an effect that the tables of the test do not
permit, decide first whether the caller may have that effect. Extend the table only when
the answer is yes.

Each thing a request can do to a recording is an effect in the table of
`src/services/recording_access.py`, for example `EDIT` or `SHARE_GROUP`. The table states
who may cause the effect and which token scope it needs. A route names its effect when it
asks for access with `authorized()`, `can()` or `decide()`, and every job type has its
effect in `JOB_EFFECTS` in `src/services/job_actions.py`. The tests fail when a route
changes a recording without the effect that includes the change.

A handler checks what matters for the caller it was written for. A web handler does not
look at token scopes, because a browser session has all of them. Before you call a
handler from another module, read what it checks and what it leaves to its caller:
ownership, share level, scopes, CSRF protection, and the text of error messages. Then add
the call to the table in `tests/test_reused_handlers.py`, with a test for each point.

A release opens one area of the API at a time. The pull request that opens an area lists
its routes, the callers of each route, and what each caller may change.

### Commit Message Guidelines

Follow the format used in the project:

```
Brief description of what was done

Optional longer explanation if needed
```

**Good examples:**
- `Add inline transcript editing in speaker identification modal`
- `Fix undefined handle_openai_api_error function call in summary error handler`
- `Optimize recording view for mobile with compact layout`

**Avoid:**
- `Fixed bug`
- `Update`
- `Changes`

### Pull Request Guidelines

- Keep PRs focused on a single feature or bug fix
- Reference related issues: `Fixes #123` or `Relates to #456`
- Provide clear description of what changed and why
- Include screenshots for UI changes
- Ensure all tests pass (if applicable)
- Be responsive to review feedback

## Development Setup

See [CLAUDE.md](CLAUDE.md) for detailed development setup instructions.

### Quick Start

```bash
# Clone your fork
git clone https://github.com/YOUR-USERNAME/speakr.git
cd speakr

# Set up development environment
docker-compose -f docker-compose.dev.yml up -d --build

# Or for local development
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install --require-hashes --no-deps -r requirements.lock -r requirements-dev.lock   # the app and the test tools
python scripts/download_offline_deps.py   # vendor JavaScript, CSS and fonts
scripts/build_css.sh                      # static/css/tailwind.css (Linux x64/arm64)
python src/app.py --debug                 # the pages load the source modules of static/js
```

The Tailwind stylesheet is compiled from the templates and scripts. After a change to the Tailwind classes in a template or script, run `scripts/build_css.sh` again, or keep `scripts/build_css.sh --watch` running. Only complete class names written out in the source are compiled; a class name assembled from parts at runtime (for example `bg-${color}-500`) is missing from the stylesheet.

### JavaScript bundle

The Docker image ships the page scripts as a bundle: `scripts/build_js.sh` runs a pinned esbuild binary (no Node.js) over the module entries of the pages and writes `static/dist/` (gitignored). The output has ES modules with code splitting, content-hashed file names, source maps, and esbuild's metafile as `static/dist/manifest.json`. The templates name an entry by its path under `static/js` with `js_module_url('app.modular.js')` and `js_module_preload('app.modular.js')` (`src/utils/js_bundle.py`).

- Without `static/dist/manifest.json`, the pages load the source modules under `static/js` as `<name>?v=<version>`. A checkout without a build, and a dev container that mounts the tree, therefore need no build step: an edit to a module shows after a reload.
- With a build in the tree, the pages load the bundle, and an edit shows only after `scripts/build_js.sh` runs again. Keep `scripts/build_js.sh --watch` running, delete `static/dist/`, or set `SPEAKR_JS_BUNDLE=false` to load the source modules.
- A new page entry goes into the `ENTRIES` list of `scripts/build_js.sh` and is named in its template with `js_module_url()`. `tests/test_js_bundle.py` checks that both lists match.
- A feature that is used only after a click (the segment editor) is imported with `import()`, so the bundle keeps it in a chunk of its own that loads on first use.
- The hashed files are served with `Cache-Control: public, max-age=31536000, immutable`, and the service worker answers them from its cache first.
- The esbuild version and the SHA-256 of each arch package are pinned in `scripts/build_js.sh` and in the js-stage of the `Dockerfile`; a change of the pin updates both places.

### Dependencies

Every Python package, including the dependencies of dependencies, is pinned with its hashes in `requirements.lock` (lite image) and `requirements-embeddings.lock` (full image), and the test tools in `requirements-dev.lock`. The images are built with `pip install --require-hashes`. The vendored JavaScript, CSS and fonts are pinned to exact versions and checked against their SHA-256 checksums in `scripts/download_offline_deps.py`.

- Give a clear reason for a new dependency in the PR description. A feature that can be built with the existing packages is preferred, and for a heavy dependency needed only by a rarely used feature, you may be asked to keep that part in a fork.
- After a change to `requirements.txt`, `requirements-embeddings.txt` or `requirements-dev.txt`, run `scripts/lock-requirements.sh` (Docker is required) and commit the lock files. The lock files are checked in CI, and a mismatch is reported as a failure.
- To update one package: `scripts/lock-requirements.sh --upgrade-package <name>`. Releases that have been public for less than a week are not accepted.
- The locked packages are checked against the published advisories with `scripts/audit-dependencies.sh` (pip-audit), in CI and before every release. An advisory that does not apply to Speakr is listed in `scripts/audit-exceptions.txt` with a reason and a review date.
- PRs that change dependencies, the Dockerfile, workflows or scripts, or that add minified, binary or encoded content, are reviewed line by line, so their review can take longer.

## What Happens After You Submit a PR?

1. **CLA Reminder**: A reminder about the CLA terms is posted on your PR (by submitting, you've accepted them)
2. **Automated Tests**: CI/CD pipeline runs (if configured)
3. **Code Review**: Maintainers review your code
4. **Feedback**: You may be asked to make changes
5. **Merge**: Once approved, we merge your PR!

## Other Ways to Help

There are many ways to contribute without code:

- **Bug Reports**: Detailed bug reports are incredibly valuable
- **Feature Requests**: Share your ideas and use cases
- **Documentation**: Typo fixes, clarifications, examples
- **Translations**: Help translate the UI
- **Community Support**: Help others in discussions and issues
- **Spread the Word**: Blog posts, social media, talks about Speakr

## Questions?

- **General Questions**: [GitHub Discussions](https://github.com/murtaza-nasir/speakr/discussions)
- **Bug Reports**: [GitHub Issues](https://github.com/murtaza-nasir/speakr/issues)

## Code of Conduct

Be respectful, inclusive, and professional. We're all here to build something great together.

- Be kind and courteous
- Respect differing viewpoints
- Accept constructive criticism gracefully
- Focus on what's best for the community
- Show empathy towards others

Violations may result in being blocked from contributing.

## License

By contributing to Speakr, you agree that your contributions will be licensed under the project's dual-license model (AGPLv3 and Commercial), as specified in the [CLA](CLA.md).

---

**Thank you for contributing to Speakr!** 🎉
