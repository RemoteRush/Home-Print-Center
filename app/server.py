"""Home Print Center — FastAPI application server.

Design rules enforced here (see SECURITY.md):
  * Print jobs go ONLY through the host CUPS daemon via the `lp` CLI over the
    mounted unix socket. This server never talks IPP to the printer for jobs,
    so there is exactly one submission path and no duplicate-print retries.
  * Every print/copy carries an idempotency key; a repeated key returns the
    original result instead of re-submitting.
  * Ink levels are REAL: queried live from the printer over read-only IPP
    (ipp_client.py). Never cached beyond 15 s, never fabricated.
  * Scans run through SANE (scanimage, eSCL backend) inside this container.
  * Access is controlled by network reachability. No application login.
  * Documents/scans stay on this host under /data (git-ignored), retention
    is configurable and enforced by a background task.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from starlette.datastructures import UploadFile
from guard import Guard
import devices
import datetime as dt
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import ipp_client
import updates

# --- configuration (deployment settings) -------------------
DATA = Path(os.environ.get("HPC_DATA_DIR", "/data"))
UPLOADS = DATA / "uploads"
DOCS = DATA / "documents"
TMP = DATA / "tmp"
DB_PATH = DATA / "db" / "history.db"

QUEUES = devices.parse_queues(os.environ["HPC_QUEUES"])
IPP_HOSTS = devices.hosts(os.getenv("HPC_IPP_HOSTS", ""), QUEUES)
ESCL_URL = devices.scanner_url(os.getenv("HPC_ESCL_URL", ""))


def destination():
    return devices.selected.get(QUEUES[0])


def valid_job(job):
    return re.fullmatch(re.escape(destination()) + r"-[0-9]+", job)


CUPS_SOCKET = os.environ.get("CUPS_SERVER", "/run/cups/cups.sock")
MAX_UPLOAD_MB = int(os.environ.get("HPC_MAX_UPLOAD_MB", "25"))
SCAN_TIMEOUT = int(os.environ.get("HPC_SCAN_TIMEOUT_S", "300"))
if not (1 <= MAX_UPLOAD_MB <= 100 and 1 <= SCAN_TIMEOUT <= 900):
    raise RuntimeError("Invalid upload or scanner limits")
ALLOWED_PRINT_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".txt"}
ALLOWED_SCAN_FORMAT = {"pdf", "png", "jpeg"}
SIDES = {"one-sided", "two-sided-long-edge", "two-sided-short-edge"}
# --- database ----------------------------------------------------------------
_db_lock = threading.RLock()


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('upload','scan','copy')),
            original_name TEXT,
            stored_path TEXT NOT NULL,
            mime TEXT,
            bytes INTEGER NOT NULL,
            created_at REAL NOT NULL
        )""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS print_jobs (
            id TEXT PRIMARY KEY,
            document_id TEXT REFERENCES documents(id),
            idempotency_key TEXT UNIQUE NOT NULL,
            cups_job TEXT,
            status TEXT NOT NULL CHECK (status IN ('pending','submitted','failed')),
            options TEXT,
            error TEXT,
            created_at REAL NOT NULL
        )""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )""")
    return con


_db: sqlite3.Connection | None = None


def db() -> sqlite3.Connection:
    global _db
    with _db_lock:
        if _db is None:
            _db = _connect()
        return _db


def get_setting(key: str, default: str) -> str:
    with _db_lock:
        row = db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


# --- CUPS helpers (the ONLY path to the printer) ------------------------------

def _cups_env() -> dict[str, str]:
    env = os.environ.copy()
    env["CUPS_SERVER"] = CUPS_SOCKET
    env["LC_ALL"] = "C"
    return env


