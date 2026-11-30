# DeskFlow — Public Repository Security & Documentation Audit

- **Audit date:** 2026-11-30
- **Repository:** `https://github.com/ehsadev/deskflow`
- **Local path:** `D:\projects\DevEhsan\deskflow`
- **Baseline HEAD (audited tree):** `a62a6196dc9eaa5cf5da85d170a8a92ce1c9113a` (branch `development`)
- **Public remote `master`:** `d4f8e96d94f9b0793f98b396db31a5032939bfbd`
- **Nature of this document:** audit-only. No application file, test, migration, setting, workflow, dependency, Git history, or repository setting was modified. The only files created are this report and `docs/audits/readme-rewrite-proposal.md`.

---

## 1. Baseline and repository identity

| Item | Value |
|---|---|
| Git root | `D:/projects/DevEhsan/deskflow` |
| Current branch | `development` (tracks `origin/development`) |
| Local HEAD | `a62a6196dc9eaa5cf5da85d170a8a92ce1c9113a` |
| Local `master` | `a62a619` — ahead of `origin/master` by 2 commits |
| `origin` | `https://github.com/ehsadev/deskflow.git` (fetch and push) |
| Working tree at start | clean (no staged, unstaged, or untracked changes) |
| Divergence `origin/master...HEAD` | `0` behind (remote side) / `2` ahead (local side) |
| Public repo metadata (anonymous API) | `private=false`, `default_branch=master`, `license=null`, size ≈ 1685 KB, 0 stars, created 2026-11-13, last push 2026-11-30T21:07:57Z |
| Open refs observed | `refs/heads/development` = `a62a619`, `refs/heads/master` = `d4f8e96`, `refs/pull/1/head` = `a62a619` |

**Important divergence finding.** The public `master` branch (`d4f8e96`) does **not** contain the `docs/architecture/`, `docs/api/`, `docs/database/`, `docs/security/`, `docs/deployment/`, `docs/development/`, `docs/workflows/` set or the refreshed root README. That documentation set exists only on `development` and in **Pull Request #1** (`a62a619`). Therefore the live public repository currently shows the older README and none of the expanded documentation package. Any claim that the documentation package is "public" is premature until PR #1 merges.

User-owned changes: none were present at audit start (tree clean). Nothing was stashed, reset, cleaned, or discarded.

---

## 2. Tools, commands, and scope

**Tools available:** Git, `grep`/`rg`, `find`, `curl`, the project virtualenv Python (used read-only for JSON parsing). **Not installed:** `gitleaks`, `trufflehog`, `git-filter-repo`, `pip-audit`. Per instructions, no tool was installed globally and no dependency was changed.

**Representative commands (all read-only):**

- `git rev-parse --show-toplevel`, `git status --porcelain`, `git remote -v`, `git rev-list --left-right --count origin/master...HEAD`
- `git log --all --full-history -- .env .env.local .env.production`
- `git log --all --diff-filter=A --name-only` filtered for secret-like filenames
- `git rev-list --objects --all | git cat-file --batch-check` (largest blobs)
- tracked-file scans: `git ls-files -z | xargs -0 grep -lE 'SECRET_KEY=|password=|BEGIN … PRIVATE KEY|AKIA…|xox[baprs]-|bot[0-9]{6,}:…|ghp_…|sk-…'`
- email/private-IP/local-path scans over tracked files
- `curl -s https://api.github.com/repos/ehsadev/deskflow` (public metadata only)
- `git ls-remote origin` (read-only)

**Scope covered:** all 393 tracked files; all 149 reachable commits (largest-blob and commit-message review); settings (`base`/`development`/`production`); CI workflow; authentication, throttling, tokens, tenancy middleware, authorization core/policies/legacy projection, API permissions, webhook handlers, outbound HTTP transport, redirect helper, health probes; dependency files; documentation set.

**Limitations (do not read beyond them):**

