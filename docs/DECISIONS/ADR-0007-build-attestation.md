# ADR-0007 — Offline-signed release manifest for build attestation

- **Status:** Accepted — architecture decision only; implementation pending
- **Date:** 2026-11-27
- **Phase:** 18 (deployment verification) — prerequisite for Phase 6 enforcement

> **Nothing in this ADR is implemented.** No manifest generator, signing tool,
> verifier, key, schema or test exists in the repository. `UNATTESTED` in
> `apps/access/build_identity.py` still blocks every Shadow Mode evidence record,
> `approval_trust_source()` still returns `None`, `ACCESS_CONTROL_MODE` is still
> `legacy`, `EXTERNAL_MEMBERSHIP_ROLLOUT` is still `disabled`, no observation
> cycle has run, no release has been approved and enforcement has not been
> enabled. This document records the architecture those changes would follow.

## Context

### What the deployment can prove today

Shadow Mode evidence is bound to a build through a single configuration value:

```text
DJANGO_DEPLOYED_COMMIT → settings.DEPLOYED_COMMIT → apps.access.build_identity
```

The deployment sets it in the environment that starts Uvicorn. The application
records it with every observation event, requires all events in a log to carry
the same value, and refuses events that do not carry one. The record labels its
provenance `deployment_declared_environment`, and `evidence_problems()` appends
`UNATTESTED` to every record, so `rollout_ready` is false even when the runtime
commit, the event commits, the coverage categories and a claimed approval all
agree.

That is accurate, not overcautious. The value is asserted by the same party the
mechanism is supposed to check:

- Anyone who can write the service environment can set it to any hexadecimal
  string. Nothing compares it to the files on disk.
- The application proves only that its events agree with **itself**, over time.
  A process started on modified source with a plausible declared commit produces
  a self-consistent record that names a commit it never ran.
- There is no build step whose output could be independently inspected, and no
  artefact whose identity the process could read back.
- `docs/DEPLOYMENT.md` installs code with `pip install -r requirements/base.txt`
  and a release directory; nothing records what was installed or who approved
  it.

A declared commit is therefore a **claim about provenance**, and treating it as
provenance is exactly the failure the blocker exists to prevent. The blocker is
also an independent one: it is derived from the record alone, survives a
re-read, and cannot be cleared by a matching `--commit`, an approval document or
an approval trust callback. Deleting it without a real mechanism would convert a
known unknown into a false statement, so it stays until verification actually
happens in the running process.

### Why the deployment shape rules out the obvious alternatives

`compose.yaml` runs PostgreSQL 17 and nothing else; the Django process runs from
a virtual environment on the host, behind Nginx, on loopback. There is no
`Dockerfile`, no registry, no CI build step that produces a deployable artefact
(`.github/workflows/ci.yml` has a single test job with `contents: read`), and no
remote CI run has been observed for any revision. "We use Docker" is true only
of the database; containerising the application would be a new deployment
architecture adopted for the sake of an attestation feature.

A signed container image would prove what was pushed to a registry. It would not
prove what the process imported unless the process reads its own image identity
and verifies the files it loaded — the same in-process verification this ADR
defines, with an added build, registry and runtime layer that the project does
not otherwise need. If DeskFlow is containerised later, the same trust model
should be revisited and the image digest adopted as the artifact identity.

### Repository visibility

The GitHub repository is **public**. Public visibility is not a weakness here and
must not be used as a trust boundary:

- Public keys, the manifest schema, the verification code and this document are
  public by design. A public key is not a secret.
- The trust anchor is **repository write access under enforced branch
  protection, plus review**, not secrecy: a key definition is reviewable because
  it reached the released branch through a reviewed pull request, and it becomes
  usable only when a privileged installation on the host records it in the
  root-owned trust policy. The first half of that sentence is a prerequisite the
  repository does not satisfy today — see "Repository trust anchor and branch
  protection".
- Private keys, production secrets and sensitive deployment details must never
  be committed, and must not be the only thing standing between an attacker and
  a forged release.
- Because the repository is public, the manifest is public too. Manifest content
  must therefore stay free of secrets, hostnames, credentials and personal data.

Git commits in this repository are unsigned, and `AGENTS.md` places Git signing
configuration out of scope. An unsigned commit carries no cryptographic evidence
about who wrote it or when, so the source-commit identity is bound by how the
commit reached the released branch and not by the commit itself. That places the
whole anchor on branch protection and review, which is why "Repository trust
anchor and branch protection" makes protection a prerequisite rather than an
assumption. The limitation carries into every guarantee below.

## Options considered

1. **Signed container image plus image digest (Approach A).** Strong, standard,
   and the right end state for a containerised deployment; requires a
   `Dockerfile`, an image build, a registry, digest pinning and a runtime
   identity read-back. None of that exists, and the application is not
   containerised.
2. **Signed release manifest over the installed tree (Approach B).** The build
   signer signs a canonical manifest of every in-scope file plus its metadata;
   the running process verifies the signature and re-hashes the tree it is
   serving from. Fits the host-based deployment and verifies the code actually
   installed.
3. **Git checkout plus a signed manifest over the Git tree (Approach C).**
   Attractive because `git cat-file` gives an authenticated tree hash for free,
   but it requires `.git` metadata and a worktree on Production, and the tree
   that runs is not the Git tree: `collectstatic` adds `staticfiles/` with hashed
   names after install, and that output materially serves users. Binding only
   Git-tracked content would leave the served assets unattested, or force a
   verification that silently excludes them.
4. **An external attestation service (in-toto, Sigstore, a transparency log).**
   Strong ecosystem answers to the same problem; each adds either a network
   dependency, an identity provider, or a hosted service that the project has no
   account for, and none has been evaluated here.

## Decision

**Approach B — a signed release manifest, verified by the running process.**

- The release tree is generated by a deterministic manifest containing one
  SHA-256 entry per in-scope file plus the metadata that identifies the source
  commit, the release and the generator version.
- The manifest is signed **offline** with an Ed25519 **Build Private Key** that
  never exists on GitHub, in CI secrets, in the repository, on the Production
  server, in the release artefact, or in application configuration.
- The signature is **detached**, so the signed bytes are exactly the manifest
  bytes and do not contain a signature over themselves.
- The application verifies the signature against a **public key carried by the
  independent, root-owned trust policy** held outside the release tree,
  re-hashes the installed tree, and refuses to treat evidence as verified when
  anything differs, is missing, or was added. Revocation is therefore possible
  without building or deploying a new application release.
- A separate root-owned **high-water mark** outside the release tree refuses a
  rolled-back policy, and an emergency revocation is complete only after the
  workers that accepted the previous policy have been drained and restarted
  under the new one.
- **Git-tree binding is optional in the generation process.** The manifest
  records `source.commit`, and the signer may cross-check tracked file digests
  against `git archive <commit>` output. Production needs no `.git` directory,
  no worktree and no Git client.
- The artifact identity bound by a release approval is the **Artifact Digest**:
  the SHA-256 of the canonical manifest bytes. It is not the commit, and not a
  container image digest.
- `DJANGO_DEPLOYED_COMMIT` is **demoted to an assertion**: it must match
  `source.commit` in a verified manifest, and never becomes the source of
  attestation itself.

This ADR does not implement any of it, and does not choose a signing tool,
manifest file location on the host, or evidence-field names beyond the binding
described under "Artifact and approval binding".

## Trust identities

Five identities stay distinct. No single SHA, environment variable or record
field stands in for another.

| # | Identity | What it is | Evidence that establishes it | How it is bound |
|---|---|---|---|---|
| 1 | **Source Commit Identity** | The reviewed Git revision the release was cut from | A commit in the repository history, reachable from the released branch | `source.commit` in the manifest; optionally cross-checked by comparing tracked file digests against `git archive <commit>` |
| 2 | **Build / Artifact Identity** | The exact installed file tree, including generated assets | The Ed25519 Build signature over the canonical manifest, under a public key the root-owned host policy carries and trusts | `artifact_digest` = SHA-256 of the canonical manifest bytes |
| 3 | **Deployment Identity** | Which installation, on which host, at which time, under which operator procedure | Operator record: `release_id`, install directory, `deployed_at`, installed-by procedure; corroborated by the tree the process verifies | `release_id` recorded in evidence and in the approval; **not** cryptographic on its own |
| 4 | **Verified Release Tree / Runtime Environment Observation** | That the declared release files on disk matched the signed manifest at verification time, plus recorded facts about the process that is running | In-process re-hash of the release tree against the signed manifest; observed Python implementation and version, executable path, loaded first-party module origins, `release_id`, `artifact_digest`, verification time and trust-policy version | The tree must equal the verified manifest's entries, and a mismatch is a blocking problem. The observations are diagnostic facts, **not** proof that the process executed only those bytes |
| 5 | **Release Owner Approval Identity** | Who authorized this evidence for enforcement | Ed25519 **Approval** signature over a canonical approval document | Approval binds `evidence_sha256` **and** `artifact_digest`; the reviewer resolves through the accepted approval key set in the root-owned host policy, with purpose `release-approval` |

Why they cannot collapse:

- **Commit ≠ Artifact.** `collectstatic` writes `staticfiles/` with hashed names
  and `staticfiles.json` after the code is installed (DEPLOYMENT.md step 5).
  Those files are served to users and are not in Git, so two releases of the
  same commit can differ in what is served.
- **Artifact ≠ Verified Release Tree.** The manifest describes the tree the
  signer saw. Only hashing the installed files shows what is on disk now.
  Copying a release directory, restoring from a backup, or editing one file
  after install all break equality without touching the manifest. What is on
  disk, in turn, is not the same claim as what the interpreter loaded into
  memory — see "Verified Release Tree and runtime observations".
- **Deployment ≠ Artifact.** `release_id` says which install an operator claims
  to have performed; it is an operational label that a manifest digest
  corroborates, not a replacement for it.
- **Approval ≠ Build.** An approval is a statement by a person about evidence.
  It authorizes; it attests nothing about code. A valid approval over an
  unverified build must leave readiness false, which is why the two gates are
  reported as separate problems.

Two guards follow from this table and are binding on implementation:

- `DJANGO_DEPLOYED_COMMIT` is an **assertion only**. Comparing it with a verified
  manifest's `source.commit` is a consistency check; it never establishes
  attestation, and a correct-looking value proves nothing on its own.
- Neither gate substitutes for the other. A valid approval never clears a failed
  build-verification result, and a valid build verification never establishes
  release-owner approval or its trust source.

## Cryptographic design

### Algorithm

- **Ed25519** (RFC 8032) for both trust domains. 32-byte public keys, 64-byte
  signatures, no algorithm parameters to negotiate, no ASN.1 parsing surface,
  no signature-malleability caveat needing a DER canonicalisation rule.
- **Signing is deterministic.** RFC 8032 defines Ed25519 with no per-signature
  randomness: the same message and the same private key always produce the same
  64-byte signature. A re-sign of unchanged canonical bytes yields the identical
  signature value, so a signature is neither an identifier nor a freshness token,
  and two different signatures over identical canonical bytes mean different
  content or a different key — never "a newer signing event".
- Ed25519 support is already available through the `cryptography` package, which
  is already an explicit direct pin in `requirements/base.txt`
  (`cryptography==50.0.2`, listed there among `pywebpush`'s pinned
  requirements). No dependency change is required or made by this ADR, and no
  new cryptographic dependency is introduced by this decision.
- No key, key definition, signature, trust policy or trust anchor is created or
  implied here. The implementation starts with an empty key table and an empty
  trust policy, and that state verifies nothing.

### Canonical manifest serialization

Determinism is a requirement, not a nicety: from identical tree content the
signer and the verifier must produce identical canonical bytes, so a reviewer can
recompute the same digest. Every equality claimed below is equality of that
canonical serialization, and a digest comparison is treated as equality of the
content it covers on the assumption that SHA-256 is collision-resistant. It is
not an inspection of every byte, and a future collision would break it.

- UTF-8 JSON, ASCII-only content, no BOM, no trailing newline.
- Object keys sorted lexicographically; separators exactly `,` and `:` with no
  spaces; this matches the convention `evidence_digest()` already uses for
  evidence records.
- Arrays keep a defined order (tree entries sorted by `path`, byte-wise).
- Paths are relative, POSIX-separated (`/`), no leading `./`, no `..`, no NUL.
  Absolute paths, hostnames, user names and install directories are never
  serialized, so the same tree signed on two machines yields the same bytes.
- Digests are lowercase hex SHA-256. Sizes are decimal strings. Timestamps are
  ISO 8601 UTC at second resolution with an explicit `+00:00` offset.
- The only timestamp is `created_at`, supplied as an argument to the generator.
  Regenerating the manifest for the same tree with the same `created_at` must
  produce identical bytes; a generator that embeds a clock reading, mtime, inode
  or locale-dependent ordering is a defect.
- Numbers that could be integers or floats (none are expected) are serialized as
  strings, avoiding cross-language numeric formatting differences entirely.

### Exact signed bytes

The signed message is **the canonical manifest bytes exactly as stored**:

```text
signature = Ed25519_Sign(build_private_key, canonical_manifest_bytes)
```

The signature is **detached**, in a companion envelope, because a manifest that
contains its own signature cannot be canonicalized without circularity:

```json
{
  "schema": "deskflow.release-signature/1",
  "alg": "Ed25519",
  "kid": "<key id of the signing build key>",
  "signature": "<base64url, no padding, 64 bytes>"
}
```

The envelope is not part of the signed bytes and carries no fields a verifier
would trust beyond `alg` and `kid`, both of which are checked against the
accepted policy key entry before the signature is accepted.
Field names and envelope layout above are the proposal this ADR settles; no
schema file exists yet.

Because signing is deterministic, re-signing an unchanged manifest reproduces the
same `signature` value. Nothing may treat that value, the envelope, or the time
of signing as an identity: the **Artifact Digest identifies the canonical
manifest bytes**, and the envelope is a detached proof about those bytes.

### Artifact Digest

```text
artifact_digest = hex(SHA-256(canonical_manifest_bytes))
```

- Computable by anyone holding the manifest, without the signature and without
  the tree.
