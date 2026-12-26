# Home Print Center

**A private print dashboard for a Linux host running CUPS.** Choose a printer from your browser, or share a document from an iPhone over Tailscale. Review the destination and number of copies before you print. The print-only image skips scanner packages.

[Setup](#setup) · [iPhone guide](docs/IPHONE.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Test status](progress.md)

> **Preview release.** Automated tests use simulated devices. One Linux printer and scanner have been tested. Physical multi-printer testing is pending. The dashboard has no login. Limit access to trusted devices before starting.

![Home Print Center with simulated Office and Studio queues and the scanner option enabled](docs/dashboard.png)

## What works with your hardware?

| Feature | Requirement |
| --- | --- |
| Printing | One to 32 installed CUPS queues with working filters. A USB or network printer can work if the host already prints the requested format. |
| iPhone Share Sheet | A CUPS queue that can print PDFs. The shortcut uploads a PDF and opens a review page. No printer profile is required. |
| Status | CUPS queue state is available without a printer address. Optional direct IPP status uses port 631 and `/ipp/print` on a configured private IPv4 address. Ink levels depend on device support. |
| Duplex and copies | The selected queue, driver and hardware must support the requested options. The interface does not negotiate every capability. |
| Scan and copy | One optional shared LAN eSCL scanner. Scan sources, formats and resolutions vary. The scanner stays the same when you switch printers. |

The service does not install printer drivers or change CUPS, Tailscale, firewall or router settings. It makes no automatic print retries.

## Setup

```bash
git clone https://github.com/RemoteRush/Home-Print-Center.git
cd Home-Print-Center
```

Use a **new directory** on a Linux host with Python 3.12, Docker Engine with Compose v2 supporting `up --wait`, Tailscale IPv4 and CUPS. The setup tool uses the local default Docker context, `tailscale`, `lpstat` and `/run/cups/cups.sock`. Run it as a regular user with Docker access. No host pip installation is needed.

1. Check the intended queues with `lpstat -p`. Choose a free port, normally 8784. Restrict that port to trusted peers in your tailnet policy. Everyone who can reach the dashboard can see stored documents and use shared controls. Review [the trust model](SECURITY.md).
2. From this project's root, run the setup wizard and the read-only preflight.

```bash
python3 -IB scripts/manage.py setup
python3 -IB scripts/manage.py check
```

3. Enter queue numbers in order of preference. Leave both optional device prompts blank for a print-only build. Setup saves private settings in `.env` and refuses to overwrite it. The preflight checks that the selected queues still exist and the rendered Compose port matches this host's Tailscale IPv4 address.
4. Start this edition and open the address printed by the command from an authorized device.

```bash
python3 -IB scripts/manage.py start
```

5. Verify the queue names. For a paper-free test, follow [Print to Home](docs/IPHONE.md), share a small PDF, then select **Discard**. Check the queue before resubmitting if a print outcome is uncertain.

## Configuration

Edit the generated `.env` locally and run `check` and `start` again. Keep mode 600 and the six generated lines. You may add the optional retention setting below. Use plain values without quotes or comments. The wizard accepts queue names up to 127 characters starting with a letter, number or underscore, followed by those characters, dots or hyphens.

| Setting | Meaning |
| --- | --- |
| `HPC_BIND_IP4` | Current server address from `tailscale ip -4`. No wildcard, LAN, IPv6 or MagicDNS binding in this edition. |
| `HPC_PORT` | Free TCP port from 1024 to 65535. The container listens internally on 8084. |
| `HPC_QUEUES` | Comma-separated allowlist, e.g. `Office,Studio`. New tabs use the first queue. |
| `HPC_IPP_HOSTS` | Optional comma-separated pairs such as `Office=10.0.0.20` for status only. |
| `HPC_ESCL_URL` | Optional scanner origin such as `https://10.0.0.21:443`. No credentials or path. |
| `HPC_WITH_SCAN` | `1` with a scanner, otherwise `0`. Rebuild after changing it. |
| `HPC_DOC_RETENTION_DAYS` | Optional default, 1 to 3650 days. Defaults to one day. A retention setting saved through the dashboard overrides this value. |

At the scanner prompt, enter `detect` to list compatible eSCL entries already visible to the host's SANE installation. Enumeration may miss network devices. You can enter an origin manually. See the [scanimage manual](https://manpages.debian.org/bookworm/sane-utils/scanimage.1.en.html). Both optional device settings accept private LAN IPv4 addresses only. Check for Docker subnet overlap if a LAN device is unreachable.

**Before restoring an existing database**, set the intended default in the private `.env` file (for example, `HPC_DOC_RETENTION_DAYS=30`) and check for any previously saved dashboard override. Run `check` and confirm the displayed default before starting. Cleanup runs at startup. Rehearse with a disposable copy and retain an independent backup.

## Operations

The Compose project is `home-print-center-community`. A dedicated named volume holds the SQLite database and documents. Keep this project separate from any existing deployment. The host CUPS queues remain shared. Use one instance of this edition per Docker host.

```bash
docker compose -p home-print-center-community ps
docker compose -p home-print-center-community logs --tail 50
docker compose -p home-print-center-community stop
```

### Separate production deployment

Add `--production` to every management command for a separate deployment. Use
`python3 -IB scripts/manage.py setup --production` only for a new configuration.
Run `python3 -IB scripts/manage.py check --production` to validate the private
`.env.production` file, the rendered port and the `home-print-center-production_state`
volume. This check does not reserve ports or create storage. Choose an unused port
for concurrent deployments. Existing history is not copied automatically.

After preparing backups, storage and the port, use
`python3 -IB scripts/manage.py start --production` for deployment and updates.
For status or stopping, use `docker compose -p home-print-center-production --env-file .env.production ps`
or replace `ps` with `stop`. Omitting the production options selects the default project.

### Default deployment maintenance

Use `python3 -IB scripts/manage.py start` to rebuild or restart after checking changes. The stop command keeps stored files. Back up the volume privately with the service stopped before upgrades. Avoid deleting volumes during routine updates. The container mounts the host /run/cups directory read-only so replacing cups.sock inside it is visible on the next connection. A separate empty tmpfs hides /run/cups/certs. Setup checks that this directory exists. Do not create or relax permissions on host credential directories to bypass a failed check.

If the service reports a scheduler error, compare the device and inode of both /run/cups and /run/cups/cups.sock on the host and in the container. If the directory itself changed, recreate the service after verifying that no work is in progress. Check CUPS before retrying any uncertain job.

The dashboard runs one Python worker with SQLite and static HTML, CSS and JavaScript. Compose limits the container to 96 MiB. Actual usage depends on workload. High-resolution scans may require fewer pages or lower DPI. The 25 MiB upload limit and eight-draft limit apply independently of disk space.

## Updating from GitHub

Select **Check for updates** in the dashboard header for the installed and latest
Git revisions and [release notes](CHANGELOG.md). The check runs on demand.
Successful results are cached for five minutes, failures for one minute.
Build from a clean Git checkout with `scripts/manage.py start` to embed the
revision. Archives and unmarked builds show an unknown installed version.
A different revision can also mean a fork or a local commit. Use the CLI
check below to verify fast-forward compatibility before installing.

Use one checkout per deployment. Run these commands in the repository root.
Only update from an origin you trust. The updater runs code from its main branch.
For a standard installation omit `--production` from both commands.

```bash
python3 -IB scripts/update.py --production --check
python3 -IB scripts/update.py --production
```

The first command fetches and lists incoming changes. The second updates on demand.
It requires a clean main branch and an existing running service. A current checkout
is left alone. A new revision must be a fast-forward. The updater saves the old
image as `:previous`, rechecks the configuration and waits for Docker health.
Local settings and the named volume stay in place. Schedule updates between jobs
and back up the data and private settings first. The updater does not reverse
database migrations, restore expired documents or back up the volume.

If deployment fails it attempts to switch back to the previous commit and image
without rebuilding. Check service health before retrying. After a successful
rollback the checkout is detached and main still points to the attempted update.
After addressing the failure, use `git switch main`, `git pull --ff-only` and
`python3 -IB scripts/manage.py start --production` to retry. If rollback itself
fails, inspect the Compose logs and use the saved image and your private backup.
Never use `down -v` during an update.

## License

[MIT](LICENSE). Contributors are welcome through pull requests. See [Contributing](CONTRIBUTING.md). Dependencies retain their own licenses.
