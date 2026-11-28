# Runbook — Phase 6 Shadow Mode observation

Target: collect a complete, privacy-safe `shadow` observation for every
organization and role category in scope, with one reviewable evidence record per
organization, **without** changing anyone's access, enabling enforcement or
granting any membership automatically.

Normative source: `ACCESS_CONTROL_MIGRATION_PLAN.md` §8.8. This runbook is the
procedure that satisfies it; where the two disagree, §8.8 wins.

## What Shadow Mode does and does not do

- `shadow` computes the new resolver decision and the legacy decision, records
  one safe denial line and one safe coverage line per observed workflow, and
  **returns the legacy decision**. No user sees a change.
- Shadow Mode never grants access, never creates a `ProjectMembership` or
  `TeamMembership`, never repairs a session `authorization_version` entry and
  never writes the database.
- The required configuration throughout is:

  ```
  ACCESS_CONTROL_MODE=shadow          # observation only; never "enforce"
  EXTERNAL_MEMBERSHIP_ROLLOUT=disabled
  ```

  A malformed `ACCESS_CONTROL_MODE` reads as `legacy`. Switching to `enforce` is
  a separate release decision with its own approval (§8.8, "Enforcement gate");
  nothing in this runbook enables it.

## 0. Preconditions

- [ ] The change to observe is deployed at a single known commit, and the
      process that serves the cycle declares it through
      `DJANGO_DEPLOYED_COMMIT` (see "Build identity" below). Without that
      value every event records `deployed_commit=-` and the evidence command
      refuses the log, because no build can be shown to have produced it.
- [ ] The environment is representative of the intended deployment (same code,
      middleware and authorization data shape).
- [ ] `ACCESS_CONTROL_MODE=shadow` is deployed through configuration, not a
      per-request hack, and the process has restarted since it was set.
- [ ] `EXTERNAL_MEMBERSHIP_ROLLOUT=disabled` is confirmed in the same
      environment.
- [ ] The `apps.access.shadow` logger reaches durable, access-controlled storage
      at **`INFO`**, not only `WARNING`: denial lines are warnings and coverage
      lines are informational. A handler that drops `INFO` silently removes the
      coverage evidence and keeps the record incomplete.
- [ ] `legacy` remains available as the rollback (§8.7); no migration or data
      change accompanies the mode switch.

```bash
python manage.py check
python manage.py shell -c "from django.conf import settings; print(settings.ACCESS_CONTROL_MODE, settings.EXTERNAL_MEMBERSHIP_ROLLOUT, settings.DEPLOYED_COMMIT)"
# expect: shadow disabled <the released commit sha>
```

### Build identity

Shadow Mode records **which build** emitted each event and **when**. The commit
comes from `DJANGO_DEPLOYED_COMMIT`, read into `settings.DEPLOYED_COMMIT`
(`apps/access/build_identity.py`), which the deployment process sets in the same
environment that starts Django:

```
DJANGO_DEPLOYED_COMMIT=$(git rev-parse HEAD)   # set at release time, in the service environment
```

The value must be 7–40 hexadecimal characters; anything else (`HEAD`, a tag, a
branch name, an empty string) reads as *no build identity*, so events record
`deployed_commit=-` and evidence refuses them rather than guessing.

This is **deployment-declared metadata, not attested provenance**. The project
has no image build, build server or signed artefact the process could read back,
so the application can prove only that every event carries the same commit the
process was started with — not that the files on disk match that commit. The
evidence record says so: `deployed_commit_source` is
`deployment_declared_environment`, and a process that declares no commit, or a
commit different from the captured events, leaves `rollout_ready` false with an
explicit blocker. Treat a configured deployment variable, a reviewed release
directory and the recorded commit as the available evidence; do not describe the
build as cryptographically verified.

Declared metadata is also an **independent readiness blocker**, not only a
documented caveat. `evidence_problems()` always reports

```
the deployed build is not attested: the deployed commit is declared by the
deployment environment (DJANGO_DEPLOYED_COMMIT) and no build system independently
ties the running code to that commit, so rollout readiness stays blocked until an
attested build identity exists
```

