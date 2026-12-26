"""Minimal IPP client (RFC 8010/8011) — pure standard library, read-only queries.

Used by Home Print Center for:
  * printer state / alerts        (dashboard status)
  * marker-names + marker-levels  (REAL ink levels — never fabricated)
  * document-format-supported     (upload/print capability)

Job submission itself goes through the host CUPS daemon (lp/lpstat) over the
unix socket — this module never talks to the printer directly for jobs, so
there is no path to duplicate submissions.

Wire format (RFC 8010 section 3), tags per RFC 8010 Tables 3-6:
  request:  version(2) operation(2) request-id(4)
            0x01 begin-op-attrs  [attributes]  0x03 end-of-attributes
  attribute: value-tag(1) name-length(2) name(0..n) value-length(2) value
             -- a zero-length name means "additional value of the preceding
                attribute" (multi-valued attributes, e.g. marker-levels).
  tags:     0x10 unsupported  0x12 unknown   0x13 no-value
            0x21 integer      0x22 boolean   0x23 enum
            0x31 dateTime     0x32 resolution 0x33 rangeOfInteger
            0x41 text         0x42 name      0x44 keyword
            0x45 uri          0x47 charset   0x48 naturalLanguage
            0x49 mimeMediaType  (0x4a memberAttrName)
Value tags were tested with CUPS 2.4.7.
"""
from __future__ import annotations

import http.client
import struct
import uuid

IPP_OK = 0x0000

# --- value tags (RFC 8010 Tables 3-6) ---
TAG_UNSUPPORTED = 0x10
TAG_UNKNOWN = 0x12
TAG_NO_VALUE = 0x13
TAG_INTEGER = 0x21
TAG_BOOLEAN = 0x22
TAG_ENUM = 0x23
TAG_DATETIME = 0x31
TAG_RESOLUTION = 0x32
TAG_RANGE = 0x33
TAG_TEXT = 0x41
TAG_NAME = 0x42
TAG_KEYWORD = 0x44
TAG_URI = 0x45
TAG_CHARSET = 0x47
TAG_NATURAL_LANGUAGE = 0x48
TAG_MIME = 0x49


class IppError(Exception):
    pass


def build_get_printer_attributes_request(printer_uri: str) -> bytes:
    """Get-Printer-Attributes (operation 0x000B).

    printer-uri is a REQUIRED operation attribute (RFC 8011 sec 8.3.8);
    validated against ipptool's wire bytes on 2026-12-22.
    """
    out = bytearray()
    out += b"\x01\x01"                                   # version 1.1
    out += struct.pack(">H", 0x000B)                     # Get-Printer-Attributes
    # (RFC 8011 App B: 0x0002=Print-Job, 0x000B=Get-Printer-Attributes —
    #  using 0x0002 here caused client-error-bad-request, 2026-12-22)
    # RFC 8011 requires a positive signed 32-bit request ID.
    out += struct.pack(">I", 1 + uuid.uuid4().int % 0x7FFFFFFF)
    out.append(0x01)                                    # begin operation-attributes group

    def attr(name: str, tag: int, value: bytes) -> None:
        # Every attribute carries value-tag + name-length + name + value-length
        # + value (RFC 8010 Fig 4). name="" (name-length 0) encodes an
        # additional value of the preceding attribute (Fig 5).
        nb = name.encode()
        out.append(tag)
        out.extend(struct.pack(">H", len(nb)))
        out.extend(nb)
        out.extend(struct.pack(">H", len(value)))
        out.extend(value)

    # charset and naturalLanguage are REQUIRED operation attributes.
    attr("attributes-charset", TAG_CHARSET, b"utf-8")
    attr("attributes-natural-language", TAG_NATURAL_LANGUAGE, b"en")
    attr("printer-uri", TAG_URI, printer_uri.encode())
    attr("requested-attributes", TAG_KEYWORD, b"all")
    attr("", TAG_KEYWORD, b"media-col-database")   # additional value, name-length 0
    out.append(0x03)                                    # end-of-attributes-tag
    return bytes(out)


