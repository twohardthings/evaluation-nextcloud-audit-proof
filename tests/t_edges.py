"""Storage-level edge cases (direct ArchiveStorage calls) plus an independent verifier run on the result."""
import json, uuid
from lib import *

arch = f"edge-{uuid.uuid4().hex[:6]}"
subprocess.run(COMPOSE + ["cp", "php/storage_edges.php", "app:/tmp/"], check=True, capture_output=True)
out = json.loads(sh(f"php /tmp/storage_edges.php {arch}", user="www-data"))
dd = out["dir_over_dir_log"]
cases = [
    ("G1", "A '.part' name on the Candidate B mount is logged like any document", out["part_name_logged"]),
    ("G2", "rename(x, x) is a no-op (no retraction, file still readable)",
     out["self_rename_ret"] and out["self_rename_no_record"] and out["self_rename_still_readable"]),
    ("G3", "Directory replaced by rename: its committed documents are retracted",
     out["dir_over_dir_ret"] and ["retract", "dst/old.txt"] in dd and ["rename", "dst/a.txt"] in dd
     and dd.index(["retract", "dst/old.txt"]) < dd.index(["rename", "dst/a.txt"])),
    ("G4", "File onto directory, directory into its own subtree and directory onto its ancestor are refused",
     out["rename_file_onto_dir"] is False and out["rename_into_own_subtree"] is False
     and out["rename_onto_ancestor"] is False and out["rename_onto_ancestor_no_record"]),
    ("G4b", "touch() of a path whose parent does not exist creates nothing",
     out["touch_missing_parent"] is False and out["touch_missing_parent_no_record"]),
    ("G5", "copy() onto a directory is refused and leaves the directory intact",
     out["copy_onto_dir_ret"] is False and out["copy_onto_dir_no_record"] and out["dir_still_dir"]),
    ("G5b", "Directory self-copy and overlapping directory copies are no-ops or refused, with no records",
     out["dir_self_copy"] is True and out["dir_copy_into_self"] is False and out["dir_copy_onto_ancestor"] is False and out["dir_copies_no_record"]),
    ("G6", "Directory ETags are stable and change only when the subtree changes",
     out["dir_etag_stable"] and out["dir_etag_changes_on_child_write"] and out["root_etag_changes_on_any_write"] and out["sibling_etag_unchanged"]),
    ("G7", "A parent removed or renamed while content is staged makes the commit fail, with no record, node or blob left",
     out["parent_rmdir_during_stage"] == "OCA\\EvidenceArchive\\Storage\\CommitFailedException"
     and out["parent_rename_during_stage"] == "OCA\\EvidenceArchive\\Storage\\CommitFailedException"
     and out["parent_rmdir_during_stage_clean"] and out["parent_rename_during_stage_clean"]),
    ("G7b", "State changed by another caller between a check and the write lock: rename of a vanished source and copy under a vanished parent are refused",
     out["rename_source_vanished_ret"] is False and out["rename_source_vanished_target_kept"]
     and out["copy_parent_vanished_ret"] is False and out["copy_parent_vanished_clean"]),
    ("G8", "getLocalFile() temp copies of descendants are dropped on directory rename and rmdir",
     out["localfile_gone_after_dir_rename"] and out["localfile_gone_after_rmdir"]
     and out["localfile_after_dir_rename_and_rmdir"] == ["first", "second", "third"]),
]
for cid, title, ok in cases:
    record(cid, title, "PASS" if ok else "FAIL", out)
vr = verify_export(arch)
record("G9", "Independent verifier accepts the edge-case archive (chain, sizes, pointer replay)",
       "PASS" if not vr["errors"] else "FAIL", {"records": vr["records"], "errors": vr["errors"][:5]})
# G10: a Redis error reply (WRONGTYPE) must raise in the lock helpers, not read as "no locks"
import lib
wk = f"probe-wrongtype-{uuid.uuid4().hex[:6]}/lockfiles/x"
redis(f"redis-cli rpush '{wk}' v")
raised = {}
try:
    for name, fn in (("get", lambda: lib._redis_cli("get", wk)), ("stale_locks", stale_locks)):
        try:
            fn()
            raised[name] = False
        except RuntimeError as e:
            raised[name] = "WRONGTYPE" in str(e)
finally:
    redis(f"redis-cli del '{wk}'")
record("G10", "Redis lock helpers raise on an error reply (WRONGTYPE) instead of treating it as no locks",
       "PASS" if all(raised.values()) and not stale_locks() else "FAIL", raised)
json.dump(RESULTS, open("results/edges.json", "w"), indent=1)
