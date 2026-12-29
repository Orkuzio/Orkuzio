# Restore test

Last test: 2026-11-30 21:02, backup `2026-11-30_210206` (244 MB), outcome **passed**.

Done with `make restore-test` in an isolated environment (temporary Postgres and Qdrant, data/ in a temporary folder): the app and its data are not touched.

| Step | Outcome |
|---|---|
| Integrity | SHA256 checksums verified |
| Postgres | 29 tables, 15243 rows, migrations `c7a2e5f81d09` — 1 s |
| Qdrant | 4 collections, 9845 points — 0 s |
| data/ | extracted — 2 s |
| Secrets | 2/2 decrypted with the backup's secret.key |
| Comparison with the backup | counts recorded by the backup |
| Total time | 7 s (containers included) |

## Notes

Small differences are normal if the app was working during the backup (the counts are taken just before the dump).

- jobs: 2320 rows (2319 at the backup)