- Stable: the same tree and `created_at` always yield the same digest.
- This is the object an approval binds. It identifies the **canonical manifest
  bytes only** — not the detached signature envelope, not the commit, not a
  container digest and not a signing timestamp. Deterministic signing means a
  re-sign of unchanged bytes produces an identical signature and therefore
  proves nothing new; the digest stays the single identifier.
- An optional `tree_root` inside the manifest — SHA-256 over
  `path + NUL + sha256 + NUL + size + "\n"` for entries in sorted order — is an
  internal convenience for diffing two manifests. `artifact_digest` remains the
  binding object; `tree_root` is never accepted in its place.

### Repository trust anchor and branch protection

Unsigned Git commits provide no cryptographic evidence, so the only thing that
distinguishes a reviewed key definition from an unreviewed one is the path a
change is allowed to take into `master`. Branch protection is therefore a **hard
prerequisite** for using the reviewed key table, not an operational preference.
Without it, "reviewed" describes an intention, and the installer would be
validating candidates against a file anyone with write access can change
directly.

Every one of the following is required, together:

- Changes to `master` arrive only through a pull request; direct pushes are
  refused for every account.
- At least one approving review from someone other than the author is required
  before merge.
- Approvals are dismissed when new commits are pushed to the pull request, so an
  approval covers the diff that actually merges.
- A required status check named `django` must pass before merge. A skipped,
  cancelled, missing or still-running check is not a pass.
- Force pushes and branch deletion are refused.
- No account has an unrestricted bypass. An administrator override that can
  merge without the review or the check is equivalent to no protection, and the
  prerequisite counts as unmet while one exists.

**Current state: the prerequisite is not satisfied.** As observed on 2026-11-28,
the GitHub `master` branch reports `protected=false`, no required status checks,
and the latest commit is unsigned. GitHub Actions success is consequently
informational: nothing makes a failing or absent `django` run block a merge. This
document does not claim those settings are in place, and no sentence elsewhere in
it may be read as though they were.

**New trust is refused while the prerequisite is unverified.** The installer
requires a recorded result for each item above before it validates any candidate
entry, and refuses with `review_anchor_unverified` when that result is missing or
negative. The refusal is specifically about granting trust: a candidate that
would make any entry `trusted` which the currently accepted policy does not
already record as `trusted` is refused, so no new key is installed from an
unverified or unreviewed table and no revoked key is reinstalled from one.
Nothing else in this ADR works around that refusal: not a manifest, not an
approval, not an environment variable, not an operator's assurance that the
change "was reviewed anyway", and not an older policy that already trusted the
key.

A candidate that only *removes* trust — every changed entry moving to `revoked`,
with tombstones preserved — is still installable without the prerequisite.
Refusing it would make an emergency revocation depend on a repository setting,
which is the one direction this design must never fail in: the anchor gates what
becomes trusted, never what stops being trusted. Where a reviewed table snapshot
is present it must still match its pinned digest. Where none is present, the
candidate is accepted only if it proves, from the accepted policy and its own
bytes, that it changes nothing but trust state in the revoking direction; the
exact shape, and the refusal that names each violation, are in "Revocation-only
installation without a reviewed table".

The check is procedural, and this ADR does not pretend otherwise. The installer
runs on the host and does not query GitHub, so the evidence is the operator's
recorded observation of the settings at installation time, kept in the
administrative record alongside the table identity described in "Key material,
review and pinning". Its strength is that it is explicit, attributable and
auditable — not that it is cryptographic.

**An independently signed offline key registry is not adopted.** If branch
protection cannot be enforced at all, the reviewed table cannot carry the
anchor, and the architecture that would replace it is a key registry signed
offline by a key whose fingerprint reaches each host out of band. That moves the
trust root out of the repository entirely, which is a different bootstrap problem
with its own distribution, rotation and compromise procedures; it is not decided
here, not implemented here, and must not be improvised from this paragraph. Until
a separate decision adopts one, the answer to an unprotected repository is
refusal: no key installation, and therefore no attested release.

### Key material, review and pinning

Two artifacts carry key material, and only one of them is a source of trust.

**The reviewed key table** is repository content, added in reviewed commits,
under a dedicated path (`docs/security/trust/build-keys.json` and
`approval-keys.json`; no such file exists today). It records `kid`, `purpose`,
the raw 32-byte public key (base64url), `created_at`, an optional
`superseded_by` and `revoked_at`. It is the provenance record of which keys were
introduced, reviewed and for what purpose; because the repository is public,
these keys are public by design.

The table sits **outside the signed release-tree digest**, because `docs/**` is
excluded, and that is now intentional rather than incidental: a release must not
carry its own trust state, so key definitions inside the tree would be exactly
the circular input this design forbids. The exclusion cannot weaken a verdict,
because the runtime never reads the table to decide anything.

**How the installer obtains the table.** Only from a root-owned snapshot outside
the release tree (for example `/etc/deskflow/reviewed-keys/`), placed there by the
same privileged procedure from one reviewed commit. The installer never reads a
Git working tree, a branch or tag that can move, the release tree, the candidate
policy, the manifest, or a path taken from an environment variable, and it
accepts no caller-supplied replacement in place of the pinned content. Two values
identify the input, and the operator supplies both:

- The **full 40-hex commit SHA** of the reviewed commit the snapshot was taken
  from, recorded as the provenance label. The installer cannot verify a commit
  SHA offline and does not claim to: with unsigned commits this value is a
  record, not evidence, and it means nothing without the branch-protection
  prerequisite above.
- The **SHA-256 of each table file's exact bytes**, which the installer
  recomputes from the snapshot before validating any entry and refuses as
  `review_table_digest_mismatch` when it differs. A table that does not match its
  recorded digest is not the reviewed table, whatever its path.

Both values, the branch-protection result and the outcome go into the
administrative record, so a later reviewer can tell which table authorized which
policy generation. A table update is therefore a new pinned digest and a new
installation; it is never a silent substitution of content behind an unchanged
path.

**The Trust Policy Key Set** is the runtime source of key material. Every policy
entry carries `kid`, `purpose`, the same 32-byte public key, its state and the
optional lifecycle fields. The root-owned policy is therefore the single
unambiguous source of build and approval public keys, and the verifier resolves a
signature from that document alone.

- A `kid` is an opaque, stable label assigned when a key is created, unique
  across both trust domains, and never reused after revocation.
- **Purposes:** `build-signing` and `release-approval`. A signature whose `kid`
  resolves to an entry with the wrong purpose is rejected even when the signature
  verifies — a build key must not be able to sign an approval, and an approval
  key must not be able to sign a release.
- **Review defines; installation trusts.** A key is usable only when both hold:
  it is defined in the reviewed key table, and the privileged installer
  installed it as a trusted policy entry. The installer validates every
  candidate entry against the table — same `kid`, `purpose` and public key —
  before writing anything, and refuses an entry the table does not define
  (`policy_key_not_pinned`) or one the table marks revoked
  (`key_revoked_in_review`). The runtime never reads the table, so no release
  content can add, replace or authorize a key.
- **Rotation:** add the new key to the reviewed table and install it into each
  host's trust policy before the first release it signs, announce the effective
  release, keep the old key trusted while installed releases still depend on it,
  then revoke it in the policy (and mark it revoked in the table) once nothing
  depends on it. A retired `kid` is never reinstated; returning a key to service
  means a new `kid` and a new key pair — see "Revoked keys are permanent".

### Verification behaviour (fail closed)

| Situation | Result |
|---|---|
| Manifest absent, unreadable, not canonical, or schema version unknown | Reject; the release tree is unverified |
| Signature envelope missing or whose `signature` is not 64 bytes after decoding | Reject |
| `alg` is not `Ed25519` | Reject |
| Trust policy missing, unreadable, malformed, empty or self-contradictory | Reject as `trust_policy_unavailable`; no default policy and no fallback to the reviewed key table |
| Trust policy owned or writable by the application service user | Reject; ownership and mode are enforced, not assumed |
| Policy pair lower than the mark's `target` and not equal to its `previous` | Reject as `policy_rollback_detected`; the policy on disk is not used |
| Policy pair equal to the mark's `previous` while a higher `target` exists | Reject as `policy_installation_incomplete`; `previous` is not an accepted state |
| Same `policy_version` as `target` but a different `policy_digest` | Reject; two documents claim one version |
| Embedded `policy_digest` disagrees with the digest recomputed from the document | Reject as `trust_policy_digest_invalid` |
| High-water mark missing, unreadable, unparsable or itself inconsistent | Reject as `trust_policy_high_water_mark_unavailable`; absence is not version zero |
| `kid` absent from the accepted policy key set | Reject as `unknown_signing_key` |
| `kid` present but not in state `trusted` | Reject as `revoked_signing_key`, even for a release signed before revocation |
| Key not defined in the reviewed table, or revoked there | Refuse at installation (`policy_key_not_pinned`, `key_revoked_in_review`); the runtime never reads the table |
| Key purpose is not the purpose the document requires | Reject as `key_purpose_mismatch` |
| Key outside a validity window, if expiry is ever adopted | Reject as `expired_signing_key`; expiry is not adopted by this ADR |
| Manifest names a policy path, a key file, or claims its own trust state | Reject as `manifest_trust_policy_rejected` |
| Signature does not verify over the canonical bytes | Reject as `invalid_signature` |
| Manifest parses but a listed file is missing, has a different size or digest | Reject; name the path in the operational error, never dump file content |
| An in-scope file exists that the manifest does not list | Reject as `unlisted_file` |
| A symlink, device node or other non-regular file appears in scope | Reject |
| `source.commit` is absent or not 7–40 lowercase hex | Reject |
| Manifest verified but `DJANGO_DEPLOYED_COMMIT` disagrees with `source.commit` | Reject; the existing `MISMATCH` blocker is preserved |

Installer-time refusals are separate from these runtime checks and happen before
any active state changes: a candidate entry absent from the reviewed key table is
`policy_key_not_pinned`; one the table marks `revoked_at` is
`key_revoked_in_review`; one whose public key or purpose differs from the table's
definition for that `kid` is `policy_key_definition_mismatch`; one reinstating a
key an accepted policy revoked is
`key_revoked_in_policy`; one removing such a tombstone is
`revoked_key_tombstone_removed`; and a table whose bytes do not match the pinned
digest is `review_table_digest_mismatch`, with an unrecorded branch-protection
result refused first as `review_anchor_unverified`. With no table snapshot
available at all, that validation becomes the revocation-only shape check
described in "Revocation-only installation without a reviewed table": a
differing `kid` set is `revocation_only_key_set_changed`, a changed definition or
tombstone is `revocation_only_definition_changed`, and a revocation with no
`revoked_at` is `revocation_only_missing_revoked_at`.

No code path in the application accepts, loads, decrypts or derives a private
key. Verification needs public keys only, and the release tree contains none of
the private material.

## Trust policy and revocation

### Why a reviewed key table is not enough for revocation

A public-key table merged into the repository is an auditable provenance record,
but it is a poor revocation channel. It grants nothing at runtime, and it cannot
remove a key a host already trusts: doing so would mean editing each host's
policy or shipping a release that changes the table. An operator who must ship a
release to stop trusting a stolen key has already lost the race, and a host that
cannot be upgraded quickly stays vulnerable by design. Revocation has to be a
local, privileged, release-independent operation.

### Four layers, kept separate

| Layer | Content | Location | Written by | Read at verification |
|---|---|---|---|---|
| 1. Key definitions | Which `kid` exists, its purpose, its public key, its lifecycle intent | Repository, reviewed commit (`docs/security/trust/…`) | Maintainers through pull requests merged under the branch-protection prerequisite | Never, at runtime; validated by the installer only |
| 2. Runtime trust policy | Which `kid`/purpose/public-key entries are trusted **now**, and which are revoked | Host, outside the release tree (for example `/etc/deskflow/trust-policy.json`) | Trusted system administrator / root, through the privileged installer | On every verification |
| 3. Build manifest signature verification | Whether this manifest was signed by a currently trusted build key | In-process | — | Startup and evidence generation |
| 4. Approval signature verification | Whether this approval was signed by a currently trusted approval key, over this evidence and this artifact | In-process | — | Evidence generation |

Layers 3 and 4 may share a loader, but never a trust decision: a key trusted for
`build-signing` is not thereby trusted for `release-approval`. Layer 1 is review
material, not a trust source: it is validated by the installer and never read by
the verifier, so no release file can define the trust the release is checked
against. A fifth file, the high-water mark, sits beside layer 2 and is **not** a
trust layer: it names no key and records only how new an accepted policy must be.
It is defined below.

### Trust policy requirements

- **Outside the release tree.** It is not part of the manifest, not signed by the
  build key and not installed by the release. Replacing the application must not
  replace the trust policy.
- **Root-owned and root-writable.** Ownership and mode are checked, not assumed:
  a policy writable by the application service user, or by a group that account
  belongs to, is refused.
- **Readable, not writable, by the application.** Verification runs as the service
  user; that account can read the policy and cannot change it.
- **Installed only by the privileged installer.** The document is replaced only
  by the administrative procedure in "Two components, split privileges". The
  running application never writes, repairs or initializes it.
- **Carries the key material it decides with.** Every entry names `kid`,
  `purpose` and the public key, so the document is self-contained for
  verification: the runtime resolves a signature from the policy alone and never
  from the release it is checking.

### Two components, split privileges

Two components touch this state, and their privileges do not overlap.

**A. Privileged Trust Policy Installer.** The only component authorized to
modify the trust policy or its high-water mark.

| Requirement | Detail |
|---|---|
| Authority | Runs only through an explicitly authorized privileged administrative procedure, as root or the designated trusted system administrator |
| Outside the request path | Not part of Django request handling, not reachable from a public endpoint, not an application hook |
| Never automatic | Never executed by ordinary application startup, and never used to make startup succeed |
| Not app-writable | Not executable with write privileges by the service account; no management command that account can run may install trust state |
| Validates first | The reviewed table's pinned digest where a snapshot is supplied, and the branch-protection result wherever the candidate grants new trust; with no snapshot, the revocation-only shape described below; then the complete candidate policy, before any active state changes: canonical serialization including `kid` order, strict schema, `policy_version`, recomputed `policy_digest`, review reconciliation, key purposes, revocation consistency |
| Installs atomically | Takes the exclusive installation lock and follows the two-file protocol below |
| Records | Previous and new version and digest, operator identity, timestamp, outcome, the reviewed table's commit SHA and per-file digests, and the branch-protection result it required, in a host-side administrative record outside the release tree — never in the release tree or the application database |
| Refuses races | A conflicting or concurrent update is refused, never merged or overwritten |
| Never guesses | A corrupted, missing or unexplained inconsistent policy or mark is reported, not reconstructed. The one provable interrupted mark-first transition is completed under the continuation rules, and nothing else is |

