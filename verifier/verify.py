#!/usr/bin/env python3
"""Independent verifier for the probe's minimal evidence log (no Nextcloud / PHP code involved).

usage: verify.py <archive-dir-copy> [--expect SEQ:HEAD] [--export-head FILE]

Checks:
  * seq is contiguous from 1, each record's prev == previous head
  * head == sha256(canonical JSON of the record) - must match the PHP producer byte for byte
  * every committed content digest is present in blobs/ (content check by re-hashing every blob)
  * the current pointer (nodes) references existing blobs whose hash matches
  * optionally: an externally retained (seq, head) checkpoint is still part of the chain
"""
import hashlib, json, sqlite3, sys
from pathlib import Path


def canon(rec):
    # Mirrors ArchiveStorage::canon(): ksort + json_encode(JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE)
    return json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def verify(root: Path, archive: str, expect=None):
    db = sqlite3.connect(f"file:{root / 'state.db'}?mode=ro", uri=True)
    errors = []
    blob_hashes = {}
    for b in (root / "blobs").iterdir():
        blob_hashes[b.name] = hashlib.sha256(b.read_bytes()).hexdigest()
    have = set(blob_hashes.values())
    prev = "0" * 64
    heads = {}
    rows = db.execute("SELECT seq,action,doc,path,content,size,prev,head FROM log ORDER BY seq").fetchall()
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
    for path, blob, digest in db.execute("SELECT path,blob,digest FROM nodes WHERE type='file' AND partial=0"):
        if blob not in blob_hashes:
            errors.append(f"current {path!r}: blob missing")
        elif blob_hashes[blob] != digest:
            errors.append(f"current {path!r}: blob content altered")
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
    if "--export-head" in sys.argv:
        Path(sys.argv[sys.argv.index("--export-head") + 1]).write_text(f"{res['last_seq']}:{res['head']}\n")
    print(json.dumps({**res, "errors": res["errors"][:20], "error_count": len(res["errors"])}, indent=1))
    sys.exit(1 if res["errors"] else 0)
