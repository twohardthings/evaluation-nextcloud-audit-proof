# evaluation-nextcloud-audit-proof

Hands-on evaluation of the "Evidence Archive for Nextcloud" Month 1 feasibility study against a real Nextcloud 34.0.6.

**Read [FINDINGS.md](FINDINGS.md).**

| Path | What |
|---|---|
| `docker/` | Compose stack (Nextcloud stable-apache + PostgreSQL 17 + Redis 7) and `setup.sh` (users alice/bob/clara, group `archive`) |
| `app/evidencearchive/` | Throwaway probe app: custom mount provider, logical `ArchiveStorage` (blobs + SQLite hash-chained log + call trace + fail points), and a naive observing wrapper around `Local` |
| `tests/` | Python end-to-end tests over real WebDAV, PHP Node API probes, `run_all.sh` (fresh stack + full run) |
| `tests/results/` | Raw output of the run cited in FINDINGS.md |
| `verifier/verify.py` | Independent verifier (Python, no Nextcloud code) |

```bash
tests/run_all.sh   # ~10 min, needs Docker
```
