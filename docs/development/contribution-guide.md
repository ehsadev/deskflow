# Contribution Guide

Thank you for considering contributing to DeskFlow! This guide explains how to contribute code, documentation, and tests.

## Code of Conduct

Please be respectful and constructive in all interactions. This project follows a professional collaboration standard.

## Getting Started

1. **Fork the repository** on GitHub.
2. **Clone your fork** locally: `git clone https://github.com/your-user/deskflow.git`
3. **Follow the Getting Started guide** (`docs/development/getting-started.md`) to set up the development environment.
4. **Create a branch** for your change: `git checkout -b description-of-fix`
5. **Make your changes** following the conventions below.
6. **Test your changes** thoroughly.
7. **Commit** with a conventional commit message.
8. **Push to your fork** and open a Pull Request against the upstream `master` branch.

## Development Conventions

### Conventional Commits

All commits must follow the conventional commits format:

```
type(scope): description

[optional body]

[optional footer(s)]
```

Types:
- `feat` — new feature
- `fix` — bug fix
- `test` — adding or modifying tests
- `docs` — documentation changes only
- `style` — formatting, missing semi-colons, etc. (no code change)
- `refactor` — refactoring existing code
- `perf` — performance-related change
- `chore` — routine maintenance, dependency updates, etc.

Subject in the imperative mood, lower-case after the colon, no trailing period.

**Example**: `fix(throttling): correct race condition in record_attempt`

### Branch Protection

The repository does not currently have branch protection enforced, but ADR-0007 (build attestation) will require:
- Pull-request-only merges
- An independent approval
- A required `django` check before merge

### Code Style

- Follow the existing code style in the repository.
- Run `python -m ruff format --check .` before committing to verify formatting.
- Run `python -m ruff check . --select E9,F63,F7,F82` to check blocking lint rules.
- 292 files are already formatted; new files must match the project's formatting.

### Database Migrations

- All model changes must be accompanied by a new migration: `python manage.py makemigrations`.
- Run `python manage.py makemigrations --check --dry-run` to verify no unintended changes.
- Migrations are applied with `python manage.py migrate`; the full test suite uses PostgreSQL 17.
- Never apply migrations directly to production without verification.

### Adding New Features

1. Add the feature implementation in the appropriate app's `services.py` or `views.py`.
2. Add authorization checks following the existing patterns (`organization_required`, `role_required`, `HasPermission`).
3. Add or update tests in the `tests/` directory.
4. Update documentation if the feature changes user-visible behavior.
5. Run the full test suite: `python manage.py test tests --noinput`.

### Adding New API Endpoints

1. Add the endpoint to `apps/api/views.py` as a DRF viewset action or a new view.
2. Add the URL route in `apps/api/urls.py`.
3. Add permission classes matching the existing pattern.
4. Update API documentation in `docs/api/api-reference.md`.
5. Test the endpoint with `python manage.py test tests.test_api --noinput`.

### Adding New Notification Channels

1. Add the channel to `apps/notifications/models.py` (Channel TextChoices, EventType if needed).
2. Add event handling in `apps/notifications/events.py` or `apps/notifications/services.py`.
3. Add dispatcher logic in `apps/notifications/dispatcher.py` if out-of-band delivery is needed.
4. Add admin configuration in `apps/notifications/admin.py` if applicable.
5. Update notification documentation in `docs/architecture/integrations.md`.
6. Test with the existing test suite.

### Query-Count Awareness

- List and dashboard views have guarded query counts (six headline figures from two SQL statements).
- When adding new views or modifying existing ones, be aware of query counts.
- Run `python manage.py test tests.test_query_counts` to verify your changes don't regress query counts.

## Testing

### Running the Suite

```bash
python manage.py test tests --noinput
```

This runs the full 1308-test suite against PostgreSQL 17. It takes approximately 2140 seconds (35 minutes) on the test machine.

### Focused Tests

```bash
python manage.py test tests.test_tasks -v 2
python manage.py test tests.test_auth_hardening -v 2
python manage.py test tests.test_security -v 2
```

### Test Isolation

- The test suite requires PostgreSQL; SQLite is not supported.
- Two test processes must not run concurrently — both would create/destroy the `test_deskflow` database.
- `connections.close_all()` is used between test runs in concurrency tests.

### Adding Tests

1. Place tests in `tests/` or `apps/*/tests/` as appropriate.
2. Follow the existing test patterns (see `tests/test_auth_hardening.py`, `tests/test_tasks.py`, etc.).
3. Use `pytest` conventions compatible with Django's `TestCase` and `TransactionTestCase`.
4. For concurrency tests, use `threading`, `ThreadPoolExecutor`, and `connections.close_all()`.
5. For database tests, use the `test_deskflow` database; it is created and destroyed automatically by Django's test runner.

## Documentation Contributions

- Follow the documentation structure outlined in `docs/`.
- Use Markdown with Mermaid diagrams for architecture and workflow documents.
- Verify every documented module against source code before submitting.
- Run Markdown validation if available.
- New documentation files must match the project's existing style and formatting.

## Pull Request Process

1. Ensure all tests pass (`python manage.py test tests --noinput`).
2. Ensure formatting checks pass (`ruff format --check .` and `ruff check . --select E9,F63,F7,F82`).
3. Ensure migration consistency check passes (`python manage.py makemigrations --check --dry-run`).
4. Ensure Django checks pass (`python manage.py check` and `python manage.py check --deploy`).
5. Update `docs/PROJECT_STATUS.md` if the change affects phase state.
6. Update `docs/CHANGELOG.md` with a brief entry for user-visible changes.
7. Open a Pull Request against the upstream `master` branch.

The PR description should include:
- A clear description of the change.
- The issue or feature being addressed.
- Any relevant testing performed.
- Documentation updates made.
- Screenshots (if UI changes) embedded via Markdown `![alt](url)`.

## License

Proprietary. All rights reserved. The repository is publicly visible, but public visibility does not grant permission to use, modify, distribute, or sublicense the software.