def cups_submit(path: str, title: str, options: dict) -> tuple[str | None, str | None]:
    """Submit a file to the dedicated queue via `lp`. Returns (job_id, error).

    Never retried internally: if lp fails we report the error and the client
    must explicitly retry with the same idempotency key (handled above us).
    """
    # lp(1) semantics (verified against man lp, CUPS 2.4.7, 2026-12-22):
    #   -d destination   printer name      (-i means "modify job X" — NOT this)
    #   -t title         job title
    #   -n N             copies            (-o copies=N also valid; -n preferred)
    #   -o name=value    job options (sides, orientation-requested)
    cmd = ["lp", "-d", destination(), "-t", title[:120]]
    copies = options.get("copies")
    if copies is not None:
        cmd += ["-n", str(int(copies))]
    sides = options.get("sides")
    if sides in SIDES:
        cmd += ["-o", f"sides={sides}"]
    orientation = options.get("orientation")
    if orientation in (3, 4, 5, 6):
        cmd += ["-o", f"orientation-requested={orientation}"]
    cmd.append(path)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              env=_cups_env(), timeout=30)
    except subprocess.TimeoutExpired:
        return None, "lp timed out (30 s); job state unknown — check the queue"
    out = (proc.stdout or "") + (proc.stderr or "")
    m = re.search(r"request id is (\S+)", out)
    if proc.returncode == 0 and m and valid_job(m.group(1)):
        return m.group(1), None
    return None, "CUPS did not confirm submission. Check the queue before retrying."


def submitted_here(job):
    with _db_lock:
        return db().execute(
            "SELECT 1 FROM print_jobs WHERE cups_job=? AND status='submitted' LIMIT 1",
            (job,)).fetchone() is not None