The constant is one string, wrapped above for width. `rollout_ready` is therefore
false even when the process and the captured events agree, every role and
workflow is covered, and an approval document verifies. Collecting diagnostic
observations with declared metadata is supported and useful; it is not
enforcement authorization. Nothing in the command clears the blocker — not a
matching `--commit`, not `--approval`, not the mode. A record whose
`deployed_commit_source` names anything other than
`deployment_declared_environment` is refused, so a saved file cannot rename
declared metadata into attestation. Removing the blocker requires an attested
build identity, which is a separate, reviewed project decision; none exists here.
ADR-0007 (`DECISIONS/ADR-0007-build-attestation.md`, accepted 2026-11-27)
records that architecture — an offline-signed release manifest re-verified in the
running process — and requires an independent, root-owned trust policy outside
the release tree so a signing key can be revoked without a new release. No
manifest, key, trust policy or verifier exists, so nothing in this runbook
changes: `DJANGO_DEPLOYED_COMMIT` remains declared metadata and every record
stays blocked by `UNATTESTED`.

Two operational consequences follow once that architecture exists. An emergency
key revocation is not complete until every affected worker has been drained and
restarted under the current trust policy and its high-water mark — a running
process keeps the policy it accepted at startup, and a policy edit alone does not
change what it trusts. Evidence generation must use the current accepted policy
and mark, and no worker with an unresolved verification state may contribute
events to a record that is claimed rollout-ready.

Both files are written only by a privileged installation procedure run by root
outside request handling. The application's verification is read-only: startup
and evidence generation neither initialize nor advance the mark, and a policy the
mark does not already record is refused rather than accepted. An interrupted
installation leaves a mismatched pair that verification refuses until the
installer completes it from the mark's own `previous` and `target` pairs; an
older policy that does not equal the recorded `previous` pair is refused rather
than completed, and nothing is inferred from version ordering. A recorded
`target` that is wrong is superseded by an authorized abandonment that records a
new, higher version; it is never completed and never removed by hand. Key material
comes only from that root-owned policy, never from the release. No policy, mark,
installer or verifier exists today, so the blocker and this runbook are unchanged.

Event timestamps are **not** operator input either: the application writes
`observed_at` as a timezone-aware UTC ISO 8601 value at emission time
(`datetime.now(datetime.UTC)`, second resolution). A line whose timestamp is
missing, naive, not UTC or not inside the declared window is refused.

## 1. Safe representative data

- Use representative organization, project and team structures: several
  organizations, projects with and without linked teams, and the full role set.
- Do not copy production payloads into a lower environment. Task titles, comment
  bodies and notification text are not needed for this exercise; denial codes,
  identifiers and categorical metadata are.
- External-membership scenarios are exercised with **isolated fixtures while the
  gate stays `disabled`**. Never enable `EXTERNAL_MEMBERSHIP_ROLLOUT` to create a
  scenario. If an external scenario cannot be staged with the gate closed, record
  it as not covered — it does not make the cycle complete.
- Do not "prepare" the data by pre-creating memberships to avoid expected
  denials. That erases the evidence the observation exists to collect.

An environment with no real organizations or no representative activity has not
completed the observation. Say so in the evidence; do not claim §8.8 coverage.

## 2. Observation procedure

1. Record `observation_start`, the environment and the deployed commit **before**
   the first request.
2. Run one complete normal working cycle of the application for each organization
   in scope: sign in as each covered role, list, open details, search, use the
   dashboard, and exercise the API with the same users. Phase 6 converts internal
   surfaces only, so no client route is part of the cycle.
3. Leave the environment in `shadow` for the full cycle. Do not restart into
   `legacy` mid-cycle; a partial cycle is not evidence.
4. Do not repair a stale session or membership during the cycle. A stale session
   is class 4 evidence; resolving it is a follow-up action recorded in the
   evidence, not a silent fix.
5. Record `observation_end` after the last request of the cycle.
6. Capture the log lines from all application processes that served the cycle.
   Coverage is deduplicated per process, so two workers each contribute their own
   lines; one process's log alone may not show the whole cycle.

A test suite, a local `runserver` smoke test or a single request is **not** an
observation cycle. This step must run against the deployed environment and its
real data.