- No dedicated secret scanner was installed, so secret detection relied on pattern/heuristic scanning plus manual review of every secret-shaped match.
- Dependency CVE status was **not** verified (no offline advisory database, no `pip-audit`).
- GitHub Actions run history and branch-protection settings were **not** fetched (anonymous endpoints not queried for runs; treating CI as unverified).
- The full test suite was **not** re-run in this audit; test counts cited below are quoted from documentation, not re-measured.
- The application was not executed, and no live environment was inspected.

---

## 3. Secret exposure findings

**No confirmed real secret was found in tracked files or reachable Git history.**

| Check | Result |
|---|---|
| `.env` ever tracked | **No.** `git log --all --full-history -- .env .env.local .env.production` returns nothing; `.env` is not in the tree. |
| Secret-like filenames ever added | Only `.env.example`. No `.pem`, `.key`, `id_rsa`, credentials, SQL dumps, or backups. |
| `.env.example` | Placeholders only (`DJANGO_SECRET_KEY=change-me`, `deskflow` DB user/password, empty SMTP/Telegram/WhatsApp/WebPush values). Safe. |
| CI values (`.github/workflows/ci.yml`) | `DJANGO_SECRET_KEY: ci-only-not-a-production-secret-key-0123456789abcdef` is explicitly commented as CI-only and non-production. Classified **test-only placeholder**. |
| Tests / factories | Matches are field names (`password`, `current_password`, `new_password`) and test fixture passwords. **Test-only placeholders.** |
| Private keys / certificates / cloud / OAuth / payment / GitHub tokens / webhook secrets | None found in tracked files or history. |
| Real email addresses | All matches are `example.com` / `deskflow.local`. No personal or customer emails in tracked content. |

**Local `.env` (informational, not a repository exposure).** An untracked, git-ignored `.env` exists on the audited workstation with populated values for `DJANGO_SECRET_KEY`, `DATABASE_URL`, `POSTGRES_PASSWORD`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `WEBPUSH_VAPID_PUBLIC_KEY`, and `WEBPUSH_VAPID_PRIVATE_KEY`. It is **not** in the repository and was **never** committed. No values were read into this report or printed. If any of those values are real (not local-only fixtures), confirm they are unique to this machine and rotate them if the file was ever copied to a shared location. Recommended: treat local Telegram/VAPID secrets as development-only.

---

## 4. Sensitive data exposure

| Finding | Evidence | Severity |
|---|---|---|
| Internal workflow/agent artifacts tracked in a public repo | `CLAUDE.md`, `.codex-phase-23.5.3-report.md`, `COMPLETION_REPORT.md`, `PRODUCT_AUDIT.md`, `PRODUCT_FINDINGS.md`, `PRODUCT_ROADMAP.md` | Low |
| Local workstation path with operator username | `docs/PROJECT_STATUS.md:490` (`C:\Users\Ehsan\…`) and `offline/requirements/pip-version.txt:1` (`D:\projects\DevEhsan\deskflow\…`) | Low / Informational |
| Accidental artifact: ~20 KB terminal diff (ANSI escapes) of `docs/ACCESS_CONTROL_AUDIT.md` committed under a mangled filename at repo root | tracked blob `s -ExecutionPolicy RemoteSigned) ; (& d…ScriptsActivate.ps1)` | Low |
| Production data / DB dumps / backups / logs | None tracked. `.log`, `/staticfiles/`, `*.dump`, `*.whl`, docker `.tar` are git-ignored. | — |
| Internal hostnames / private IPs | Only `example.com` placeholders in docs and config. | — |

None of the above are credentials. They are hygiene/exposure issues, not active vulnerabilities.

---

## 5. Git history findings

- **149 reachable commits.** Review of all commit subjects found no secret-bearing message; matches for "secret/token/password" were documentation/test-related (e.g., "reject low-entropy production secret keys", "secure password recovery").
- **Largest blobs are documentation** (`docs/ACCESS_CONTROL_DESIGN.md` ~219 KB and successive versions; `ACCESS_CONTROL_MIGRATION_PLAN.md`). No large binaries.
- The only binary artifact in history is a small sdist, `offline/requirements/sdists/http_ece-1.2.1.tar.gz`, a dependency source archive.
- **No deleted/renamed environment files** and no historical `.env`. No history rewrite is required or recommended.

