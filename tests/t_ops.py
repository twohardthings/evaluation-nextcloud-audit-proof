"""B (chunked uploads), C (file operations), naive-wrapper bypass tests."""
import json, os, re, sys, time, uuid
from lib import *

run = uuid.uuid4().hex[:6]


def dest(user, path):
    return f"{NC}/remote.php/dav/files/{user}/{path}"


def chunked(user, path, data, csize, finish=True, total=None, dup=None, order=None):
    up = f"probe-{uuid.uuid4().hex[:10]}"
    h = {"Destination": dest(user, path)}
    r0 = dav(user, "MKCOL", up, root="uploads", headers=h).status_code
    chunks = [data[i:i + csize] for i in range(0, len(data), csize)]
    idx = list(range(len(chunks))) if order is None else order
    st = []
    for i in idx:
        st.append(dav(user, "PUT", f"{up}/{i + 1:05d}", data=chunks[i], root="uploads",
                      headers={**h, "OC-Total-Length": str(total or len(data))}).status_code)
    if dup is not None:
        st.append(dav(user, "PUT", f"{up}/{dup + 1:05d}", data=chunks[dup], root="uploads",
                      headers={**h, "OC-Total-Length": str(total or len(data))}).status_code)
    mv = None
    if finish:
        mv = dav(user, "MOVE", f"{up}/.file", root="uploads",
                 headers={**h, "OC-Total-Length": str(total or len(data))})
    return up, r0, st, mv


def t_chunked(mount, archive):
    MB = 1024 * 1024
    data = os.urandom(12 * MB)
    for name, kw, expect_versions in [
        ("complete", {}, 1),
        ("no-final-move", {"finish": False}, 0),
        ("repeated-chunk", {"dup": 1}, 1),
        ("reordered", {"order": [2, 0, 1]}, 1),
        ("wrong-total-length", {"total": 13 * MB}, 0),
    ]:
        p = f"{mount}/chunk-{name}-{run}.bin"
        seq = maxid(archive, "log", "seq"); tid = maxid(archive)
        up, r0, st, mv = chunked("alice", p, data, 5 * MB, **kw)
        time.sleep(0.5)
        log = logsince(archive, seq)
        tr = [(t["method"], t["path"][:60]) for t in tracesince(archive, tid)]
        g = get("bob", p)
        okbytes = g.status_code == 200 and sha(g.content) == sha(data)
        staged = r0 == 201 and all(200 <= c < 300 for c in st)
        good = staged and len(log) == expect_versions and (okbytes if expect_versions else g.status_code == 404)
        if name == "wrong-total-length":
            good = good and mv is not None and mv.status_code == 400 and "do not sum up" in mv.text
        if expect_versions:
            good = good and log[0]["content"] == sha(data)
        record(f"B6/B7[{mount}] {name}", f"Chunked upload ({name}): expect {expect_versions} version(s)",
               "PASS" if good else "FAIL",
               {"mkcol": r0, "chunks": st, "move": mv.status_code if mv is not None else None,
                "move_err": (mv.text[:200] if mv is not None and mv.status_code >= 400 else None),
                "log": [(l["seq"], l["action"], l["path"], l["size"]) for l in log], "bob_get": g.status_code,
                "trace": tr})
        if name == "no-final-move":
            dav("alice", "DELETE", up, root="uploads")
    # chunked overwrite preserves previous
    p = f"{mount}/chunk-complete-{run}.bin"
    data2 = os.urandom(11 * MB)
    seq = maxid(archive, "log", "seq")
    chunked("alice", p, data2, 5 * MB)
    hist = q(archive, f"SELECT action,content FROM log WHERE path='chunk-complete-{run}.bin' ORDER BY seq")
    ok = [h["content"] for h in hist] == [sha(data), sha(data2)]
    record(f"B6[{mount}] overwrite", "Chunked overwrite keeps prior version", "PASS" if ok else "FAIL", hist)


