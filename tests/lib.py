"""Helpers for the Nextcloud feasibility probe tests (run from the host)."""
import hashlib, json, os, socket, subprocess, sys, time, uuid
import requests

NC = os.environ.get("NC_URL", "http://localhost:8080")
COMPOSE = ["docker", "compose", "-f", os.path.join(os.path.dirname(__file__), "..", "docker", "compose.yml")]
PW = {u: f"Test-Pass-{u}-1" for u in ("alice", "bob", "clara")}
PW["admin"] = "admin-Pass-123"

class _NoCookies:
    def request(self, *a, **k):
        return requests.request(*a, **k)

    def get(self, *a, **k):
        return requests.get(*a, **k)


S = _NoCookies()


def auth(u):
    return (u, PW[u])


def dav(user, method, path, data=None, headers=None, owner=None, root="files"):
    owner = owner or user
    url = f"{NC}/remote.php/dav/{root}/{owner}/{path.lstrip('/')}"
    return S.request(method, url, data=data, headers=headers or {}, auth=auth(user))


def put(user, path, data, headers=None):
    return dav(user, "PUT", path, data=data, headers=headers)


def get(user, path, owner=None):
    return dav(user, "GET", path, owner=owner)


def propfind(user, path, depth="0", owner=None, props=None):
    props = props or "<d:getetag/><d:getcontentlength/><oc:fileid/><d:getlastmodified/><oc:permissions/>"
    body = f'<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" xmlns:nc="http://nextcloud.org/ns"><d:prop>{props}</d:prop></d:propfind>'
    return dav(user, "PROPFIND", path, data=body, headers={"Depth": depth}, owner=owner)


def prop(r, name):
    import re
    m = re.search(rf"<[a-z]+:{name}>([^<]*)</[a-z]+:{name}>", r.text)
    return m.group(1).replace("&quot;", "") if m else None


def sh(cmd, check=True, user=None, input=None):
    args = COMPOSE + ["exec", "-T"] + (["-u", user] if user else []) + ["app", "sh", "-c", cmd]
    r = subprocess.run(args, capture_output=True, text=True, input=input)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd}: {r.stderr}")
    return r.stdout


def occ(*a):
    return sh("php occ " + " ".join(a), user="www-data", check=False)


PHPQ = r'''
$p=new PDO("sqlite:/var/www/archive/".$argv[1]."/state.db");
$p->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$p->exec("PRAGMA busy_timeout=30000");
echo json_encode($p->query($argv[2])->fetchAll(PDO::FETCH_ASSOC));
'''


def q(archive, sql):
    args = COMPOSE + ["exec", "-T", "-u", "www-data", "app", "php", "-r", PHPQ, "--", archive, sql]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr + r.stdout)
    return json.loads(r.stdout)


def pg(sql):
    r = subprocess.run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "nextcloud", "-At", "-F", "|", "-c", sql],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"psql failed: {r.stderr}")
    return [l.split("|") for l in r.stdout.strip().splitlines() if l]


def maxid(archive, table="trace", col="id"):
    return q(archive, f"SELECT COALESCE(MAX({col}),0) m FROM {table}")[0]["m"]


def logsince(archive, seq):
    return q(archive, f"SELECT seq,action,doc,path,content,size FROM log WHERE seq>{seq} ORDER BY seq")


def tracesince(archive, tid, skip=("needsPartFile",)):
    rows = q(archive, f"SELECT method,path,extra FROM trace WHERE id>{tid} ORDER BY id")
    return [r for r in rows if r["method"] not in skip]


def naive_trace_len():
    return int(sh("wc -l < /var/www/archive/naive-trace.jsonl").strip() or 0)


def naive_trace_since(n):
    out = sh(f"tail -n +{n + 1} /var/www/archive/naive-trace.jsonl")
    return [json.loads(l) for l in out.splitlines() if l.strip()]


def sha(b):
    return hashlib.sha256(b).hexdigest()


def raw_put_truncated(user, path, announced, body):
    """Send a PUT announcing `announced` bytes but only send `body`, then close the socket."""
    import base64
    host, port = NC.split("//")[1].split(":")
    s = socket.create_connection((host, int(port)))
    tok = base64.b64encode(f"{user}:{PW[user]}".encode()).decode()
    req = (f"PUT /remote.php/dav/files/{user}/{path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: Basic {tok}\r\n"
           f"Content-Length: {announced}\r\nConnection: close\r\n\r\n").encode() + body
    s.sendall(req)
    time.sleep(1.0)
    s.shutdown(socket.SHUT_WR)
    s.settimeout(30)
    resp = b""
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            resp += c
    except Exception:
        pass
    s.close()
    return resp.split(b"\r\n", 1)[0].decode(errors="replace")


def set_failpoint(point):
    sh(f"echo '{point}' > /var/www/archive/failpoint", user="www-data")


RESULTS = []


def record(tid, title, verdict, evidence):
    RESULTS.append({"id": tid, "title": title, "verdict": verdict, "evidence": evidence})
    print(f"[{verdict}] {tid} {title}\n    {json.dumps(evidence, default=str)[:1500]}")


def redis(cmd):
    r = subprocess.run(COMPOSE + ["exec", "-T", "redis", "sh", "-c", cmd], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"redis command failed: {r.stderr}")
    return r.stdout


def _redis_cli(*args):
    """One redis-cli call; a failed scan/get/ttl raises instead of looking like 'no locks'."""
    out = redis("redis-cli -e " + " ".join(f"'{a}'" for a in args))  # -e: error replies exit non-zero
    if out.startswith(("ERR", "(error)", "Could not connect")):
        raise RuntimeError(f"redis-cli {' '.join(args)}: {out.strip()}")
    return out


def stale_locks():
    keys = [k for k in _redis_cli("--scan", "--pattern", "*lockfiles/*").splitlines() if k.strip()]
    return [[_redis_cli("get", k).strip(), _redis_cli("ttl", k).strip()] for k in keys]


def clear_locks():
    for k in [k for k in _redis_cli("--scan", "--pattern", "*lockfiles/*").splitlines() if k.strip()]:
        _redis_cli("del", k)
    if _redis_cli("--scan", "--pattern", "*lockfiles/*").strip():
        raise RuntimeError("file locks still present after clear_locks()")


def export_archive(archive, dst):
    """Consistent export: one SQLite snapshot (VACUUM INTO) first, blobs copied after it.
    Blobs are published before the DB commit that references them, so every blob the snapshot
    references is already present when the blob directory is copied."""
    snap = f"/tmp/export-{archive}-{uuid.uuid4().hex[:8]}.db"
    q(archive, f"VACUUM INTO '{snap}'")
    subprocess.run(COMPOSE + ["cp", f"app:/var/www/archive/{archive}", str(dst)], check=True, capture_output=True)
    for f in ("state.db", "state.db-wal", "state.db-shm"):
        (dst / f).unlink(missing_ok=True)
    subprocess.run(COMPOSE + ["cp", f"app:{snap}", str(dst / "state.db")], check=True, capture_output=True)
    sh(f"rm -f {snap}")
    return dst


def verify_export(archive):
    """Export the archive state out of the container and run the independent verifier on the copy."""
    import shutil, tempfile
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent.parent / "verifier"))
    import verify as V
    td = Path(tempfile.mkdtemp())
    try:
        return V.verify(export_archive(archive, td / archive), archive)
    finally:
        shutil.rmtree(td, ignore_errors=True)