---

## 6. Application security findings

The implementation is unusually security-conscious: authorization is centralized, deny-by-default, and re-validated per request. Findings below are the genuine gaps; the rest are positive observations.

### 6.1 Account enumeration on registration — **Confirmed, Low**

- **File:** `apps/accounts/forms.py:56`
- **Behavior:** `RegistrationForm.clean_email` rejects a duplicate with `"An account with this email already exists."`, so the public registration form tells an unauthenticated visitor whether an address already has an account.
- **Impact:** enables account discovery / targeted phishing; complements, but does not defeat, login and password-reset enumeration defenses.
- **Preconditions:** access to the registration page; outbound email verification is unrelated.
- **Severity rationale:** Low — it confirms a known address only, is a common UX trade-off, and does not grant access.
- **Remediation:** respond generically ("If that address can be registered, you will receive a verification email") and complete registration asynchronously, or gate self-registration. Login (`apps/accounts/backends.py`, identical `None` for wrong password and lockout) and password reset (`DeskFlowPasswordResetView.form_valid`, identical redirect) already avoid enumeration.

### 6.2 Throttling fails open on database errors — **Confirmed, Informational (documented trade-off)**

- **File:** `apps/accounts/throttling.py`
- **Behavior:** `record_attempt`, `consume_attempts`, and read helpers log and allow authentication on `DatabaseError` ("fail open"), by explicit design; the module states external edge limits remain required.
- **Impact:** during a DB outage, brute-force counters do not apply.
- **Remediation (if desired):** require a reverse-proxy/WAF rate limit as documented; no code change proposed here.

### 6.3 CSP permits inline styles; admin exempt — **Confirmed, Informational**

- **File:** `config/settings/production.py` (`CONTENT_SECURITY_POLICY`), `apps/core/middleware.py`
- **Behavior:** `style-src 'self' 'unsafe-inline'` (template `style` attributes) and `/admin/` is exempt from CSP (Django admin uses inline script).
- **Impact:** reduced XSS hardening on `style-src`; admin surface retains inline script.
- **Remediation:** remove inline `style` attributes to drop `'unsafe-inline'`; long-term, move admin under a hardened gateway.

### 6.4 Positive controls verified in code

- **Multi-tenancy / IDOR/BOLA:** middleware resolves one organization per request and re-validates `authorization_version` from the session (`apps/organizations/middleware.py`); object lookups use `get_object_or_404(..., organization=request.organization)` (`apps/access/integration.py`), yielding 404 for foreign ids. API viewsets scope by `self.get_organization()` (`apps/api/views.py:91–438`); API permissions reuse the same session gate (`apps/api/permissions.py`).
- **Authorization invariants preserved:** `admitted()` requires `ProjectMembership`/`TeamMembership` or the explicit `organization.access_all_projects`/`access_all_teams` grant; organization membership or team membership alone does **not** admit; external membership never reaches the organization grant or team admission (`apps/access/policies.py`, `apps/organizations/permissions.py`). Fail-closed contexts, no auto-repair of memberships.
- **Rollout preserved:** `ACCESS_CONTROL_MODE` defaults to `legacy` and unknown values read as `legacy` (`apps/access/mode.py`); `EXTERNAL_MEMBERSHIP_ROLLOUT` defaults to `disabled` (`config/settings/base.py`); shadow/enforce are rollback-safe by configuration.
- **Webhooks:** Telegram (`X-Telegram-Bot-Api-Secret-Token`, constant-time compare) and WhatsApp (`X-Hub-Signature-256` HMAC-SHA256, verify-token handshake), body-size bounded, no payload/header logging, idempotent ordering (`apps/notifications/webhooks.py`).
- **Outbound HTTP:** fixed provider URLs, timeouts, no `str(exception)`/raw-body leakage into storage; token never logged (`apps/notifications/providers/http.py`, `sanitize.py`). No user-supplied URL fetch → **no SSRF path identified**.
- **Open redirect:** `safe_redirect_target` delegates to `url_has_allowed_host_and_scheme` (`apps/core/http.py`).
- **No file uploads:** no `FileField`/`ImageField`; uploads, path traversal, and upload-based XSS are out of scope by absence.
- **No raw SQL / unsafe deserialization / eval:** no `raw(`, `.extra(`, `RawSQL`, `pickle`, `yaml.load`, `eval`, `exec`, `subprocess`, `os.system`.
- **XSS:** single `|safe` use is Django form `help_text` (`templates/partials/form_fields.html:11`); notification sanitization has dedicated tests.
- **Password policy:** four validators, minimum length 10; reset tokens single-use/expiring; completing reset invalidates other sessions.
- **Health probes:** `/healthz/` (DB readiness) and `/healthz/live/` (liveness) never return exception text (`apps/core/views.py`).
- **CSRF/session:** CSRF middleware + Django session rotation on login; webhooks `csrf_exempt` but signature-verified.

