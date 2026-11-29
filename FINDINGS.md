# Evidence Archive for Nextcloud: Month 1 claims tested on a real Nextcloud

**Date:** 29 Nov 2026 · **Target:** Nextcloud **34.0.6** (`nextcloud:stable-apache`, PHP 8.5.13), PostgreSQL 17, Redis 7 (distributed cache + transactional file locking), Docker Compose; the Nextcloud image is pinned by digest in `docker/compose.yml`. Everything here can be re-run with `tests/run_all.sh`; the raw output is in `tests/results/`.

## Bottom line

**The architecture in the study works on a real Nextcloud.** A throwaway probe app, about 500 lines of PHP built in one session, got through most of the 38-item acceptance list. It used a custom mount plus a *logical* storage (extending `OC\Files\Storage\Common`), with immutable blobs, an SQLite evidence log and a hash chain. None of the core files were changed. Every supported write path we drove went through one commit function:

- normal PUT
- overwrite
- empty file
- chunked upload v2
- move-in and copy-in
- rename
- directory rename
- copy
- delete to trash
- trash restore
- version restore
- Node API

The study's warning about an "observing wrapper around Local" turned out to be **correct and concrete**. Moves and deletes bypass such a wrapper completely.

We also found five problems the study does not name, or names without enough weight:

1. **A crash leaves the file locked for about 1 hour.** A worker killed mid-commit leaves a Redis lock behind with a TTL of 3600 s, and the file returns `423 Locked` until it expires.
2. **The Nextcloud cache goes stale after a crash.** If the crash comes right after the DB commit, the cache keeps the old size and ETag. `GET` returns the new bytes while `PROPFIND` still reports the old size, and nothing fixes this until `occ files:scan`. The study predicted this; we reproduced it, and repair works.
3. **Rebuilding the cache changes every file id.** That breaks shares, comments, tags and links. The study says the cache "must be reconstructable"; it is, but not with stable ids.
4. **ETags can silently not change.** Nextcloud's scanner reuses the cached ETag whenever the storage mtime (1-second resolution) is unchanged. Two writes within the same second then keep the same ETag: in about 1 of 4 rounds, a stale `If-Match` upload was accepted (a lost update), and sync clients would not see the change. The study's same-size test passed only by timing. The fix is cheap and public: implement `OCP\Files\Storage\IReliableEtagStorage`. After that, 20 of 20 rounds changed the ETag and rejected the stale write, 2 of them with both writes provably in the same second (E2b).
5. **PHP and Python disagree on canonical JSON for a real filename.** Nextcloud accepts a filename containing U+2028, and PHP `json_encode` and Python `json.dumps` produce different bytes for it. The first version of our own independent verifier rejected a valid record; it now mirrors PHP's escaping of U+2028/U+2029 and agrees on every record (F1), but the vector (F1b) shows how easily two "independent" implementations drift. The study rates "independent proof errors" as low plausibility (2/5); this happened on the first day.

