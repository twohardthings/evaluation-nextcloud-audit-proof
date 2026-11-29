"""Rough overhead: PUT latency, archive (Candidate B / A) vs ordinary home storage. Not a benchmark."""
import json, os, statistics, time, uuid
from lib import *
run = uuid.uuid4().hex[:6]
out = {}
for size in (10_000, 5_000_000):
    data = os.urandom(size)
    for target in ("", "Archive/", "ArchiveA/"):
        ts = []
        for i in range(15):
            t = time.perf_counter(); r = put("alice", f"{target}perf-{run}-{size}-{i}.bin", data); dt = time.perf_counter() - t
            if r.status_code in (201, 204):
                ts.append(dt)
        out[f"{target or 'home/'}{size}B"] = round(statistics.median(ts) * 1000, 1)
record("P1", "Median PUT latency in ms (15 uploads each, single client, same container)", "INFO", out)
json.dump(RESULTS, open("results/perf.json", "w"), indent=1)