**B. Runtime Trust Policy Verifier.** Strictly read-only.

It may read the policy and the mark, validate ownership and permissions,
validate canonical form and schema, recompute and validate `policy_digest`,
apply the anti-rollback rules, resolve the signer's `kid` against the accepted
policy key set, validate key purpose and revocation state, and produce a
verdict.

It never:

- writes or advances the high-water mark;
- replaces, repairs or rewrites the policy;
- initializes missing trust state;
- performs disaster recovery;
- accepts a new policy by modifying persistent state;
- uses application privileges to alter root-owned trust state.

### Trust policy document

The policy is one canonical JSON document: a schema version, a monotonically
increasing `policy_version`, an `updated_at` timestamp, a `keys` array of
entries, and a `policy_digest`. Each entry names `kid`, `purpose`, the public
key, a state (`trusted` / `revoked`) and optional `revoked_at` and
`superseded_by`.

- **Purpose-aware.** A key is trusted for exactly the purpose its entry names;
  the same public key cannot serve both purposes by entry reuse.
- **Deterministic key order.** The `keys` array is sorted byte-wise by `kid`, and
  a `kid` appears at most once in the document. The order carries no meaning, so
  fixing it costs nothing and leaves exactly one canonical form for a given key
  set. A document whose entries are in another order is refused as
  `trust_policy_keys_unordered`, and a repeated `kid` as
  `trust_policy_duplicate_kid`. Both are refusals, not normalizations: rewriting
  a candidate into canonical order would install content the operator did not
  validate, and would let two different inputs share one digest.
- **Revocation without a release.** Revoking a `kid` is a policy edit plus a
  verified restart of the workers; no code, manifest or key changes. A running
  worker keeps the policy it accepted at startup, so the drain and restart in
  "Emergency key revocation for running workers" is part of the revocation, not
  a follow-up to it.
- **Fail closed.** Missing, unreadable, malformed, non-canonical, empty,
  duplicate-`kid` or self-contradictory policy — a key both trusted and revoked,
  or a `superseded_by` cycle — refuses every verification. There is no "use a
  default policy" path and no fallback to the reviewed key table.
- **Expiry is optional and not adopted here.** Validity windows complicate
  offline signing and clock trust, so revocation is the mechanism. If expiry is
  ever adopted, it is carried in the policy and enforced from it.
- **Monotonic acceptance is enforced outside the document.** A version number
  inside a file cannot stop that file from being replaced by an older copy of
  itself, so it orders revisions without protecting them. Acceptance is gated by
  the separate Trust Policy High-Water Mark below.
- **Independently identified and versioned.** The document carries a schema
  version and a `policy_digest` derived from its own content, and verification
  records the version and the digest it **computed**, so a reviewer can tell
  which policy produced a verdict.

#### Trust policy digest

`policy_digest` is derived from the document's content. It is not a field the
document may assert about itself, and no component accepts it on the document's
word.

- **Canonical serialization.** UTF-8 JSON, ASCII-only content, no BOM, no
  trailing newline, object keys sorted lexicographically, separators exactly `,`
  and `:` with no spaces, arrays in the order the document defines. This is the
  same convention as the manifest and `evidence_digest()`.
- **Exact bytes hashed.** Parse the stored bytes and require them to equal their
  own canonical serialization. Remove the top-level `policy_digest` member,
  serialize the remaining object canonically, and hash exactly those bytes:
  `policy_digest = hex(SHA-256(canonical(policy_without_digest)))`.
- **Nothing else is hashed.** No filename, path, owner, mode, timestamp of
  modification, extended attribute, signature or envelope is part of the input.
  `updated_at` is content and is hashed.
- **The field is excluded by construction, not convention.** Removing one
  top-level member from a canonical object and re-serializing is deterministic,
  so the digest is defined without a circularity and cannot be changed by how the
  field itself is formatted or ordered.
- **No signature envelope exists or is contemplated.** The policy is not signed.
  Its integrity rests on root ownership, the installation record and the
  high-water mark. If a signature is ever added it must be a detached companion
  file, excluded from the digest, and it could never replace the mark
  comparison.
- **Installer.** Computes the digest from the candidate payload, writes the
  stored form whose embedded field equals that value, and writes the **computed**
  digest into the mark. A candidate whose embedded field disagrees with the
  recomputation is refused before anything is written.
- **High-water mark.** Compares `policy_version` and the **computed** digest with
  `target` and `previous`. The embedded field is never used for that comparison,
  so editing it changes nothing a verdict depends on.
- **Runtime verifier.** Recomputes the digest independently from the stored
  bytes, refuses as `trust_policy_digest_invalid` when the embedded field
  disagrees, and otherwise compares the recomputed value with the mark exactly as
  the installer does.

**A policy whose version is higher than the recorded mark is not accepted merely
because the verifier can validate its contents.** Validating a candidate is not
installing it: the privileged installer must have completed successfully,
leaving a mark that already names that version and digest, before the runtime
accepts the document. A policy the mark does not record — newer or older — is
refused.

### Review, installation and runtime authority

Four roles stay distinct, and none of them can substitute for another:

| Role | May | May not |
|---|---|---|
| Repository review | Define a `kid`, its purpose and public key in a reviewed commit; mark it revoked | Trust a key, sign a release or change any host |
| Privileged installer | Validate a candidate against the reviewed table, then record it in the mark and install it | Trust a key the table does not define, or lower the mark |
| Trust policy and mark (root-owned host state) | Decide which keys are trusted now and how new a policy must be | Define a key nobody reviewed, or be written by the application |
| Runtime verifier | Read that state, check signatures, hash the tree, refuse | Write trust state, accept an unrecorded policy, repair anything |

Effective trust at runtime is decided from root-owned state alone:

```text
trusted(kid, purpose) =
    installed_in_accepted_policy(kid, purpose)
    AND policy_state(kid) == trusted
```

Review does not appear in that expression, because the verifier never reads the
table: repository review is an **installation-time gate**, not a runtime key
lookup. The gate is an invariant the installer establishes once, under privilege,
and that every accepted policy then satisfies by construction:

```text
every accepted policy entry with state == trusted
    has a reviewed-table definition with the same kid, purpose and public key,
    and no reviewed revoked_at
```

That keeps the accepted policy the single runtime authority without making it a
second source of key material: the policy carries the key bytes, and the
invariant is what keeps an unreviewed or revoked key from ever appearing there as
trusted. The runtime does not re-read the table, so the release it is verifying
cannot influence which keys it is checked against. A missing reviewed table is a
refusal for anything that would trust a key, and permission only for the
revocation-only shape below.

| Disagreement | Outcome |
|---|---|
| Candidate entry absent from the reviewed table | `policy_key_not_pinned` — installer refuses; nothing is written |
| Candidate installs a table-revoked key as `trusted` | `key_revoked_in_review` — installer refuses |
| Candidate reinstates a key an accepted policy revoked | `key_revoked_in_policy` — installer refuses |
| Candidate drops an entry an accepted policy recorded as revoked | `revoked_key_tombstone_removed` — installer refuses |
| Public key or purpose differs from the table's definition for that `kid` | `policy_key_definition_mismatch` — installer refuses |
| Candidate keeps a revoked key as a `revoked` tombstone, with matching `kid`, purpose and public key | Allowed; it grants no trust |
| Candidate changes the `kid` set, or an entry's definition or tombstone, with no reviewed table snapshot available | `revocation_only_key_set_changed` or `revocation_only_definition_changed` — installer refuses |
| Candidate revokes a trusted entry without recording `revoked_at` | `revocation_only_missing_revoked_at` — installer refuses |
| Policy revokes a key the table still lists as active | Installation is allowed: the policy is the stricter source, and the table update follows in review. Refusing would make emergency revocation depend on a merge |
| Policy schema, version, digest or key order unreadable or non-canonical | `trust_policy_unavailable` — refuse every signature check |

The reviewed table can therefore *define* a key only after review; only the
host policy can *trust* it; only the installer can move a definition into that
policy; and only with the repository trust anchor verified. No component can
silently un-revoke or reinstate a key.

#### Revocation-only installation without a reviewed table

The anchor paragraph above leaves exactly one candidate installable without the
branch-protection prerequisite: the one that only removes trust. That is the
emergency case, and it is also the case in which no pinned table snapshot may
exist, because an operator revoking a stolen key must not wait for a table to be
placed on the host. The installer therefore has to decide such a candidate from
the accepted policy and the candidate alone, and it does so by proving a shape:

- **The key set is identical.** The candidate's `keys` contains exactly the
  accepted policy's `kid` values — no addition, removal or replacement.
- **Every entry keeps its identity.** For each `kid`, the `purpose`, the public
  key and `created_at` are identical to the accepted policy's values, and an
  entry the accepted policy already records as `revoked` keeps its `revoked_at`,
  so a tombstone cannot be re-dated, repointed or dropped and re-added.
- **The only permitted transition is `trusted` → `revoked`.** No entry's state
  changes in any other direction, and a `revoked` entry never becomes `trusted`.
  `superseded_by` is lifecycle rather than identity: it may be recorded on an
  entry that transitions to `revoked`, and is otherwise unchanged. It names a
  `kid` without trusting one, so recording it grants nothing.
- **Every transition records `revoked_at`.** A candidate that revokes a trusted
  entry without a non-empty `revoked_at` is refused: an unrecorded revocation
  is a tombstone the next candidate could not tell from a fresh definition.

Each violation has its own refusal: a differing key set is
`revocation_only_key_set_changed`; a changed `purpose`, public key, `created_at`
or tombstone `revoked_at`, or a `superseded_by` changed on an entry that does not
transition, is `revocation_only_definition_changed`; a `trusted` → `revoked`
transition without `revoked_at` is `revocation_only_missing_revoked_at`; and a
revoked entry set back to `trusted` is `key_revoked_in_policy`, as on every other
path. Where any
of the four conditions cannot be established from those two documents, the
installation is refused. The installer does not substitute "probably a
revocation" for a proof, and it never accepts the candidate merely because the
host is in a hurry.

Three properties make the shape sufficient on its own:

- **Review provenance is inherited, not re-established.** Every `trusted` entry
  in an accepted policy satisfied the review invariant when it was installed,
  and an entry that cannot change its definition cannot have acquired a
  different one since. Checking the shape preserves the provenance the table
  would have confirmed, without reading it.
- **Nothing can be granted.** The candidate's trusted set can only be a subset
  of the accepted policy's, so no key becomes usable, no key is reinstated, no
  purpose moves and no `kid` is reused. That is why this path needs no anchor:
  the anchor gates what becomes trusted, and this path trusts nothing.
- **Removal and replacement are not revocation.** Deleting an entry, or defining
  the same `kid` differently, destroys the record that its key was revoked, so
  both are refused rather than read as a smaller trust set.

The preservation test compares `keys` only. `policy_version`, `updated_at` and
`policy_digest` belong to the installation protocol and follow it unchanged: a
strictly higher version, a digest the installer recomputes from the candidate
bytes, mark-first ordering and the administrative record. They are metadata
about a generation, never evidence about which keys may change, and a candidate
that alters a key definition fails the test whatever its version says.

This path exists only while no snapshot does. With a reviewed table the ordinary
reconciliation applies, and a newly reviewed key may be installed as `trusted`
because the table defines it. The two never mix: a candidate that both adds a
key and revokes one is not revocation-only, and it needs the table.

#### Revoked keys are permanent

A key that has been revoked is never reactivated and its `kid` is never reused.
Three rules make that true, and each closes a different hole:

1. **The reviewed table's revocation is permanent.** `revoked_at` is set in a
   reviewed commit and never cleared, and the entry is never deleted, so a later
   attempt to install the key as `trusted` is refused (`key_revoked_in_review`).
2. **An accepted policy's tombstone is retained.** A candidate may keep a
   revoked entry as a tombstone — same `kid`, same purpose, same public key,
   state `revoked` — and it grants nothing, because `trusted()` requires state
   `trusted`. Once an accepted policy has recorded a `kid` as revoked, the
   installer refuses a candidate that sets it back to `trusted`
   (`key_revoked_in_policy`) or that removes the entry
   (`revoked_key_tombstone_removed`). This covers the interval in which the
   policy has revoked a key but the reviewed table has not yet been updated:
   without it, dropping the tombstone and re-adding the key would undo the
   revocation.
3. **A `kid` is not reused.** A replacement key is a new `kid` with a new key
   pair, reviewed and installed like any other; nothing about the revoked entry
   is copied forward or repointed.

The tombstone's `revoked_at` and the reviewed table's `revoked_at` are separate
records and need not agree: the policy decides what the runtime accepts, and the
table decides what may ever be installed.

The order of the two records differs by situation. Routine rotation marks the key
revoked in the policy and in the table in the same reviewed change. Emergency
revocation writes the policy first, because it must not wait for a merge: the
policy tombstone stops new releases immediately, and the table entry follows in a
reviewed pull request. Policy-first is permitted; table-first is not possible,
because a table revocation changes nothing at runtime until a policy naming it is
installed.

### Trust Policy High-Water Mark (anti-rollback)

A `policy_version` orders revisions; it does not prevent a revision from being
replaced by an older one. If version 13 revokes build key `build-key-01` and a
restored backup puts version 12 back in place, every check in this document
passes for a document that trusts the revoked key, because nothing outside that
file remembers version 13.

**Trust Policy High-Water Mark:** the accepted policy pair for this host's
production trust domain, together with the pair it replaced, recorded in
independent state. The accepted pair — the `target` — is the authority on how
new a policy must be; the policy itself never is. The replaced pair —
`previous` — is evidence about one transition and is never a state that may
serve.

| Field | Holds | Taken from |
|---|---|---|
| `schema` | Mark schema version, so an old shape is not reinterpreted | Fixed by the implementation |
| `previous` | `version` and `digest` of the accepted pair that was replaced, or null at first initialization | The pair the installer reads from the active policy and mark under the lock |
| `target` | `version` and `digest` of the accepted pair | The candidate after full validation |

