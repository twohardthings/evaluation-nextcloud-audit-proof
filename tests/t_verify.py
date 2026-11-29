"""F: independent verifier, external head, tamper detection, PHP/Python canonicalization agreement."""
import hashlib, json, os, shutil, sqlite3, subprocess, sys, tempfile, urllib.parse
from pathlib import Path
from lib import *
sys.path.insert(0, str(Path(__file__).parent.parent / "verifier"))
import verify as V

A = "main"


def export(dst):
    q(A, "PRAGMA wal_checkpoint(TRUNCATE)")
    subprocess.run(COMPOSE + ["cp", f"app:/var/www/archive/{A}", str(dst)], check=True, capture_output=True)
    for f in ("state.db-wal", "state.db-shm"):
        (dst / f).unlink(missing_ok=True)
    return dst


def main():
    # names that stress canonical JSON: non-ASCII, emoji, slash-like, U+2028
    names = ["Beschluss-Ü-ß.txt", "emoji-\U0001F4C4.txt", "quote-\"-back\\slash.txt", "ls sep.txt"]
    st = {n: put("alice", "Archive/" + urllib.parse.quote(n), n.encode()).status_code for n in names}
    td = Path(tempfile.mkdtemp())
    a = export(td / A)
    res = V.verify(a, A)
    record("F1", "Independent Python verifier agrees with PHP producer on every record (incl. unicode names)",
           "PASS" if not res["errors"] else "FAIL", {"upload_status": st, "records": res["records"], "errors": res["errors"][:5]})
    cp = f"{res['last_seq']}:{res['head']}"
    (td / "external-head.txt").write_text(cp)
    # F3 altered blob
    b = td / "t1"; shutil.copytree(a, b)
    db = sqlite3.connect(b / "state.db"); blob, = db.execute("SELECT blob FROM nodes WHERE type='file' AND size>0 LIMIT 1").fetchone(); db.close()
    os.chmod(b / "blobs" / blob, 0o644); (b / "blobs" / blob).write_bytes(b"tampered")
    r3 = V.verify(b, A)
    record("F3", "Altered blob detected", "PASS" if r3["errors"] else "FAIL", {"errors": r3["errors"][:3]})
    # F4 privileged rewrite of history: change an old record and recompute the whole chain
    c = td / "t2"; shutil.copytree(a, c)
    db = sqlite3.connect(c / "state.db")
    rows = db.execute("SELECT seq,action,doc,path,content,size FROM log ORDER BY seq").fetchall()
    prev = "0" * 64
    for seq, action, doc, path, content, size in rows:
        if seq == 3:
            path = "forged-" + path
        rec = {"v": 1, "archive": A, "seq": seq, "action": action, "doc": doc, "path": path, "content": content, "size": size, "prev": prev}
        head = hashlib.sha256(V.canon(rec)).hexdigest()
        db.execute("UPDATE log SET path=?, prev=?, head=? WHERE seq=?", (path, prev, head, seq))
        prev = head
    db.commit(); db.close()
    r4a = V.verify(c, A)
    r4b = V.verify(c, A, expect=(res["last_seq"], res["head"]))
    record("F4", "Root/DB-admin rewrites history and recomputes the chain",
           "PASS" if (not r4a["errors"] and r4b["errors"]) else "FAIL",
           {"internal_check_errors": r4a["errors"][:2], "against_external_head": r4b["errors"][:2],
            "meaning": "internal chain alone cannot detect a full rewrite; the externally retained head does"})
    # F1b: does PHP json_encode match Python on U+2028? (direct vector)
    php = sh("php -r 'echo json_encode([\"p\"=>\"a\\u{2028}b/c\\u{00dc}\"], JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE);'", user="www-data")
    py = json.dumps({"p": "a b/cÜ"}, separators=(",", ":"), ensure_ascii=False)
    record("F1b", "Canonicalization test vector: U+2028 in a string", "INFO" if php == py else "CONFIRMED-RISK",
           {"php": php, "python": py, "equal": php == py})


main()
json.dump(RESULTS, open("results/verify.json", "w"), indent=1)