**No Critical or High application vulnerabilities were identified with evidence.** Absence of proof is not proof of absence: no dynamic testing or dependency advisory scan was performed.

---

## 7. Dependency and CI findings

| Item | Observation | Severity |
|---|---|---|
| Pinning | `requirements/base.txt` and `dev.txt` pin every direct and transitive dependency (`Django==6.1.3`, `djangorestframework==3.18.3`, `psycopg[binary]==3.3.9`, `django-environ==0.14.0`, `uvicorn[standard]==0.54.0`, `pywebpush==2.5.0`, etc.). | Good |
| Python/Django/Postgres | CI uses Python 3.13; docs state PostgreSQL 17; CI service `postgres:17-alpine`. Compatible by declaration. | Good |
| CVE status | **Not verified.** No advisory DB, no `pip-audit`, no Dependabot config, no CodeQL. | Informational |
| Workflow name vs job name | Workflow `name: CI`; job id `DeskFlow-CI` (no `name:` override, so the status check is `DeskFlow-CI`). `on: push[master], pull_request`; `permissions: contents: read`. | Good |
| Third-party Actions pinning | `actions/checkout@v4`, `actions/setup-python@v5` — pinned to **major tags, not commit SHAs**. | Low (supply chain) |
| CI secret handling | Only the explicitly-marked CI-only secret and example hosts; no real credentials. | Good |
| Checks present | `manage.py check`, `check --deploy`, `collectstatic`, `makemigrations --check`, full suite on PostgreSQL, `ruff format --check`, blocking `ruff check E9,F63,F7,F82`, advisory full ruff. | Good |
| CI actually green | **Unverified** in this audit (no run history fetched). Documentation itself says GitHub Actions has not been checked (`docs/PROJECT_STATUS.md:36`), which is honest. | Unverified |
| Stale required-check name | Documentation requires a status check named **`django`**, but the job is **`DeskFlow-CI`**: `docs/DECISIONS/ADR-0007-build-attestation.md:318` (and `:1781`, `:1969`, `:2044`), `docs/DEPLOYMENT.md:352`, `docs/development/contribution-guide.md:53`, `docs/PROJECT_STATUS.md:532`. | Medium (doc) |
| Branch protection | `master` unprotected (per ADR-0007/deployment docs); no required checks. | High (governance) — but a repository setting, not code |

---

## 8. Operational readiness assessment

Classified honestly against the six states required by the brief.