def cups_queue_jobs() -> list[dict]:
    """List jobs in the dedicated queue via lpstat (read-only)."""
    try:
        proc = subprocess.run(["lpstat", "-o", destination()], capture_output=True,
                              text=True, env=_cups_env(), timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        raise HTTPException(503, "CUPS queue timed out")
    if proc.returncode:
        raise HTTPException(503, "CUPS queue unavailable")
    jobs = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and valid_job(parts[0]):
            jobs.append({
                "job": parts[0], "cancelable": submitted_here(parts[0]),
                "user": parts[1],
                "bytes": int(parts[2]) if parts[2].isdigit() else None,
                "when": " ".join(parts[3:]),
            })
    return jobs


def cups_cancel(job: str) -> tuple[bool, str | None]:
    if not valid_job(job) or not submitted_here(job):
        return False, f"invalid job id: {job!r}"
    proc = subprocess.run(["cancel", job], capture_output=True, text=True,
                          env=_cups_env(), timeout=10)
    if proc.returncode == 0:
        return True, None
    return False, (proc.stdout or proc.stderr or "cancel failed").strip()[:200]


# --- printer status (read-only IPP; ink levels are REAL) ----------------------

_status_cache = {}
_STATUS_TTL = 15.0


_status_lock = threading.Lock()


def printer_status(fresh: bool = False) -> dict:
    with _status_lock:
        return _printer_status(fresh)


def _printer_status(fresh: bool) -> dict:
    name = destination()
    now = time.monotonic()
    cached = _status_cache.get(name)
    if not fresh and cached and now - cached[0] < _STATUS_TTL:
        return cached[1]
    try:
        if name not in IPP_HOSTS:
            result = subprocess.run(["lpstat", "-p", name], env=_cups_env(),
                                    capture_output=True, text=True, timeout=5)
            if result.returncode:
                raise RuntimeError("Queue unavailable")
            status = {"source": "cups", "make_and_model": name, "ink": [],
                      "state_text": result.stdout.strip()[:180],
                      "checked_at": dt.datetime.now(dt.UTC).isoformat()}
            _status_cache[name] = (now, status)
            return status
        attrs = ipp_client.get_printer_attributes(IPP_HOSTS[destination()], 631,
                                                  "/ipp/print", timeout=8.0)
        status = ipp_client.printer_status(attrs)
        status["formats"] = ipp_client.texts(attrs, "document-format-supported")
        status["copies_range"] = (ipp_client.ranges(attrs, "copies-supported") or [None])[0]
        status["checked_at"] = dt.datetime.now(dt.UTC).isoformat()
        status["source"] = "printer-ipp-live"
    except Exception as exc:  # printer offline etc. — report honestly
        status = {"state": None, "state_text": "unreachable", "error": str(exc)[:200],
                  "ink": [], "checked_at": dt.datetime.now(dt.UTC).isoformat(),
                  "source": "printer-ipp-live"}
    _status_cache[name] = (now, status)
    return status


# --- scanning (SANE eSCL inside the container) --------------------------------

async def run_scan(source: str, resolution: int, mode: str, fmt: str,
                   pages: int, title: str) -> tuple[str | None, str | None, str | None]:
    """Scan and return (document ID, error, partial-page warning).

    One scanimage invocation per page (ADF feeds the next document each call).
    Multi-page results are merged into a single PDF with pypdf.
    """
    if not ESCL_URL:
        raise HTTPException(409, "No scanner configured")
    if source not in ("Flatbed", "ADF"):
        return None, f"invalid source: {source!r}", None
    if resolution not in (75, 100, 150, 200, 300, 600):
        return None, f"invalid resolution: {resolution}", None
    if mode not in ("Gray", "Color"):
        return None, f"invalid mode: {mode!r}", None
    if fmt not in ALLOWED_SCAN_FORMAT:
        return None, f"invalid format: {fmt!r}", None

    if pages > 1:
        # The dashboard promises a single download. Produce PDF at the scanner
        # rather than decoding multiple high-resolution rasters in memory.
        fmt = "pdf"
    device = f"escl:{ESCL_URL}"
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        tdp = Path(td)
        warning = None
        parts: list[Path] = []
        for page in range(pages):
            out_file = tdp / f"page{page + 1}.{fmt}"
            cmd = ["scanimage", "-d", device,
                   "--format", fmt,
                   "--resolution", str(resolution),
                   "--mode", mode, "--source", source,
                   "--output-file", str(out_file)]
            try:
                proc = await asyncio.to_thread(
                    subprocess.run, cmd, capture_output=True, text=True,
                    timeout=SCAN_TIMEOUT)
            except (subprocess.TimeoutExpired, OSError):
                return None, f"scan failed or timed out after {SCAN_TIMEOUT} s", None
            if proc.returncode != 0 or not out_file.exists() or out_file.stat().st_size == 0:
                err = (proc.stderr or proc.stdout or "scan failed").strip()[:400]
                if page == 0:
                    return None, f"scan failed: {err}", None
                warning = f"Scanner stopped after {page} of {pages} pages"
                break
            parts.append(out_file)
            if len(parts) > 1 and sum(f.stat().st_size for f in parts) > 12 * 1024**2:
                return None, "Combined scan exceeds 12 MiB. Reduce DPI or scan fewer pages.", None
        if not parts:
            return None, "scan produced no output", None

        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        safe_title = re.sub(r"[^A-Za-z0-9._ -]", "_", title)[:80] or "scan"
        doc_id = uuid.uuid4().hex

        final = DOCS / f"{safe_title}-{stamp}-{doc_id}.{fmt}"
        if len(parts) == 1:
            parts[0].replace(final)
        else:
            await asyncio.to_thread(merge_pdf, parts, tdp / "merged.pdf", final)

        with _db_lock, db() as con:
            con.execute(
                "INSERT INTO documents (id, kind, original_name, stored_path, mime, bytes, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (doc_id, "scan", f"{safe_title}.{fmt}", str(final),
                 mimetypes.guess_type(final.name)[0] or "application/octet-stream",
                 final.stat().st_size, time.time()))
            con.commit()
        return doc_id, None, warning


def merge_pdf(parts, temp, final):
    from pypdf import PdfWriter
    with PdfWriter() as writer:
        for page in parts:
            writer.append(str(page))
        writer.write(str(temp))
    temp.replace(final)


class ScanRequest(BaseModel):
    source: str = "Flatbed"
    resolution: int = 150
    mode: str = "Color"
    format: str = "pdf"
    pages: int = Field(1, ge=1, le=20)
    title: str = Field("scan", max_length=80)


class CopyRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=64,
                                pattern=r"^[A-Za-z0-9_.:-]+$")
    source: str = "Flatbed"
    resolution: int = 200
    mode: str = "Color"
    copies: int = Field(1, ge=1, le=99)
    sides: str | None = None


class RetentionRequest(BaseModel):
    days: int = Field(1, ge=1, le=3650)


# --- idempotent submission core ------------------------------------------------

async def submit_document(doc_id: str, title: str, options: dict,
                          idem_key: str) -> dict:
    """Shared print-submission core used by /api/print and /api/copy.

    Idempotency: the key is checked in SQLite BEFORE any lp call; a repeat
    returns the recorded result. No automatic retries anywhere.
    """
    with _db_lock:
        con = db()
        existing = con.execute(
            "SELECT id, cups_job, status, error FROM print_jobs WHERE idempotency_key=?",
            (idem_key,)).fetchone()
        if existing:
            return {"duplicate": True, "job_db_id": existing[0],
                    "cups_job": existing[1], "status": existing[2],
                    "error": existing[3]}
        job_db_id = uuid.uuid4().hex[:12]
        con.execute(
            "INSERT INTO print_jobs (id, document_id, idempotency_key, status, options, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (job_db_id, doc_id, idem_key, "pending", json.dumps({**options, "queue": destination()}), time.time()))
        con.commit()

    doc_row = db().execute("SELECT stored_path FROM documents WHERE id=?",
                           (doc_id,)).fetchone()
    if not doc_row:
        raise HTTPException(404, f"document {doc_id} not found")
    path = doc_row[0]

    try:
        cups_job, error = await asyncio.to_thread(cups_submit, path, title, options)
    except (OSError, ValueError):
        cups_job, error = None, "Submission uncertain. Check the queue."

    status = "submitted" if cups_job else "failed"
    with _db_lock:
        con = db()
        con.execute("UPDATE print_jobs SET cups_job=?, status=?, error=? WHERE id=?",
                    (cups_job, status, error, job_db_id))
        con.commit()
    return {"duplicate": False, "job_db_id": job_db_id, "cups_job": cups_job,
            "status": status, "error": error}


# --- retention -----------------------------------------------------------------

async def retention_loop() -> None:
    """Delete documents older than the configured retention (default 1 d)."""
    while True:
        await asyncio.sleep(6 * 3600)
        try:
            await asyncio.to_thread(run_retention)
        except (OSError, sqlite3.Error, ValueError):
            logging.exception("Scheduled retention failed")


def effective_retention():
    default = os.environ.get("HPC_DOC_RETENTION_DAYS", "1")
    return devices.retention_days(get_setting("retention_days", default))


def run_retention() -> dict:
    days = effective_retention()
    cutoff = time.time() - days * 86400
    removed_files, removed_rows = 0, 0
    with _db_lock:
        con = db()
        rows = con.execute("SELECT id, stored_path FROM documents WHERE created_at < ?",
                           (cutoff,)).fetchall()
        for doc_id, path in rows:
            p = Path(path)
            if p.parent not in (DOCS, UPLOADS) or p.parent.is_symlink() or p.is_symlink():
                continue
            if p.exists():
                try:
                    p.unlink()
                    removed_files += 1
                except OSError:
                    continue
            con.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            removed_rows += 1
        # prune job records older than cutoff too (keep audit trail short)
        con.execute("DELETE FROM print_jobs WHERE created_at < ?", (cutoff,))
        con.commit()
    return {"removed_files": removed_files, "removed_rows": removed_rows,
            "retention_days": days}


# --- app lifecycle --------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    for d in (UPLOADS, DOCS, TMP, DATA / "db"):
        if d.is_symlink():
            raise RuntimeError("Unsafe data directory")
        d.mkdir(parents=True, exist_ok=True)
    expire_phone_files(startup=True)
    task = asyncio.create_task(retention_loop())
    cleanup = asyncio.create_task(phone_cleanup())
    try:
        # Finish initial cleanup before admitting requests or closing the database.
        await asyncio.to_thread(run_retention)
        yield
    finally:
        global _db
        cleanup.cancel()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup
        with suppress(asyncio.CancelledError):
            await task
        with _db_lock:
            if _db is not None:
                _db.close()
                _db = None


app = FastAPI(title="Home Print Center", docs_url=None, redoc_url=None,
              openapi_url=None, lifespan=lifespan)


# --- public endpoints ---------------------------------------------------------------

@app.get("/api/health")
def health() -> Response:
    sock_ok = Path(CUPS_SOCKET).is_socket()
    queue_ok = False
    try:
        proc = subprocess.run(["lpstat", "-p", destination()], capture_output=True,
                              text=True, env=_cups_env(), timeout=5)
        queue_ok = proc.returncode == 0
    except Exception:
        pass
    body = {"ok": sock_ok and queue_ok, "cups_socket": sock_ok,
            "queue_present": queue_ok, "queue": destination()}
    return Response(content=json.dumps(body), media_type="application/json",
                    status_code=200 if body["ok"] else 503)


@app.post("/api/updates/check")
def check_updates():
    return updates.check()


@app.get("/api/devices")
def available_devices():
    return {"queues": QUEUES, "scanner": bool(ESCL_URL),
            "retention": effective_retention()}


@app.get("/api/status")
def status() -> dict:
    return printer_status()


@app.get("/api/queue")
def queue() -> dict:
    return {"queue": destination(), "jobs": cups_queue_jobs()}


@app.post("/api/queue/cancel")
async def queue_cancel(request: Request) -> dict:
    try:
        job = (await request.json())["job"]
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "Missing job")
    if not isinstance(job, str) or not valid_job(job):
        raise HTTPException(400, "Invalid job")
    if not submitted_here(job):
        raise HTTPException(403, "Only jobs submitted here may be cancelled")
    try:
        ok, err = await asyncio.to_thread(cups_cancel, job)
    except (OSError, subprocess.TimeoutExpired):
        raise HTTPException(502, "Cannot confirm cancellation")
    if not ok:
        raise HTTPException(502, "CUPS rejected cancellation")
    return {"ok": ok, "error": err}


