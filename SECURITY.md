# Security and privacy

## Trust model

This dashboard is for a small, mutually trusted household or team. It has **no application login, per-user permissions or separate administrator role**. All reachable clients can upload and print, read stored documents and history, change retention and perform cleanup. With scanning enabled they can operate the scanner. Only tracked submissions matching the selected queue are eligible for cancellation. CUPS ultimately controls job permissions.

Restrict the chosen TCP port in Tailscale to specific trusted peers. Review existing grants before starting. Also trust the Docker host and protect its container network. Do not expose this service through a public proxy, router forwarding or a shared network. HTTP uses Tailscale for remote transport. Local IPP and scanner traffic use the configured LAN. Use trusted devices and a trusted LAN.

## Deployment boundaries

- Use `scripts/manage.py`. It validates the selected address against local Tailscale and checks Docker's rendered port before startup. The app checks the address range again. The lightweight internal health endpoint is exempt from the browser Host allowlist.
- The browser guard checks Host, Origin and cross-site write metadata. Scripted uploads without an Origin need the public XMLHttpRequest header. These checks do not identify users.
- Queue names come from an operator allowlist. Requests cannot supply new devices or complete command lines. The host CUPS socket permits print operations even though the filesystem mount is read-only. The mount includes runtime metadata such as the scheduler PID. An empty tmpfs hides the local authentication directory /run/cups/certs. Keep host CUPS policies restrictive.
- The service runs as a non-root user with a read-only root filesystem, dropped capabilities, a bounded temporary filesystem and no Docker socket. Keep one worker and one replica. Job serialization and the draft cap assume a single process.
- File checks reject obvious format errors. They do not certify content. Keep printer filters, SANE, dependencies and the host updated. A trusted client can still exhaust storage or consume paper and ink.

## Update checks

The dashboard contacts GitHub only when someone requests a version check.
The server sends a fixed HTTPS request for the public main commit. GitHub
sees the server's outbound IP. The request contains no local revision, queue
information, document data or credentials. Release notes open separately in
the browser. The dashboard cannot install updates or control Docker.

## Data handling

Draft uploads expire after 15 minutes and are periodically cleaned. Treat review links as private. Confirmed files, scans, names and job records remain in the private volume. The default retention is one day, configurable in the dashboard. Cleanup runs at startup, every six hours and on request. Job keys suppress repeats while records exist. A new upload is a new request. CUPS, browsers, printers and backups have separate retention.

Keep `.env`, databases, backups, addresses, documents and identifying screenshots out of commits and tickets. For a suspected security issue use private vulnerability reporting on the repository when enabled, or contact a maintainer privately. Avoid public disclosure of sensitive details.
