#!/usr/bin/env python3
"""Independent verifier for the probe's minimal evidence log (no Nextcloud / PHP code involved).

usage: verify.py <archive-dir-copy> [--expect SEQ:HEAD] [--export-head FILE]

Checks:
  * seq is contiguous from 1, each record's prev == previous head
  * head == sha256(canonical JSON of the record) - must match the PHP producer byte for byte
  * every committed content digest is present in blobs/ (content check by re-hashing every blob)
  * the current pointer (nodes) equals a replay of the log (doc, digest, size) and references existing blobs
    whose hash and byte length match
  * blobs are hashed in streamed chunks; a blob that vanishes after enumeration is skipped (rolled-back
    commits delete their unreferenced blob) and is reported only if the snapshot references it
  * all tables are read inside one read transaction (a single WAL snapshot); blobs are enumerated only after
    that snapshot, which is safe because the producer publishes a blob before the DB commit that references it
  * optionally: an externally retained (seq, head) checkpoint is still part of the chain

--export-head writes the checkpoint only when verification passes (exit code 0); on any error the file is
left untouched and the exit code is 1.
"""
import hashlib, json, sqlite3, sys
from pathlib import Path


def canon(rec):
    # Mirrors ArchiveStorage::canon(): ksort + json_encode(JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE)
    # PHP escapes U+2028/U+2029 even with JSON_UNESCAPED_UNICODE (unless JSON_UNESCAPED_LINE_TERMINATORS);
    # a first version of this verifier did not, and rejected valid records (see FINDINGS.md, F1/F1b).
    s = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return s.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").encode()


def verify(root: Path, archive: str, expect=None):
    db = sqlite3.connect(f"file:{root / 'state.db'}?mode=ro", uri=True, isolation_level=None)
    db.execute("BEGIN")  # one consistent snapshot for log + nodes, even against a live producer
    rows = db.execute("SELECT seq,action,doc,path,content,size,prev,head FROM log ORDER BY seq").fetchall()
    nodes = db.execute("SELECT path,doc,blob,digest,size FROM nodes WHERE type='file' AND partial=0").fetchall()
    db.execute("COMMIT")
    db.close()
    errors = []
    blob_hashes, blob_sizes = {}, {}
    for b in (root / "blobs").iterdir():
        h, n = hashlib.sha256(), 0
        try:
            with open(b, "rb") as f:  # streamed: blobs can be larger than the verifier's memory
                while chunk := f.read(1 << 20):
                    h.update(chunk)
                    n += len(chunk)
        except FileNotFoundError:
            # an unreferenced blob of a rolled-back commit can vanish after enumeration on a live copy;
            # if the snapshot needs it, the checks below report it as missing
            continue
        blob_hashes[b.name] = h.hexdigest()
        blob_sizes[b.name] = n
    have = set(blob_hashes.values())
    prev = "0" * 64
    heads = {0: prev}  # genesis: a checkpoint exported from an empty archive is "0:" + zero hash
    live = {}  # path -> (doc, digest, size) as implied by replaying the authenticated log
    for n, (seq, action, doc, path, content, size, p, head) in enumerate(rows, 1):
        if seq != n:
            errors.append(f"seq gap: expected {n}, got {seq}")
        if p != prev:
            errors.append(f"seq {seq}: prev link broken")
        rec = {"v": 1, "archive": archive, "seq": seq, "action": action, "doc": doc, "path": path,
               "content": content, "size": size, "prev": p}
        h = hashlib.sha256(canon(rec)).hexdigest()
        if h != head:
            errors.append(f"seq {seq}: head mismatch (path={path!r})")
        if content is not None and content not in have:
            errors.append(f"seq {seq}: content {content[:12]} not found in blob store")
        heads[seq] = head
        prev = head
        if action in ("create", "write", "copy"):
            live[path] = (doc, content, size)
        elif action == "rename":
            for old, (d, *_) in list(live.items()):
                if d == doc and old != path:
                    del live[old]
            live[path] = (doc, content, size)
        elif action == "retract":
            live.pop(path, None)
    current = {}
    for path, doc, blob, digest, size in nodes:
        current[path] = (doc, digest, size)
        if blob not in blob_hashes:
            errors.append(f"current {path!r}: blob missing")
        elif blob_hashes[blob] != digest:
            errors.append(f"current {path!r}: blob content altered")
        elif blob_sizes[blob] != size:
            errors.append(f"current {path!r}: stored size {size} != blob length {blob_sizes[blob]}")
    # the current pointer table is not authenticated by itself: it must equal the log replay
    for path in sorted(set(live) | set(current)):
        if live.get(path) != current.get(path):
            errors.append(f"current {path!r}: pointer {current.get(path)} does not match log replay {live.get(path)}")
    if expect:
        s, h = expect
        if heads.get(s) != h:
            errors.append(f"external checkpoint seq {s} not in chain (history rewritten or truncated)")
    return {"records": len(rows), "head": prev, "last_seq": len(rows), "errors": errors}


if __name__ == "__main__":
    root = Path(sys.argv[1])
    archive = root.name
    expect = None
    if "--expect" in sys.argv:
        s, h = sys.argv[sys.argv.index("--expect") + 1].split(":")
        expect = (int(s), h)
    res = verify(root, archive, expect)
    if "--export-head" in sys.argv and not res["errors"]:
        Path(sys.argv[sys.argv.index("--export-head") + 1]).write_text(f"{res['last_seq']}:{res['head']}\n")
    print(json.dumps({**res, "errors": res["errors"][:20], "error_count": len(res["errors"])}, indent=1))
    sys.exit(1 if res["errors"] else 0)