def get_printer_attributes(host: str, port: int = 631, path: str = "/ipp/print",
                           timeout: float = 8.0) -> dict[str, list[tuple[int, bytes]]]:
    """Returns {attribute-name: [(value-tag, value-bytes), ...]}.

    Multi-valued attributes (zero-length names on the wire) are collected
    into the list under the first-seen name.
    """
    printer_uri = f"ipp://{host}:{port}{path}"
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("POST", path, build_get_printer_attributes_request(printer_uri),
                     {"Content-Type": "application/ipp"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise IppError(f"IPP HTTP status {resp.status}")
        data = resp.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise IppError("Oversized IPP response")
    finally:
        conn.close()
    if len(data) < 8:
        raise IppError(f"short IPP response ({len(data)} bytes)")
    _maj, _min, status, _req = struct.unpack(">BBHI", data[:8])
    if status != IPP_OK:
        raise IppError(f"IPP status 0x{status:04x}")
    return _parse(data[8:])


def _parse(data: bytes) -> dict[str, list[tuple[int, bytes]]]:
    out: dict[str, list[tuple[int, bytes]]] = {}
    last_name: str | None = None
    i, n = 0, len(data)
    while i < n:
        tag = data[i]
        i += 1
        if tag == 0x03:
            break
        if tag <= 0x0f:          # delimiter tag (group begin/end, RFC 8010 Tbl 2)
            continue
        if i + 2 > n:
            raise IppError("Truncated attribute")
        name_len = struct.unpack(">H", data[i:i + 2])[0]
        i += 2
        name = data[i:i + name_len].decode("utf-8", "replace")
        i += name_len
        if i + 2 > n:
            raise IppError("Truncated attribute")
        val_len = struct.unpack(">H", data[i:i + 2])[0]
        i += 2
        if i + val_len > n:
            raise IppError("Truncated value")
        value = data[i:i + val_len]
        i += val_len
        if name:
            out[name] = [(tag, value)]
            last_name = name
        elif last_name is not None:
            out[last_name].append((tag, value))
        # zero-length name with no preceding attribute: skip (malformed)
    return out


# --- decoders ---------------------------------------------------------------

def text(attrs: dict, name: str) -> str | None:
    """First text/keyword/name value, or None."""
    for tag, raw in attrs.get(name, []):
        if tag in (TAG_TEXT, TAG_KEYWORD, TAG_NAME):
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw.hex()
    return None


def texts(attrs: dict, name: str) -> list[str]:
    return [raw.decode("utf-8", "replace")
            for tag, raw in attrs.get(name, [])
            if tag in (TAG_TEXT, TAG_KEYWORD, TAG_NAME, TAG_MIME)]


def ranges(attrs: dict, name: str) -> list[tuple[int, int]]:
    """rangeOfInteger values (8 bytes: min, max, both signed BE)."""
    out = []
    for tag, raw in attrs.get(name, []):
        if tag == TAG_RANGE and len(raw) >= 8:
            lo, hi = struct.unpack(">ii", raw[:8])
            out.append((lo, hi))
    return out


def ints(attrs: dict, name: str) -> list[int]:
    """Integer/enum values (4-byte signed BE)."""
    return [struct.unpack(">i", raw[:4])[0]
            for tag, raw in attrs.get(name, [])
            if tag in (TAG_INTEGER, TAG_ENUM) and len(raw) >= 4]


def boolean(attrs: dict, name: str) -> bool | None:
    for tag, raw in attrs.get(name, []):
        if tag == TAG_BOOLEAN and raw:
            return bool(raw[0])
    return None


def resolution(attrs: dict, name: str) -> tuple[int, int] | None:
    """resolution: x-direction(4) y-direction(4) as signed ints."""
    for tag, raw in attrs.get(name, []):
        if tag == TAG_RESOLUTION and len(raw) >= 8:
            return struct.unpack(">ii", raw[:8])
    return None


def ink_levels(attrs: dict) -> list[dict]:
    """Real ink levels: [{'name': 'Color', 'level': 40}, ...].

    Returns [] when the printer reports no markers — never fabricated.
    """
    names = texts(attrs, "marker-names")
    levels = ints(attrs, "marker-levels")
    return [{"name": n, "level": l} for n, l in zip(names, levels)]


def printer_status(attrs: dict) -> dict:
    """Compact status summary for the dashboard."""
    state = ints(attrs, "printer-state")            # 3=idle,4=processing,5=stopped
    return {
        "state": state[0] if state else None,
        "state_text": {3: "idle", 4: "processing", 5: "stopped"}.get(
            state[0] if state else None, "unknown"),
        "state_reasons": texts(attrs, "printer-state-reasons"),
        "accepting_jobs": boolean(attrs, "printer-is-accepting-jobs"),
        "make_and_model": text(attrs, "printer-make-and-model"),
        "ink": ink_levels(attrs),
    }


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 2:
        raise SystemExit("Pass the printer address")
    attrs = get_printer_attributes(sys.argv[1])
    print("== status ==")
    for k, v in printer_status(attrs).items():
        print(f"  {k}: {v}")
    print("== formats ==")
    print(" ", texts(attrs, "document-format-supported")[:6], "...")
    print("== raw dump ==")
    for name in sorted(attrs):
        for tag, raw in attrs[name]:
            print(f"{name}  tag=0x{tag:02x}  len={len(raw)}  raw={raw[:24].hex()}")
