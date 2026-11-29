"""A (mount/access) and B (file capture) tests."""
import json, sys, time, uuid
from lib import *

run = uuid.uuid4().hex[:6]


def t_mount_access():
    put("alice", f"Archive/shared-{run}.txt", b"hello")
    ra, rb = propfind("alice", f"Archive/shared-{run}.txt"), propfind("bob", f"Archive/shared-{run}.txt")
    fa, fb = prop(ra, "fileid"), prop(rb, "fileid")
    c1 = propfind("clara", "Archive/").status_code
    c2 = propfind("clara", "Archive/", owner="alice").status_code
    c3 = S.get(f"{NC}/remote.php/dav/files/alice/Archive/shared-{run}.txt", auth=auth("clara")).status_code
    # file-id based routes as clara
    search = f'''<?xml version="1.0"?><d:searchrequest xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"><d:basicsearch>
<d:select><d:prop><oc:fileid/></d:prop></d:select><d:from><d:scope><d:href>/files/clara</d:href><d:depth>infinity</d:depth></d:scope></d:from>
<d:where><d:eq><d:prop><oc:fileid/></d:prop><d:literal>{fa}</d:literal></d:eq></d:where></d:basicsearch></d:searchrequest>'''
    c4 = S.request("SEARCH", f"{NC}/remote.php/dav/", data=search, headers={"Content-Type": "text/xml"}, auth=auth("clara"))
    c5 = S.get(f"{NC}/index.php/core/preview?fileId={fa}&x=32&y=32", auth=auth("clara")).status_code
    c6 = S.request("PROPFIND", f"{NC}/remote.php/dav/versions/clara/versions/{fa}", auth=auth("clara")).status_code
    c7 = S.get(f"{NC}/index.php/f/{fa}", auth=auth("clara"), allow_redirects=False)
    ok = fa == fb and fa and c1 == 404 and c2 in (401, 403, 404) and c3 in (401, 403, 404) and c4.status_code == 207 and fa not in c4.text and c5 in (403, 404) and c6 in (403, 404, 405)
    record("A2-A4", "Alice and Bob share the archive; Clara cannot reach it", "PASS" if ok else "FAIL",
           {"fileid_alice": fa, "fileid_bob": fb, "clara_own_path": c1, "clara_alice_path": c2, "clara_get": c3,
            "clara_search_status": c4.status_code, "clara_search_hit": fa in c4.text, "clara_preview": c5, "clara_versions": c6,
            "clara_f_route": [c7.status_code, c7.headers.get("Location")]})


def t_upload(mount, archive):
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    data = b"Resolution 2026-11: approved\n" * 10
    r = put("alice", f"{mount}/res-{run}.txt", data)
    log = logsince(archive, seq); tr = [t["method"] for t in tracesince(archive, tid)]
    dl = get("bob", f"{mount}/res-{run}.txt").content
    ok = r.status_code in (201, 204) and len(log) == 1 and log[0]["content"] == sha(data) and dl == data
    record(f"B1[{mount}]", "Normal upload commits exactly one valid version", "PASS" if ok else "FAIL",
           {"status": r.status_code, "log": log, "trace": tr})
    # overwrite
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    data2 = data.replace(b"approved", b"rejected")
    r = put("alice", f"{mount}/res-{run}.txt", data2)
    log = logsince(archive, seq); tr = [t["method"] for t in tracesince(archive, tid)]
    blobs = q(archive, f"SELECT content FROM log WHERE path='res-{run}.txt' ORDER BY seq")
    ok = len(log) == 1 and log[0]["action"] == "write" and [b["content"] for b in blobs] == [sha(data), sha(data2)]
    record(f"B2[{mount}]", "Overwrite creates a new version and keeps the old one", "PASS" if ok else "FAIL",
           {"status": r.status_code, "log": log, "trace": tr})


def t_empty(mount, archive):
    seq = maxid(archive, "log", "seq")
    r = put("alice", f"{mount}/empty-{run}.txt", b"")
    log = logsince(archive, seq)
    g = get("bob", f"{mount}/empty-{run}.txt")
    ok = len(log) == 1 and log[0]["size"] == 0 and g.status_code == 200 and g.content == b""
    record(f"B3[{mount}]", "Empty file handled", "PASS" if ok else "FAIL", {"status": r.status_code, "log": log})


def t_same_size(mount, archive):
    p = f"{mount}/amount-{run}.txt"
    h = {"X-OC-Mtime": "1700000000"}
    put("alice", p, b"Amount: 100 EUR", h)
    e1 = prop(propfind("bob", p), "getetag")
    put("alice", p, b"Amount: 900 EUR", h)
    pf = propfind("bob", p)
    e2, size, lm = prop(pf, "getetag"), prop(pf, "getcontentlength"), prop(pf, "getlastmodified")
    body = get("bob", p).content
    ok = e1 != e2 and body == b"Amount: 900 EUR"
    record(f"B4/E2[{mount}]", "Same size + same mtime, different bytes: ETag changes, Bob sees new bytes",
           "PASS" if ok else "FAIL", {"etag1": e1, "etag2": e2, "size": size, "mtime": lm, "bob_body": body.decode()})


def t_truncated(mount, archive):
    seq = maxid(archive, "log", "seq"); tid = maxid(archive)
    p = f"trunc-{run}.txt"
    status = raw_put_truncated("alice", f"{mount}/{p}", 4000, b"X" * 1000)
    time.sleep(1)
    log = logsince(archive, seq)
    tr = tracesince(archive, tid)
    vis = propfind("alice", f"{mount}/{p}").status_code
    node = q(archive, f"SELECT path,size,partial FROM nodes WHERE path LIKE 'trunc-{run}%'")
    ok = len(log) == 0 and vis == 404 and not [n for n in node if not n["partial"]]
    record(f"B5[{mount}]", "Interrupted upload (announced 4000 B, sent 1000 B) commits nothing", "PASS" if ok else "FAIL",
           {"http": status, "log": log, "visible": vis, "nodes": node, "trace": [(t["method"], t["extra"]) for t in tr]})


def t_truncated_home():
    status = raw_put_truncated("alice", f"trunc-home-{run}.txt", 4000, b"X" * 1000)
    time.sleep(1)
    vis = propfind("alice", f"trunc-home-{run}.txt").status_code
    record("B5[home baseline]", "Interrupted upload on ordinary home storage", "INFO", {"http": status, "visible": vis})


if __name__ == "__main__":
    t_mount_access()
    for m, a in (("Archive", "main"), ("ArchiveA", "partA")):
        t_upload(m, a); t_empty(m, a); t_same_size(m, a); t_truncated(m, a)
    t_truncated_home()
    json.dump(RESULTS, open(f"results/basic.json", "w"), indent=1)
