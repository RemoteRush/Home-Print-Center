"""Read-only, opt-in check against the same branch used by scripts/update.py."""
import http.client
import os
import re
import threading
import time

SHA = re.compile(r"[0-9a-f]{40}")
_lock = threading.Lock()
_cache = None


def github_head():
    connection = None
    try:
        connection = http.client.HTTPSConnection("api.github.com", timeout=5)
        connection.request("GET", "/repos/RemoteRush/Home-Print-Center/commits/main",
                           headers={"Accept": "application/vnd.github.sha",
                                    "User-Agent": "Home-Print-Center"})
        response = connection.getresponse()
        if response.status == 200:
            value = response.read(64).strip().decode("ascii")
            if SHA.fullmatch(value):
                return value
    except (OSError, UnicodeError, http.client.HTTPException):
        pass
    finally:
        if connection is not None:
            connection.close()
    return None


def check():
    global _cache
    installed = os.getenv("HPC_REVISION", "")
    with _lock:
        if _cache is None or time.monotonic() >= _cache[0]:
            latest = github_head()
            _cache = (time.monotonic() + (300 if latest else 60), latest)
        return {"installed": installed if SHA.fullmatch(installed) else None,
                "latest": _cache[1],
                "production": os.getenv("HPC_DEPLOYMENT") == "home-print-center-production"}
