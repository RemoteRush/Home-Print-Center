"""On-demand fast-forward updates for one existing Home Print Center checkout."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import manage


def output(*cmd, env=None):
    return subprocess.check_output(cmd, cwd=ROOT, env=env, text=True).strip()


def run(*cmd, env=None):
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def update(production, check_only):
    if output("git", "branch", "--show-current") != "main":
        raise ValueError("Switch to main before updating.")
    if output("git", "status", "--porcelain"):
        raise ValueError("Save local changes outside the checkout before updating.")
    old = output("git", "rev-parse", "HEAD")
    run("git", "fetch", "--no-tags", "origin", "refs/heads/main")
    new = output("git", "rev-parse", "FETCH_HEAD")
    if old == new:
        print("Already up to date.", old[:12])
        return
    run("git", "merge-base", "--is-ancestor", old, new)
    run("git", "log", "--oneline", old + ".." + new)
    if check_only:
        print("Update available. No deployment changes made.")
        return

    cmd, env, project = manage.run("check", production=production)
    cid = output(*cmd, "ps", "-q", "print-center", env=env)
    if not cid or len(cid.splitlines()) != 1:
        raise ValueError("Expected one running service. Use manage.py start for initial setup.")
    image = output("docker", "inspect", "-f", "{{.Image}}", cid, env=env)
    tag = project + "-print-center"
    run("docker", "image", "tag", image, tag + ":previous", env=env)
    run("git", "update-ref", "refs/hpc/" + project + "/previous", old)
    run("git", "merge", "--ff-only", new)
    try:
        flags = ["--production"] if production else []
        run(sys.executable, "-IB", "scripts/manage.py", "start", *flags)
    except (subprocess.CalledProcessError, OSError, KeyboardInterrupt):
        print("Update failed. Attempting to restore the previous code and image.", file=sys.stderr)
        run("git", "switch", "--detach", old)
        run("docker", "image", "tag", image, tag + ":latest", env=env)
        run(*cmd, "up", "-d", "--no-build", "--wait", "--wait-timeout", "120", env=env)
        print("Previous service restored. Checkout is detached. See README before retrying.",
              file=sys.stderr)
        raise
    print("Updated and healthy.", new[:12])


if __name__ == "__main__":
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", action="store_true", help="Use the production deployment")
    parser.add_argument("--check", action="store_true", help="Fetch and list updates only")
    args = parser.parse_args()
    try:
        lock = os.open(ROOT, os.O_RDONLY)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        update(args.production, args.check)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"Stopped. {exc}")