app.add_middleware(Guard, queues=QUEUES, upload_limit=MAX_UPLOAD_MB * 1024**2)


def prior(key):
    with _db_lock:
        row = db().execute("SELECT id,cups_job,status,error FROM print_jobs WHERE idempotency_key=?", (key,)).fetchone()
    if row:
        return dict(duplicate=True, job_db_id=row[0], cups_job=row[1], status=row[2], error=row[3])


def check_format(ext, data):
    magic = {".pdf": (b"%PDF-",), ".png": (b"\x89PNG\r\n\x1a\n",),
             ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
             ".tif": (b"II*\0", b"MM\0*"), ".tiff": (b"II*\0", b"MM\0*")}
    if ext == ".txt":
        if b"\0" not in data and not data.lstrip().startswith((b"%!", b"%PDF", b"\x1b")):
            return
    elif data.startswith(magic[ext]):
        return
    raise HTTPException(415, "File does not match its extension")


@app.post("/api/print")
async def print_upload(request: Request):
    key = request.headers.get("X-Idempotency-Key", "")
    if key.startswith("phone-") or not re.fullmatch(r"[A-Za-z0-9_.:-]{8,64}", key):
        raise HTTPException(400, "Send a valid X-Idempotency-Key")
    if previous := prior(key):
        return previous
    async with request.form(max_files=1, max_fields=2, max_part_size=4096) as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(400, "Missing file")
        filename = re.sub(r"[\x00-\x1f\x7f]", "_", upload.filename or "document")
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_PRINT_EXT:
            raise HTTPException(415, "Unsupported file type")
        copies = str(form.get("copies", "1"))
        sides = form.get("sides")
        if not re.fullmatch(r"[1-9][0-9]?", copies) or (sides and sides not in SIDES):
            raise HTTPException(400, "Invalid print options")
        if not upload.size:
            raise HTTPException(400, "Empty file")
        if upload.size > MAX_UPLOAD_MB * 1024**2:
            raise HTTPException(413, "File too large")
        check_format(ext, await upload.read(1024))
        await upload.seek(0)
        doc_id = uuid.uuid4().hex
        dest = UPLOADS / (doc_id + ext)
        with tempfile.NamedTemporaryFile(dir=TMP, delete=False) as tmp:
            staged = Path(tmp.name)
        try:
            with staged.open("wb") as fh:
                while chunk := await upload.read(262144):
                    fh.write(chunk)
            staged.replace(dest)
            with _db_lock, db() as con:
                con.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?)",
                            (doc_id, "upload", filename[:200], str(dest),
                             mimetypes.guess_type(filename)[0], upload.size, time.time()))
        except BaseException:
            staged.unlink(missing_ok=True)
            dest.unlink(missing_ok=True)
            raise
    return await submit_document(doc_id, filename, {"copies": int(copies), "sides": sides}, key)


