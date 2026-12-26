"""Exercise the 25 MiB draft workflow over loopback with no real print jobs."""
import asyncio
import http.client
import json
import os
from pathlib import Path
import re
import socket
import tempfile

import uvicorn

SIZE = 25 * 1024**2
HOST = "100.64.0.10:8784"
CGROUP = Path("/sys/fs/cgroup")


def memory(stage):
    if (CGROUP / "memory.peak").is_file():
        values = [int((CGROUP / name).read_text()) / 1024**2
                  for name in ("memory.current", "memory.peak")]
        print(f"{stage}: current {values[0]:.2f} MiB, peak {values[1]:.2f} MiB", flush=True)


def chunks():
    # Synthetic upload fixture. Never confirm or print these bytes.
    yield b"%PDF-1.7\n"
    block = b"0" * 65536
    for _ in range(SIZE // len(block) - 1):
        yield block
    yield block[:-15] + b"%%EOF\n"


def exercise(port):
    def request(method, suffix="", body=None, expected=200):
        headers = {"Host": HOST, "X-Requested-With": "XMLHttpRequest",
                   "Content-Type": "application/pdf" if not suffix else "application/json"}
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request(method, "/api/iphone" + suffix, body, headers)
            response = conn.getresponse()
            data = response.read().decode()
            if response.status != expected:
                raise RuntimeError(f"HTTP {response.status}: {data[:160]}")
            return data
        finally:
            conn.close()

    memory("Before")
    for cycle in range(1, 4):
        link = request("POST", body=chunks())
        uid = link.removeprefix(f"http://{HOST}/#review=")
        assert re.fullmatch("[0-9a-f]{32}", uid)
        draft = json.loads(request("GET", "/" + uid))
        assert draft["status"] == "ready" and draft["bytes"] == SIZE
        memory(f"Upload {cycle}")
        result = request("POST", "/discard", json.dumps({"draft": uid}))
        assert json.loads(result)["status"] == "discarded"
        request("GET", "/" + uid, expected=410)
        memory(f"Discard {cycle}")


async def run():
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        os.environ.update(HPC_DATA_DIR=tmp, HPC_QUEUES="TestQueue", HPC_PORT="8784",
                          HPC_BIND_IP4=HOST.split(":")[0], HPC_ESCL_URL="", HPC_IPP_HOSTS="",
                          CUPS_SERVER=str(Path(tmp) / "no-printer.sock"))
        import server
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(server.app, host="127.0.0.1", port=port, ws="none",
                                proxy_headers=False, access_log=False, limit_concurrency=12)
        web = uvicorn.Server(config)
        task = asyncio.create_task(web.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not web.started:
                    if task.done():
                        raise RuntimeError("Server failed to start")
                    await asyncio.sleep(0.05)
            await asyncio.to_thread(exercise, port)
            assert not list(server.TMP.glob("phone-*"))
        finally:
            web.should_exit = True
            await task
    if (CGROUP / "memory.events").is_file():
        print((CGROUP / "memory.events").read_text().strip())
    print("PASS: three 25 MiB HTTP uploads reviewed, discarded and verified absent")


if __name__ == "__main__":
    asyncio.run(run())
