# Evidence Archive for Nextcloud

**Technical feasibility evaluation of a tamper-evident file archive with independently verifiable evidence.**

> [!WARNING]
> This repository contains an experimental feasibility probe, not a production-ready Nextcloud app. Use it only with disposable test data in an isolated environment. The probe includes deliberate failure injection, experimental mounts and test credentials.

The proposed Evidence Archive integrates a dedicated archive folder into [Nextcloud](https://nextcloud.com/). It preserves committed file versions and records supported archive operations in cryptographically linked histories. The target architecture adds Merkle proofs, independent timestamps and an open evidence format that can be verified without access to the original Nextcloud instance.

A custom logical storage backend has already been tested on Nextcloud **34.0.6**, without modifying Nextcloud core. This repository contains the probe, reproducible tests, an independent Python verifier and the recorded results. The extended evidence format, timestamping and privacy-conscious removal described below are design objectives, not implemented features of the probe.

**Technical findings:** [FINDINGS.md](FINDINGS.md) · [Raw test results](tests/results/) · [Evaluated revision `b955823cb1a`](https://github.com/twohardthings/evaluation-nextcloud-audit-proof/tree/b955823cb1a5188ab619de00ceab23b22337a27b) (29 November 2026).

## Contents

- [Technical motivation](#technical-motivation)
- [Repository layout and reproducibility](#repository-layout-and-reproducibility)
- [Evaluation results](#evaluation-results)
- [Target functionality](#target-functionality)
- [Evidence model](#evidence-model)
- [Commit and recovery semantics](#commit-and-recovery-semantics)
- [File lifecycle and privacy-conscious removal](#file-lifecycle-and-privacy-conscious-removal)
- [Timestamping and independent verification](#timestamping-and-independent-verification)
- [Threat model and security guarantees](#threat-model-and-security-guarantees)
- [Target architecture](#target-architecture)
- [Nextcloud API compatibility and App Store eligibility](#nextcloud-api-compatibility-and-app-store-eligibility)
- [Technical references](#technical-references)

## Technical motivation

Nextcloud provides file versioning, a trash bin and activity records. These are useful operational features, but they do not, in combination, provide the independent cryptographic evidence model investigated here:

- Native file versions may be pruned according to retention settings.
- Activity records have configurable retention and are not independently cryptographically anchored by default.
- A client-supplied modification time or a server-generated timestamp is not an independent time attestation.
- An administrator with access to the filesystem or database may modify local content and logs.

The technical objective is to make inconsistencies with independently retained evidence detectable, including after the original server is no longer available. This is **tamper evidence, not tamper prevention** against a privileged administrator.

## Repository layout and reproducibility

| Path | Purpose |
| --- | --- |
| [`FINDINGS.md`](FINDINGS.md) | Detailed empirical findings, test identifiers, limitations and recommendations |
| [`docker/`](docker/) | Docker Compose stack and setup script |
| [`app/evidencearchive/`](app/evidencearchive/) | Experimental Nextcloud app: custom mount provider, logical storage and instrumented comparison wrapper |
| [`tests/`](tests/) | Python WebDAV end-to-end tests, PHP Node API and storage contract probes, fault injection and browser checks |
| [`.github/workflows/probe.yml`](.github/workflows/probe.yml) | Optional, manually triggered GitHub Actions run of the full suite |
| [`tests/results/`](tests/results/) | Recorded JSON results, execution log and Files UI screenshot |
| [`verifier/verify.py`](verifier/verify.py) | Independent Python verifier for the probe's evidence format |

### Test environment

The recorded evaluation uses Nextcloud 34.0.6 (PHP 8.5.13), PostgreSQL 17 for Nextcloud, Redis 7 for distributed cache and transactional file locking, and SQLite for the probe's evidence database. The Nextcloud container image is pinned by digest in [`docker/compose.yml`](docker/compose.yml). The evidence database is **not** PostgreSQL in this evaluation.

The setup creates two authorised test users, Alice and Bob, and an unauthorised test user, Clara. It registers three mounts for members of the `archive` group:

| Mount | Implementation | Purpose |
| --- | --- | --- |
| `/Archive` | Logical `ArchiveStorage`, `needsPartFile() = false` | Candidate B: storage-controlled staging and commit |
| `/ArchiveA` | Logical `ArchiveStorage`, `needsPartFile() = true` | Candidate A: publication through the final rename of a part file |
| `/NaiveWrapped` | Observing wrapper around `OC\Files\Storage\Local` | Comparison demonstrating bypass paths |

### Run the evaluation

Use a disposable local environment with Docker and Docker Compose, Bash, curl, Python 3 with `requests`, and Node.js with Playwright and its Chromium browser installed. For example, install the host-side Python dependency in a virtual environment and install Playwright locally in `tests/` if it is not already available.

```bash
git clone https://github.com/twohardthings/evaluation-nextcloud-audit-proof.git
cd evaluation-nextcloud-audit-proof
git checkout b955823cb1a5188ab619de00ceab23b22337a27b
python3 -m venv .venv
source .venv/bin/activate
python -m pip install requests
(cd tests && npm install --no-save playwright && npx playwright install chromium)
```

> [!CAUTION]
> `tests/run_all.sh` executes `docker compose down -v` for the evaluation stack and replaces `tests/results/`. It deletes that stack's persistent volumes, including its test data. Do not run it against a real deployment. Keep a separate copy of the recorded results if needed. The test service uses port 8080 and known test credentials; do not expose it to untrusted networks.

```bash
bash tests/run_all.sh
```

The test script runs the full probe suite and writes the results into `tests/results/`. Consult [the recorded log](tests/results/run.log) for the evaluated run; a fresh run may produce different timings and concurrency outcomes.

### Run on GitHub Actions (optional)

[`.github/workflows/probe.yml`](.github/workflows/probe.yml) runs the same `tests/run_all.sh` on a GitHub-hosted Ubuntu runner with the real Docker stack. It is manual only: it never runs on push, pull requests or a schedule, and it is not a required check. Start it from the repository's **Actions** tab (**Run probe suite**, then **Run workflow**, choosing a branch) or with `gh workflow run probe.yml --ref <branch>`. A run takes roughly 10 to 20 minutes. The job summary lists the verdict counts and every non-`PASS` row; the full `tests/results/` directory, plus the container logs, is uploaded as the `probe-results-<run number>` artifact. The run does not commit anything, so the recorded results in the repository stay unchanged. Expected non-`PASS` rows such as D6b are findings, not workflow failures; the job fails only if the suite itself cannot run.

## Evaluation results

The evaluated revision records **85 result rows**: 75 `PASS`, one `PASS-WITH-CAVEAT`, one `PARTIAL`, one `FAIL`, two `CONFIRMED-RISK` and five `INFO` rows. These counts describe one recorded run, not complete coverage or a production-readiness score.

| Area | Demonstrated behaviour | Remaining limitation |
| --- | --- | --- |
| Mount and access | Shared archive mount for authorised test users; unauthorised access rejected on tested routes | Full role/ACL model, sharing, public links and access to historical content |
| File capture | Normal PUT, overwrite, empty files, chunked uploads, rename, copy, move and native restore paths tested | Overwriting COPY failure (D6b); MOVE with `Overwrite: T` was not tested but is expected to share the delete-before-write behaviour; unsupported stream paths require explicit safeguards |
| Failure propagation | Chunked upload commit failure (D6c) and Node API `putContent()` failure now reported correctly | Direct writable `fopen('w')` / `fclose()` can still report success after a failed commit |
| Concurrency | 20 parallel overwrites: seven successes, 13 HTTP 423 responses, exactly seven log entries; 20 parallel creates succeeded; 100 sequential writes without read-after-write mismatches | Retry semantics, client compatibility and wider load testing |
| Recovery | Process termination before commit preserved the old version; termination after commit preserved the new version | Stale locks, cache reconciliation, physical storage errors and power-loss durability |
| Cache and ETags | `IReliableEtagStorage` resolved stale ETags in the tested scenarios; 20/20 conditional-write rounds passed, including two verified same-second pairs | Preserve Nextcloud file IDs during repair; actual desktop/mobile sync clients not tested |
| Native versions and trash | Restores re-enter the commit path | Per-user duplicate content and divergent version lists; trash restore creates a new document ID |
| Independent verification | Detects altered blobs, inconsistent current pointers and rewrites inconsistent with a retained checkpoint | Normative evidence format, Merkle proofs, independent timestamps, privacy-conscious removal and complete evidence export |
| Verifier robustness | Streamed hashing (a 300 MB blob under a 150 MB memory limit was checked once by hand, not in the suite); disappearing unreferenced blobs tolerated while missing referenced content remains an error (F7) | Uploads through Nextcloud were tested only up to 5 MB; resource limits, snapshot consistency during cleanup and broader scale testing |

### Key architectural finding: logical storage, not a passive wrapper

The evaluation reproduced a bypass of a passive wrapper around `Local` storage (C3-naive). Nextcloud can optimise certain moves and deletions by operating directly on physical filesystem paths. A wrapper observing the expected storage calls can therefore miss archive mutations.

The preferred design is a **custom logical storage backend** that owns the publication of committed file versions, rather than a normal folder with supplementary logging. Both tested staging variants worked for the evaluated upload paths; the storage-controlled variant is simpler.

### Unresolved integration issues

- **Overwrite semantics:** WebDAV `COPY` with `Overwrite: T` can remove the destination before attempting the copy. In D6b, a subsequent failure returned HTTP 403 while the destination had already been removed from the active archive. Its historical blob and log remained. MOVE with `Overwrite: T` was not tested; it is expected to behave the same way because Sabre also deletes the destination first. Overwriting COPY/MOVE must be rejected before this side effect or implemented as a controlled operation with safe failure semantics.
- **Failure reporting:** D6c demonstrated a false HTTP success when a chunk assembly commit failed with `GenericFileException`. The probe now uses a different exception for commit failures on that path. `putContent()` is also fixed through an explicit `file_put_contents()` implementation. Direct writable streams still lack reliable commit-failure reporting at close; reject this mode unless a safe alternative is demonstrated.
- **Locks and cache:** A killed worker left Redis locks with a remaining lifetime of about one hour. Reconcile only locks that are demonstrably abandoned; do not blindly clear active locks. After a post-commit crash, GET returned new content while PROPFIND reported old metadata. A scan repaired the cache, but deleting and rebuilding the cache changed file IDs, potentially invalidating shares, comments, tags and links.
- **Native copies:** Versions and trash may retain content in personal home storage. The production design must prevent uncontrolled copies or integrate them into archive-owned retention and restoration semantics.
- **Canonical encoding:** A filename containing U+2028 exposed a PHP/Python serialization mismatch. The probe's verifier now mirrors the PHP encoding, but this is not RFC 8785 conformance. Shared normative vectors are required.
- **Storage contracts:** Direct storage tests exposed edge cases that WebDAV tests did not reach, including self-renames, directory overlap, reserved temporary names and concurrent parent removal. Mutations must revalidate their assumptions inside the write transaction.
- **Durability and retries:** Check write, flush and synchronization errors; establish filesystem and database durability guarantees. An HTTP retry may currently create a second record because no client operation ID reaches the storage.

The probe has not established desktop/mobile sync, Office autosave, Redis restart recovery, power-loss durability, PostgreSQL as the evidence database, S3, server-side encryption, permanent removal or App Store eligibility. See [FINDINGS.md](FINDINGS.md) for the full evidence and caveats.

## Target functionality

The following describes the proposed archive, **not the current feature set of the probe**.

- **Dedicated archive mount:** A folder in Nextcloud that supports explicitly defined operations. Importing an existing file does not authenticate its pre-import history.
- **Committed file versions:** Preserve each successfully committed version produced by supported write paths, without automatic thinning. Optional aggregation of multiple saves into one version requires separate validation; intermediate uncommitted content is not independently evidenced. Storage exhaustion must produce a controlled failure.
- **Archive operation log:** Cryptographically link supported operations and role changes in an application-level append-only history. Privileged administrators are not prevented from modifying the underlying data.
- **Archive-wide checkpoints:** Combine file-chain heads into a deterministic Merkle tree and bind its root to the archive log. Selective proofs demonstrate membership without disclosing other file contents; they do not automatically prove completeness.
- **Independent timestamps:** Timestamp consistent archive checkpoints using at least one RFC 3161 service. Validate returned tokens before relying on them. Additional services and direct file timestamping are optional extensions.
- **Controlled removal:** Removing a file from the active archive preserves its committed versions and evidence. Permanent content removal is a separate authorised operation with explicit privacy and recovery requirements.
- **Portable evidence:** Export a documented ZIP package containing the manifest, disclosed files, commitments and opening data, chains, relevant log records, Merkle proofs and timestamp tokens. Verify offline against separately obtained trust material.
- **External checkpoints:** Allow independent retention and comparison of checkpoints outside the archive server. Email delivery may supplement, but must not replace, independent retention and comparison.

## Evidence model

Each file has a stable archive document ID, independent of its mutable path. In the target format, each file has its own version chain; an archive-wide log binds supported operations and affected versions. Every record binds its predecessor's hash. A consistent checkpoint binds archive identity, sequence, log head, Merkle root, policy and the previous checkpoint reference.

```mermaid
flowchart TB
  subgraph FA["File A: version chain"]
    direction LR
    A1["V1"] --> A2["V2"] --> A3["V3 · chain head"]
  end
  subgraph FB["File B: version chain"]
    direction LR
    B1["V1"] --> B2["V2 · chain head"]
  end
  subgraph LOG["Archive operation log"]
    direction LR
    L1["L1"] --> L2["L2"] --> L3["L3"] --> L4["L4"] --> L5["L5 · log head"]
  end
  A1 -.-> L1
  B1 -.-> L2
  A2 -.-> L3
  B2 -.-> L4
  A3 -.-> L5
  A3 --> M["Merkle root over file-chain heads"]
  B2 --> M
  L5 --> CP["Checkpoint: archive ID, sequence, policy, predecessor"]
  M --> CP
  CP --> TS["RFC 3161 timestamp service"]
  TS --> L6["Subsequent record binds validated token"]
```

Arrows indicate chronological succession within chains: each later record binds its predecessor. The Merkle construction must define deterministic leaf ordering, encoding and domain separation. A local hash chain alone cannot detect an attacker who rewrites the complete history and recomputes all hashes. This limitation was demonstrated in F4 of the evaluation.

The existing probe implements a simpler archive-wide log with plain content hashes, not the full version-chain and Merkle design shown here.

## Commit and recovery semantics

The archive database is authoritative for the current committed file version. Content is staged, validated and published as an application-level immutable blob before the transaction that updates the current pointer and evidence records. The Nextcloud file cache is a derived representation, not the authoritative evidence store.

```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant S as Logical archive storage
  participant B as Local blob store
  participant D as Evidence database
  participant N as Nextcloud file cache
  C->>S: Save file
  S->>S: Validate and hash complete content
  S->>B: Publish durable blob
  S->>D: Acquire lock and begin transaction
  S->>D: Commit version, log, pointer and pending cache update
  alt Commit succeeds
    S->>N: Reconcile cache entries
    alt View is consistent
      S-->>C: Report success
    else Cache reconciliation fails
      S-->>C: Report failure or uncertain outcome
      Note over S,N: Committed version remains, recovery required
    end
  else Commit fails
    S-->>C: Report failure
    Note over S,D: Previous committed version remains
  end
```

There is no shared atomic transaction between the filesystem and the database. Blob publication must precede the database commit, with appropriate durability checks. Recovery must detect abandoned staging files and unreferenced blobs, while preserving all blobs referenced by committed history or active exports. A durable pending-cache marker enables targeted reconciliation without needlessly changing existing file IDs.

Archive mutations must use transactionally validated state and a consistent lock order. Successful writes must not create unintended forks. An interrupted HTTP request does not prove that the server-side commit failed; replay and retry semantics must account for uncertain outcomes.

The sequence diagram specifies intended behaviour. The probe demonstrates process-crash recovery of the authoritative archive state, but automatic cache repair, stable file IDs and physical power-loss durability remain unresolved.

## File lifecycle and privacy-conscious removal

Removing a document from the active archive is a logical deletion (retraction), not a legal or semantic revocation. Its historical versions and evidence remain available subject to archive access policy. Restoring it should preserve its archive identity and record the operation. Native trash restoration does not yet provide this identity continuity in the probe.

```mermaid
stateDiagram-v2
  state "Active" as Active
  state "Inactive (content and evidence retained)" as Retracted
  state "Removal pending (conditional)" as Pending
  state "Removed (chain verifiable, opening data absent)" as Purged
  [*] --> Active: Create or import
  Active --> Active: Commit new file version
  Active --> Retracted: Remove from active archive
  Retracted --> Active: Restore
  Retracted --> Pending: Authorised permanent removal
  Pending --> Purged: Removal verified and recorded
```

The intended evidence format uses salted cryptographic commitments. A commitment binds the content without exposing it directly. One candidate construction is `C = SHA-256(s || SHA-256(file_bytes))`, where `s` is an independently generated, secret, high-entropy 256-bit random value. The content and the opening data are retained separately from the evidence chain.

If the content and its opening data are completely removed, the remaining chain can still be checked, but the removed version cannot be verified against that commitment alone. This property depends on the absence of other accessible copies of the opening data, content or unprotected content hashes. Filenames, personal metadata, native versions, trash, backups and previously exported evidence require separate handling. No claim is made that copies outside the archive can be erased.

The probe uses unsalted content hashes and does not implement this removal scheme. Permanent removal requires explicit authorization, verified retention rules, crash recovery and consistent behaviour for evidence exports. Cryptographic key erasure and long-term evidence preservation are additional design considerations.

## Timestamping and independent verification

A checkpoint can be submitted to an independent timestamp authority (TSA) using RFC 3161. A validated token is bound into the subsequent archive history. Separately retained checkpoints allow detection of histories inconsistent with previously observed state.

```mermaid
flowchart LR
  CP["Consistent checkpoint"] --> T1["Independent TSA"]
  CP -.-> T2["Additional TSA (optional)"]
  T1 --> VAL["Validate token"]
  T2 --> VAL
  VAL --> TOK["Bind token into subsequent record"]
  TOK --> EXP["Evidence ZIP"]
  CP --> EXT["Externally retained checkpoint"]
  EXP --> VER["Independent offline verifier"]
  EXT --> VER
  TRUST["Separately obtained trust policy and certificates"] --> VER
  VER --> R["Separate verification results"]
  R --> OK["Integrity and anchor confirmed"]
  R --> NOK["Mismatch or missing evidence"]
  R --> UNK["Freshness or trust unresolved"]
```

The target verifier must independently validate the canonical record encoding, chain links, disclosed content commitments, Merkle inclusion proofs, checkpoint identity, timestamp tokens and external references. Trust material must not be accepted solely because it is included in an untrusted export. Integrity, content availability, anchor validity and freshness are distinct results.

### Temporal bounds

```mermaid
flowchart LR
  E1["Committed evidence"] --> S1(("TSA token 1"))
  S1 --> E2["New commitment binds token 1"]
  E2 --> S2(("TSA token 2"))
  S2 --> E3["Further records not yet externally anchored"]
```

A valid timestamp token supports the assertion that the committed imprint existed by the attested time, assuming the TSA and cryptographic assumptions are trustworthy. If a subsequent commitment actually incorporates the previous issued token, its creation can be bounded between the corresponding timestamp attestations, subject to their accuracy. This does **not** establish when the underlying file operation occurred in the real world.

### Existing independent verifier

[`verifier/verify.py`](verifier/verify.py) operates on a copy of the probe's SQLite evidence database (`state.db`) and `blobs/` directory. It does not import any Nextcloud or PHP code. It checks sequence continuity, record hashes, predecessor links, content hashes, current pointers against a replay of the log, and optionally an externally retained sequence/head checkpoint. Blob hashing is streamed.

```bash
python3 verifier/verify.py /path/to/consistent-copy/main
python3 verifier/verify.py /path/to/consistent-copy/main --expect SEQ:HEAD
```

Replace `SEQ:HEAD` with an independently retained checkpoint. The probe derives the archive ID from the directory name, so preserve the original archive directory name (for example `main`). Do not treat a checkpoint obtained only from the same untrusted export as an independent anchor. The verifier exits with code 1 on any error and 0 only when every check passes. With `--export-head FILE` it writes the current `SEQ:HEAD` checkpoint to `FILE`, but only after a passing run; on failure the file is left untouched. This guard was added after the evaluated revision: at `b955823`, which the setup above checks out, the file is written even when verification fails, so do not point `--export-head` at a retained checkpoint there. No recorded result uses `--export-head`. Even an exported checkpoint is only as trustworthy as the copy it was computed from, so retain it independently and apply the relevant policy.

A raw copy of a live SQLite WAL database is not a consistent export. The evaluation uses `VACUUM INTO` to obtain a consistent database snapshot, followed by copying blobs. A production export additionally needs protection against concurrent removal of referenced content and must define its snapshot and trust semantics. The probe verifier does not yet validate Merkle proofs, salted commitments or timestamp tokens.

## Threat model and security guarantees

The intended guarantee is **detectability of deviations from independently retained, cryptographically anchored evidence**, subject to the trust policy and cryptographic assumptions.

| Actor | Intended application-level protection | Independent verification |
| --- | --- | --- |
| Authorised archive member | Prevent unauthorised changes to historical versions and controlled removal | Inspect committed operations and version history |
| Archive administrator | Restrict privileged archive operations through defined roles and policies | Verify the recorded operations and role changes |
| Server or database administrator | No prevention guarantee against root/DB access | Detect inconsistencies with known external checkpoints and disclosed evidence |
| External verifier | No access to the original Nextcloud required for an adequate export | Independently assess integrity, commitments and anchors |

The design does not guarantee:

- Complete capture of all real-world operations, the truth of recorded assertions, or proof of storage on a particular server.
- Detection of every rollback, split view, app deactivation or change to unanchored history. Comparing trusted external checkpoints is essential.
- Attribution to the real person behind an account, or proof of the actual time a file operation occurred.
- Availability if all relevant copies are lost or destroyed.
- Legal or regulatory compliance by itself. An RFC 3161 token is not automatically a qualified electronic timestamp; long-term evidence preservation requires additional measures.

## Target architecture

```mermaid
flowchart TB
  subgraph CL["Clients (supported paths require tests)"]
    WEB["Files web UI"]
    DESK["Desktop / mobile"]
    OFF["Office clients"]
  end
  subgraph NC["Nextcloud / server trust boundary"]
    DAV["WebDAV / Files API"]
    CACHE[("Nextcloud file cache")]
    subgraph APP["Evidence Archive app"]
      MP["Mount provider"]
      SW["Logical archive storage / API adapter"]
      REC["Commit service, locks and recovery"]
      UI["Archive UI and roles"]
      VB["Archive-owned versions and trash"]
      CORE["Independent evidence core"]
      JOB["Background jobs"]
      BLOB[("Local blob store")]
      DB[("Version chains and operation log")]
    end
  end
  WEB --> DAV
  DESK -.-> DAV
  OFF -.-> DAV
  DAV --> MP --> SW --> REC
  UI --> REC
  VB -.-> REC
  REC --> BLOB
  REC --> DB
  REC --> CACHE
  JOB --> CACHE
  DB --> CORE
  BLOB --> CORE
  CORE --> JOB --> TSA["RFC 3161 TSA"]
  TSA --> JOB --> DB
  CORE --> CP["Externally retainable checkpoint"]
  CORE --> EXP["Evidence ZIP"]
  CP --> VER["Offline verifier"]
  EXP --> VER
  TRUST["Independent trust policy"] --> VER
```

The preferred implementation uses PHP, Nextcloud's public OCP interfaces wherever supported, a custom logical storage, a local blob store with random blob IDs and dedicated evidence tables. Deduplication is not a requirement. The evidence core should remain independent of private Nextcloud implementation details.

The normative evidence format should use SHA-256, versioned canonical JSON according to RFC 8785 (JCS), a precisely specified Merkle construction and RFC 3161 timestamp validation. Cross-language test vectors must cover U+2028/U+2029, non-BMP characters, NFC/NFD pairs without normalization, encoding and ordering. The existing probe's PHP/Python encoding agreement does not establish JCS compliance.

Production database choice, durable publication, backup and restore, access control, large-file handling, cache reconciliation, native retention and support for specific clients all require independent validation. Start compatibility analysis from the evaluated Nextcloud release; do not infer support for other releases from the probe's metadata alone.

## Nextcloud API compatibility and App Store eligibility

The intended distribution channel is the official [Nextcloud App Store](https://apps.nextcloud.com/). Eligibility of the current storage architecture has **not** been confirmed.

The [App Store rules](https://docs.nextcloud.com/server/stable/developer_manual/app_publishing_maintenance/publishing.html) require public Nextcloud APIs. However, the [filesystem developer documentation](https://docs.nextcloud.com/server/stable/developer_manual/basics/storage/filesystem.html) recommends subclassing `OC\Files\Storage\Common` for storage backends. The evaluated architecture also constructs `OC\Files\Mount\MountPoint`. Both are internal classes, despite the availability of public interfaces such as `IMountProvider`, `IStorageFactory`, `IStorage` and `IReliableEtagStorage`.

The public interfaces alone have not been shown to suffice for a complete compatible logical storage. The internal `Storage` contract includes a `getStorageCache()` return type from the `OC` namespace. Comparable published apps use internal APIs, but this does not establish a general exception for independent third-party apps.

The proposed design isolates the necessary internal dependencies in a small compatibility layer, documents them and validates them against explicitly supported Nextcloud versions. Their acceptability must be clarified with the relevant maintainers and App Store operator. Installation success, code signing or release validation is not equivalent to confirmation of policy compliance.

```mermaid
flowchart TD
  A["Evaluated logical archive storage"] --> B["API inventory and maintainer clarification"]
  B --> C{"Public API or explicit acceptance?"}
  C -->|Yes| D["Validate logical storage integration"]
  C -->|No or unresolved| E{"Supported public alternative feasible?"}
  E -->|Yes| F["Validate public integration"]
  E -->|No| G["Explicit file capture via public APIs"]
  D --> H["Technical and distribution acceptance checks"]
  F --> H
  G --> H
  H --> I["Signed App Store release (target)"]
```

If a supported transparent mount is not feasible, an alternative is an explicit file action that captures a selected file version through public APIs and displays archived versions in a dedicated app view. This retains independent evidence verification but does not automatically archive ordinary folder operations. The alternative must also satisfy the applicable security and distribution requirements.

Any distributable app must exclude experimental mounts, request-triggerable failure points and unsafe diagnostics. Static analysis, version-specific compatibility tests, valid release metadata, an unambiguous SPDX license identifier, a public issue tracker, an app certificate and signed release packages are part of the distribution requirements. External services should receive only the necessary timestamp imprint and protocol parameters, not file contents or names; connection metadata may still be observable. App deactivation and software uninstallation must be distinct from permanent removal of archive data, with documented export and retention behaviour.

## Technical references

- [Evaluation findings](FINDINGS.md) and [recorded test results](tests/results/)
- [Nextcloud Filesystem API](https://docs.nextcloud.com/server/stable/developer_manual/basics/storage/filesystem.html) and [API reference](https://docs.nextcloud.com/server/stable/developer_manual/digging_deeper/api.html)
- [Nextcloud 34.0.6 source: Common](https://github.com/nextcloud/server/blob/v34.0.6/lib/private/Files/Storage/Common.php), [MountPoint](https://github.com/nextcloud/server/blob/v34.0.6/lib/private/Files/Mount/MountPoint.php), [internal Storage contract](https://github.com/nextcloud/server/blob/v34.0.6/lib/private/Files/Storage/Storage.php)
- [Nextcloud transactional file locking](https://docs.nextcloud.com/server/stable/admin_manual/configuration_files/files_locking_transactional.html)
- [App Store rules](https://docs.nextcloud.com/server/stable/developer_manual/app_publishing_maintenance/publishing.html), [App Store developer guide](https://nextcloudappstore.readthedocs.io/en/latest/developer.html), [code signing](https://docs.nextcloud.com/server/stable/developer_manual/app_publishing_maintenance/code_signing.html), [certificate requests](https://github.com/nextcloud/app-certificate-requests)
- [RFC 3161: Time-Stamp Protocol](https://www.rfc-editor.org/rfc/rfc3161.html)
- [RFC 8785: JSON Canonicalization Scheme](https://www.rfc-editor.org/rfc/rfc8785.html)
- [RFC 9162: Certificate Transparency Version 2.0 (Merkle tree techniques)](https://www.rfc-editor.org/rfc/rfc9162.html)
- [RFC 4998: Evidence Record Syntax](https://www.rfc-editor.org/rfc/rfc4998.html)

## Technical feedback

Reproducible bug reports, additional storage contract cases, failure-injection scenarios, interoperability vectors and observations about public Nextcloud extension points are welcome via [GitHub Issues](https://github.com/twohardthings/evaluation-nextcloud-audit-proof/issues). Include the tested revision, Nextcloud version and relevant logs, without real user data or credentials.