# Share Sheet uploads create temporary drafts only. No CUPS call is possible
# until the review page sends a separate, explicit confirmation.
DRAFT_TTL = 900
MAX_DRAFTS = 8


def expire_phone_files(startup=False):
    now = time.time()
    for path in TMP.glob("phone-*"):
        if not re.fullmatch(r"phone-[0-9a-f]{32}[.](pdf|part)", path.name):
            continue
        if path.is_symlink():
            continue
        if (startup and path.suffix == ".part") or now - path.stat().st_mtime >= DRAFT_TTL:
            path.unlink(missing_ok=True)


async def phone_cleanup():
    while True:
        await asyncio.sleep(60)
        try:
            expire_phone_files()
        except OSError:
            logging.exception("Phone draft cleanup failed")


def draft_path(uid):
    if not re.fullmatch("[a-f0-9]{32}", uid):
        raise HTTPException(404, "Unknown draft")
    path = TMP / f"phone-{uid}.pdf"
    if path.is_symlink() or not path.is_file() or time.time() - path.stat().st_mtime >= DRAFT_TTL:
        raise HTTPException(410, "Draft expired or discarded. Share the file again.")
    return path


@app.post("/api/iphone")
async def phone_upload(request: Request):
    expire_phone_files()
    if sum(1 for _ in TMP.glob("phone-*.pdf")) >= MAX_DRAFTS:
        raise HTTPException(429, "Discard a draft or wait 15 minutes")
    uid = uuid.uuid4().hex
    draft = TMP / f"phone-{uid}.pdf"
    part = draft.with_suffix(".part")
    size = 0
    try:
        async with asyncio.timeout(120):
            with part.open("xb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD_MB * 1024**2:
                        raise HTTPException(413, "PDF too large")
                    f.write(chunk)
        with part.open("rb") as f:
            check_format(".pdf", f.read(5))
            f.seek(max(0, size - 1024))
            if b"%%EOF" not in f.read():
                raise HTTPException(415, "Incomplete PDF. Use Make PDF before sending.")
        part.replace(draft)
    except TimeoutError:
        raise HTTPException(408, "Upload timed out")
    finally:
        part.unlink(missing_ok=True)
    # Guard checked the Host. The fragment stays out of server access logs.
    return Response(f"http://{request.headers['host']}/#review={uid}", media_type="text/plain")


class PhoneDraft(BaseModel):
    draft: str = Field(pattern="^[a-f0-9]{32}$")


class PhonePrint(PhoneDraft):
    copies: int = Field(ge=1, le=99, strict=True)
    sides: str


@app.get("/api/iphone/{uid}")
async def phone_review(uid: str):
    if previous := prior("phone-" + uid):
        return previous
    info = draft_path(uid).stat()
    return {"status": "ready", "bytes": info.st_size, "expires": info.st_mtime + DRAFT_TTL,
            "queue": destination()}


@app.post("/api/iphone/discard")
async def phone_discard(req: PhoneDraft):
    draft_path(req.draft).unlink()
    return {"status": "discarded"}


@app.post("/api/iphone/confirm")
async def phone_confirm(req: PhonePrint):
    if req.sides not in SIDES:
        raise HTTPException(400, "Invalid sides")
    key = "phone-" + req.draft
    if previous := prior(key):
        return previous
    path = draft_path(req.draft)
    dest = UPLOADS / (req.draft + ".pdf")
    title = "iPhone " + req.draft[:8] + ".pdf"
    path.replace(dest)
    try:
        with _db_lock, db() as con:
            con.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?)",
                        (req.draft, "upload", title, str(dest), "application/pdf",
                         dest.stat().st_size, time.time()))
    except Exception:
        dest.replace(path)
        raise
    return await submit_document(req.draft, title, {"copies": req.copies, "sides": req.sides}, key)