def t_rename_copy(mount, archive):
    put("alice", f"{mount}/doc-{run}.txt", b"v1")
    doc = q(archive, f"SELECT doc FROM nodes WHERE path='doc-{run}.txt'")[0]["doc"]
    seq = maxid(archive, "log", "seq")
    r = dav("alice", "MOVE", f"{mount}/doc-{run}.txt", headers={"Destination": dest("alice", f"{mount}/doc-renamed-{run}.txt")})
    log = logsince(archive, seq)
    ok = r.status_code == 201 and len(log) == 1 and log[0]["action"] == "rename" and log[0]["doc"] == doc
    record(f"C1[{mount}]", "Rename keeps document id", "PASS" if ok else "FAIL", {"status": r.status_code, "log": log})
    # directory ops
    dav("alice", "MKCOL", f"{mount}/dir-{run}")
    put("alice", f"{mount}/dir-{run}/a.txt", b"a"); put("alice", f"{mount}/dir-{run}/b.txt", b"b")
    seq = maxid(archive, "log", "seq")
    r = dav("alice", "MOVE", f"{mount}/dir-{run}", headers={"Destination": dest("alice", f"{mount}/dir2-{run}")})
    log = logsince(archive, seq)
    ok = r.status_code == 201 and sorted(l["path"] for l in log) == [f"dir2-{run}/a.txt", f"dir2-{run}/b.txt"]
    record(f"C4[{mount}]", "Directory rename re-paths each document history", "PASS" if ok else "FAIL", {"status": r.status_code, "log": log})
    # directory names with SQL wildcard characters must not touch sibling directories
    dav("alice", "MKCOL", f"{mount}/case_1-{run}"); dav("alice", "MKCOL", f"{mount}/caseX1-{run}")
    put("alice", f"{mount}/case_1-{run}/a.txt", b"a"); put("alice", f"{mount}/caseX1-{run}/b.txt", b"b")
    seq = maxid(archive, "log", "seq")
    r = dav("alice", "DELETE", f"{mount}/case_1-{run}")
    log = logsince(archive, seq)
    sib = get("bob", f"{mount}/caseX1-{run}/b.txt").status_code
    ok = r.status_code == 204 and [l["path"] for l in log] == [f"case_1-{run}/a.txt"] and sib == 200
    record(f"C4b[{mount}]", "Deleting dir 'case_1' leaves sibling 'caseX1' untouched", "PASS" if ok else "FAIL",
           {"status": r.status_code, "log": [(l["action"], l["path"]) for l in log], "sibling_get": sib})
    # copy within archive
    seq = maxid(archive, "log", "seq")
    r = dav("alice", "COPY", f"{mount}/doc-renamed-{run}.txt", headers={"Destination": dest("alice", f"{mount}/doc-copy-{run}.txt")})
    log = logsince(archive, seq)
    record(f"C2a[{mount}]", "Copy inside archive is recorded", "PASS" if len(log) == 1 and log[0]["action"] == "copy" else "FAIL",
           {"status": r.status_code, "log": log})


def t_cross(mount, archive):
    # copy-in & move-in from home
    put("alice", f"home-in-{run}.txt", b"from home")
    put("alice", f"home-cp-{run}.txt", b"copied from home")
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    r1 = dav("alice", "MOVE", f"home-in-{run}.txt", headers={"Destination": dest("alice", f"{mount}/moved-in-{run}.txt")})
    r2 = dav("alice", "COPY", f"home-cp-{run}.txt", headers={"Destination": dest("alice", f"{mount}/copied-in-{run}.txt")})
    log = logsince(archive, seq); tr = [(t["method"], t["path"]) for t in tracesince(archive, tid)]
    ok = r1.status_code == 201 and r2.status_code == 201 and len(log) == 2 and {l["content"] for l in log} == {sha(b"from home"), sha(b"copied from home")}
    record(f"C2[{mount}]", "Move-in / copy-in from home storage pass through the archive commit", "PASS" if ok else "FAIL",
           {"move": r1.status_code, "copy": r2.status_code, "log": log, "trace": tr})
    # move-out
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    r = dav("alice", "MOVE", f"{mount}/moved-in-{run}.txt", headers={"Destination": dest("alice", f"moved-out-{mount}-{run}.txt")})
    log = logsince(archive, seq); tr = [(t["method"], t["path"]) for t in tracesince(archive, tid)]
    blob_ok = q(archive, f"SELECT COUNT(*) n FROM log WHERE path='moved-in-{run}.txt' AND content IS NOT NULL")[0]["n"] >= 1
    ok = r.status_code == 201 and len(log) == 1 and log[0]["action"] == "retract" and blob_ok
    record(f"C3[{mount}]", "Move-out = copy-out + recorded retraction (archive unlink is reached)", "PASS" if ok else "FAIL",
           {"status": r.status_code, "log": log, "trace": tr})