Requirements:

- **Outside the release tree, and separate from the policy document.** It is not
  part of the manifest, not signed by the build key, not installed by a release,
  and not stored inside the document it constrains.
- **Owned and writable only by root or the designated trusted system
  administrator.** The application service account can read it and cannot change
  it; ownership and mode are enforced the same way they are for the policy. The
  privileged installer is its only writer.
- **Never supplied or overridden by another input.** No manifest, signature
  envelope, approval document, environment variable or command-line argument may
  set, raise, lower or redirect it. Its location is a deployment fact, exactly
  like the policy's.
- **Not held only in application memory.** A value that exists only in the
  running process disappears on restart, which is precisely when a rollback
  would be replayed. It must be durable host state.
- **Read on every verification, and again whenever evidence is generated**,
  because that path re-loads the policy rather than reusing an older decision.
  Reading is all the runtime does with it.
- **Two pairs, self-consistent by construction.** `previous` and `target` are
  fields of one document written by one atomic replacement, so no crash can
  separate them. The installer sets `previous` from the accepted pair it read
  under the lock and `target` from the validated candidate; it never takes
  either from the candidate, an audit record or a caller. A mark where
  `previous` is present but not a well-formed pair, or not strictly lower than
  `target`, is refused as `trust_policy_high_water_mark_unavailable`.
- **`previous` never authorises serving.** Only `target` can produce an accept.
  A policy that equals `previous` is the interrupted state and is refused; the
  field exists so an interrupted transition can be completed, not so an old
  policy can be trusted again.
- **Refusing, never repairing.** A policy that fails the comparison below is
  refused; the verifier never writes at all, and the installer refuses rather
  than adjusting the mark to fit an unexpected policy. The one exception is the
  interrupted-installation continuation, which installs the exact `target` pair
  the mark records and touches nothing else.

| Observed policy | Mark state | Outcome |
|---|---|---|
| Version **and** digest equal `target` | any well-formed mark | Accept: a completed installation recorded this pair, and re-reading it is normal |
| Version **and** digest equal `previous`, with a higher `target` recorded | well-formed | Refuse as `policy_installation_incomplete`. The pair is provably the pre-transition state, not an accepted one; only the installer may complete it |
| Version lower than `target`, anything else | any | Refuse as `policy_rollback_detected`. An arbitrary older policy has no proof of being the previous pair, so it is treated as a rollback |
| Version higher than `target` | any | Refuse as `policy_installation_incomplete`. A document the mark does not record is a candidate, not an installed policy, and the verifier has no write path |
| Same version as `target`, different digest | any | Refuse as `policy_digest_mismatch_at_version`; two documents claim one version |
| Mark missing, unreadable, unparsable, or inconsistent (malformed `previous`, `previous` not strictly lower than `target`, `target` absent) | — | Refuse as `trust_policy_high_water_mark_unavailable`. Absence is never read as version zero |

#### Crash-safe two-file installation protocol

The policy and the mark are separate files, so no single rename changes both
atomically. This ADR does not pretend otherwise: it defines an ordered protocol
in which every intermediate state is refused, and the only states that verify are
complete, consistent pairs.

**Order: the mark is raised first, then the policy it names is installed.** The
two mismatch windows are not equally safe to reason about. With the mark ahead,
the readable policy equals the recorded `previous` pair, so the state is provably
the interrupted transition rather than a served policy. With the policy ahead, a
new document would sit on
disk that the mark does not cover, and the obvious "fix" is to raise the mark to
match it, which is exactly the write the runtime must never make. Raising the
mark first means its `target` can only ever name a pair the installer has
validated and committed to.

| Step | Actor | Action |
|---|---|---|
| 1 | Installer | Read the candidate bytes once and validate that buffer without touching active state: canonical form, strict schema, version, digest, key order, reconciliation, purposes, revocation consistency. The digest the mark will record is computed from this buffer, not from a later read of the path |
| 2 | Installer | Acquire the exclusive installation lock; refuse if another installer holds it |
| 3 | Installer | Read the active policy and mark. Either the active policy equals the mark's `target` in version and digest (consistent: proceed with a candidate whose version is higher), or it equals `previous` exactly while a complete `previous`/`target` pair is recorded (the interrupted transition, handled below), or the state is unexplained: report that and stop |
| 4 | Installer | Persist the new mark by durable atomic replacement: `previous` = the accepted pair read at step 3, `target` = the candidate's version and digest, both in one document |
| 5 | Installer | Install the buffered candidate bytes validated at step 1 — the same bytes whose digest the mark now records as `target` — by the same durable replacement |
| 6 | Installer | Re-read both files, re-validate them, and confirm they still describe the pair the mark records |
| 7 | Installer | Record the outcome, then release the lock |

**One buffer, from validation to persistence.** The candidate is read once, and
everything downstream uses those bytes: the digest written into the mark, the
validation verdict and the file that lands on disk. An installer that reopened
the candidate path to copy it would accept a file changed after validation, so a
second read is either avoided or immediately re-hashed and refused as
`policy_candidate_changed` when its digest differs from the validated one. Step 6
then re-reads the stored file and confirms it still equals the pair the mark
records, which checks the result rather than substituting for one set of bytes.
The mark's `target` digest and the installed file's recomputed digest are
therefore the same value by construction, not by a later comparison.

| Interruption | State on disk | Runtime outcome |
|---|---|---|
| Before step 4, or during steps 1–3 | Policy equals `target`; old mark | Consistent; the accepted pair stays in force |
| During step 4's replacement | Old mark, or the complete new mark; a partial file exists only under its temporary name | Old mark with the old policy is consistent; the new mark with the old policy is the interrupted transition. A temporary file is never read as the mark |
| Between steps 4 and 5 (process killed, host crash) | Mark records `previous` = old pair, `target` = new; policy still equals `previous` | `policy_installation_incomplete`: the pair is provably the pre-transition state, so the service stays refused until the continuation installs `target` |
| During step 5's replacement | Policy equals `previous`, or equals `target`; a partial file exists only under its temporary name | Refused as incomplete, or consistent once `target` has landed. A temporary file is never read as the policy |
| After step 5, before step 6 | Policy equals `target`; mark unchanged since step 4 | Consistent; the installer's re-read and the runtime's own load verify the same pair |

**Interrupted-installation continuation.** One interrupted state is recoverable,
and only one: the mark recorded a new `target`, and the policy matching it was
never installed. Completing it continues the same authorized installation; it is
not a new policy acceptance and not a general repair mechanism.

A lower version alone proves nothing. An older policy restored from a backup, or
substituted by any actor who can write the policy file, has a lower version too,
so "the active policy is older than the mark" is exactly the state a rollback
produces. The proof has to be digest equality against what the mark recorded
before the transition, not a version comparison:

- the active policy must equal `previous` in **version and digest**, and
- the supplied candidate must equal `target` in **version and digest**.

Both values come from the root-owned mark, which the installer wrote in a single
atomic replacement before touching the policy. Nothing is inferred from the
version ordering, from the installer's own record, or from an audit log: an audit
entry is accountability, not proof, and it is not consulted here.

Continuation proceeds only while every condition holds:

1. The mark is readable, root-owned, well-formed, and `previous` is a complete
   pair with `previous.version < target.version`.
2. The active policy equals `previous` in version **and** digest.
3. The operator supplies a candidate that equals `target` in version **and**
   digest.
4. The candidate independently passes every normal check: canonical form, strict
   schema, review reconciliation, key purpose, revocation state and path rules.
5. The installer holds the exclusive lock for the whole continuation.
6. The installer replaces only the policy, with those exact validated bytes, by
   durable atomic replacement, then re-reads both files and verifies the exact
   pair.
7. The mark is not lowered, rewritten or touched, and `previous` is not replaced
   by whatever the policy currently on disk happens to be.
8. The runtime verifier stays strictly read-only and refuses the mismatched pair
   until the continuation completes.

**What the proof establishes.** That the policy on disk is the pair the mark
recorded as accepted immediately before this transition — the same canonical
content, because recomputed `policy_digest` equality with the mark is not
obtainable by choosing another older document without a SHA-256 collision — and
that the candidate is the pair the same mark recorded as its target. It does not
establish why the installation stopped, and it does not make `previous` trusted:
the runtime refuses that pair before and after.

**Initialization interruption.** The same mechanism covers a first installation,
where `previous` is null and no policy file exists: the installer may install a
candidate equal to `target` when the mark records `previous: null` and the active
policy is absent. A deleted policy is indistinguishable from one never created,
and that does not matter here: the only document installable in this state is
`target`, the pair already accepted, so no downgrade is available.

**Repeated continuation.** After a successful continuation the active policy
equals `target`, so the pair is consistent: a second run validates that pair,
writes nothing, and reports it as already installed. It never reinstalls, never
uses `previous` as licence to restore an older document, and never touches the
mark.

**Subsequent updates.** Once the pair is consistent, the next installation writes
`previous` = the pair just accepted and `target` = the next candidate, in the
same single atomic replacement. The mark therefore carries exactly one
generation of history, which is all a continuation needs: two installations
cannot be pending at once, because the exclusive lock serialises them and each
one ends with a consistent pair.

If any condition fails — the mark missing, corrupt, unreadable or invalid;
`previous` malformed, absent where it is required, or not strictly lower than
`target`; the active policy not exactly `previous`; a candidate version or
digest not exactly `target`; a policy newer than `target`; a
same-version/different-digest ambiguity; any state that cannot be proven to be
this transition; or invalid ownership, permissions, symlink, lock, signature or
key state — the installer refuses and stops. The remedy is an authorized
abandonment when the recorded `target` is itself wrong, or the separately
authorized disaster-recovery procedure otherwise. It is never an improvised
rewrite, a journal, an environment override, a runtime write path or a lowered
mark.

#### Abandoning a validated but incorrect installation target

A `target` can be validated and still be wrong: a mistaken revocation, a key
entry the reviewer later rejects, a policy whose content is simply not the one
intended. Continuing would install it, and the runtime would then accept a
policy nobody should serve. Retrying the same version is impossible, because the
mark already records it. The only safe end state is a **new installation
generation**, written forward.

Abandonment is a distinct, privileged installer mode — not a repair and not a
continuation. It covers the interrupted state only, where the wrong pair was
never installed. If the wrong pair *was* installed and the mark agrees with it,
the situation is an ordinary policy update: the next version supersedes it, and
the abandoned generation is not involved.

- **Required authority.** The same authority as any installation: root or the
  designated trusted system administrator, invoked explicitly, outside request
  handling and never by application startup. It is recorded as its own
  operation: operator, timestamp, the abandoned `version` and `digest`, the new
  `version` and `digest`, and the stated reason. The record is accountability,
  never proof, and it is never consulted when deciding a state.
- **Exact state checks, all under the exclusive lock.** The mark is readable,
  root-owned and well formed, with a complete `previous` pair and
  `previous.version < target.version`; the active policy equals `previous` in
  version and recomputed digest; the abandoned pair is not the active policy;
  and no runtime verdict under that `target` can exist, because the verifier
  refuses it.
- **A new generation is always required.** The operator supplies a candidate
  whose `policy_version` is strictly greater than the abandoned `target.version`,
  and it passes every normal check: canonical form, strict schema, recomputed
  digest, review reconciliation, purposes, revocation consistency. The version is
  new even when the content equals the last accepted policy, because the version
  is part of the hashed payload. That is how an operator returns to earlier
  content without lowering anything.
- **The transition is steps 4 to 7, unchanged.** One atomic replacement writes a
  mark whose `previous` is still the pair currently on disk and whose `target` is
  the new generation; the exact new policy bytes are then installed and both
  files are re-read and re-validated. `previous` is never set to the abandoned
  pair, because that pair never served and must not become a state a later
  continuation could install.
- **Interruption and recovery.** A crash during abandonment leaves either the
  original interrupted state (mark naming the abandoned `target`, policy equal to
  `previous`) or a new interrupted state (mark naming the new generation, policy
  equal to `previous`). Both are refused at runtime and both are completable by
  the ordinary continuation, which installs only what the mark records. The
  abandoned generation is unreachable from either state.
- **What it never does.** It never lowers the mark, reuses the abandoned
  version, hand-edits either file, accepts a policy the mark does not name, runs
  from the application, or treats the audit record as authorization. An operator
  who cannot satisfy the preconditions has a mark defect, and the remedy is
  disaster recovery, not abandonment.

**Why this ordering rather than policy first.** Policy-first has the same two
windows but leaves a newer document on disk that the mark does not authorise, so
an interrupted install looks like "the mark is merely behind" and invites the
wrong repair. It also forces a retry to recompute what is installed before it
can commit anything. Mark-first makes the refusal reason identical to a rollback
and leaves one idempotent remaining action.

**Why not a single-file transaction or a separate journal.** Packing policy and
mark into one document would make the pair atomic, but it would put the mark
inside the file the policy controls, which is what the anti-rollback design
exists to prevent. A separate journal adds a third piece of state whose own crash
consistency must be argued, and it does not remove the need for ordering. The
staged protocol with a mandatory consistency precondition is the smallest
mechanism that keeps every window fail-closed.

#### Atomic persistence requirements

Every filesystem step below is performed by the installer as root (or the
designated trusted administrator). The runtime performs none of them.

| Operation | Component | Identity | Requirement |
|---|---|---|---|
| Create a staging file in the target's directory | Installer | root | Same directory as the destination, so the rename is intra-filesystem |
| Write candidate bytes, `fsync` the file | Installer | root | Complete and durable before any name refers to it |
| Set ownership and mode on the staging file | Installer | root | `root:root`, `0644` (no group or other write), applied before activation rather than after |
| `rename` over the active path | Installer | root | Atomic replacement of one name; never truncate-and-write in place |
| `fsync` the parent directory | Installer | root | The rename is durable, not only the file content |
| Create and own the lock file | Installer, at initialization | root | Fixed path outside the release tree, `root:root`, `0644`; the runtime only opens it |
| Hold the exclusive lock | Installer | root | Across steps 1–7 of the protocol, not per file |
| Hold a shared lock while reading both files | Verifier | service user | Read-only open; no write access is needed to participate |
| Leftover staging files | Installer only | root | Ignored by both components, removed only by an explicit installer run |

