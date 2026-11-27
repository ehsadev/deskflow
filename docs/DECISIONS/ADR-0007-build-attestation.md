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
- The trust anchor is **repository write access plus review**, not secrecy: a
  signing key is trusted because it was added in a reviewed commit to a branch
  the release process watches.
- Private keys, production secrets and sensitive deployment details must never
  be committed, and must not be the only thing standing between an attacker and
  a forged release.
- Because the repository is public, the manifest is public too. Manifest content
  must therefore stay free of secrets, hostnames, credentials and personal data.

Git commits in this repository are unsigned, and `AGENTS.md` places Git signing
configuration out of scope. The source-commit identity is consequently bound by
repository write access and review, not by a commit signature. That limitation
carries into every guarantee below.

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
- The application verifies the signature against a pinned public key, re-hashes
  the installed tree, and refuses to treat evidence as attested when anything
  differs, is missing, or was added.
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
| 2 | **Build / Artifact Identity** | The exact installed file tree, including generated assets | The Ed25519 Build signature over the canonical manifest | `artifact_digest` = SHA-256 of the canonical manifest bytes |
| 3 | **Deployment Identity** | Which installation, on which host, at which time, under which operator procedure | Operator record: `release_id`, install directory, `deployed_at`, installed-by procedure; corroborated by the tree the process verifies | `release_id` recorded in evidence and in the approval; **not** cryptographic on its own |
| 4 | **Runtime Identity** | The files the running process actually has under its application root, and the interpreter running them | In-process re-hash of the loaded tree, `module.__file__` for loaded application modules, interpreter and installed-distribution list | Must equal the verified manifest's entries; a mismatch is a blocking problem, not a warning |
| 5 | **Release Owner Approval Identity** | Who authorized this evidence for enforcement | Ed25519 **Approval** signature over a canonical approval document | Approval binds `evidence_sha256` **and** `artifact_digest`; the reviewer resolves through a pinned approval public key |

Why they cannot collapse:

- **Commit ≠ Artifact.** `collectstatic` writes `staticfiles/` with hashed names
  and `staticfiles.json` after the code is installed (DEPLOYMENT.md step 5).
  Those files are served to users and are not in Git, so two releases of the
  same commit can differ in what is served.
- **Artifact ≠ Runtime.** The manifest describes the tree the signer saw. Only
  reading the running process's files shows what it has. Copying a release
  directory, restoring from a backup, or editing one file after install all
  break equality without touching the manifest.
- **Deployment ≠ Artifact.** `release_id` says which install an operator claims
  to have performed; it is an operational label that a manifest digest
  corroborates, not a replacement for it.
- **Approval ≠ Build.** An approval is a statement by a person about evidence.
  It authorizes; it attests nothing about code. A valid approval over an
  unverified build must leave readiness false, which is why the two gates are
  reported as separate problems.

## Cryptographic design

### Algorithm

- **Ed25519** (RFC 8032) for both trust domains. 32-byte public keys, 64-byte
  signatures, no algorithm parameters to negotiate, no ASN.1 parsing surface,
  no signature-malleability caveat needing a DER canonicalisation rule.
- Ed25519 support is already available through the `cryptography` package that
  is pinned in `requirements/base.txt` (`cryptography==50.0.2`, currently present
  as a `pywebpush` dependency). Implementation would promote it to an explicit
  direct pin; **that is a dependency change and is not made by this ADR**, and no
  new cryptographic dependency is introduced by this decision.
- No key, signature, key ID or trust anchor is created or implied here. The
  implementation starts with an empty pin list, and an empty pin list verifies
  nothing.

### Canonical manifest serialization

Determinism is a requirement, not a nicety: the signer and the verifier must be
able to produce byte-identical manifests from identical trees, and a reviewer
must be able to recompute the digest.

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
would trust beyond `alg` and `kid`, both of which are checked against the pin
list before the signature is accepted. Field names and envelope layout above are
the proposal this ADR settles; no schema file exists yet.

### Artifact Digest

```text
artifact_digest = hex(SHA-256(canonical_manifest_bytes))
```

- Computable by anyone holding the manifest, without the signature and without
  the tree.