def t_naive():
    put("alice", f"naive-src-{run}.txt", b"payload for naive")
    n0 = naive_trace_len()
    r = dav("alice", "MOVE", f"naive-src-{run}.txt", headers={"Destination": dest("alice", f"NaiveWrapped/in-{run}.txt")})
    tin = [(t["m"]) for t in naive_trace_since(n0)]
    n1 = naive_trace_len()
    r2 = dav("alice", "MOVE", f"NaiveWrapped/in-{run}.txt", headers={"Destination": dest("alice", f"naive-out-{run}.txt")})
    tout = [(t["m"]) for t in naive_trace_since(n1)]
    n2 = naive_trace_len()
    put("alice", f"NaiveWrapped/del-{run}.txt", b"to be deleted")
    n3 = naive_trace_len()
    r3 = dav("alice", "DELETE", f"NaiveWrapped/del-{run}.txt")
    tdel = [(t["m"]) for t in naive_trace_since(n3)]
    sees = lambda t: any(m in ("writeStream", "fopen", "file_put_contents", "unlink", "rename", "copy") for m in t)
    ops_ok = r.status_code == 201 and r2.status_code == 201 and r3.status_code == 204
    bypass_in = not sees(tin); bypass_out = not sees(tout); bypass_del = not sees(tdel)
    verdict = "INCONCLUSIVE" if not ops_ok else ("CONFIRMED-RISK" if (bypass_out or bypass_del or bypass_in) else "NOT-REPRODUCED")
    record("C3-naive", "Observing wrapper over Local: are moves/deletes seen as writes/unlinks?", verdict,
           {"move_in": [r.status_code, tin], "move_out": [r2.status_code, tout], "delete_to_trash": [r3.status_code, tdel]})


def t_trash_versions(mount, archive):
    p = f"{mount}/tv-{run}.txt"
    put("alice", p, b"version one"); time.sleep(1.1)
    put("alice", p, b"version two!")
    fid = prop(propfind("alice", p), "fileid")
    v = dav("alice", "PROPFIND", f"versions/{fid}", root="versions", headers={"Depth": "1"})
    hrefs = [h for h in __import__("re").findall(r"<d:href>([^<]*)</d:href>", v.text) if not h.endswith(f"/{fid}/")]
    home_versions = pg(f"SELECT path FROM oc_filecache WHERE path LIKE 'files_versions/%tv-{run}%'")
    vb = dav("bob", "PROPFIND", f"versions/{fid}", root="versions", headers={"Depth": "1"})
    bob_hrefs = [h for h in re.findall(r"<d:href>([^<]*)</d:href>", vb.text) if not h.endswith(f"/{fid}/")]
    record(f"C5a[{mount}]", "Native versions for archive files", "INFO",
           {"versions_status": v.status_code, "alice_versions": hrefs, "bob_versions": bob_hrefs,
            "copies_in_home_files_versions": home_versions})
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    if hrefs:
        rr = S.request("MOVE", NC + sorted(hrefs)[0], headers={"Destination": f"{NC}/remote.php/dav/versions/alice/restore/target"}, auth=auth("alice"))
        log = logsince(archive, seq)
        record(f"C5b[{mount}]", "Restoring a native version goes through archive commit", "PASS" if log and log[-1]["content"] == sha(b"version one") else "FAIL",
               {"status": rr.status_code, "log": log})
    # delete -> trashbin
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    d = dav("alice", "DELETE", p)
    log = logsince(archive, seq); tr = [(t["method"], t["path"]) for t in tracesince(archive, tid)]
    tb = dav("alice", "PROPFIND", "trash", root="trashbin", headers={"Depth": "1"})
    names = [h for h in __import__("re").findall(r"<d:href>([^<]*)</d:href>", tb.text) if f"tv-{run}" in h]
    record(f"C5c[{mount}]", "Delete in archive: retraction recorded? trashbin copy?", "PASS" if log and log[-1]["action"] == "retract" else "FAIL",
           {"status": d.status_code, "log": log, "trace": tr, "trash_entries": names})
    if names:
        seq = maxid(archive, "log", "seq")
        rr = S.request("MOVE", NC + names[0], headers={"Destination": f"{NC}/remote.php/dav/trashbin/alice/restore/x"}, auth=auth("alice"))
        log = logsince(archive, seq)
        record(f"C5d[{mount}]", "Trash restore re-enters via commit", "PASS" if log and log[-1]["action"] in ("create", "write") else "FAIL",
               {"status": rr.status_code, "log": log})


if __name__ == "__main__":
    which = sys.argv[1:] or ["chunk", "ops", "cross", "naive", "tv"]
    for m, a in (("Archive", "main"), ("ArchiveA", "partA")):
        if "chunk" in which: t_chunked(m, a)
        if "ops" in which: t_rename_copy(m, a)
        if "cross" in which: t_cross(m, a)
        if "tv" in which: t_trash_versions(m, a)
    if "naive" in which: t_naive()
    json.dump(RESULTS, open(f"results/ops-{'-'.join(which)}.json", "w"), indent=1)