| Capability | Implemented in code | Automated tests | Verified in CI | Verified in real env | Status |
|---|---|---|---|---|---|
| Production settings validation (secret entropy, hosts, CSRF/HTTPS origins, SMTP sender) | Yes (`config/settings/production.py`) | `tests/test_production_hardening.py` | Unverified | No | Implemented + tested; not live-verified |
| Health/readiness probes | Yes (`/healthz/`, `/healthz/live/`) | Partial | Unverified | No | Implemented |
| Login throttling (DB-backed pair + IP counters) | Yes | `tests/test_auth_hardening.py`, security regressions | Unverified | No | Implemented + tested |
| Email verification lifecycle | Yes | `tests/test_email_verification.py` | Unverified | No | Implemented + tested |
| Password recovery | Yes | `tests/test_password_reset.py` | Unverified | No | Implemented + tested |
| Notification outbox + dispatcher | Yes (`dispatch_notifications` command) | `tests/test_notifications.py`, channels | Unverified | No | Implemented; requires scheduled invocation |
| SMTP delivery | Yes (production SMTP backend) | Unit-level | Unverified | No | **Not verified in a real relay** |
| Telegram / WhatsApp delivery | Yes (providers + webhooks) | `tests/test_channels.py`, `test_webpush.py` | Unverified | No | **Live delivery unverified** |
| Web Push | Yes (`pywebpush` optional) | `tests/test_webpush.py` | Unverified | No | Implemented behind optional dependency |
| Reverse proxy | Reference config only (`deploy/nginx.conf.example`) | — | — | No | Example, not deployed |
| Backup/restore | Scripts (`scripts/backup_db.sh`, `restore_db.sh`) | — | — | No | Scripts only |
| Offline bundle | Scripts + checksums | — | — | No | Tooling |
| Branch protection / signed commits | — | — | — | No | **Not implemented** |
| Build attestation (ADR-0007) | No manifest/signature/verifier | — | — | No | **Architecture only** |
| Real-time / WebSocket | No | — | — | No | Not implemented |
| File attachments | No | — | — | No | Not implemented |
| Background job queue (Celery) | No (DB outbox instead) | — | — | No | Not implemented by design |

**Rollout constraints preserved (unchanged by this audit):** `ACCESS_CONTROL_MODE=legacy`; `EXTERNAL_MEMBERSHIP_ROLLOUT=disabled`; Shadow Mode operational observation not approved; enforcement not approved; ADR-0007 is accepted architecture, not implemented functionality; client-facing Phase 7 is outside the completed internal authorization work. Nothing in the repository contradicts these.

---

## 9. Documentation inconsistencies

1. **Stale required status check name (Medium).** Docs mandate a check named `django`; the workflow job is `DeskFlow-CI`. Files/lines: `docs/DECISIONS/ADR-0007-build-attestation.md:318,1781,1969,2044`; `docs/DEPLOYMENT.md:352`; `docs/development/contribution-guide.md:53`; `docs/PROJECT_STATUS.md:532`. Note ADR-0007 line 326 correctly states `master` reports `protected=false`, so its "current state" wording itself is accurate; only the check **name** is stale.
2. **Outdated / inconsistent test counts (Low).** `docs/development/contribution-guide.md:108` states a "full 1308-test suite"; `docs/PROJECT_STATUS.md:31` cites **954 tests** at `48274e0`; `:36` cites **1307 tests**; older CHANGELOG/phase reports cite 114–326. Historical values are labeled historical, but the contribution guide presents one number as current. No single authoritative current count exists in the docs, and this audit did not re-measure it.
3. **Public vs local documentation divergence (Medium, release).** Public `master` (`d4f8e96`) lacks the expanded documentation package and the refreshed README; both live on `development`/PR #1. Readers of the public repo see the older README.
4. **No LICENSE and no usage terms (Medium).** `license=null` on GitHub and no `LICENSE`/`COPYING` file. With no license, the code is "all rights reserved" by default — it is **not** open source. Neither README claims open-source, which is correct, but neither states the usage position.
5. **Internal artifacts in public tree (Low).** `CLAUDE.md`, `.codex-phase-23.5.3-report.md`, `COMPLETION_REPORT.md`, `PRODUCT_AUDIT.md`, `PRODUCT_FINDINGS.md`, `PRODUCT_ROADMAP.md`.
6. **Local-path leakage (Low/Informational).** `docs/PROJECT_STATUS.md:490`; `offline/requirements/pip-version.txt:1`.
7. **Accidental root artifact (Low).** The ~20 KB ANSI terminal diff committed under a mangled filename.
8. **Relative links (Informational).** A scan of all `docs/**/*.md` and `README.md` found no broken on-disk links; the only miss is a placeholder `](url)` inside a code sample in `docs/development/contribution-guide.md`.
9. **Positive:** `docs/PROJECT_STATUS.md:36` explicitly refuses to treat local test runs as CI evidence; ADR-0007 states its own prerequisites are unmet. These are honest, not inflated.

