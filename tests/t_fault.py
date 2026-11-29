"""D (recovery/consistency) and E (cache/compat) tests against the Candidate-B mount /Archive."""
import json, sys, time, uuid, concurrent.futures as cf
from lib import *

run = uuid.uuid4().hex[:6]
M, A = "Archive", "main"


def state(path):
    node = q(A, f"SELECT digest,size,etag,blob FROM nodes WHERE path='{path}'")
    cache = pg(f"SELECT size,etag FROM oc_filecache WHERE storage=(SELECT numeric_id FROM oc_storages WHERE id='evidencearchive::{A}') AND path='{path}'")
    pf = propfind("bob", f"{M}/{path}")
    g = get("bob", f"{M}/{path}")
    return {
        "archive_digest": node[0]["digest"][:12] if node else None,
        "archive_size": node[0]["size"] if node else None,
        "nc_cache_size": int(cache[0][0]) if cache else None,
        "dav_size": prop(pf, "getcontentlength"),
        "dav_etag": prop(pf, "getetag"),
        "get_status": g.status_code,
        "get_digest": sha(g.content)[:12] if g.status_code == 200 else None,
        "get_len": len(g.content) if g.status_code == 200 else None,
        "get_content_length_hdr": g.headers.get("Content-Length"),
    }


def orphans():
    refs = {r["blob"] for r in q(A, "SELECT blob FROM nodes WHERE blob IS NOT NULL")}
    files = set(sh(f"ls /var/www/archive/{A}/blobs").split())
    staging = sh(f"ls /var/www/archive/{A}/staging").split()
    # blobs referenced only by history (retracted/overwritten) are kept on purpose
    return {"unreferenced_by_current": len(files - refs), "staging_files": len(staging)}


def t_crash():
    for point in ["staged", "blob", "before_commit", "after_commit"]:
        p = f"crash-{point}-{run}.txt"
        v1, v2 = b"version-1 " * 50, b"VERSION-2 " * 60
        put("alice", f"{M}/{p}", v1)
        seq = maxid(A, "log", "seq"); o0 = orphans()
        set_failpoint(f"{A}:{point}")
        try:
            r = put("alice", f"{M}/{p}", v2); http = r.status_code
        except Exception as e:
            http = f"connection error: {type(e).__name__}"
        time.sleep(0.5)
        log = logsince(A, seq)
        st_locked = state(p); locks = stale_locks()
        clear_locks()  # simulate waiting out filelocking.ttl
        st = state(p); o1 = orphans()
        expected_new = point == "after_commit"
        authoritative_ok = (st["archive_digest"] == sha(v2 if expected_new else v1)[:12]) and len(log) == (1 if expected_new else 0)
        consistent = st["get_digest"] == st["archive_digest"] and str(st["archive_size"]) == st["dav_size"]
        # reconcile with the standard scanner
        scan = occ(f"files:scan --path=alice/files/{M}")
        st2 = state(p)
        consistent2 = st2["get_digest"] == st2["archive_digest"] and str(st2["archive_size"]) == st2["dav_size"]
        verdict = "PASS" if authoritative_ok and consistent else ("PARTIAL" if authoritative_ok else "FAIL")
        record(f"D[{point}]", f"Worker SIGKILL at '{point}' during overwrite",
               verdict, {"http": http, "new_log_records": len(log), "get_while_locked": st_locked["get_status"], "stale_locks_value_ttl": locks, "after_crash": st, "orphans_before": o0, "orphans_after": o1,
                         "cache_consistent_after_crash": consistent, "after_files_scan": st2, "consistent_after_scan": consistent2})