- Stable: the same tree and `created_at` always yield the same digest.
- This is the object an approval binds. Not the signature bytes (which change
  with a re-sign of the same content), not the commit, not a container digest.
- An optional `tree_root` inside the manifest — SHA-256 over
  `path + NUL + sha256 + NUL + size + "\n"` for entries in sorted order — is an
  internal convenience for diffing two manifests. `artifact_digest` remains the
  binding object; `tree_root` is never accepted in its place.

### Key IDs, purposes and pinning

- A `kid` is an opaque, stable label assigned when a key is created, unique
  across both trust domains, and never reused after revocation.
- Each pinned entry records `kid`, `purpose`, the raw 32-byte public key
  (base64url), `created_at`, an optional `superseded_by`, and `revoked_at`.
- **Purposes:** `build-signing` and `release-approval`. A signature whose `kid`
  resolves to a key with the wrong purpose is rejected even when the signature
  verifies — a build key must not be able to sign an approval, and an approval
  key must not be able to sign a release.
- Public keys are pinned in the repository, in reviewed commits, under a
  dedicated path (for example `docs/security/trust/build-keys.json` and
  `approval-keys.json`). No such file exists today. Pinning in the repository is
  what makes the anchor auditable and reviewable; because the repository is
  public, these keys are public by design.
- **Rotation:** pin the new key before the first release it signs, with an
  announced effective release, keep the old key pinned for verification of
  releases inside its validity window, then retire it by setting `revoked_at`
  once no installed release depends on it.

### Verification behaviour (fail closed)

| Situation | Result |
|---|---|
| Manifest absent, unreadable, not canonical, or schema version unknown | Reject; runtime identity is unverified |
| Signature envelope missing or whose `signature` is not 64 bytes after decoding | Reject |
| `alg` is not `Ed25519` | Reject |
| `kid` not in the pin list | Reject as `unknown_signing_key` |
| Pinned key has `revoked_at` set | Reject as `revoked_signing_key`, even for a release signed before revocation |
| Pinned key's `purpose` is not the purpose the document requires | Reject as `key_purpose_mismatch` |
| Signature does not verify over the canonical bytes | Reject as `invalid_signature` |
| Manifest parses but a listed file is missing, has a different size or digest | Reject; name the path in the operational error, never dump file content |
| An in-scope file exists that the manifest does not list | Reject as `unlisted_file` |
| A symlink, device node or other non-regular file appears in scope | Reject |
| `source.commit` is absent or not 7–40 lowercase hex | Reject |
| Manifest verified but `DJANGO_DEPLOYED_COMMIT` disagrees with `source.commit` | Reject; the existing `MISMATCH` blocker is preserved |

No code path in the application accepts, loads, decrypts or derives a private
key. Verification needs public keys only, and the release tree contains none of
the private material.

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
  the tree digest, and secrets must live outside the release tree, as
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

### What this does not guarantee

- **Bytecode.** Excluded `.pyc` files are not signed. A `.pyc` whose header
  matches a source file's size and mtime can be executed in place of the
  verified source. Mitigations: install with `PYTHONDONTWRITEBYTECODE=1`, remove
  `__pycache__` at install, keep the tree read-only. Detection is best-effort;
  the design does not claim to prove the interpreter compiled the verified bytes.
- **Modules already in memory.** Verification proves the files on disk at
  verification time. A module imported before verification, or mutated
  afterwards, is not re-checked. Verification therefore runs as early as the
  application allows, and again when evidence is produced, which narrows the
  window without closing it.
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
- **External dependencies and the interpreter.** Installed package contents are
  recorded as a resolved version set, not per file. The interpreter, libc and
  kernel are not covered at all.
- **Self-verification.** The verifier lives in the tree it verifies. An actor who
  can rewrite the tree *and* the verifier — the Production root account, or
  anyone who can replace the interpreter — can make verification report success.
  The honest guarantee is therefore about **tampering that is not equivalent to
  full host control**, and about detecting changes made after install by a
  lesser principal.

**Realistic guarantee:** the mechanism proves that the file set at the verified
release root matches, byte for byte, the set a holder of the Build Private Key
signed, and that the signed release names a specific source commit. It does not
prove that the process executed those bytes, that no privileged actor intervened,
or that the host and OS are uncompromised.

## Artifact and approval binding

