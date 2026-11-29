"""F: independent verifier, external head, tamper detection, PHP/Python canonicalization agreement."""
import hashlib, json, os, uuid, shutil, sqlite3, subprocess, sys, tempfile, urllib.parse
from pathlib import Path
from lib import *
sys.path.insert(0, str(Path(__file__).parent.parent / "verifier"))
import verify as V

A = "main"


VEC_NAME = 'vec-"q"-back\\slash.txt'
# run with: php -r PHP_DIRECT <archive> init|write  (direct ArchiveStorage calls, no DAV layer)
PHP_DIRECT = (
    'require "/var/www/html/lib/base.php";'
    '$s = new OCA\\EvidenceArchive\\Storage\\ArchiveStorage(["archive" => $argv[1], "partfile" => false]);'
    '$s->file_exists("");'
    'if ($argv[2] === "write") { $s->file_put_contents(base64_decode("' + __import__("base64").b64encode(VEC_NAME.encode()).decode() + '"), "vector"); }'
)


def export(dst):
    return export_archive(A, dst)


def main():
    # names that stress canonical JSON: non-ASCII, emoji, a quote (escaped in JSON), U+2028.
    # Every one must be accepted by Nextcloud and reach the log, or F1 is not testing it.
    names = ["Beschluss-Ü-ß.txt", "emoji-\U0001F4C4.txt", "quote-\"-only.txt", "ls\u2028sep.txt"]
    st = {n: put("alice", "Archive/" + urllib.parse.quote(n), n.encode()).status_code for n in names}
    td = Path(tempfile.mkdtemp())
    a = export(td / A)
    res = V.verify(a, A)
    db = sqlite3.connect(a / "state.db")
    logged = {n: db.execute("SELECT count(*) FROM log WHERE path=? AND action IN ('create','write')", (n,)).fetchone()[0] > 0 for n in names}
    db.close()
    ok = not res["errors"] and all(c in (201, 204) for c in st.values()) and all(logged.values())
    record("F1", "Independent Python verifier agrees with PHP producer on every record (incl. unicode names)",
           "PASS" if ok else "FAIL", {"upload_status": st, "logged": logged, "records": res["records"], "errors": res["errors"][:5]})
    # F1c: a backslash is rejected by Nextcloud's filename validation over DAV (400), so its JSON escaping
    # is covered by a direct producer vector on a separate archive instead
    va = f"vec-{uuid.uuid4().hex[:6]}"
    sh(f"php -r '{PHP_DIRECT}' {va} init", user="www-data")
    e0 = export_archive(va, td / (va + "-0"))
    r0 = V.verify(e0, va)
    genesis = f"{r0['last_seq']}:{r0['head']}"
    r0b = V.verify(e0, va, (0, r0["head"]))
    sh(f"php -r '{PHP_DIRECT}' {va} write", user="www-data")
    e1 = export_archive(va, td / (va + "-1"))
    r1 = V.verify(e1, va, (0, r0["head"]))
    db = sqlite3.connect(e1 / "state.db")
    vec_logged = [r[0] for r in db.execute("SELECT path FROM log ORDER BY seq")]
    db.close()
    record("F1c", "Direct producer vector: quote and backslash in a name (rejected over DAV) verify byte for byte",
           "PASS" if not r1["errors"] and VEC_NAME in vec_logged else "FAIL",
           {"logged_paths": vec_logged, "errors": r1["errors"][:5]})
    # F6: a checkpoint exported from an empty archive (seq 0, zero hash) is accepted then and after later writes
    # F7: a blob that disappears between enumeration and reading (dangling link) is tolerated when
    # unreferenced, and reported as missing when the snapshot references it
    g = td / "t7"; shutil.copytree(a, g)
    os.symlink(g / "blobs" / "does-not-exist", g / "blobs" / "rolled-back")
    r7a = V.verify(g, A)
    db = sqlite3.connect(g / "state.db"); rb, = db.execute("SELECT blob FROM nodes WHERE type='file' AND partial=0 AND size>0 LIMIT 1").fetchone(); db.close()
    os.chmod(g / "blobs" / rb, 0o644); (g / "blobs" / rb).unlink(); os.symlink(g / "blobs" / "does-not-exist", g / "blobs" / rb)
    r7b = V.verify(g, A)
    new7b = [e for e in r7b["errors"] if e not in set(res["errors"])]
    record("F7", "Verifier tolerates an unreferenced blob vanishing mid-run and still reports a referenced one",
           "PASS" if set(r7a["errors"]) == set(res["errors"]) and any("blob missing" in e for e in new7b) else "FAIL",
           {"unreferenced_errors": [e for e in r7a["errors"] if e not in set(res["errors"])][:3], "referenced_errors": new7b[:3]})
    record("F6", "Checkpoint exported from an empty archive (seq 0) verifies before and after later records",
           "PASS" if genesis == "0:" + "0" * 64 and not r0b["errors"] and not r1["errors"] and r1["records"] >= 1 else "FAIL",
           {"genesis": genesis, "errors_at_0": r0b["errors"][:3], "errors_after_write": r1["errors"][:3], "records_after": r1["records"]})
    cp = f"{res['last_seq']}:{res['head']}"
    (td / "external-head.txt").write_text(cp)
    # F3 altered blob
    b = td / "t1"; shutil.copytree(a, b)
    db = sqlite3.connect(b / "state.db"); blob, = db.execute("SELECT blob FROM nodes WHERE type='file' AND size>0 LIMIT 1").fetchone(); db.close()
    os.chmod(b / "blobs" / blob, 0o644); (b / "blobs" / blob).write_bytes(b"tampered")
    r3 = V.verify(b, A)
    base = set(res["errors"])
    new3 = [e for e in r3["errors"] if e not in base]
    record("F3", "Altered blob detected", "PASS" if any("altered" in e or "not found" in e for e in new3) else "FAIL", {"new_errors": new3[:3]})
    # F3b pointer table swapped to an unlogged blob, and a node deleted, without touching the log
    d = td / "t3"; shutil.copytree(a, d)
    (d / "blobs" / "unlogged").write_bytes(b"swapped content")
    db = sqlite3.connect(d / "state.db")
    p1, p2 = [r[0] for r in db.execute("SELECT path FROM nodes WHERE type='file' AND partial=0 ORDER BY path LIMIT 2")]
    db.execute("UPDATE nodes SET blob='unlogged', digest=? WHERE path=?", (hashlib.sha256(b"swapped content").hexdigest(), p1))
    db.execute("DELETE FROM nodes WHERE path=?", (p2,)); db.commit(); db.close()
    r3b = V.verify(d, A)
    new3b = [e for e in r3b["errors"] if e not in base]
    swapped = any(p1 in e and "does not match log replay" in e for e in new3b)
    dropped = any(p2 in e and "does not match log replay" in e for e in new3b)
    record("F3b", "Current pointer swapped to unlogged content / node deleted without a log record", "PASS" if swapped and dropped else "FAIL",
           {"swapped_detected": swapped, "deleted_detected": dropped, "new_errors": new3b[:4]})
    # F3c pointer size forged (digest and blob untouched): Nextcloud would report a wrong length
    e = td / "t4"; shutil.copytree(a, e)
    db = sqlite3.connect(e / "state.db")
    p3, = db.execute("SELECT path FROM nodes WHERE type='file' AND partial=0 AND size>0 ORDER BY path LIMIT 1").fetchone()
    db.execute("UPDATE nodes SET size=size+1 WHERE path=?", (p3,)); db.commit(); db.close()
    new3c = [x for x in V.verify(e, A)["errors"] if x not in base]
    record("F3c", "Current pointer size forged without touching digest, blob or log", "PASS" if any(p3 in x for x in new3c) else "FAIL", {"new_errors": new3c[:3]})
    # F4 privileged rewrite of history: change an old record and recompute the whole chain
    c = td / "t2"; shutil.copytree(a, c)
    db = sqlite3.connect(c / "state.db")
    rows = db.execute("SELECT seq,action,doc,path,content,size FROM log ORDER BY seq").fetchall()
    # forge a superseded record (a later write/retract of the same path decides the current state), so the
    # internally consistent rewrite leaves no trace in the pointer replay either
    later = {}
    for seq, action, doc, path, content, size in rows:
        later.setdefault(path, []).append((seq, action))
    target = next(seq for seq, action, doc, path, content, size in rows
                  if size is not None and any(s2 > seq and a2 in ("write", "retract") for s2, a2 in later[path]))
    prev = "0" * 64
    for seq, action, doc, path, content, size in rows:
        if seq == target:
            size = size + 1  # forge a recorded size of an old version; pointer table untouched
        rec = {"v": 1, "archive": A, "seq": seq, "action": action, "doc": doc, "path": path, "content": content, "size": size, "prev": prev}
        head = hashlib.sha256(V.canon(rec)).hexdigest()
        db.execute("UPDATE log SET size=?, prev=?, head=? WHERE seq=?", (size, prev, head, seq))
        prev = head
    db.commit(); db.close()
    r4a = V.verify(c, A)
    r4b = V.verify(c, A, expect=(res["last_seq"], res["head"]))
    record("F4", "Root/DB-admin rewrites history and recomputes the chain",
           "PASS" if (set(r4a["errors"]) <= set(res["errors"]) and len(r4b["errors"]) > len(r4a["errors"])) else "FAIL",
           {"internal_check_errors": r4a["errors"][:2], "against_external_head": r4b["errors"][:2],
            "forged_seq": target, "meaning": "internal chain alone cannot detect a full rewrite; the externally retained head does"})
    # F1b: does PHP json_encode match Python on U+2028? (direct vector)
    php = sh("php -r 'echo json_encode([\"p\"=>\"a\\u{2028}b/c\\u{00dc}\"], JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE);'", user="www-data")
    py = json.dumps({"p": "a b/cÜ"}, separators=(",", ":"), ensure_ascii=False)
    record("F1b", "Canonicalization test vector: U+2028 in a string", "INFO" if php == py else "CONFIRMED-RISK",
           {"php": php, "python": py, "equal": php == py})


main()
json.dump(RESULTS, open("results/verify.json", "w"), indent=1)
