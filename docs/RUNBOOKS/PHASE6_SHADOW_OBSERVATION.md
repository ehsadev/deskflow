# Runbook — Phase 6 Shadow Mode observation

Target: collect a complete, privacy-safe `shadow` observation for every
organization and role category in scope, with one reviewable evidence record per
organization, **without** changing anyone's access, enabling enforcement or
granting any membership automatically.

Normative source: `ACCESS_CONTROL_MIGRATION_PLAN.md` §8.8. This runbook is the
procedure that satisfies it; where the two disagree, §8.8 wins.

## What Shadow Mode does and does not do

- `shadow` computes the new resolver decision and the legacy decision, records
  one safe line per denial the new decision makes, and **returns the legacy
  decision**. No user sees a change.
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

- [ ] The change to observe is deployed at a single known commit; record it.
- [ ] The environment is representative of the intended deployment (same code,
      middleware and authorization data shape).
- [ ] `ACCESS_CONTROL_MODE=shadow` is deployed through configuration, not a
      per-request hack, and the process has restarted since it was set.
- [ ] `EXTERNAL_MEMBERSHIP_ROLLOUT=disabled` is confirmed in the same
      environment.
- [ ] The `apps.access.shadow` logger at `WARNING` reaches durable, access-
      controlled storage that covers the whole observation window. One line per
      denial is the raw evidence.
- [ ] `legacy` remains available as the rollback (§8.7); no migration or data
      change accompanies the mode switch.

```bash
python manage.py check
python manage.py shell -c "from django.conf import settings; print(settings.ACCESS_CONTROL_MODE, settings.EXTERNAL_MEMBERSHIP_ROLLOUT)"
# expect: shadow disabled
```

## 1. Safe representative data

- Use representative organization, project and team structures: several
  organizations, projects with and without linked teams, and the full role set.
- Do not copy production payloads into a lower environment. Task titles, comment
  bodies and notification text are not needed for this exercise; denial codes,
  identifiers and role categories are.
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

A test suite, a local `runserver` smoke test or a single request is **not** an
observation cycle. This step must run against the deployed environment and its
real data.

## 3. Required coverage

Every organization intended for enforcement, and for each of these role
categories (the evidence record names them):

| Category | Key |
|---|---|
| Organization owner | `owner` |
| Organization admin | `admin` |
| Ordinary organization member | `member` |
| Project lead | `project_lead` |
| Project contributor | `project_contributor` |
| Project observer | `observer` |
| External membership scenario (isolated fixtures) | `external` |

Workflows exercised, and named in the evidence record:

| Workflow | Key |
|---|---|
| HTML views | `html_views` |
| API endpoints | `api_endpoints` |
| Object detail access | `detail_access` |
| Lists | `lists` |
| Search | `search` |
| Dashboards and aggregates | `dashboards` |

## 4. Reading a denial record

Each denial the new decision makes writes one line to `apps.access.shadow`:

```
authorization_shadow code=task.view legacy=allow new=deny user_id=<uuid> organization_id=<uuid> object_id=<uuid> legacy_rule=member workflow=tasks:detail classification=missing_intended_membership
```

Identifiers, the permission code, the class and the matched workflow only —
never a title, comment body, email address, token or role name. `workflow` is
the resolved view name (`tasks:detail`, `api:project-list`), an
application-controlled identifier; a request without a router match logs `-`.
`new=deny` is the resolver's answer; `legacy=...` is what the user actually
received, because `shadow` returns the legacy decision.

### Known coverage boundaries

- Organization pages that resolve the tenant from the URL evaluate through
  `decision_for_membership`, which does not emit a shadow record, and the
  render-time `permission_map` deliberately records nothing (it asks about many
  codes per page). Those surfaces keep their legacy outcome and are not a source
  of access narrowing; the narrowing evidence comes from project, team, task and
  API routes, which do record.
- List, search and dashboard querysets apply the policy only in `enforce`; in
  `shadow` they return the legacy tenant queryset, because the switch is
  deliberately not consulted outside enforcement. A row the new policy would
  hide is therefore discovered by opening its detail route with the same actor,
  which does record and classify the denial. Exercise detail access for each
  listed object whose visibility matters to the review.
- Records written before the classification field existed are refused by the
  evidence command (a missing class is not guessed). Collect the cycle with the
  observed commit, not with older log lines.

## 5. Denial classification

Classify **every** observed denial as exactly one of:

| Class | Meaning | Action |
|---|---|---|
| `expected` | The new access model intends this denial, or the legacy answer was a denial too, so the user's outcome does not change. | Record it. No change. |
| `missing_intended_membership` | The actor is not admitted to the project/team (no active assignment and no `access_all_projects`/`access_all_teams`). | An administrator grants the intended `ProjectMembership`/`TeamMembership` through the existing UI or API, deliberately and per row. Never by migration, script or fixture. |
| `resolver_or_integration_defect` | The resolver denied something its own inputs grant, or a call site passed a foreign/mismatched scope object. | Fix the code, then observe the corrected code again with a fresh cycle. |
| `invalid_stale_or_revoked_membership_or_session` | Missing, stale or revoked session `authorization_version`, or an unusable membership. | Resolve the underlying state (re-authenticate, restore the membership through the approved path). Never copy the database version into the session. |
| `unclassified` | The classifier could not explain the denial, or the reviewer has not decided yet. | Investigate. **Blocks enforcement** and is always counted as unresolved. |

