"""Stale-base preconditions, cache rebuild, app disable/enable, restart, preview/getLocalFile."""
import json, subprocess, sys, time, uuid
from lib import *

run = uuid.uuid4().hex[:6]
M, A = "Archive", "main"
SID = lambda: pg(f"SELECT numeric_id FROM oc_storages WHERE id='evidencearchive::{A}'")[0][0]


def t_if_match():
    p = f"{M}/ifm-{run}.txt"
    put("alice", p, b"v1")
    e1 = prop(propfind("alice", p), "getetag")
    put("bob", p, b"v2 by bob")
    seq = maxid(A, "log", "seq")
    r = put("alice", p, b"v2 by alice from stale base", {"If-Match": f'"{e1}"'})
    log = logsince(A, seq)
    record("13-stale", "PUT with If-Match on a stale ETag is rejected before commit", "PASS" if r.status_code == 412 and not log else "FAIL",
           {"status": r.status_code, "log": log})


def t_same_second_etag():
    res = []
    for i in range(20):
        p = f"{M}/etag-loop-{run}-{i}.txt"
        s1 = put("alice", p, b"v1").status_code; pf1 = propfind("alice", p)
        s2 = put("bob", p, b"v2 by bob").status_code; pf2 = propfind("alice", p)
        e1, e2 = prop(pf1, "getetag"), prop(pf2, "getetag")
        m1, m2 = prop(pf1, "getlastmodified"), prop(pf2, "getlastmodified")
        setup_ok = s1 in (201, 204) and s2 in (201, 204) and bool(e1) and bool(e2) and bool(m1) and bool(m2)
        if not setup_ok:  # never send the stale write on top of a broken setup
            res.append({"setup_ok": False, "status": [s1, s2], "etags": [e1, e2], "mtimes": [m1, m2]})
            continue
        r = put("alice", p, b"stale write", {"If-Match": f'"{e1}"'})
        res.append({"setup_ok": True, "same_second": m1 == m2, "mtimes": [m1, m2],  # HTTP date: 1 s resolution
                    "changed": e1 != e2, "stale_status": r.status_code})
    valid = [x for x in res if x["setup_ok"]]
    same = [x for x in valid if x["same_second"]]
    good = lambda xs: all(x["changed"] and x["stale_status"] == 412 for x in xs)
    if len(valid) < len(res) or not good(valid):
        verdict = "FAIL"
    elif not same:
        verdict = "INCONCLUSIVE"  # no round actually hit the same-second case this test is about
    else:
        verdict = "PASS"
    record("E2b", "20x: two writes within the same second still change the ETag; stale If-Match always 412", verdict,
           {"rounds": len(res), "setup_ok": len(valid), "same_second_rounds": len(same),
            "etag_changed_and_412": sum(1 for x in valid if x["changed"] and x["stale_status"] == 412),
            "same_second_mtimes": [x["mtimes"][0] for x in same], "invalid_rounds": [x for x in res if not x["setup_ok"]],
            "note": "requires the storage to implement OCP\\Files\\Storage\\IReliableEtagStorage; without it ~25% of rounds kept the old ETag"})


def t_cache_rebuild():
    p = f"rebuild-{run}.txt"
    put("alice", f"{M}/{p}", b"rebuild me")
    fid1 = prop(propfind("alice", f"{M}/{p}"), "fileid")
    sid = SID()
    pg(f"DELETE FROM oc_filecache WHERE storage={sid} AND path<>''")
    scan = occ(f"files:scan --path=alice/files/{M}")
    pf = propfind("bob", f"{M}/{p}")
    fid2 = prop(pf, "fileid")
    body = get("bob", f"{M}/{p}").content
    ok_content = body == b"rebuild me" and prop(pf, "getcontentlength") == "10"
    record("E3", "Delete the Nextcloud file cache for the archive and rebuild with files:scan",
           "PASS-WITH-CAVEAT" if ok_content and fid1 != fid2 else ("PASS" if ok_content else "FAIL"),
           {"fileid_before": fid1, "fileid_after": fid2, "content_ok": ok_content,
            "note": "file ids are cache-assigned; rebuilding changes them (breaks shares/comments/tags/links)" if fid1 != fid2 else ""})


def t_preview():
    png = get("alice", "Nextcloud.png").content  # skeleton file shipped with every new account
    put("alice", f"{M}/img-{run}.png", png)
    fid = prop(propfind("alice", f"{M}/img-{run}.png"), "fileid")
    tid = maxid(A)
    r = S.get(f"{NC}/index.php/core/preview?fileId={fid}&x=32&y=32", auth=auth("bob"))
    tr = [(t["method"], t["extra"]) for t in tracesince(A, tid) if "img-" in t["path"]]
    exposed = any(t[0] == "getLocalFile" and "/var/www/archive" in t[1] for t in tr)
    record("C6", "Preview generation: does any path expose a mutable physical blob path?",
           "INCONCLUSIVE" if r.status_code != 200 else ("FAIL" if exposed else "PASS"),
           {"preview_status": r.status_code, "trace": tr})


def t_disable_restart():
    p = f"persist-{run}.txt"
    put("alice", f"{M}/{p}", b"persist")
    fid1 = prop(propfind("alice", f"{M}/{p}"), "fileid"); sid1 = SID()
    occ("app:disable evidencearchive")
    immediately = propfind("alice", f"{M}/", depth="1").status_code
    time.sleep(5)
    off = {
        "alice_archive_listing_immediately": immediately,
        "alice_archive_listing_after_5s": propfind("alice", f"{M}/").status_code,
        "alice_file": get("alice", f"{M}/{p}").status_code,
        "preview_by_id": S.get(f"{NC}/index.php/core/preview?fileId={fid1}&x=32&y=32", auth=auth("alice")).status_code,
        "home_listing_has_Archive": "/files/alice/Archive/<" in propfind("alice", "", depth="1").text,
        "cache_rows_left": pg(f"SELECT count(*) FROM oc_filecache WHERE storage={sid1}")[0][0],
    }
    occ("app:enable evidencearchive")
    subprocess.run(COMPOSE + ["restart", "app"], capture_output=True)
    for _ in range(60):
        try:
            if S.get(f"{NC}/status.php").status_code == 200:
                break
        except Exception:
            pass
        time.sleep(2)
    fid2 = prop(propfind("bob", f"{M}/{p}"), "fileid"); sid2 = SID()
    body = get("bob", f"{M}/{p}").content
    ok = all(v in (404, 403) for v in (off["alice_file"], off["preview_by_id"], off["alice_archive_listing_after_5s"])) and not off["home_listing_has_Archive"] and fid1 == fid2 and sid1 == sid2 and body == b"persist"
    record("A5/E5", "App disable hides the archive (no fallback mount); re-enable + container restart keep storage id and file ids",
           "PASS" if ok else "FAIL", {"while_disabled": off, "fileid": [fid1, fid2], "storage_numeric_id": [sid1, sid2]})


if __name__ == "__main__":
    which = sys.argv[1:] or ["ifm", "preview", "rebuild", "disable"]
    if "ifm" in which: t_if_match(); t_same_second_etag()
    if "preview" in which: t_preview()
    if "rebuild" in which: t_cache_rebuild()
    if "disable" in which: t_disable_restart()
    json.dump(RESULTS, open(f"results/extra-{'-'.join(which)}.json", "w"), indent=1)