Path rules for both components: resolve the parent directory once and refuse it
if it is writable by the service account; `lstat` the policy, the mark and the
lock and refuse a symlink; refuse a path that resolves inside the release tree.

#### Coordination with a running verifier

- The lock is advisory and coordinates the two components that follow this
  protocol. It is not a security boundary — root can ignore it, which is the
  host compromise already out of scope.
- The verifier takes a **shared** lock for the duration of reading both files,
  non-blocking with a short bounded retry. If it cannot take it, it refuses as
  `trust_policy_busy` rather than reading around an installation.
- Reading is all it does under the lock. Opening the lock file read-only means
  the service account needs no write permission on anything.
- The lock is held for one verification read, never between reads. A running
  worker therefore cannot block an installation for longer than one load, and an
  installation cannot leave a worker holding stale state behind a lock.
- The ordering rules are the second line of defence: a verifier that somehow
  read without the lock still refuses an old policy against a raised mark, and
  refuses a new policy against an unraised mark. The lock removes the
  observation of a window; the ordering makes the window harmless when observed.

#### Candidate validation, installation and verification

Three events, never interchangeable:

| Event | Component | Writes trust state | Establishes |
|---|---|---|---|
| Candidate validation | Installer, before step 4 | No | That this document is internally valid and reconcilable |
| Successful installation | Installer, steps 4–6 | Yes, both files, under the lock | That this version and digest is the accepted pair, recorded in the mark |
| Runtime verification | Verifier | Never | A verdict about the pair as it exists now |

Validation does not accept, installation does not serve, and verification
advances nothing.

#### Initialization, restoration and recovery

Six situations are distinct. The installer owns every one of them; the verifier
owns none.

| Situation | Required behaviour |
|---|---|
| First initialization on a new trusted host | The installer's initialization mode establishes both files together, under the lock, from reviewed material, recording the operator, version and digest. Never triggered by Django startup and never inferred from whichever policy file happens to be present |
| Normal policy update | Validate the candidate, then the two-file protocol: mark first, the matching policy second |
| Restoration from backup | Compared like any other load, by both components. An older backup is refused, and a host snapshot containing an older mark does not recreate trust: policy and mark are restored as a pair a reviewer can account for. A restored policy that happens to equal `previous` gets only the interrupted-continuation outcome, and that installs `target`, never the restored pair |
| Disaster recovery after mark loss | Installer-only, explicitly authorized: re-establish the mark from reviewed policy material, record who authorized it and the accepted version and digest, and remain refused until both files are consistent. The verifier can neither initialize nor reconstruct the mark, and no one silently lowers it |
| Abandonment of a wrong recorded `target` | Installer-only, explicitly authorized: a new generation whose version is strictly higher than the abandoned `target`, recorded in the mark first and then installed. The abandoned pair is burned and never installed (see below) |
| Emergency key revocation | The normal update path, followed by the worker drain and restart under "Emergency key revocation for running workers". A changed policy is not a completed revocation |

An authorized recovery that accepts an older policy is the one documented
exception to monotonic operation — the only case in which the mark may move
backwards — and it is recorded as such. It is not a normal policy update, and
nothing in normal operation may take that path.

#### What the high-water mark does not protect

It bounds accidental and unauthorised rollback under the host trust assumptions
already stated. It is not a defence against the host itself:

- Root compromise, or a compromised operating system, can write the policy and
  the mark alike, or make the verifier skip the comparison.
- Storage-level rollback by an attacker with sufficient privileges can restore a
  **coherent** older policy and mark pair, which is the state that existed before
  the revocation.
- A trusted administrator using the documented recovery procedure can
  deliberately accept an older policy. That is an authorized, recorded action,
  not a bypass of the mechanism.
- It says nothing about a worker that is already running and has not reloaded
  the policy; that gap is closed operationally, not by this file.
- `previous` is a record of one transition, not an independent history. Rolling
  the mark back together with the policy is the coherent-pair case above; the
  field cannot detect a mark that was replaced along with the document it
  describes.

### Verification sequence

Every policy load, including the re-load performed when evidence is generated,
follows this order. It is read-only throughout: no step writes, repairs or
advances anything. Each check is a refusal condition, not a warning.

The order exists because verification needs a key before it can check a
signature, and a key must not come from the thing being checked. It is therefore
split into two phases, and no step may be reordered across the boundary.

**Phase 1 — trust state, from root-owned inputs only.**

| Step | Action | Trust source | Authority |
|---|---|---|---|
| 1 | Take the shared installation lock, so the two host files come from one consistent state; refuse as `trust_policy_busy` if it cannot be taken | Installer's lock protocol | Verifier, read-only |
| 2 | Read the policy and the mark from their fixed paths; refuse a symlink, a parent directory or file writable by the service user, or a wrong owner or mode, before parsing either | Root-owned host state | Verifier |
| 3 | Validate canonical form and strict schema, including `kid` order and uniqueness, then recompute `policy_digest` from the stored bytes; refuse `trust_policy_digest_invalid` if the embedded field disagrees | Recomputation from the bytes | Verifier |
| 4 | Compare the **recomputed** version and digest with the mark: equal to `target` accepts; equal to `previous` is `policy_installation_incomplete`; any other lower version is `policy_rollback_detected`; a higher version is `policy_installation_incomplete`; the same version with a different digest is `policy_digest_mismatch_at_version` | Root-owned mark | Verifier |
| 5 | Build the accepted key set from the policy entries: `kid`, purpose, public key, state | Root-owned policy | Verifier |

After step 5 the verifier knows which keys it may use. It has read no release
file, so nothing in the release could have influenced that decision, and the
bootstrap has no circular dependency: keys come from root-owned state, and the
release is checked against them.

**Phase 2 — release content, untrusted until the signature verifies.**

| Step | Action | Trust source | Authority |
|---|---|---|---|
| 6 | Read the manifest and the detached envelope from the fixed paths the deployment supplies; parse strictly, and refuse an unknown schema or bytes that are not their own canonical serialization | None yet: untrusted input | Verifier |
| 7 | Resolve the envelope `kid` in the accepted key set; require purpose `build-signing` and state `trusted` | Phase 1 key set | Verifier |
| 8 | Verify the Ed25519 signature over the exact manifest bytes | Phase 1 public key | Verifier |
| 9 | Verify the tree: every listed digest and size, no missing or unlisted in-scope file, no symlink or other non-regular file | Signed manifest | Verifier |
| 10 | Verify `source.commit` format and compare it with `DJANGO_DEPLOYED_COMMIT`; a disagreement keeps the existing `MISMATCH` blocker | Signed manifest | Verifier |
| 11 | Record the verdict: accepted `policy_version`, recomputed `policy_digest`, the mark pair used, `artifact_digest`, the tree result and the runtime observation; release the lock | Phase 1 and phase 2 | Verifier, recording only |

Approval verification runs phase 1 with purpose `release-approval`, then checks
the approval signature over the approval bytes; it never reads a manifest, and
manifest verification never reads an approval.

Nothing in phase 2 can grant trust. A manifest, an envelope, an installed file or
an environment value can only cause a refusal or confirm what phase 1 already
decided. Recording a verdict in an observation is not writing trust state.

Five rules keep the checks from substituting for one another:

- **The high-water mark is not a source of key trust.** It names no `kid`, holds
  no public key and can neither trust nor revoke. It establishes only which pair
  this host has accepted — the `target` — and which pair it replaced. The
  policy decides which keys are recognised and trusted.
- **The reviewed key table is not a runtime input.** It is validated by the
  installer, before any active state changes. The verifier never reads it, so no
  release content can define a key and no stale table can authorize one.
- **A valid signature never overrides a rollback failure.** A manifest may verify
  under a key the loaded policy trusts while the policy itself was refused as
  stale. The policy load fails first, so no signature is evaluated and no verdict
  is produced.
- **An approval never overrides a build trust failure.** Approval verification
  reads the policy for `release-approval` and can fail on rollback in its own
  right, but it cannot repair a refused `build-signing` decision: the gates stay
  separate and `rollout_ready` needs both.
- **No verdict is an installation.** Delivering a verdict, recording it in the
  runtime observation, or verifying again changes neither the policy nor the
  mark. Only the privileged installer writes them.

### What the policy may never do

- A **manifest may not supply, reference or override a trust policy.** A manifest
  that names a key file, a policy path, or a "trusted" flag is refused
  (`manifest_trust_policy_rejected`); the policy location is fixed by the
  deployment, not by the release.
- An **approval document may not authorize its own signing key.** The key in an
  approval envelope must already be trusted for `release-approval`; a document
  carrying a key, a key URL or a policy is malformed and refused.
- A **policy may not be written by the application.** No request path, startup
  hook or management command reachable by the service account writes it;
  installing it is a privileged administrative action on the host.
- A **verdict may not be cached across a policy change.** Trust and revocation
  are re-evaluated whenever evidence is generated, and the `policy_version` and
  `policy_digest` used are recorded with the verdict.
- The **application may not write either file.** No request path, management
  command, startup hook or evidence command writes, repairs, initializes or
  advances the policy or the mark, whether verification succeeded or failed.
  Advancing the mark is the privileged installer's job and nothing else's.

### Emergency key revocation for running workers

The policy is read at startup and again when evidence is generated. Nothing
watches it, no process is signalled when it changes, and a worker that verified a
release an hour ago keeps serving under the decision it made then. A revocation
is therefore **not** complete when the policy file is replaced: the reference to
the key has to leave the decision every worker is using.

When a signing key is compromised or suspected:

1. **Identify the affected `kid` and its purpose** — `build-signing`,
   `release-approval`, or both as separate `kid`s. One compromise does not
   revoke the other.
2. **Prepare and validate the candidate policy** without touching active state:
   state `revoked`, `revoked_at`, and `superseded_by` once a replacement exists.
   The privileged installer validates canonical form, schema, recomputed digest,
   review reconciliation (the revocation-only shape when no snapshot is
   available) and revocation consistency. A prepared document is not
   an installed one, and the running workers keep the policy they hold. This is
   the one case where the policy record precedes the reviewed table: the policy
   tombstone is what refuses reinstatement until the table entry lands.
3. **Install it through the mark-first protocol.** The installer records the new
   pair as the mark's `target` in one atomic replacement, then installs the exact
   policy bytes the mark names, under the exclusive lock, and re-reads both.
   Re-reading yields the new pair rather than the previous one or a restored
   copy. A policy written before its mark would be an unrecorded candidate the
   verifier refuses, not a revocation.
4. **Confirm that verification with the revoked key now fails.** Check an
   existing manifest signed by that key and an existing approval signed by it;
   both must be refused with `revoked_signing_key`, not with a path, permission
   or parse error that only looks like a refusal.
5. **Drain and stop every application worker that may have accepted the old
   policy**, on every host. Stop accepting new requests, let in-flight work
   finish or time out, then stop the process. The `uvicorn --workers` parent and
   every child are in scope; a worker still running is a worker still trusting
   the revoked key.
6. **Restart only after the new policy and high-water mark are verified** on that
   host, and only if the installed release verifies under them.
7. **Confirm that startup verification refuses any release signed by the revoked
   key.** A release that served before the revocation must fail to start with
   `revoked_signing_key`, not start because it had already been serving.
8. **Confirm that only a release signed by an independently trusted key can
   resume service** — a new manifest signed offline with the replacement key,
   installed and verified as in "Offline signing workflow".
9. **Invalidate affected evidence and repeat collection where required.**
   Evidence produced under the revoked key is not attested; recollect it under
   the new build rather than editing it, and treat any approval bound to it as
   void.
10. **Record the permanent revocation in the reviewed key table** in a reviewed
    pull request: `revoked_at`, and `superseded_by` once a replacement exists.
    Until it merges, the retained policy tombstone is what refuses
    reinstatement; after it merges, the installer refuses it as well. Neither
    record alone completes the revocation, and neither is optional.
11. **Record the incident**: affected `kid` and purpose, new `policy_version` and
    `policy_digest`, the mark before and after, affected `release_id` and
    `artifact_digest` values, per-host worker restart results, evidence
    invalidated, and the reviewing operator.

#### Worker lifecycle requirements

- A worker that has not reloaded the current policy must not be assumed to have
  current trust state. Its last verdict describes the policy at its last
  verification and nothing after it.
- A successful policy file update is not a successful worker revocation. Steps 2
  and 3 make a revocation possible; steps 5 to 8 are the revocation.
- A worker must not keep serving indefinitely under a previously accepted policy
  after an emergency revocation. There is no "it will pick the change up": the
  deployment has no policy-watching or hot-reload requirement, and this ADR does
  not add a per-request policy read to invent one.
- Emergency revocation therefore requires a complete drain and restart of every
  application worker on every host. That is acceptable for this deployment
  shape: one process family behind Nginx, restarted as a release step. It is the
  only mechanism this ADR relies on.
- If any worker cannot be stopped, or its restart cannot be verified, the
  incident is unresolved: readiness stays blocked and no evidence from that host
  may be treated as rollout-ready until every worker reports a verdict under the
  current policy and mark.
- A restarted worker verifies the release against the current policy and
  high-water mark **before it binds its service socket**. Either input missing,
  unreadable, unparsable, stale or failing reconciliation refuses startup.
- Restart is not a repair. A release signed by the revoked key refuses to start,
  and the remedy is a release signed by a trusted key, not another restart.

#### Build key versus approval key

Revoking one key does not do the other's work, and neither switches a mode.

**Build key revoked:**

- Releases signed by it are no longer acceptable, including releases signed
  before the revocation and already installed.
- An installed tree must not resume service merely because it still matches an
  old manifest: the signature that manifest carries is refused, so startup fails
  closed regardless of what is on disk.
- Serving again requires a new release signed offline by an independently trusted
  `build-signing` key.
- Evidence bound to the affected `artifact_digest` is reviewed, and where it was
  produced under the revoked key it is invalidated and recollected under the new
  build.

**Approval key revoked:**

- Approvals signed by it are no longer acceptable, including approvals issued
  before the revocation.
- Evidence those approvals covered must be re-evaluated rather than assumed
  approved.
- A new approval must be issued by an independently trusted `release-approval`
  key; an intact build signature is unaffected.