An approval is a canonical JSON document, signed with the **Approval Private
Key**, separate from the build signature. It records at least:

| Field | Purpose |
|---|---|
| `schema` | Document version, so an old shape is not reinterpreted |
| `organization_id` | The tenant whose evidence is approved (the evidence record's identity, not a slug) |
| `evidence_sha256` | `evidence_digest()` of the exact record |
| `artifact_digest` | SHA-256 of the canonical manifest bytes the evidence was produced under |
| `deployed_commit` | The verified source commit the evidence was collected on |
| `release_id` | The deployment identity the reviewer approved |
| `reviewer_id` | The release-owner identity, resolved through a pinned approval key |
| `reviewed_at` | UTC timestamp of the decision |
| `decision` | The explicit authorization statement |

The existing approval contract in `apps/access/approval.py` binds
`organization_id`, `deployed_commit`, `evidence_sha256`, `reviewer` and
`review_date`. Adding `artifact_digest` and `release_id` extends `APPROVAL_FIELDS`
and is implementation work; it is not done here.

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
  digest covers the record content, and the record carries the `artifact_digest`
  and commit it was produced under, so editing either changes the digest and
  invalidates the approval.
- **An approval cannot authorize a build.** Approval verification and artifact
  verification are independent gates. `rollout_ready` requires an approval that
  verifies **and** a runtime identity that matches a signature-verified
  manifest. A valid approval over an unverified build leaves the attestation
  problem in the `problems` list, exactly as the current `UNATTESTED` blocker
  behaves.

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
   byte-identical output to the manifest supplied. Separately, for Git-tracked
   paths, compare digests against `git archive <commit>` output on a reviewed
   checkout; generated paths (`staticfiles/`) are exempt with the reason
   recorded. Any difference aborts.
6. **Sign the canonical manifest bytes offline.** `Ed25519_Sign` over the exact
   canonical bytes; the detached envelope is written next to the manifest. The
   private key never leaves the machine.
7. **Export the signed release material.** Manifest, signature envelope, and the
   recorded `artifact_digest` and `source.commit`, as one release set.
8. **Verify the signature before installation.** On the installation host, check
   the signature against the pinned public key, then confirm the staged tree
   matches the manifest, before the tree becomes the live release directory.
9. **Keep private keys offline and protected.** No copy on GitHub, in CI
   secrets, in the repository, on the Production server, in the artefact or in
   application configuration.
10. **Record the resulting Artifact Digest.** It appears in the deployment
    record, in Shadow Mode evidence, and in the release-owner approval, so the
    three can be compared by a reviewer without trusting any one of them.

## Deployment and runtime verification

Intended sequence, in the order the implementation must perform it:

1. **Verify the manifest schema and signature.** Reject unknown schema versions
   rather than guessing, and verify the signature over the canonical bytes.
2. **Verify signer trust and key purpose.** `kid` must resolve in the pin list,
   with purpose `build-signing`.
3. **Verify revocation status.** A revoked or superseded key fails, including for
   releases signed before revocation.
4. **Verify every expected file digest.** Missing, unreadable, wrong-size or
   wrong-digest files fail with the path named in the operational log.
5. **Reject unexpected in-scope files.** An added module, template, migration or
   static file fails as `unlisted_file`; scope rules are those above.
6. **Verify release identity and commit consistency.** `release_id` must match
   the deployment record, and `DJANGO_DEPLOYED_COMMIT` must equal
   `source.commit`; disagreement keeps the existing `MISMATCH` blocker.
7. **Verify runtime identity before evidence is treated as attested.** Record the
   manifest digest, the recomputed tree result, the loaded first-party module
   paths, the interpreter and the installed-distribution digest. Attestation is a
   verdict computed in this process, not a stored boolean.
8. **Keep the release tree read-only for the application service user.** Owned by
   an operator account, not writable by the account that runs Uvicorn; logs and
   writable state live outside the release tree.
9. **Re-verify when producing Shadow Mode evidence.** Evidence generation
   re-runs verification and records its outcome, so the record describes the tree
   at evidence time rather than a startup result remembered from hours earlier.

Two rules the implementation must not break:

- **No environment variable is attestation.** A variable may *assert* a commit; it
  cannot *establish* one. Only a verified signature plus a matching tree can.
- **No `verified=true` flag is trusted.** A saved boolean, a cache file, a marker
  written at install time, or a database row saying "verified" is a claim by
  whoever could write it. The verdict is derived from the signature and the tree
  each time it is needed.

`UNATTESTED` stays in force until step 7 can actually succeed. The eventual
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
| 3 | Untrusted signer (`kid` not pinned) | Detected: `unknown_signing_key` | None |
| 4 | Revoked signer | Detected: `revoked_signing_key`, including for old releases | Requires a revocation decision to exist |
| 5 | Modified application file | Detected: digest mismatch, path named | Only if the change happens after verification (see 17) |
| 6 | Added import-shadowing file inside the tree | Detected: `unlisted_file` | Shadowing outside the root (site-packages, `.pth`) is recorded, not attested |
| 7 | Missing expected file | Detected: `missing_file` | None |
| 8 | Stale or replayed release | Detected at the approval gate: `artifact_digest` differs from the approved one | A reviewer who approves with no digest to compare is relying on procedure, not cryptography |
| 9 | Approval digest mismatch | Detected: evidence digest and artifact digest both checked | None |
| 10 | Modified evidence JSON | Detected: `evidence_sha256` no longer matches | None |
| 11 | Environment variable spoofing | Detected: variable must equal the verified `source.commit`; it never establishes provenance | A spoofed variable alone yields no attestation |
| 12 | Compromised Build Private Key | Partially mitigated: revocation, re-signing, suspicion window over everything signed | An attacker with the key and the offline workflow produces releases indistinguishable from real ones; detection depends on the key's absence being noticed |
| 13 | Compromised Approval Private Key | Partially mitigated: revocation invalidates approvals; re-approval required | Approvals issued in the window look valid until revoked |
| 14 | Compromised Production root account | **Not covered.** Root can rewrite the tree, the verifier and the process | Out of scope; stated, not implied |
| 15 | Python interpreter or OS compromise | **Not covered.** The interpreter and libc are outside the digest | Out of scope |
| 16 | Writable release directory | Detected as a verification failure and refused; ownership is an install requirement | A privileged actor can still change the tree between checks |
| 17 | TOCTOU between verification and execution | Partially mitigated: read-only tree, early verification, re-verification at evidence time | The race is narrowed, not eliminated |
| 18 | Clock skew | Mitigated: signatures carry no validity window, so skew cannot expire a release; `created_at` and `reviewed_at` are advisory ordering data | Ordering and "newer than" claims are not cryptographically enforced |
| 19 | Public-key pin tampering (adding an attacker key) | Detected by review: pin files are normal repository content with a small diff | A merged malicious pin commit defeats the anchor; repository write access is the anchor |

Two further points are stated rather than defended:

- Public repository visibility changes nothing in this table. Every attack above
  works identically against a private repository, except that a private one would
  make the pinned keys less scrutinised.
- Without Git commit signing, the source-commit identity rests on branch
  protection and review. An attacker who can push to the released branch can
  cause a release to be built and signed from code nobody reviewed — the
  signature would be genuine.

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

### Public keys

- Pinned in the repository as reviewed content, with `kid`, purpose, key, dates
  and revocation state.
- Because the repository is public, these keys and the pin list are public. That
  is intended: trust comes from the reviewed commit, not from secrecy.
- The pin list is versioned with the release tree, so a running process verifies
  against the pins that were installed with it. A pin update is a release, not a
  runtime edit.

### Rotation

- Generate the new key offline, add it to the pin list with its purpose and
  `created_at`, and announce the first release it will sign.
- Keep the previous key pinned while any installed release still verifies under
  it; both may be pinned at once, and `kid` selects which one is checked.
- After the last dependent release is retired, set `revoked_at` on the old key.
  Revocation does not delete the entry, so history stays auditable.

### Revocation and compromise response

- **Build key compromised or suspected:** publish the revocation in a reviewed
  commit; treat every release signed in the suspicion window as unattested and
  re-verify the installed trees against a freshly signed manifest produced from a
  reviewed source commit on a clean signer. Do not re-sign from an unverified
  tree.
- **Approval key compromised or suspected:** revoke it, treat approvals issued in
  the window as unverified, and require the release owner to re-approve from a
  clean machine. Note that a revoked approval cannot block an already-enabled
  enforcement mode by itself — mode changes are operational, not
  signature-driven — so the response is procedural as well as cryptographic.
- **Revoked key on a live release:** readiness reports it as a blocking problem;
  the release is re-signed under a valid key rather than accepted with a note.

### Backup and recovery

- Offline, encrypted backups of both private keys, with a documented and
  periodically exercised restore. A backup that has never been restored is a hope,
  not a control.
- Losing the Build key without a backup means no new signatures until a new key
  is pinned; existing installed trees remain verifiable under the old key while it
  is still pinned. Losing the Approval key means existing approvals cannot be
  extended; a new key is pinned and the evidence is re-approved.
- Compromise recovery and disaster recovery are different procedures with
  different first steps: revocation first versus restore first.

## Operational workflow

Seven stages, in this order. **No stage authorizes the next.**

| # | Stage | Produces | Does not authorize |
|---|---|---|---|
| 1 | **Build signing** | Signed manifest, signature envelope, `artifact_digest`, `source.commit` | Deployment, observation, approval |
| 2 | **Deployment verification** | A verified signature and a tree that matches it, installed read-only | Runtime trust in itself, evidence, approval |
| 3 | **Runtime identity verification** | A verdict computed in the running process, with the digest it was computed against | Attestation of evidence not yet produced |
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
- No new infrastructure: no registry, no image build, no hosted service, no
  network path in the signing step.
- The trust anchor is reviewable: pinned public keys in a public repository,
  verified by code anyone can read.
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

### Trust assumptions

- The pinned public keys in the repository are the anchor; whoever can merge to
  the released branch can add a key.
- The Build signer is offline and uncompromised during signing.
- The Approval key is held by the Release Owner independently of the build role.
- The Production host's root account and OS are trusted; they are explicitly out
  of scope.
- The service user cannot write the release tree.
- Source commits are trusted because of branch protection and review, not because
  they are signed.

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

### Explicit statement

This mechanism does **not** prove that the Production host or its operating
system is uncompromised, that the Python interpreter executed the verified
source, or that no privileged actor changed the tree. It proves the tree matched
a signed manifest at verification time, on a host whose integrity is assumed.
Calling it "supply-chain attestation" without that sentence would overstate it.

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
- No key, pin file, manifest, signature, schema or verifier exists.
- `ACCESS_CONTROL_MODE` remains `legacy`; `EXTERNAL_MEMBERSHIP_ROLLOUT` remains
  `disabled`; no Shadow Mode observation cycle has run; no release has been
  approved; enforcement has not been enabled; Phase 7 remains out of scope.

## Follow-up

Implementation is a staged, separately reviewed effort; each stage fails closed
until the next exists. This ADR approves the architecture, not the work.

1. **Manifest schema and generator** — deterministic, scope-enumerating, with
   tests for ordering, exclusions, unlisted and missing files, and
   byte-identical regeneration.
2. **Offline signing tool** — detached Ed25519 signature, canonical bytes,
   `kid`/`purpose`, no key material in the repository, with fixtures and
   wrong-purpose, unknown-key and malformed-signature tests.
3. **Runtime verifier** — pinned public keys, `revoked_at` handling, digest and
   scope checks, module-path cross-check, read-only-tree check; fail-closed
   verdict.
4. **Evidence integration** — derive the attestation verdict instead of
   appending `UNATTESTED`, allow `deployed_commit_source` to name a verified
   manifest only after verification passed, and keep every ordering and trust
   check in place.
5. **Approval binding** — extend the approval document and `APPROVAL_FIELDS`
   with `artifact_digest` and `release_id`; pin the approval key and implement
   `approval_trust_source()` against it.

Open questions for the implementation review, not decided here:

- Whether the manifest and signature live inside the release tree (excluded from
  their own digest) or in a sibling directory, and which the verifier must be
  given.
- Whether installed distribution contents should be attested per file, or the
  resolved version set remains sufficient.
- Whether revocation for pre-revocation releases needs a documented exception
  path, or stays an absolute refusal.
- Whether any manifest expiry policy is needed, given that approvals bind to a
  digest rather than to time.