## 3. Required coverage — observed, never declared

Every organization intended for enforcement must show observed activity for each
of these role categories:

| Category | Key |
|---|---|
| Organization owner | `owner` |
| Organization admin | `admin` |
| Ordinary organization member | `member` |
| Project lead | `project_lead` |
| Project contributor | `project_contributor` |
| Project observer | `observer` |
| External membership scenario (isolated fixtures) | `external` |

and for each of these workflows:

| Workflow | Key |
|---|---|
| HTML views | `html_views` |
| API endpoints | `api_endpoints` |
| Object detail access | `detail_access` |
| Lists | `lists` |
| Search | `search` |
| Dashboards and aggregates | `dashboards` |

### How coverage is observed

Two read-only emission points write a coverage line, and only in `shadow`:

- `CurrentOrganizationMiddleware` writes the **organization role** category for
  every authenticated tenant request, after the response, using the resolved
  view name. This is what covers lists, search, dashboards and org pages that
  never ask the policy a question.
- The authorization gate writes the **project or team assignment** category when
  it is asked a project- or team-scoped question, so `project_lead`,
  `project_contributor` and `observer` are observed from the scopes those roles
  actually use.

The line is categorical and application-controlled, and carries the build and
emission time like every denial line:

```
authorization_shadow_coverage organization_id=<uuid> role_category=member workflow_category=detail_access workflow=tasks:detail deployed_commit=<sha> observed_at=2026-11-23T09:14:03+00:00
```

A role key outside the required set (for example a team role or a custom role) is
recorded as `role_category=other`: it is visible to the reviewer but never
satisfies a required category. Search is a filter on the list surface rather than
a route; a list request carrying a non-empty `q` is recorded as `search`, and the
query text is never read or written.

Coverage is deduplicated per process for volume control. That is not a permission
cache and never changes an authorization decision.

`report_shadow_evidence` derives the covered categories from these lines alone.
It has no option to declare them, so a list of category names typed on the
command line cannot produce coverage.

### Known coverage boundaries

- A category that no request exercised remains **uncovered** and blocks
  readiness. Do not describe it as covered because the code path exists.
- Organization pages that resolve the tenant from the URL evaluate through
  `decision_for_membership`, which does not emit a *denial* record, and the
  render-time `permission_map` deliberately records nothing (it asks about many
  codes per page). Their *workflow* is still observed by the middleware, and
  their legacy outcome is unchanged; narrowing evidence comes from project, team,
  task and API routes, which do record denials.
- List, search and dashboard querysets apply the policy only in `enforce`; in
  `shadow` they return the legacy tenant queryset. Their workflow coverage is
  observed, but a row the new policy would hide is discovered by opening its
  detail route with the same actor, which does record and classify the denial.
  Exercise detail access for each listed object whose visibility matters.
- Work that does not pass through the tenant middleware (management commands,
  scripts, background jobs) emits neither denial nor coverage lines. It is not
  part of an observed request cycle.
- Records written before the build-identity and timestamp fields existed are
  refused by the evidence command (a missing field is not guessed, and it cannot
  show which build produced it). Such a log must be **recollected** with the
  observed commit deployed and `DJANGO_DEPLOYED_COMMIT` set; it cannot be
  relabelled after the fact.

## 4. Reading the records

Each denial the new decision makes writes one line to `apps.access.shadow`:

```
authorization_shadow code=task.view legacy=allow new=deny user_id=<uuid> organization_id=<uuid> object_id=<uuid> legacy_rule=member workflow=tasks:detail classification=missing_intended_membership deployed_commit=<sha> observed_at=2026-11-23T09:14:02+00:00
```

Identifiers, the permission code, the class and the matched workflow only —
never a title, comment body, email address, token or role name. `workflow` is
the resolved view name (`tasks:detail`, `api-v1:task-list`), an
application-controlled identifier; a request without a router match logs `-`.
`new=deny` is the resolver's answer; `legacy=...` is what the user actually
received, because `shadow` returns the legacy decision.

Coverage lines are described in §3. Both kinds carry the organization id, the
deployed commit and the UTC emission time, so a log can always be attributed to
exactly one tenant and one build, or refused.