- Revoking an approval key does **not** change `ACCESS_CONTROL_MODE` and does not
  disable an enforcement configuration that is already enabled. Mode changes
  remain separate, explicit release actions, and `report_shadow_evidence` still
  refuses to change the mode.
- The same drain and restart applies: a running worker's policy view is the one it
  loaded, so an approval decision made under the old policy is not a decision
  under the new one.

### What this does not fix

The policy makes revocation local and release-independent; it does not make the
host trustworthy. The verifier that reads the policy still lives in the release
tree, so an actor who can rewrite that tree *and* run as root is not stopped by a
root-owned policy file — that is host compromise, which remains out of scope.
The policy raises the cost of a **key** compromise and bounds its blast radius;
it does not detect a compromised **host**.

Nor does a policy edit reach a process that is already running. Revocation is
only as complete as the drain and restart that follow it, and a host whose
workers were never restarted keeps serving under the policy it accepted at
startup. The high-water mark has the corresponding boundary: it detects a stale
policy when one is loaded, not a worker that never loaded one.

## Manifest scope and runtime integrity

Hashing `apps/` and `config/` is **not** sufficient, and this ADR does not claim
it is. Anything that can change behaviour must either be inside the digest or be
recorded as an external input with its own digest.

### Scope discovery requirement

The generator must enumerate from the release root in a defined order, applying
an explicit, reviewed exclusion list, rather than walking a hardcoded allowlist
of directories that silently misses a new top-level package. The verifier
applies the same rules and fails when:

- an in-scope file is present but unlisted (`unlisted_file`), or
- a listed file is missing, unreadable, or differs (`digest_mismatch`,
  `missing_file`).

An exclusion list is a place where files can hide, so it is deliberately small
and each entry states why it cannot influence runtime behaviour.

### A. Files inside the release-tree digest

- **Entrypoints and configuration:** `manage.py`, `config/**` (settings package,
  `urls.py`, `asgi.py`, `wsgi.py`).
- **Django application code:** `apps/**` — every module, every migration, every
  management command, every templatetag.
- **Templates:** `templates/**`.
- **Static source:** `static/**`.
- **Collected static:** `staticfiles/**`, including `staticfiles.json`. These are
  generated after the code is installed and are served to users; leaving them out
  would attest the code but not the bytes the browser receives.
- **Pinned dependency declarations:** `requirements/**` (`base`, `dev`, and any
  future file), so the reviewed intent is signed even though the resolved
  environment is a separate input.
- **Operational scripts shipped with the release:** `scripts/**`, `deploy/**`.
  They are not imported, but they can change state and are the difference
  between an inspected deploy and an improvised one.

Excluded, with reasons: `.git/` (not required on Production, and its presence is
not evidence), `__pycache__/`, `*.pyc`, `*.pyo` (derived from sources), `.venv/`
(an external input, recorded separately), `logs/`, `*.log`, `media/` (data, not
code), `.env` (secret material — see below), `.ruff_cache/`, `.pytest_cache/`,
`.freebuff/`, `tests/**` and `docs/**` (neither is imported by the running
application), plus the manifest and signature files themselves.

### B. External runtime inputs recorded by digest or identity

These are not in the tree, cannot be, and must be recorded so a reviewer can see
what the verified tree was running against:

- **Installed distributions:** the resolved name/version set actually installed
  in the environment, as one canonical digest plus the pinned requirement files.
  Third-party package *contents* are not per-file attested in this stage.
- **Python interpreter:** implementation, version, executable path, and whether
  bytecode writing is disabled.
- **Database:** the target database identity and the applied-migration set
  (`django_migrations` names), as a digest. Not the data.
- **Configuration:** the set of environment variable **names** that influence
  behaviour, plus non-secret values such as `DJANGO_SETTINGS_MODULE` and the
  access-control mode flags. **Secret values are never hashed into a public
  manifest** — a published SHA-256 of a secret is an offline guessing oracle,
  and the manifest is public. This is a real gap: configuration is not covered
  by the tree digest, and secrets must live outside the release tree, as
  `docs/DEPLOYMENT.md` already requires.
- **Hosted service versions** (PostgreSQL, Nginx) are recorded as environment
  facts, not as attested components.

### C. Outside the initial attestation scope

Explicitly not covered, and never to be described as covered:

- the operating system, kernel, libc, OpenSSL, the Python interpreter binary and
  its standard library;
- PostgreSQL server binaries and configuration, Nginx and its installed
  configuration, the TLS private key and certificate;
- systemd units, cron entries, log destinations;
- database contents, backups and `media/`;
- the Production root account and any other principal able to rewrite the release
  tree, the verifier, or the running process's memory.

### Import shadowing and load-path integrity

The `sys.path` the process gets is part of its behaviour, so the design names the
risk instead of hashing directories and hoping:

- A module placed earlier on `sys.path` than the intended package can shadow it
  (`json.py`, `logging.py`, `config/`, `apps/` at a working-directory level).
- `sitecustomize.py`, `usercustomize.py` and `.pth` files execute or alter
  imports before application code runs.
- A stray `conftest.py` or a duplicate package directory inside the release root
  changes which file an import resolves to.

Mitigations in this design:

- Verification runs from a known-working-directory, with `sys.path` derived from
  the release root and the virtual environment, and records the resolved
  `__file__` of loaded first-party modules (`apps.*`, `config.*`) so a module
  loading from outside the verified tree is visible as a problem.
- The tree rules refuse symlinks and unlisted files in scope, which covers the
  static forms of shadowing inside the release root.
- Files outside the release root that the interpreter loads (site-packages,
  `.pth`, `sitecustomize`) are reported as external inputs, not silently
  accepted as attested.

Shadowing that happens *before* the verifier runs — in the settings module or in
an earlier import — is only detected if the verifier's own inputs are intact;
see the self-verification limit below.

### Verified Release Tree and runtime observations

Two terms are used consistently here and must be used by the implementation:

- **Verified Release Tree** — the result of comparing the declared release files
  on disk with the signed manifest, at verification time. It is a statement about
  files, and it is the only thing the signature supports.
- **Runtime Environment Observation** — the facts the process records about
  itself: Python implementation and version, executable path, origins
  (`__file__`) of loaded first-party modules, `release_id`, `artifact_digest`,
  the verification time, and the trust-policy version and digest. Configuration
  identity is recorded by name, never by secret value.

The observation is **diagnostic**, not proof. It lets a reviewer see whether the
process that produced the evidence is plausibly the installation that was
verified; it cannot show that the interpreter executed exactly those bytes. Any
statement that this mechanism "attests in-memory code" or "proves the running
application is unmodified" is wrong and must not appear in code, logs, evidence
or documentation.

Verification must run **before Uvicorn starts** — a process that serves first
and verifies afterwards has already executed unverified code — and again when
evidence is generated. Failure at either point fails closed.

### What disk verification does not guarantee

- **Disk state is not memory state.** The digest describes files. Python may
  already hold modules in memory, may compile sources at import time, and may
  never read a file the verifier hashed. Verification proves the tree on disk
  matched the manifest; it does not prove the process's code objects came from
  those bytes.
- **Bytecode.** Excluded `.pyc` files are not signed, and a `.pyc` whose header
  matches a source file's size and mtime can be executed in place of the verified
  source. The implementation must address this explicitly: install with
  `PYTHONDONTWRITEBYTECODE=1`, remove `__pycache__` at install, keep the tree
  read-only, and treat a writable bytecode cache as a finding. Detection stays
  best-effort; the design does not claim the interpreter compiled the verified
  bytes.
- **Modules already in memory.** A module imported before verification, or
  mutated afterwards, is not re-checked. Verifying before Uvicorn narrows the
  window; re-verification at evidence time shows the disk did not change
  underneath the process, not that memory still matches it.
- **Startup is not continuous.** A verification that passed at boot does not
  prevent a later modification of the tree, the loaded modules or the process.
- **Dynamic imports and monkey-patching.** Runtime `importlib` calls outside the
  recorded set, or attribute patching after startup, are not enumerated. Only
  loaded first-party modules are cross-checked.
- **Writable release directories.** If the service user can write the tree, the
  tree can change between verification and use. The tree must be owned by an
  operator account and read-only for the service user; a writable tree is a
  verification failure, not a configuration preference.
- **Symlinks and path traversal.** Refused in scope, and paths are normalized and
  required to stay inside the root; but a symlinked *root* itself, or a bind
  mount swapped by a privileged actor, is outside what digesting can see.
- **Time-of-check to time-of-use.** Verification and execution are separated by
  time. A privileged actor can change files in between. Read-only ownership and
  re-verification at evidence time reduce the window; they do not eliminate the
  race.
- **Environment-driven behaviour.** Settings, environment variables, database
  state and feature flags change behaviour without changing files. Some are
  recorded; none are attested.
- **External dependencies.** Installed distribution contents are recorded as a
  resolved version set, not per file. Stronger guarantees need a separate
  verification strategy — per-file digests or package-level attestation — and
  none is provided here.
- **Operating system and interpreter.** Hashing application files cannot
  establish the integrity of the OS, the kernel, libc, the Python interpreter or
  its standard library. A compromised interpreter can make every check above
  report success.
- **Self-verification.** The verifier lives in the tree it verifies. An actor who
  can rewrite the tree *and* the verifier — the Production root account, or
  anyone who can replace the interpreter — can make verification report success.
  The honest guarantee is therefore about **tampering that is not equivalent to
  full host control**, and about detecting changes made after install by a
  lesser principal. The root-owned trust policy does not change this: it fixes
  revocation, not verifier integrity.

**Realistic guarantee:** at the moment of verification, the file set at the
release root matched, by canonical content digest under a currently trusted
holder of the Build Private Key's signature, the set that key signed — treating
SHA-256 as collision-resistant — and that release names a specific source
commit. It
does not prove that the process executed those bytes, that nothing changed
afterwards, that no privileged actor intervened, or that the host and OS are
uncompromised.

## Artifact and approval binding

An approval is a canonical JSON document, signed with the **Approval Private
Key**, separate from the build signature. It records at least:

| Field | Purpose |
|---|---|
| `schema` | Document version, so an old shape is not reinterpreted |
| `organization_id` | The tenant whose evidence is approved (the evidence record's identity, not a slug) |
| `evidence_sha256` | `evidence_digest()` of the record's covered fields, as defined below |
| `artifact_digest` | SHA-256 of the canonical manifest bytes the evidence was produced under |
| `deployed_commit` | The verified source commit the evidence was collected on |
| `release_id` | The deployment identity the reviewer approved |
| `reviewer_id` | The release-owner identity, resolved through the accepted approval key in the host policy |
| `reviewed_at` | UTC timestamp of the decision |
| `decision` | The explicit authorization statement |

The existing approval contract in `apps/access/approval.py` binds
`organization_id`, `deployed_commit`, `evidence_sha256`, `reviewer` and
`review_date`. Adding `artifact_digest` and `release_id` extends `APPROVAL_FIELDS`
and is implementation work; it is not done here.

#### What `evidence_sha256` covers

`evidence_digest()` is not a digest of the whole record. It is the SHA-256 of
`json.dumps(covered, sort_keys=True, separators=(",", ":"), default=str)`
encoded as UTF-8, where `covered` is the record without the top-level fields
`approval`, `rollout_ready`, `problems` and `record_status` — exactly
`DIGEST_EXCLUDED` in `apps/access/observation.py`. Every other field the record
carries is covered: the window, the commit, `deployed_commit_source`, the denial
and coverage lines, the organization identity, and — once implemented —
`artifact_digest` and `release_id`.

Consequences the documentation must keep:

- **The approval does not cover itself.** `approval` is excluded, so attaching an
  approval cannot change the digest it binds.
- **The verdict is not covered.** `rollout_ready` and `problems` are recomputed
  on every read, never carried by the digest.
- **The stage is not covered.** `record_status` moves a record from `populated`
  to `reviewed` to `approved` without changing `evidence_sha256`.
- **Digest equality is content equality of the covered fields**, under SHA-256
  collision resistance. It says nothing about an excluded field.
- **Every future field is covered unless it is added to `DIGEST_EXCLUDED`**,
  which is therefore itself a reviewed decision.

An approval must never be described as covering "the complete evidence record".

### Substitution resistance

- **A different artefact at the same commit cannot be approved.** Two releases of
  one commit can differ in `staticfiles/`. The approval names one
  `artifact_digest`, and the runtime reports its own; a mismatch is
  `artifact_digest_mismatch` and blocks.
- **An older, validly signed release cannot be swapped in.** Its manifest is
  valid but its `artifact_digest` is not the approved one, so the comparison
  fails. Approval is not a permission attached to a key; it is attached to one
  digest.
- **A modified evidence record cannot be re-approved silently.** The approval
  digest covers the record's non-derived content, and the record carries the
  `artifact_digest` and commit it was produced under, so editing either changes
  the digest and invalidates the approval.
- **An approval cannot authorize a build.** Approval verification and artifact
  verification are independent gates. `rollout_ready` requires an approval that
  verifies **and** a release tree that matches a signature-verified manifest
  under a currently trusted policy. A valid approval over an unverified build
  leaves the attestation problem in the `problems` list, exactly as the current
  `UNATTESTED` blocker behaves.

Two further rules keep the gates unmixed:

- An approval document may not name, add or authorize its own signing key. The
  key must already be trusted for `release-approval` under the host policy.
- The two verdicts are computed and reported separately: approval verification
  never reads a manifest, and manifest verification never reads an approval.

## Offline signing workflow

The Build Private Key is generated and retained on a dedicated offline machine.
The workflow is deterministic, repeatable and auditable, and requires no
network-dependent signing service:

1. **Obtain a specific reviewed source commit.** The release is cut from a commit
   on the released branch; the commit id is recorded, not inferred from a branch
   name or `HEAD`.
2. **Verify the source checkout is clean.** No uncommitted changes, no untracked
   files that would enter the tree, and the checkout's `HEAD` equals the intended
   commit.
3. **Generate the release manifest deterministically.** Produce the staged tree
   including `collectstatic` output, then generate the manifest with a supplied
   `created_at`. Generate it twice and compare digests; a difference is a
   generator defect and aborts the release.
4. **Transfer only the required release material to the offline signing
   machine.** The staged tree (or its exact file set) plus the manifest. The
   transfer medium is the operator's choice; this ADR does not prescribe one and
   assumes no hardware security module.
5. **Verify the material and the commit identity independently.** On the offline
   machine, regenerate the manifest from the transferred tree and require
   identical canonical bytes, and therefore the same digest, as the manifest
   supplied. Separately, for Git-tracked
   paths, compare digests against `git archive <commit>` output on a reviewed
   checkout; generated paths (`staticfiles/`) are exempt with the reason
   recorded. Any difference aborts.
6. **Sign the canonical manifest bytes offline.** `Ed25519_Sign` over the exact
   canonical bytes; the detached envelope is written next to the manifest. The
   private key never leaves the machine.
7. **Export the signed release material.** Manifest, signature envelope, and the
   recorded `artifact_digest` and `source.commit`, as one release set.
8. **Verify the signature before installation.** On the installation host, check
   the signature against the public key in the host trust policy, then confirm
   the staged tree
   matches the manifest, before the tree becomes the live release directory.
9. **Keep private keys offline and protected.** No copy on GitHub, in CI
   secrets, in the repository, on the Production server, in the artefact or in
   application configuration.
10. **Record the resulting Artifact Digest.** It appears in the deployment
    record, in Shadow Mode evidence, and in the release-owner approval, so the
    three can be compared by a reviewer without trusting any one of them.

## Deployment and runtime verification

Intended sequence, in the order the implementation must perform it:

1. **Verify before the server starts.** Verification is a startup step that must
   succeed before Uvicorn binds a socket. Serving first and verifying afterwards
   means unverified code has already run.
2. **Load and validate the trust policy and its high-water mark, read-only.**
   Take the shared lock, then read the policy from its fixed, root-owned
   location outside the release tree: schema and canonical form, ownership and
   mode, `policy_version` and `policy_digest`. Read the independent high-water
   mark and apply the anti-rollback rules: a lower version, or the same version
   with a different digest, is refused, and a higher version is refused as
   `policy_installation_incomplete` until a completed privileged installation
   has recorded it. A missing or unusable mark is
   `trust_policy_high_water_mark_unavailable`, never an empty state. Missing,
   unreadable, writable by the service user, or self-contradictory policy or mark
   is a refusal, not a warning. Nothing in this step writes either file.
3. **Verify the manifest schema and signature.** Reject unknown schema versions
   rather than guessing, and verify the signature over the canonical bytes.
4. **Resolve the signer in the accepted policy key set.** The `kid` must be
   present in the installed policy with purpose `build-signing` and state
   `trusted`. Review already gated that entry when the installer validated the
   candidate against the reviewed table; the runtime reads no release file here.
   A signature that verifies under a key that is unknown, revoked or of the wrong
   purpose is refused.
5. **Verify every expected file digest.** Missing, unreadable, wrong-size or
   wrong-digest files fail with the path named in the operational log.
6. **Reject unexpected in-scope files.** An added module, template, migration or
   static file fails as `unlisted_file`; scope rules are those above.
7. **Verify release identity and commit consistency.** `release_id` must match
   the deployment record, and `DJANGO_DEPLOYED_COMMIT` must equal
   `source.commit`; disagreement keeps the existing `MISMATCH` blocker.
8. **Record the runtime environment observation.** Persist, as diagnostic facts,
   the manifest digest, the recomputed tree result, the loaded first-party module
   origins, the interpreter implementation and version, the executable path, the
   installed-distribution digest, the verification time, and the trust-policy
   version, digest and high-water mark. The attestation verdict is computed from
   these checks in this process; it is not a stored boolean and the observation
   is not a claim about memory.
9. **Keep the release tree read-only for the application service user.** Owned by
   an operator account, not writable by the account that runs Uvicorn; logs,
   bytecode caches and other writable state live outside the release tree.
10. **Re-verify when producing Shadow Mode evidence.** Evidence generation
    re-runs policy loading, high-water-mark comparison, signature verification
    and tree hashing, and records its outcome, so the record describes the tree
    and the policy at evidence time rather than a startup result remembered from
    hours earlier. A worker that cannot load the current policy and mark does not
    produce evidence at all.

Rules the implementation must not break:

- **No environment variable is attestation.** A variable may *assert* a commit; it
  cannot *establish* one. Only a verified signature plus a matching tree can.
- **No `verified=true` flag is trusted.** A saved boolean, a cache file, a marker
  written at install time, or a database row saying "verified" is a claim by
  whoever could write it. The verdict is derived from the signature, the policy
  and the tree each time it is needed.
- **No trust policy or key material comes from the release.** The manifest, the
  approval and the application configuration cannot name, supply or relax the
  policy path, and no installed file can provide a key. Both are host facts owned
  by root.
- **No running process is presumed current.** A verdict this process reached at
  startup is not evidence that the policy still stands. Emergency revocation is
  complete only after the workers were drained and restarted under the new policy
  and mark, and a worker that has not done so has no current trust state to
  report.

`UNATTESTED` stays in force until step 8 can actually succeed. The eventual
change replaces the unconditional append of the constant with a derived verdict,
and must keep failing closed: absent, partial or failed verification produces a
blocking problem with the same meaning, and `deployed_commit_source` may only name
a signed manifest when verification ran and passed in that process. Until then,
the constant and the refusal of any other source remain exactly as they are.

## Threat model

| # | Threat | Initial design response | Residual |
|---|---|---|---|
| 1 | Forged manifest (fabricated tree, no key) | Detected: signature does not verify | None beyond key compromise |
| 2 | Invalid or malformed signature | Detected: reject on decode, length, `alg`, cryptography failure | None |
| 3 | Untrusted signer (`kid` absent from the accepted policy, wrong purpose, or never reviewed) | Detected: `unknown_signing_key` and `key_purpose_mismatch` at runtime; `policy_key_not_pinned`, `key_revoked_in_review` and `key_revoked_in_policy` refuse the installation that would have trusted the key | None |
| 4 | Revoked signer | Detected from the host trust policy once the workers reload it: `revoked_signing_key`, including for releases signed before revocation, without deploying a new release | Requires an operator to perform the revocation and restart the workers |
| 5 | Modified application file | Detected: digest mismatch, path named | Only if the change happens after verification (see 17) |
| 6 | Added import-shadowing file inside the tree | Detected: `unlisted_file` | Shadowing outside the root (site-packages, `.pth`) is recorded, not attested |
| 7 | Missing expected file | Detected: `missing_file` | None |
| 8 | Stale or replayed release | Detected at the approval gate: `artifact_digest` differs from the approved one | A reviewer who approves with no digest to compare is relying on procedure, not cryptography |
| 9 | Approval digest mismatch | Detected: evidence digest and artifact digest both checked | None |
| 10 | Modified evidence JSON | Detected for every covered field: `evidence_sha256` no longer matches. The excluded derived fields are recomputed, not trusted | An edit confined to an excluded field is not a content change and is not what the approval binds |
| 11 | Environment variable spoofing | Detected: variable must equal the verified `source.commit`; it never establishes provenance | A spoofed variable alone yields no attestation |
| 12 | Compromised Build Private Key | Partially mitigated: revocation through the host policy (no release required), re-signing, suspicion window over everything signed | An attacker holding the key and the offline workflow produces releases indistinguishable from real ones until the key is distrusted |
| 13 | Compromised Approval Private Key | Partially mitigated: policy revocation invalidates approvals; re-approval with a replacement key | Approvals issued in the window look valid until revoked |
| 14 | Compromised Production root account | **Not covered.** Root can rewrite the tree, the verifier and the process | Out of scope; stated, not implied |
| 15 | Python interpreter or OS compromise | **Not covered.** The interpreter and libc are outside the digest | Out of scope |
| 16 | Writable release directory | Detected as a verification failure and refused; ownership is an install requirement | A privileged actor can still change the tree between checks |
| 17 | TOCTOU between verification and execution | Partially mitigated: read-only tree, early verification, re-verification at evidence time | The race is narrowed, not eliminated |
| 18 | Clock skew | Mitigated: signatures carry no validity window, so skew cannot expire a release; `created_at` and `reviewed_at` are advisory ordering data | Ordering and "newer than" claims are not cryptographically enforced |
| 19 | Repository pin tampering (adding an attacker key) | Detected only where branch protection makes the diff reviewable: a pull request, a required `django` check and an independent approval. The pin stays inert until a privileged installation validates it against that table and records it in the host policy | On today's unprotected `master` this control does not exist: a direct push can add a pin, and an installation that trusts the unverified table would then trust an attacker key (see "Repository trust anchor and branch protection") |
| 20 | Stale trust policy on an old release | Mitigated by design: revocation is a host-policy edit plus a verified restart, so an old release stops trusting a revoked key once the policy changes and its workers reload it | A host whose operator never revokes, or never restarts, keeps trusting the key |
| 21 | Policy file replaced by the application service user | Detected: ownership and mode are enforced and a writable policy is refused | Root-level replacement is host compromise (14) |
| 22 | Approval document naming its own signing key | Refused: the key must be reviewed, installed in the policy and of purpose `release-approval`; a document cannot add one | A malicious policy edit can, but that is a root action (21) |
| 23 | In-memory code differs from the verified on-disk code | **Not covered.** Only disk state is verified; the runtime observation is diagnostic | Requires a separate mechanism; stated, not implied |
| 24 | Replayed or rolled-back trust policy (restored older backup, stale copy) | Detected: the high-water mark refuses a lower version and a same-version/different-digest document; a higher version is refused until the privileged installer has recorded it, and only the installer ever records one | A privileged actor can roll the mark back with the policy (26) or use the authorized recovery procedure |
| 25 | Running worker keeps the trust state it accepted before a revocation | Mitigated operationally: every worker is drained and restarted, and startup then refuses a release signed by the revoked key | A worker nobody restarts keeps serving until an operator restarts it; readiness stays blocked until then |
| 26 | High-water mark lost, corrupted or rolled back by a privileged actor | Detected as `trust_policy_high_water_mark_unavailable` and refused; recovery needs the explicit authorized procedure | Root or storage compromise cannot be distinguished from a legitimate recovery by this mechanism |
| 27 | Policy and mark rolled back together by root or the storage layer | **Not covered.** A coherent older pair is the state that existed before the revocation | Host compromise (14); stated, not implied |
| 28 | A valid-looking policy accepted without being installed | Refused: a version the mark does not record is `policy_installation_incomplete`; the verifier has no write path to the mark | An actor able to run the installer already holds root (14) |
| 29 | The application service account writes the policy or the mark | Refused by filesystem ownership and mode before parsing, and by the absence of any write path in the application | Root-equivalent access is host compromise (14) |
| 30 | Interrupted installation treated as complete | Refused: mark-first ordering makes every partial state either consistent or refused, and the installer re-reads before releasing the lock | An operator who lowers the mark by hand is performing an unauthorized recovery (24–27) |
| 31 | Arbitrary older policy presented as the "previous" policy | Refused: continuation requires an exact digest match to the mark's `previous`, installs only the mark's `target`, and the runtime refuses `previous` regardless | Requires writing the root-owned mark, which is root (14) |
| 32 | Key installed from an unprotected or unreviewed table | Refused: the installer requires a recorded branch-protection result and a pinned table digest before any entry becomes `trusted`, and refuses as `review_anchor_unverified` or `review_table_digest_mismatch` otherwise. Revocation-only candidates remain installable, and only in the shape that keeps the key set and definitions and records `revoked_at` on every revocation | The check is procedural: the installer cannot query GitHub, and the repository does not meet the prerequisite today, so no new key can become trusted |

Two further points are stated rather than defended:

- Public repository visibility changes nothing in this table. Every attack above
  works identically against a private repository, except that a private one would
  make the reviewed key definitions less scrutinised.
- Without Git commit signing, the source-commit identity rests on branch
  protection and review — a prerequisite this repository does not meet today.
  Until it does, no new key can become trusted, and an attacker who can push to
  the released branch could cause a release to be built and signed from code
  nobody reviewed, with a genuine signature.

## Key management

### Custody

- **Build Private Key:** generated on, and retained on, a dedicated offline
  machine, under the control of the build/release role. It is never copied to
  GitHub, GitHub Actions secrets, the public repository, the Production server,
  the release artefact, or application configuration. It is used only for
  signing release manifests.
- **Approval Private Key:** a **separate** Ed25519 key pair, controlled
  independently by the Release Owner, used only to sign approval documents. It is
  never the Build key, never present on Production, and never handled by the
  build process.
- **Neither private key may exist on Production.** The application verifies with
  public keys only and has no code path that reads private material.
- Custodians are identified by role in operational records, not in this
  repository; no person's name, contact detail or machine identifier belongs
  here.

### Public keys and the runtime trust policy

- Key **definitions** live in the repository as reviewed content: `kid`, purpose,
  key, dates and lifecycle state. Because the repository is public they are
  public by design; review is a gate, not a source of trust, and the gate exists
  only while branch protection makes those revisions arrive by review.
- Which key is **currently trusted**, and which public key the runtime uses, is
  decided by the host trust policy outside the release tree, owned by root. The
  policy carries the public key bytes, so no release file is consulted for key
  material.
- The two are related as described in "Review, installation and runtime
  authority": the installer validates a candidate against the reviewed table,
  and the runtime trusts only the installed policy. Adding a definition does not
  make a key trusted, and no release can add, replace or relax one.

### Rotation

- Generate the new key offline, add it to the reviewed key table with its
  purpose and `created_at`, install it into each host's trust policy as
  `trusted`, and announce the first release it will sign.
- Keep the previous key trusted while any installed release still verifies under
  it; both may be trusted at once, and `kid` selects which one is checked.
- After the last dependent release is retired, mark the old key `revoked` in the
  policy and `revoked_at` in the table. Neither revocation deletes the entry, so
  history stays auditable.

### Revocation and compromise response

- **Build key compromised or suspected:** follow "Emergency key revocation for
  running workers": revoke the `kid` through the privileged installer on each
  host (no new release needed), which records the new pair in the mark first and
  then installs the matching policy, record the permanent revocation in the
  reviewed key table in a reviewed commit (the policy tombstone covers the
  interval before that merge), drain and restart every application worker, treat
  every release signed in the suspicion window as unattested, and re-verify
  installed trees against a freshly signed manifest produced from a reviewed
  source commit on a clean signer. Do not re-sign from an unverified tree.
- **Approval key compromised or suspected:** revoke it through the privileged
  installer, which records the new pair in the mark first and then installs the
  matching policy, treat approvals issued in the window as
  unverified, and require the release owner to re-approve from a clean machine
  with a replacement key. The
  same worker drain and restart applies: a running worker's policy view is the
  one it loaded. A revoked approval cannot by itself undo an enforcement mode
  that is already enabled; mode changes are operational, not signature-driven,
  so the response is procedural as well as cryptographic.
- **Revoked key on a live release:** readiness reports it as a blocking problem;
  the release is re-signed under a valid key rather than accepted with a note.

### Backup and recovery

- Offline, encrypted backups of both private keys, with a documented and
  periodically exercised restore. A backup that has never been restored is a hope,
  not a control.
- Losing the Build key without a backup means no new signatures until a new key
  is reviewed and installed; existing installed trees remain verifiable under the
  old key while the host policy still trusts it. Losing the Approval key means
  existing approvals cannot be extended; a new key is installed in the policy and
  the evidence is re-approved.
- Compromise recovery and disaster recovery are different procedures with
  different first steps: revocation first versus restore first.

## Operational workflow

Seven stages, in this order. **No stage authorizes the next.**

| # | Stage | Produces | Does not authorize |
|---|---|---|---|
| 1 | **Build signing** | Signed manifest, signature envelope, `artifact_digest`, `source.commit` | Deployment, observation, approval |
| 2 | **Deployment verification** | A verified signature and a tree that matches it, installed read-only | Runtime trust in itself, evidence, approval |
| 3 | **Release verification and runtime observation** | A verified-tree verdict computed in the running process from the manifest and the host trust policy, plus recorded runtime facts | Attestation of evidence not yet produced; enforcement |
| 4 | **Shadow Mode observation** | Denial and coverage lines carrying build and time | Review, approval, enforcement |
| 5 | **Evidence generation** | A `populated` record, then a `reviewed` record with derived coverage and provenance | Approval, enforcement |
| 6 | **Release-owner approval** | An `approved` record with a signed approval bound to evidence and artifact digests | Enforcement |
| 7 | **Enforcement authorization** | A separate, explicit mode change decision | Phase 7 surfaces, client publication |

Stage 7 is a release decision with its own approval; nothing in stages 1–6 flips
`ACCESS_CONTROL_MODE`, and `report_shadow_evidence` continues to refuse to change
it.

## Consequences and limitations

### Benefits

- The running process verifies the **installed tree**, including generated static
  assets, rather than a value someone typed into an environment.
- Revocation needs no new release: a compromised key is distrusted on every
  host by a local, root-owned policy edit plus a verified worker restart.
- A policy rollback is detected rather than assumed away: the separate high-water
  mark refuses an older document, or a different document at an already accepted
  version.
- Revocation has a defined end state: the policy edit, the mark, and the worker
  drain and restart are one procedure with one set of recorded results.
- No new infrastructure: no registry, no image build, no hosted service, no
  network path in the signing step.
- The trust anchor is reviewable while it is enforced: reviewed key definitions,
  a root-owned policy that alone decides trust, and verification code anyone can
  read.
- Two independent gates — build attestation and release-owner approval — so a
  compromised approval cannot launder an unattested build, and a verified build
  cannot authorize itself.
- `DJANGO_DEPLOYED_COMMIT` keeps its operational value (consistency, window
  derivation) while losing its ability to masquerade as provenance.
- The workflow is deterministic and auditable: a reviewer can regenerate the
  manifest from a tree and compare digests.

### Costs

- A release now has an extra offline step, an extra artefact pair and a
  read-only-tree requirement; a release cannot be produced on a laptop in one
  command.
- Manifest generation must run after `collectstatic`, and the signer must receive
  the tree, which is slower than signing a hash someone pasted in.
- Generated static output makes manifests differ between builds of the same
  commit, so "same commit" is not a reusable artifact identity.
- Key custody is a real operational obligation, including backup, rotation and
  revocation procedures and someone who performs them.
- Verification adds startup work proportional to the number of in-scope files and
  an operational failure mode: a botched install refuses to serve.
- An emergency revocation costs a full worker drain and restart on every host. It
  is the price of the policy being read at startup rather than on every request,
  and it is stated as a procedure rather than left implicit.

### Trust assumptions

- The reviewed key table and the host trust policy together are the anchor, and
  the table is an anchor only because branch protection makes its revisions
  reviewable — a prerequisite this repository does not meet today. A pull
  request merged under that protection can *define* a key; only an installation
  that
  validates the candidate against the pinned table can *trust* it and supply its
  public key. Both are privileged actions.
- The host trust policy is correct and current; an operator who never revokes a
  compromised key leaves it trusted.
- The high-water mark reflects the newest policy this host has accepted, and no
  one restored an older policy and mark together through the authorized recovery
  procedure without recording it.
- The Build signer is offline and uncompromised during signing.
- The Approval key is held by the Release Owner independently of the build role.
- The Production host's root account and OS are trusted; they are explicitly out
  of scope.
- The service user cannot write the release tree.
- Source commits are trusted only if branch protection with review and a
  required `django` check is actually enforced on `master`. It is required above
  and not enabled today, and unsigned commits add no evidence of their own.

### Residual risks

- A compromised host, root account, interpreter or OS defeats verification.
- A compromised Build key produces genuine-looking releases until revocation is
  noticed and applied.
- Bytecode, dynamic imports, monkey-patching and TOCTOU are narrowed, not closed.
- Configuration (including secrets) and installed package contents are recorded
  as identities but not attested per file.
- Manifest scope is a policy: a file the generator's exclusion list hides is not
  verified, so the list is part of the reviewed surface.
- Ordering ("this release is newer than that one") is not cryptographically
  enforced; the approval's `artifact_digest` prevents substitution, not
  regression by a confused reviewer.
- Revocation is a procedure, not a broadcast: a host whose trust policy is stale
  keeps trusting a key that has already been distrusted elsewhere, and a worker
  nobody restarted keeps serving under the policy it loaded.
- Trust-policy rollback is bounded, not eliminated: a privileged actor able to
  restore the policy and its high-water mark together returns the host to the
  trust state that existed before the revocation.
- In-memory code integrity is not attested. A process whose disk tree verified
  can still be running mutated or shadowed code.
- The repository trust anchor is procedural and currently unmet: `master` is
  unprotected, so no new key can become trusted and no attested release can
  exist. Enabling it later still depends on GitHub settings a privileged actor
  can change, and on an operator recording them truthfully.
- Revocation is permanent through two records, a retained policy tombstone and a
  reviewed table entry, and a root actor can edit either. The installer refuses
  every candidate that tries, but direct root editing is host compromise (14).

### Explicit statement

This mechanism does **not** prove in-memory code integrity, that the Production
host or its operating system is uncompromised, that the Python interpreter
executed the verified source, or that no privileged actor changed the tree. It
proves that the files on disk matched a signed manifest under a currently trusted
key and policy at verification time, on a host whose integrity is assumed.
Calling it "supply-chain attestation", or saying it "verifies the running code",
without that sentence would overstate it.

## Alternatives rejected

- **Approach A (signed image plus digest).** Rejected for now because the
  application is not containerised, the repository has no image build, and adding
  Docker solely for attestation would change the deployment architecture without
  removing the need for in-process verification. Revisit if DeskFlow is
  containerised; the image digest would then become the artifact identity.
- **Approach C (git checkout plus signed manifest over the Git tree).** Rejected
  as the primary identity because it needs `.git` metadata and a worktree on
  Production, and because the served tree includes generated `staticfiles/` that
  the Git tree cannot describe. Git-tree binding is retained as an optional
  cross-check during manifest generation, where it costs nothing and needs no Git
  on Production.
- **Keeping `DJANGO_DEPLOYED_COMMIT` as the only identity.** Rejected: it is a
  self-assertion, and the existing `UNATTESTED` blocker documents exactly why it
  is insufficient.
- **An external attestation service.** Not rejected on merit, but deferred: it
  introduces a network/identity dependency with no account, credential or
  evaluated vendor in this project, and the first step does not need it.

## Implementation status

Not implemented. This ADR changes no source file, setting, dependency, migration,
test or workflow. In particular:

- `apps/access/build_identity.py` is unchanged; `UNATTESTED` still blocks every
  record and no attestation verdict exists.
- `apps/access/observation.py` still appends the constant and still refuses any
  `deployed_commit_source` other than `deployment_declared_environment`.
- `apps/access/approval.py` still returns `None` from `approval_trust_source()`;
  there is no approval key and no trust source.
- No key, manifest, signature or verifier exists.
- The repository trust anchor is not in place operationally: the GitHub `master`
  branch is unprotected, no `django` check is required, and the latest commit is
  unsigned. The installer's branch-protection check and pinned table digest are
  requirements, this configuration satisfies neither, so no key can become
  trusted; a revocation-only candidate would still be installable, and only in
  the shape that keeps the key set and definitions and records `revoked_at` on
  every revocation.
- No reviewed key table, host trust policy, policy document schema, policy
  digest implementation, policy parser or policy path exists; that architecture
  is a requirement on the host, not a description of it. There is likewise no
  high-water mark state, no `previous`/`target` pair schema, no anti-rollback
  comparison, and no procedure exercised for initializing, recovering,
  abandoning or advancing one. No privileged installer, installation lock,
  two-file protocol or administrative audit record exists either, so nothing can
  write, initialize or advance trust state today and nothing can be accepted or
  refused by such a procedure.
- `ACCESS_CONTROL_MODE` remains `legacy`; `EXTERNAL_MEMBERSHIP_ROLLOUT` remains
  `disabled`; no Shadow Mode observation cycle has run; no release has been
  approved; enforcement has not been enabled; Phase 7 remains out of scope.

## Follow-up

Implementation is a staged, separately reviewed effort; each stage fails closed
until the next exists. This ADR approves the architecture, not the work.

**Stage 0 is not code and is not optional.** Before any stage below can produce a
usable key, `master` must carry the branch protection described in "Repository
trust anchor and branch protection", and an operator must be able to record that
result together with a pinned reviewed-table commit and digest. Until then no key
can become trusted, so the later stages have nothing to install as trust; a
revocation-only candidate remains installable throughout, provided it preserves
the key set and definitions and records `revoked_at` on every revocation.

1. **Manifest schema and generator** — deterministic, scope-enumerating, with
   tests for ordering, exclusions, unlisted and missing files, and identical
   canonical output when regenerated.
2. **Offline signing tool** — deterministic detached Ed25519 signature,
   canonical bytes, `kid`/`purpose`, no key material in the repository, with
   fixtures and wrong-purpose, unknown-key and malformed-signature tests that
   assert identical output for repeated signing.
3. **Privileged trust policy installer** — a root-only administrative
   procedure with an explicit authorization step, unreachable from request
   handling and never run by application startup; candidate validation (canonical
   form, strict schema, version, recomputed digest, review reconciliation, key
   purposes, revocation consistency); the mark-first two-file protocol under an
   exclusive lock with durable atomic replacement (`fsync`, rename, directory
   `fsync`), a consistency precondition before any write, the single interrupted-
   installation continuation case with its explicit refusal list, the authorized
   abandonment mode that supersedes a wrong recorded `target` with a higher
   version, and the administrative audit record. Tests must cover an exact
   `previous` match being completed; a `previous` digest mismatch refused; a
   `target` version or digest mismatch refused; an arbitrary older policy
   substituted for `previous` refused; a second continuation finding a consistent
   pair and writing nothing; a normal installation following a continuation; an
   abandonment to an equal or lower version refused; a crash during abandonment
   recovered by the ordinary continuation; an abandoned generation never
   installed; a crash at every persistence boundary; concurrent installers; an
   unverified branch-protection result refusing a new `trusted` entry while a
   revocation-only candidate that preserves the key set and records `revoked_at`
   is still accepted, and one that adds, removes, redefines or reinstates a key
   is refused; a table digest mismatch refused;
   `keys` in a non-canonical order or with a duplicate `kid` refused; a candidate
   reinstating a policy-revoked key refused; a candidate dropping a revoked
   tombstone refused; the candidate changed between validation and persistence
   refused; and refusal to run as the service account.
4. **Read-only policy loader and runtime verifier** — no write call path at all;
   shared-lock participation without write access; refusal as
   `trust_policy_busy` during an installation and on any incomplete pair;
   signature and purpose checks against the accepted policy key set; digest and
   scope checks; explicit bytecode-cache handling; module-origin cross-check;
   read-only-tree check; startup verification before the socket is bound;
   verification again at evidence time; refusal to serve any release signed by a
   revoked build key; fail-closed verdict. Tests must prove the service account
   cannot write either trust file or advance the mark, and that a restarted
   process cannot treat a policy it accepted before an emergency revocation as
   current.
5. **Evidence integration** — derive the attestation verdict instead of
   appending `UNATTESTED`, allow `deployed_commit_source` to name a verified
   manifest only after verification passed, record the policy version, digest and
   runtime observation, and keep every ordering and trust check in place.
6. **Approval binding** — extend the approval document and `APPROVAL_FIELDS`
   with `artifact_digest` and `release_id`; trust the approval key only through
   the policy, and implement `approval_trust_source()` against it.

Open questions for the implementation review, not decided here:

- Whether the manifest and signature live inside the release tree (excluded from
  their own digest) or in a sibling directory, and which the verifier must be
  given.
- Whether installed distribution contents should be attested per file, or the
  resolved version set remains sufficient.
- Whether revocation for pre-revocation releases needs a documented exception
  path, or stays an absolute refusal.
- The trust policy's exact path and the installer's update tooling. The single
  document schema, the key-set fields and the digest rule are fixed above.
- The high-water mark's exact path, and whether one file or one per trust domain
  holds it. Its fields, ownership and atomic persistence are fixed above.
- The installer's concrete form — a root-run management command, a standalone
  script or a packaged tool — and the destination of its audit record. The
  privilege boundary and the protocol above are fixed; the interface is not, and
  whatever is chosen must stay unreachable from request handling.
- Whether any manifest or key expiry policy is needed, given that approvals bind
  to a digest rather than to time.