Unexpected denials are either fixed or resolved by an explicit, authorized grant.
An unclassified denial is never discarded, rounded away or relabelled to make the
record look complete. The classifier is rule-based and conservative: it never
labels an ambiguous denial `expected` — anything it cannot explain stays
`unclassified` for a reviewer to decide.

`report_missing_project_access --organization SLUG` remains the read-only
worklist for finding members whose history sits in projects they are not admitted
to. It writes nothing; grants stay manual.

## 6. Evidence collection

One record per organization. The record has three explicit stages, so a
skeleton can never be presented as reviewed evidence:

| Stage | Produced by | Meaning |
|---|---|---|
| `template` | `--template` | Blank skeleton with the open problems. Proves nothing; never rollout-ready. |
| `populated` | a normal run | Built from actual captured observations, not yet reviewed. Never rollout-ready. |
| `approved` | the same run with `--approve` | Reviewed and approved by the named release owner. Only this stage can become rollout-ready. |

Build the skeleton before the cycle, if useful:

```bash
python manage.py report_shadow_evidence --organization acme --template
```

After the cycle, build the populated record, then re-run it with `--approve` at
review time:

```bash
python manage.py report_shadow_evidence \
  --organization acme \
  --environment staging \
  --commit <deployed-commit-sha> \
  --start 2026-11-23T08:00:00+00:00 \
  --end 2026-11-24T08:00:00+00:00 \
  --roles owner,admin,member,project_lead,project_contributor,observer,external \
  --workflows html_views,api_endpoints,detail_access,lists,search,dashboards \
  --records /var/log/deskflow/shadow.log \
  --reviewer "Release owner" \
  --review-date 2026-11-24 \
  --unresolved 0 \
  --grant "project 9f2…: granted project_contributor to 41c…" \
  --fix "resolver: scope project before admission (commit abc1234)" \
  --output shadow-evidence-acme.json \
  --approve \
  --require-ready
```

What the command guarantees:

- It runs only while `ACCESS_CONTROL_MODE=shadow`; in `legacy` or `enforce` it
  refuses, and it never changes the setting.
- Denial counts come from the log alone, so the record cannot claim a
  distribution the log does not show.
- Records from more than one organization are refused: one record, one tenant.
- Unclassified denials are added to `unresolved_denials`; they cannot be set to
  zero by hand.
- A log line with an unexpected field is refused, and the error names the field
  but never its value, so pasted content cannot leak into a terminal or the file.
- `--require-ready` exits non-zero while any §8.8 condition fails; the JSON is
  still written so the reviewer can see exactly what is missing.
- It is read-only: no membership, role, session or setting is written.

The record contains: organization identifier, environment, deployed commit,
observation start/end, covered role categories, declared workflow categories,
the workflow identifiers actually observed, total denials, denial counts by
class, the unclassified count, representative safe denial codes, object
identifiers, unresolved count, corrective actions, approved membership grants,
reviewer, review date, the mode it was collected in, the record stage, and
`rollout_ready` with its `problems` list.

`rollout_ready` is true only for an `approved` record. A populated record, a
skeleton, any unclassified denial or any missing field keeps it false, and the
`problems` list names each reason.

`--grant` and `--fix` are free-text notes written into the record. Keep them to
the action, the decision and safe identifiers (project/team/membership ids);
never paste a task title, comment body, email address or other content into
them. Each entry must be a short single line.

## 7. Reviewer responsibilities

The authorized release owner, not the operator:

- [ ] Confirmed the environment and commit match the code proposed for
      enforcement.
- [ ] Confirmed the cycle covered every organization in scope, every required
      role category and every required workflow, for a complete working cycle.
- [ ] Read every non-`expected` denial and agreed with its class.
- [ ] Confirmed every `missing_intended_membership` was granted deliberately,
      or is counted as unresolved.
- [ ] Confirmed every `resolver_or_integration_defect` was fixed and
      re-observed, not waived.
- [ ] Confirmed every
      `invalid_stale_or_revoked_membership_or_session` was resolved at its
      source.
- [ ] Confirmed `unclassified` and `unresolved_denials` are zero.
- [ ] Stored the record with the release decision and dated the approval.

## 8. Completion criteria

An observation cycle is complete only when, for every organization in scope:

- the record was produced by `report_shadow_evidence --approve` with
  `rollout_ready=true` (stage `approved`, not `populated` or `template`);
- the cycle spanned at least one full normal working cycle, with start and end
  recorded;
- every required role category and workflow is listed;
- every denial has exactly one class and none is `unclassified`;
- no unexpected denial is unresolved and no approved grant is outstanding;
- the observed code is the code proposed for enforcement (otherwise a fresh
  observation is required);
- the authorized release owner signed and dated the record.

Passing tests, a clean local run or a complete evidence file are **not** rollout
approval and do not switch the mode.

### Conditions that block enforcement

Switching to `enforce` is blocked while any of these is true:

- any organization in scope has not completed its cycle;
- any observed denial is unclassified;
- any unexpected denial is unresolved;
- an intended membership grant is still outstanding;
- the observed code differs from the code proposed for enforcement, with no
  fresh observation of that code;
- the evidence record is a template or merely populated, or is missing a
  mandatory field.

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
- Any claim that an observation happened when it was not run against
  representative deployed data with recorded evidence.