### Build and window verification

The evidence command derives provenance from the events, not from the flags:

- every captured line must carry `deployed_commit` and `observed_at`;
- all lines must name the **same** commit; a mixed-build log is refused whole,
  never split, merged or averaged;
- every `observed_at` must be valid, timezone-aware UTC, and inside the
  declared `--start`/`--end` window; an event before the start or after the end
  invalidates the log rather than being silently dropped;
- `--commit` is an **assertion** that must equal the commit the events carry;
  the record's `deployed_commit` is the observed one, so labelling another
  build's log with the requested commit fails;
- the record also stores `observed_first_event_at` and
  `observed_last_event_at`, the derived span of the events it was built from, so
  a reviewer can check the window without re-reading the log;
- the process that runs the command must itself declare the same commit
  (`DJANGO_DEPLOYED_COMMIT`), otherwise the record is blocked with an explicit
  provenance problem.

A log that fails any of these is not partially usable evidence. Recollect the
cycle; do not edit log lines, and do not pass a different `--commit`.

## 5. Denial classification

Classify **every** observed denial as exactly one of:

| Class | Meaning | Action |
|---|---|---|
| `expected` | The new access model intends this denial, or the legacy answer was a denial too, so the user's outcome does not change. | Record it. No change. |
| `missing_intended_membership` | No assignment row exists at all for the project/team (and no `access_all_projects`/`access_all_teams`). | An administrator grants the intended `ProjectMembership`/`TeamMembership` through the existing UI or API, deliberately and per row. Never by migration, script or fixture. |
| `resolver_or_integration_defect` | The resolver denied something its own inputs grant, a scope object belongs to another tenant, or a call site passed a mismatched scope/object. | Fix the code, then observe the corrected code again with a fresh cycle. |
| `invalid_stale_or_revoked_membership_or_session` | The `ProjectMembership`/`TeamMembership` row exists but is inactive (revoked), the organization membership is inactive, or the session `authorization_version` is missing/stale/malformed. | Resolve the underlying state (re-authenticate, restore the membership through the approved path). Never copy the database version into the session, and never add a second row to paper over a revoked one. |
| `unclassified` | The classifier could not explain the denial, or the reviewer has not decided yet. | Investigate. **Blocks enforcement** and is always counted as unresolved. |

Unexpected denials are either fixed or resolved by an explicit, authorized grant.
An unclassified denial is never discarded, rounded away or relabelled to make the
record look complete. The classifier is rule-based and conservative: it never
labels an ambiguous denial `expected`, and an active assignment that still fails
admission is reported as a resolver defect rather than a user outcome.

`report_missing_project_access --organization SLUG` remains the read-only
worklist for finding members whose history sits in projects they are not admitted
to. It writes nothing; grants stay manual.

## 6. Evidence collection

One record per organization. The record has four explicit stages, so a skeleton
can never be presented as reviewed evidence:

| Stage | Produced by | Meaning |
|---|---|---|
| `template` | `--template` | Blank skeleton with the open problems. Proves nothing; never rollout-ready. |
| `populated` | a normal run | Built from actual captured observations, not yet reviewed. Never rollout-ready. |
| `reviewed` | the same run with `--review` | The named reviewer and date are recorded. Still **not** approved and never rollout-ready. |
| `approved` | the same run with `--approval FILE` | Carries a release-owner approval document. Readiness additionally needs that approval to verify against a trust source — see below. |

The organization is identified by UUID and resolved against the `Organization`
table; a slug, a display name or a free-text label is not an identity and is
refused. Every denial and coverage line must carry that same organization id: a
missing, foreign or mixed tenant is refused, never re-labelled or silently
dropped.

Build the skeleton before the cycle, if useful:

```bash
python manage.py report_shadow_evidence --organization-id <organization-uuid> --template
```

After the cycle, build the populated record, then re-run it with `--review` at
review time (same arguments plus the reviewer and date):

