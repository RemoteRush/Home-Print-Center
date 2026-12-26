# Home Print Center progress

## Public preview

- Linux single-printer testing covered CUPS printing, flatbed PDF scanning,
  iPhone review and discard over cellular with Tailscale, document retention,
  database integrity and Docker container replacement.
- Automated tests also cover simulated multi-queue selection, upload limits,
  repeated confirmations, scanner failures and deployment isolation.
- The Git updater has simulated deployment and rollback tests. A live upgrade
  between public versions remains to be verified.
- Physical multi-printer routing, automatic document feeder and copy tests
  remain open. The print-only image vulnerability scan is pending.
- A prior scan of the scanner build flagged high and critical Debian package
  findings. Review the current base image and distribution advisories before
  deployment. CI functional tests do not establish vulnerability status.

See [security guidance](SECURITY.md) and [contribution instructions](CONTRIBUTING.md).