@app.post("/api/scan")
async def scan(request: ScanRequest) -> dict:
    doc, error, warning = await run_scan(request.source, request.resolution, request.mode,
                                         request.format, request.pages, request.title)
    if error:
        raise HTTPException(502, error)
    name = db().execute("SELECT original_name FROM documents WHERE id=?", (doc,)).fetchone()[0]
    return {"ok": True, "name": name, "warning": warning, "download": f"/api/documents/{doc}"}


@app.post("/api/copy")
async def copy(req: CopyRequest) -> dict:
    if req.idempotency_key.startswith("phone-"):
        raise HTTPException(400, "Reserved key")
    if previous := prior(req.idempotency_key):
        return previous
    if req.sides and req.sides not in SIDES:
        raise HTTPException(400, "Invalid sides")
    doc, error, _ = await run_scan(req.source, req.resolution, req.mode, "pdf", 1, "copy")
    if error:
        raise HTTPException(502, error)
    return await submit_document(doc, "Copy", {"copies": req.copies, "sides": req.sides},
                                 req.idempotency_key)


@app.get("/api/documents/{document_id}")
async def get_document(document_id: str):
    with _db_lock:
        row = db().execute("SELECT stored_path,original_name FROM documents WHERE id=?",
                           (document_id,)).fetchone()
    if row:
        path = Path(row[0])
        if path.parent in (DOCS, UPLOADS) and not path.parent.is_symlink() and not path.is_symlink() and path.is_file():
            return FileResponse(path, filename=Path(row[1]).name, media_type="application/octet-stream")
    raise HTTPException(404, "Document not found")


# --- admin endpoints ---------------------------------------------------------------

@app.get("/api/admin/status")
def admin_status() -> dict:
    return printer_status(fresh=True)


@app.get("/api/admin/history")
async def admin_history(limit: int = 100) -> dict:
    with _db_lock:
        rows = db().execute(
            "SELECT d.id, d.kind, d.original_name, d.bytes, d.created_at, "
            "j.cups_job, j.status FROM documents d "
            "LEFT JOIN print_jobs j ON j.document_id = d.id "
            "ORDER BY d.created_at DESC LIMIT ?", (max(1, min(limit, 500)),)).fetchall()
    return {"history": [
        {"id": r[0], "kind": r[1], "name": r[2], "bytes": r[3],
         "created": dt.datetime.fromtimestamp(r[4]).isoformat(),
         "cups_job": r[5], "print_status": r[6]} for r in rows]}


@app.post("/api/admin/retention")
async def admin_retention(req: RetentionRequest) -> dict:
    with _db_lock:
        con = db()
        con.execute("INSERT INTO settings (key, value) VALUES ('retention_days', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(req.days),))
        con.commit()
    return {"ok": True, "retention_days": req.days}


@app.post("/api/admin/cleanup")
def admin_cleanup() -> dict:
    return run_retention()


@app.get("/api/admin/config")
async def admin_config() -> dict:
    return {"queue": destination(), "printer_host": IPP_HOSTS.get(destination()), "escl_url": ESCL_URL,
            "max_upload_mb": MAX_UPLOAD_MB, "scan_timeout_s": SCAN_TIMEOUT,
            "ocr_enabled": False,
            "retention_days": effective_retention()}


# --- static frontend ------------------------------------------------------------------

app.mount("/", StaticFiles(directory=str(Path(__file__).parent / "static"),
                          html=True), name="static")