```bash
python manage.py report_shadow_evidence \
  --organization-id 8b1c…-… \
  --environment staging \
  --commit <deployed-commit-sha> \
  --start 2026-11-23T08:00:00+00:00 \
  --end 2026-11-24T08:00:00+00:00 \
  --records /var/log/deskflow/shadow.log \
  --reviewer "Release owner" \
  --review-date 2026-11-24 \
  --unresolved 0 \
  --grant "project 9f2…: granted project_contributor to 41c…" \
  --fix "resolver: scope project before admission (commit abc1234)" \
  --output shadow-evidence-8b1c.json \
  --review
```

What the command guarantees:

- It runs only while `ACCESS_CONTROL_MODE=shadow`; in `legacy` or `enforce` it
  refuses, and it never changes the setting.
- The organization is resolved from the database, and every captured line must
  belong to it. One record, one verified tenant.
- Denial counts come from the log alone, and the covered role and workflow
  categories are derived from the captured coverage lines, not from an operator's
  list. The command has no `--roles`, `--workflows` or `--approve` option.
- Unclassified denials are added to `unresolved_denials`; they cannot be set to
  zero by hand, and any remaining unresolved denial blocks readiness.
- The deployed commit and the observation window are verified against the
  events, not taken from the flags. The record's commit is derived from the
  captured lines, `--commit` must equal it, every event must lie inside
  `--start`/`--end`, and a mixed-build, out-of-window or pre-provenance line is
  refused whole. See "Build and window verification" in §4.
- A log line with an unexpected field is refused, and the error names the field
  but never its value, so pasted content cannot leak into a terminal or the file.
- `--require-ready` exits non-zero while any §8.8 condition fails; the JSON is
  still written so the reviewer can see exactly what is missing.
- It is read-only: no membership, role, session or setting is written.

The record contains: the verified organization identity (uuid and slug),
environment, the deployed commit derived from the events and its source
(`deployment_declared_environment`), observation start/end, the derived first and
last event timestamps, observed role categories,
observed workflow categories, the workflow identifiers actually observed, the
coverage-observation count, total denials, denial counts by class, the
unclassified count, representative safe denial codes, object identifiers,
unresolved count, corrective actions, approved membership grants, reviewer, review
date, the mode it was collected in, the record stage, the approval document (if
any), and `rollout_ready` with its `problems` list.

`rollout_ready` is true only for an `approved` record whose approval verifies
**and** whose deployed build is attested. This project cannot attest a build, so
no record is rollout-ready: every `problems` list carries the unattested-build
blocker. Independently of it, a populated or reviewed record, a skeleton, any
unobserved role or workflow, any unclassified denial, any unresolved denial or
any missing field also keeps readiness false, and the `problems` list names each
reason. Re-reading a saved record re-derives the same list, blocker included.

`--grant` and `--fix` are free-text notes written into the record. Keep them to
the action, the decision and safe identifiers (project/team/membership ids);
never paste a task title, comment body, email address or other content into
them. Each entry must be a short single line.

### Approval is not self-declaration

`--review` records a review; it does not approve. `--approval FILE` attaches a
JSON approval document naming the reviewer, organization, deployed commit, review
date and `evidence_digest()` of the record. That digest covers the record's
content except four derived fields — the approval, `rollout_ready`, `problems`
and the record stage — so the approval is bound to the covered content and the
commit, and any later edit to a covered field invalidates it. The excluded fields
are recomputed on every read, not carried by the digest.

That document only counts if the reviewer can be checked against a **trust
source** — a deployment-controlled answer to "is this person an authorized
release owner". This project has none: there is no release-owner directory,
signing key, attestation service or identity binding, and §8.8 forbids inventing
an attestation service for this gate. The external-membership readiness gate
(§9.8) is likewise a written release artefact, not a verified identity.

So `report_shadow_evidence` reports **every** claimed approval with the blocking
problem `release-owner approval cannot be verified: this project has no configured
trust source for release-owner identity`, and `rollout_ready` stays false. This is
deliberate: an approval entered by the same operator who produced the evidence is
not an authorized release approval. Resolving it is a project decision about the
trust anchor, not a flag. The build-side anchor in ADR-0007 has its own
prerequisite: reviewed key definitions are usable only behind a protected
`master` (pull-request merges, an independent approval, a required `django`
check), and that protection is not enabled, so no new key could become trusted
and the unattested-build blocker stands; a revocation-only policy change, which
keeps the key set and only removes trust, is still installable.