---

## 10. Severity-ranked remediation plan

**High**

1. **Protect `master`.** Enable branch protection: PR-only merges, ≥1 external approval, dismiss stale approvals, required status check **`DeskFlow-CI`**, no force-push/deletion, no admin bypass. (Repository setting; ADR-0007 prerequisite.)
2. **Confirm CI runs green** on `master` and PRs before presenting the project as CI-verified; record the run as evidence.

**Medium**

3. **Fix the stale required-check name** `django` → `DeskFlow-CI` in the four documentation locations listed in §9.1.
4. **Decide and publish licensing.** Add a `LICENSE` (e.g., MIT/Apache-2.0) if open source is intended; otherwise add explicit "All rights reserved"/usage terms and keep the README's non-open-source wording.
5. **Merge or close PR #1** so the public README and docs match the intended presentation.
6. **Reconcile test counts** by publishing one dated, current full-suite count (or removing the single "current" claim in the contribution guide).

**Low**

7. **Address registration account enumeration** (`apps/accounts/forms.py:56`) with a generic response, or document it as an accepted trade-off.
8. **Remove internal artifacts** from the tracked tree or move them out of the public repo: `CLAUDE.md`, `.codex-phase-23.5.3-report.md`, `COMPLETION_REPORT.md`, `PRODUCT_*`.
9. **Delete the mangled 20 KB diff artifact** at repo root.
10. **Scrub local paths** from `docs/PROJECT_STATUS.md:490` and `offline/requirements/pip-version.txt:1`.
11. **Pin third-party Actions to commit SHAs** (`actions/checkout`, `actions/setup-python`) and add Dependabot for `actions` and `pip`.
12. **Add dependency scanning** (`pip-audit` in CI or Dependabot alerts) to cover the currently-unverified CVE surface.

**Informational**

13. Document the intentional fail-open throttle behavior as a deployment prerequisite for an edge rate limit.
14. Consider dropping `'unsafe-inline'` from `style-src` once template inline styles are removed.

---

## 11. Evidence appendix (file references)

- Secret hygiene: `.gitignore` (lines for `.env`, `.env.*`, `*.pem`, `*.key`), `.env.example`, `config/settings/base.py` (secret required, no insecure fallback), `config/settings/production.py` (entropy/host/origin/sender validation).
- Enumeration: `apps/accounts/forms.py:56`; contrast `apps/accounts/backends.py`, `apps/accounts/views.py` (`DeskFlowPasswordResetView`).
- Tenancy/authorization: `apps/organizations/middleware.py`, `apps/organizations/permissions.py`, `apps/access/services.py`, `apps/access/policies.py`, `apps/access/integration.py`, `apps/access/mode.py`, `apps/access/legacy.py`, `apps/api/permissions.py`, `apps/api/views.py`.
- Notifications: `apps/notifications/webhooks.py`, `providers/http.py`, `providers/sanitize.py`.
- Transport/redirect/health: `apps/core/http.py`, `apps/core/views.py`, `apps/core/urls.py`.
- CI: `.github/workflows/ci.yml` (workflow `CI`, job `DeskFlow-CI`, actions at lines 42/44).
- Dependencies: `requirements/base.txt`, `requirements/dev.txt`.
- Doc inconsistencies: as listed in §9 with exact line numbers.