def t_io_failures():
    # blob store not writable -> commit must fail, no false success
    p = f"iofail-{run}.txt"
    put("alice", f"{M}/{p}", b"orig")
    seq = maxid(A, "log", "seq")
    sh(f"chmod 500 /var/www/archive/{A}/blobs", user="www-data")
    try:
        r = put("alice", f"{M}/{p}", b"new content")
    finally:
        sh(f"chmod 770 /var/www/archive/{A}/blobs", user="www-data")
    log = logsince(A, seq); st = state(p)
    ok = r.status_code >= 400 and not log and st["get_digest"] == sha(b"orig")[:12]
    record("D6", "Blob store write failure (stand-in for disk full) gives no false success", "PASS" if ok else "FAIL",
           {"http": r.status_code, "log": log, "state": st})
    # failed cross-storage COPY over an existing archive file must not retract it
    src_put = put("alice", f"home-src-{run}.txt", b"from home, never committed").status_code
    src_ok = src_put in (201, 204) and get("alice", f"home-src-{run}.txt").content == b"from home, never committed"
    seq = maxid(A, "log", "seq")
    sh(f"chmod 500 /var/www/archive/{A}/blobs", user="www-data")
    try:
        r = dav("alice", "COPY", f"home-src-{run}.txt",
                headers={"Destination": f"{NC}/remote.php/dav/files/alice/{M}/{p}", "Overwrite": "T"})
    finally:
        sh(f"chmod 770 /var/www/archive/{A}/blobs", user="www-data")
    log = logsince(A, seq); st = state(p)
    ok = r.status_code >= 400 and not log and st["get_digest"] == sha(b"orig")[:12]
    record("D6b", "WebDAV COPY (Overwrite: T) from home that fails at commit must keep the existing archive file",
           ("PASS" if ok else "FAIL") if src_ok else "INCONCLUSIVE",
           {"source_setup": [src_put, src_ok], "http": r.status_code, "log": [(l["action"], l["path"]) for l in log], "state": st})
    # chunked upload whose final assembly (MOVE, no announced size) fails at commit
    from t_ops import chunked
    p = f"iofail-chunk-{run}.txt"
    put("alice", f"{M}/{p}", b"orig")
    seq = maxid(A, "log", "seq")
    data = b"C" * 30000
    up, r0, st_chunks, _ = chunked("alice", f"{M}/{p}", data, 10000, finish=False)
    staged = r0 == 201 and all(200 <= c < 300 for c in st_chunks)
    sh(f"chmod 500 /var/www/archive/{A}/blobs", user="www-data")
    try:
        mv = dav("alice", "MOVE", f"{up}/.file", root="uploads",
                 headers={"Destination": f"{NC}/remote.php/dav/files/alice/{M}/{p}", "OC-Total-Length": str(len(data))})
    finally:
        sh(f"chmod 770 /var/www/archive/{A}/blobs", user="www-data")
    log = logsince(A, seq); st = state(p)
    ok = mv.status_code >= 400 and not log and st["get_digest"] == sha(b"orig")[:12]
    record("D6c", "Chunked upload whose assembly fails at commit must not report success", ("PASS" if ok else "FAIL") if staged else "INCONCLUSIVE",
           {"chunk_setup": [r0, st_chunks], "move_http": mv.status_code, "log": log, "state": st})
    # evidence DB read-only -> commit must fail (own file, independent of D6b)
    p = f"iofail-db-{run}.txt"
    put("alice", f"{M}/{p}", b"orig")
    seq = maxid(A, "log", "seq")
    sh(f"chmod 440 /var/www/archive/{A}/state.db /var/www/archive/{A}/state.db-wal 2>/dev/null; true", user="www-data")
    try:
        r = put("alice", f"{M}/{p}", b"newer content")
    finally:
        sh(f"chmod 660 /var/www/archive/{A}/state.db /var/www/archive/{A}/state.db-wal /var/www/archive/{A}/state.db-shm 2>/dev/null; true", user="www-data")
    log = logsince(A, seq); st = state(p)
    ok = r.status_code >= 400 and not log and st["get_digest"] == sha(b"orig")[:12]
    record("D7", "Evidence DB write failure gives no false success", "PASS" if ok else "FAIL",
           {"http": r.status_code, "log": log, "state": st})


def t_concurrency():
    p = f"race-{run}.txt"
    put("alice", f"{M}/{p}", b"base")
    seq = maxid(A, "log", "seq")
    bodies = [f"writer {i:02d} ".encode() * (20 + i) for i in range(20)]

    def go(i):
        u = "alice" if i % 2 == 0 else "bob"
        try:
            return put(u, f"{M}/{p}", bodies[i]).status_code
        except Exception as e:
            return str(e)[:60]
    with cf.ThreadPoolExecutor(20) as ex:
        codes = list(ex.map(go, range(20)))
    log = logsince(A, seq)
    ok_codes = [c for c in codes if c in (201, 204)]
    st = state(p)
    seqs = [l["seq"] for l in log]
    final_ok = st["archive_digest"] == (log[-1]["content"][:12] if log else None) == st["get_digest"]
    vr = verify_export(A)  # chain, heads, blobs and pointer replay after the race
    ok = len(log) == len(ok_codes) and seqs == list(range(seq + 1, seq + 1 + len(log))) and final_ok and str(st["archive_size"]) == st["dav_size"] and not vr["errors"]
    record("D8a", "20 concurrent overwrites of one file (Alice+Bob)", "PASS" if ok else "FAIL",
           {"http_codes": sorted(map(str, codes)), "log_records": len(log), "success_responses": len(ok_codes), "final": st,
            "verifier": {"records": vr["records"], "errors": vr["errors"][:5]}})
    # different files
    seq = maxid(A, "log", "seq")
    with cf.ThreadPoolExecutor(20) as ex:
        codes = list(ex.map(lambda i: put("alice" if i % 2 else "bob", f"{M}/par-{run}-{i}.txt", bodies[i]).status_code, range(20)))
    log = logsince(A, seq)
    ok = len(log) == 20 and all(c == 201 for c in codes)
    record("D8b", "20 concurrent creates of different files", "PASS" if ok else "FAIL", {"codes": codes, "log_records": len(log)})


def t_repeat():
    p = f"repeat-{run}.txt"
    seq = maxid(A, "log", "seq")
    bad = 0
    for i in range(100):
        body = f"iteration {i}".encode()
        put("alice" if i % 2 else "bob", f"{M}/{p}", body)
        if get("alice", f"{M}/{p}").content != body:
            bad += 1
    log = logsince(A, seq)
    record("G-100", "100 sequential overwrites (Alice/Bob alternating), read-after-write each time", "PASS" if len(log) == 100 and bad == 0 else "FAIL",
           {"log_records": len(log), "read_mismatches": bad})


def t_retry():
    p = f"retry-{run}.txt"
    seq = maxid(A, "log", "seq")
    put("alice", f"{M}/{p}", b"same"); put("alice", f"{M}/{p}", b"same")
    log = logsince(A, seq)
    record("D9", "HTTP retry of an identical PUT", "INFO",
           {"log_records": len(log), "note": "no client operation id reaches the storage; a retry is a second write unless dedup is designed"})


if __name__ == "__main__":
    which = sys.argv[1:] or ["crash", "io", "conc", "repeat", "retry"]
    if "crash" in which: t_crash()
    if "io" in which: t_io_failures()
    if "conc" in which: t_concurrency()
    if "repeat" in which: t_repeat()
    if "retry" in which: t_retry()
    json.dump(RESULTS, open(f"results/fault-{'-'.join(which)}.json", "w"), indent=1)