Two smaller gaps also showed up. Writes that fail inside `fclose()` were reported as success through the Node API; this is fixable inside the app for `putContent()` (done) but not for `fopen('w')` + `fclose()`, which stays a documented limitation unless the archive rejects that mode (see risk #8). And native versions and trash keep their own per-user copies of archive content in each user's home storage.

**Is the Month 1 plan realistic?** Yes for the technical gate, with corrections. The storage, upload and commit questions (WP "mount", "upload paths", "commit/locks/recovery") were less risky than budgeted. The remaining risk is in operations and integration: locks, cache, file ids, versions/trash, canonicalization and App Store status. The 160 h plan should move hours from the storage skeleton to those areas, and it must pin the Nextcloud version. `stable35` from the study does not exist as a stable Docker image yet; the current stable is 34.0.6.

## What was built (`app/evidencearchive`)

| Mount for group `archive` (Alice, Bob) | Storage | Purpose |
|---|---|---|
| `/Archive` | `ArchiveStorage` (extends `Common`), `needsPartFile()=false` | Candidate B: storage controls staging and checks announced size in `writeStream($size)` |
| `/ArchiveA` | same, `needsPartFile()=true` | Candidate A: part file is staged without evidence, and the publishing `rename(.part → final)` is the commit |
| `/NaiveWrapped` | observing `Wrapper` around `OC\Files\Storage\Local` | the anti-pattern the study warns about, instrumented |

Clara is not in the group. `verifier/verify.py` is an independent Python verifier that reads only the exported `state.db` and blobs. Test-only fail points `SIGKILL` the Apache worker at `staged`, `blob`, `before_commit` and `after_commit`.

## Results against the study's claims

### "Critical Nextcloud Implementation Risks" (the 11-item summary)

| # | Risk | Verdict | Evidence (test id in `tests/results/run.log`) |
|---|---|---|---|
| 1 | Complete capture of supported operations | **Largely refuted for a logical storage, confirmed for a wrapper.** | All write paths reach the single commit (B1–B6, C1–C5d). Directory delete and rename use literal prefix matching, so `case_1` never touches `caseX1` (C4b). The observing wrapper never saw an unlink or write for move-out or delete-to-trash. It only saw `isDeletable` and `__call:getSourcePath`, then `Local::moveFromStorage` renamed the physical file directly (C3-naive). |
| 2 | API / upgrade compatibility | **Confirmed.** | The minimal working app needs `OC\Files\Storage\Common` and `OC\Files\Mount\MountPoint`; there is no OCP-only way to return a mount. The internal `Storage` interface returns `OC\…` types (`getStorageCache()`). App Store acceptance was not tested. |
| 3 | Hash the complete final content | **Refuted as a blocker.** | A truncated PUT (4000 announced, 1000 sent) was rejected before commit on both candidates (B5). Chunk sets that don't add up are rejected by Nextcloud before assembly (B7). Assembly arrives as **one** `writeStream` of the full file (B6). Repeated and reordered chunks give exactly one correct version. |
| 4 | Consistency / atomicity storage ↔ DB | **Confirmed, mitigable.** | Crashes at staged, blob and before_commit leave the old version authoritative and consistent. A crash at after_commit leaves the new version authoritative, but the NC cache still has the old size and ETag (D[after_commit]). `occ files:scan` repairs it. Orphan blobs and staging files accumulate as predicted. |
| 5 | Concurrency | **Refuted as a blocker.** | 20 concurrent overwrites by Alice and Bob gave 7 successes and 13 `423 Locked`. That is exactly 7 log records, a contiguous sequence, and the independent verifier finds no fork or broken link afterwards (D8a). 20 parallel creates gave 20 records (D8b). 100 sequential alternating writes had 0 read-after-write mismatches (G-100). A stale `If-Match` returns 412 before commit. |
| 6 | Session-based versioning | **Open.** | Not tested; it needs Text/Office autosave. Every Node API `putContent` is one record, so autosave will produce a record per save. |
| 7 | Native versions and trash | **Partly confirmed (new detail).** | Version restore and trash restore both re-enter through the commit (C5b, C5d). But versions are stored as copies in the *writer's home* (`files_versions/Archive/...`), and Alice and Bob see different version lists (C5a). Trash entries sit in Alice's personal trash. A trash restore creates a **new document id**, so the history is not linked to the retracted one. |
| 8 | Failures and recovery | **Confirmed with a new finding.** | No false success on blob-store or DB write failure over WebDAV (D6, D7). **New:** for a chunked upload, Nextcloud's `File::put()` catches a `GenericFileException` from `writeStream()` and, because the stream was read to the end and chunk assembly announces no size, reports success: the client got `204` while nothing was committed (D6c, observed before the fix). The storage must signal commit failures with another exception type; with `CommitFailedException` (a `RuntimeException`) the same upload returns `500` and D6c passes. **New:** a WebDAV `COPY` with `Overwrite: T` onto an existing archive file deletes the target *before* copying (Sabre behaviour), so when the copy then fails at commit the archive has recorded a retraction: the document is no longer live, although its immutable blob and log history stay in archive storage and a copy sits in the user's trash (D6b, still failing; the storage-level copy path no longer unlinks on failure). The archive must refuse overwrite-by-COPY/MOVE or turn the delete+copy into one commit. **New:** after any worker crash, the file stays `423 Locked` for about 3600 s because of stale Redis locks (all D[*] tests). **New:** through the Node API, a commit that fails in `fclose()` is invisible: `fclose()` returns true and, before the fix, `putContent()` returned normally while nothing was committed (`tests/php/fclose_fail.php`). Policy is no upstream changes to Nextcloud, so only app-side handling counts: **`putContent()` is fixed in the app.** `Common::file_put_contents()` writes through `fopen('w')`, so the storage now implements `file_put_contents()` itself (stage, then commit) and returns false on a failed commit; Nextcloud's `File::putContent()` then throws `GenericFileException`, and the probe shows exactly that. **`fopen('w')` + `fclose()` cannot be fixed in the app:** PHP's `fclose()` ignores a stream wrapper's close result, so there is no channel back to the caller. The app has two choices: reject `fopen('w')` on the archive mount (feasible, as other modes already return false through the Node API, §9; callers then get an explicit error instead of a silent loss), or keep it and document that a failed commit at close is only visible in the archive trace and the unchanged content. We recommend rejecting it unless a required app turns out to depend on it. |
| 9 | Bypass paths | **Confirmed for Local-based designs, not for the logical storage.** | See #1. `getLocalFile()` on the logical storage returns a temporary copy, never a blob path (`tests/php/nodeapi.php`). The preview path only used `fopen('r')`. Disabling the app removes the mount; there is no fallback mount, and listings vanish within about 1–5 s. Root and DB admins are out of scope, as the study states. |
| 10 | Privacy-conscious removal | **Open.** | Not in scope for this probe. |
| 11 | Performance and storage | **Open (rough indication only).** | Median PUT 10 kB: home 419 ms vs archive 433 ms (Candidate A 417 ms); 5 MB: 410 vs 452 ms (A 420 ms) (single client, same container, basic auth dominates). Every write keeps a full blob, plus a copy in the user's `files_versions`, so storage use roughly doubles. |

### Month 1 feasibility study: specific claims

| Study section / claim | Verdict | Notes |
|---|---|---|
| §4 Custom mount is "one of the best-supported components" | **Confirmed** | `IMountProviderCollection::registerProvider()` in `boot()`. Alice and Bob get the same storage id and file id; it is stable across app disable/enable and container restart (A5/E5). Clara got 404 on her own path, on Alice's path, on SEARCH by fileid, on preview by fileid and on the versions route (A2–A4). |
| §5 Internal namespace needed | **Confirmed** | See risk #2. App Store eligibility is still a question for the maintainers. |
| §6 Write may return before validation; partial upload could be recorded | **Refuted for Candidate B with this design.** | In NC 34, `File::put()` passes the `Content-Length` into `writeStream($path, $stream, $size)`, so the storage can refuse before commit. Also, with `needsPartFile()=false` Nextcloud does **not** unlink the target on a size mismatch, so a storage that commits naively would keep a truncated file. |
| §6 Candidate A vs B | **Both work.** | A leaves a `.part` node in the archive root during the upload (trace B1[ArchiveA]); B is simpler. Chunk assembly (MOVE) passes `$size=null`, but Nextcloud already checks the total before that. |
| §7 Chunked upload table | **7 of 8 rows tested, all 7 pass** | Complete, no final MOVE, repeated chunk, reordered, overwrite and wrong total length pass (each case also asserts that the upload was actually staged). Redis restart during assembly was not tested. |
| §8 Optimized `Local` cross-storage paths bypass a new wrapper | **Confirmed, empirically** | `Local::canDoCrossStorageMove()` excludes ACL, access-control and encryption wrappers only, not new ones. Recommendation "prefer a logical storage based on `Common`" is confirmed: move-in goes `moveFromStorage → copyFromStorage → writeStream`, and move-out reaches the archive's `unlink`. |
| §9 Unsupported stream modes must be rejected | **Confirmed feasible** | `a`, `r+`, `w+`, `c`, `x` return false through the Node API, and the content is unchanged. |
| §11 Recovery model | **Confirmed in real Nextcloud** (it was Python-only before) | Same outcome table as the Python model, plus the stale-lock and stale-cache effects. |
| §12 Cache is underestimated; same-size/same-mtime test | **Confirmed** | ETag changes and Bob sees the new bytes (B4/E2), but only reliably once the storage implements `IReliableEtagStorage`; without it, same-second writes kept the old ETag (E2b). After a crash at after_commit the cache is stale until a scan. **New:** rebuilding the cache from authoritative state changes all file ids (E3). |
| §13 Locking helps but is not the archive transaction | **Confirmed** | NC locks serialize concurrent PUTs, but turn them into 423s instead of queuing them. |
| §15 PHP producer + independent verifier with shared test vectors | **Confirmed necessary** | Unicode, umlaut, emoji and quote names agree, and F1 now fails unless every one of them was accepted by Nextcloud and reached the log. A backslash is rejected over DAV (400), so its escaping is checked with a direct producer vector (F1c). A name containing **U+2028 broke agreement** until the verifier copied PHP's escaping (F1 now passes, F1b keeps the raw vector). Use RFC 8785 (JCS) in both, or hash a binary encoding. |
| §15/F4 External head detects privileged rewrite | **Confirmed** | A full chain rewrite passes the internal check and is caught only against the exported head. The verifier also replays the log and checks the current-file table against it, so pointing a file at unlogged content or dropping a file without a log record is caught (F3b), and so is a forged size in the current-file table (F3c: size is checked against the replayed record and the blob's real length). The verifier only checks the copy it is given. The test export makes that copy consistent while writers are active: it takes one SQLite snapshot with `VACUUM INTO` and copies the blobs afterward (a blob is always published before the DB commit that references it). A plain file copy of a live WAL database is not consistent. |
| §26 "No full Nextcloud environment could be installed" | **Resolved** | Docker works in this environment; `docker/compose.yml` + `docker/setup.sh` bring it up in about 2 minutes. |

### Acceptance checklist (§17) status after this probe

- **A (mount/access):** 5/5 demonstrated, with internal classes. Bob sees the archive in the normal Files web UI (`tests/results/files-ui-bob-archive.png`); note that the share action is offered there, so sharing out of the archive needs its own test.
- **B (capture):** 8/8.
- **C (operations):** 6/6 work. The C5 versions/trash design needs the caveats above.
- **D (recovery):** 7/9, plus D6b (failed COPY-overwrite retracts the target) open and D6c (chunked-upload commit failure) fixed in the probe. The cache-update crash passes only after a scan. A retry of the same operation creates a second record, because no client operation id reaches the storage (D9). A real disk full was approximated by an unwritable blob store.
- **E (compat):** 4/5. E3 cache rebuild works, but file ids change.
- **F (evidence):** 7/7 after the verifier fix (F1); F5 (documenting limits) is this file. Added in review: F1c (direct producer vector for a backslash name) and F6 (a checkpoint exported from an empty archive, `0:` plus the zero hash, was always rejected by `--expect`; it is now accepted before and after later records). F7: the verifier now hashes blobs in streamed chunks (it previously ran out of memory on a 300 MB blob under a 150 MB limit) and skips an unreferenced blob that vanishes mid-run, as a rolled-back commit's blob does, while still reporting a referenced one as missing.
- **G (storage semantics, added after code review):** 13/13 (`tests/t_edges.py`, direct `ArchiveStorage` calls). Code review found evidence bugs that no WebDAV test hit: `rename(x, x)` retracted the document; replacing a directory by rename dropped its files without retraction records; renaming a directory onto its own ancestor deleted it; `copy()` onto a directory overwrote the directory row, and a directory self-copy deleted its contents; `touch()` created files without a parent; a write whose parent directory was removed or renamed while the content was being staged was committed and logged beneath a missing parent (G7: the commit now rechecks the parent inside its transaction and removes the unreferenced blob); and any name ending in `.part` on the Candidate B mount bypassed logging. Rename and copy also acted on state read before they took the write lock, so a source removed by another caller in between still deleted the rename target, and a copy could land beneath a removed parent. Every mutation now re-validates under its write lock (G7b, using a test hook that interleaves the other caller). All are fixed and covered (G1–G5b, G7, G7b). Directory ETags are now stable digests over the subtree, as `IReliableEtagStorage` promises (G6), cached temp copies are dropped for whole subtrees (G8), and the independent verifier accepts the resulting archive (G9). G10 is a self-check of the test harness: the Redis lock helpers must raise on an error reply such as `WRONGTYPE` instead of reading it as "no locks".

Not covered: desktop or mobile sync client, real power loss and fsync durability (only SIGKILL), PostgreSQL as the evidence DB (SQLite used), Redis restart, S3, encryption, Text/Office autosave, and App Store review.

## Recommendations for the application

1. **Keep "custom logical storage" as plan A.** Say explicitly that observing or wrapping a Local folder is ruled out, and cite the measured bypass.
2. **Add to Month 1:**
   - stale-lock handling after a crash (a startup or cron reconciler that clears locks and runs the cache repair for the archive storage);
   - a cache-reconciliation job driven by a `cache_pending` marker, rather than relying on `files:scan`;
   - a decision on versions and trash: disable them for the archive mount, or route them to archive-owned storage;
   - RFC 8785 test vectors that include U+2028, U+2029, non-BMP characters and NFC/NFD pairs;
   - an explicit policy for Node API `fopen('w')`: `file_put_contents` is already implemented without it in the probe; reject `fopen('w')` on the archive mount (recommended) or document the silent-close limitation, since PHP gives the app no way to report a failed `fclose()` and patching Nextcloud is out of scope;
   - implementing `IReliableEtagStorage`, with a same-second overwrite test in CI, and stable directory ETags (a stored per-directory ETag updated on descendant changes scales better than the probe's subtree digest);
   - a storage contract test suite that calls the storage directly (self-rename, replace directory, ancestor/descendant overlaps, copy onto directory, reserved names, and another caller changing state between a check and the write lock, so every mutation re-validates inside its transaction), because these cases are hard to reach through WebDAV and were only found in review;
   - a rule that commit failures never surface as `GenericFileException`, with a chunked-upload failure test, because Nextcloud's DAV layer turns that exception into a false success.
3. **Re-plan the 160 h** (rough re-allocation based on what was hard here):
   - mount and storage skeleton 24 → 16;
   - upload paths 28 → 16;
   - commit and recovery 30 → 30, with lock and cache repair added;
   - cache and sync 18 → 24, with a real desktop client and file-id stability;
   - versions/trash and Node API semantics: new, 12;
   - verifier 10 → 12, with canonicalization vectors.
   Everything else unchanged; the total stays 160 h.
4. **Pin Nextcloud 34.0.x for Month 1.** Also test against 35 when it ships, because `Common`, `Local` and `MountPoint` are internal.
5. **Ask the Nextcloud maintainers early** whether an App Store app that extends `OC\Files\Storage\Common` and creates `OC\Files\Mount\MountPoint` is acceptable.

## Caveats

This is a probe, not an implementation. It has no ACL model and no Merkle tree or timestamps, and it uses SQLite with a single node. Durability of `rename` plus `fsync` under power loss was not tested. All figures above come from a single fresh run of `tests/run_all.sh` (new stack, empty volumes) after the review fixes on PR #1 and #2 and the app-side `putContent()` fix: 75 PASS, 1 PASS-WITH-CAVEAT (E3), 1 PARTIAL (D[after_commit]), 1 FAIL (D6b, a real finding), 2 CONFIRMED-RISK (C3-naive, F1b) and 5 INFO rows. The raw output of that run is `tests/results/run.log` and the per-suite JSON files next to it.