## 7. Reviewer responsibilities

The authorized release owner, not the operator:

- [ ] Confirmed the environment and commit match the code proposed for
      enforcement.
- [ ] Confirmed the organization in the record is the organization observed, and
      that no evidence from another tenant is present.
- [ ] Confirmed the cycle covered every organization in scope, and that the
      record's observed role and workflow categories are the ones actually
      exercised.
- [ ] Read every non-`expected` denial and agreed with its class; confirmed a
      revoked membership was classified as state, not as a missing grant.
- [ ] Confirmed every `missing_intended_membership` was granted deliberately,
      or is counted as unresolved.
- [ ] Confirmed every `resolver_or_integration_defect` was fixed and
      re-observed, not waived.
- [ ] Confirmed every
      `invalid_stale_or_revoked_membership_or_session` was resolved at its
      source.
- [ ] Confirmed `unclassified` and `unresolved_denials` are zero.
- [ ] Confirmed the record names one deployed commit and one observation
      window, and understood that the commit is deployment-declared: this is
      consistency evidence, not attestation of the running artefact.
- [ ] Recorded the approval through a mechanism the project can verify. Until a
      trust source exists, record the review and treat approval as outstanding.
- [ ] Stored the record with the release decision and dated the approval.

## 8. Completion criteria

An observation cycle is complete only when, for every organization in scope:

- the build that produced the evidence is independently attested, so
  `rollout_ready` can be true (stage `approved`, not `populated`, `reviewed` or
  `template`); while provenance is only deployment-declared, this criterion
  cannot be met and no record is rollout-ready;
- the record's organization identity was resolved from the database and every
  captured line belongs to it;
- the covered role and workflow categories were observed in the captured
  coverage lines, with none of the required categories missing;
- the cycle spanned at least one full normal working cycle, with start and end
  recorded;
- every denial has exactly one class and none is `unclassified`;
- no unexpected denial is unresolved and no approved grant is outstanding;
- the observed code is the code proposed for enforcement (otherwise a fresh
  observation is required);
- the release-owner approval verifies against the project's trust source, and
  the record is signed and dated.

Passing tests, a clean local run or a complete evidence file are **not** rollout
approval and do not switch the mode.

### Conditions that block enforcement

Switching to `enforce` is blocked while any of these is true:

- the deployed build provenance is unattested (the project's current state), so
  no evidence record can be rollout-ready;
- any organization in scope has not completed its cycle;
- the organization identity is missing or the log contains another tenant's
  records;
- any required role or workflow category was not observed;
- any observed denial is unclassified;
- any unexpected denial is unresolved;
- an intended membership grant is still outstanding;
- the observed code differs from the code proposed for enforcement, with no
  fresh observation of that code;
- the captured events do not name one deployed commit, lie outside the declared
  window, or the running process does not declare the same commit;
- the evidence record is a template, populated or merely reviewed, or is missing
  a mandatory field;
- the release-owner approval cannot be verified, which is currently always the
  case because no trust source is configured.

The release owner explicitly approves the evidence before the setting is
changed; a passing command or an operator's decision is not approval.

## 9. Rollback

Set `ACCESS_CONTROL_MODE=legacy` and restart the process. The legacy decision was
already the effective one during `shadow`, so user-visible behaviour does not
change; only the comparison logging stops. No schema change, no data change, no
membership change. `legacy` stays the immediate rollback for the whole phase,
including after any later enforcement.

Keep the collected evidence: it documents what was observed even if the cycle is
abandoned.

## 10. What this runbook does not authorize

- `ACCESS_CONTROL_MODE=enforce`.
- `EXTERNAL_MEMBERSHIP_ROLLOUT=enabled`.
- Production migrations, primary-database changes or automated membership
  repair.
- Phase 7 client surfaces, publishing or notification-audience work.
- Treating a reviewer name, a `--review` run or an approval document as an
  authorized release approval while no trust source exists.
- Any claim that an observation happened when it was not run against
  representative deployed data with recorded evidence.
