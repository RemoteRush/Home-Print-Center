"""Deployment-owned destinations. Request input can only select an allowed queue."""
from contextvars import ContextVar
import re
from ipaddress import IPv4Address, IPv4Network
from urllib.parse import urlsplit

QUEUE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,126}")


def dashboard_host(address, port):
    if IPv4Address(address) not in IPv4Network("100.64.0.0/10"):
        raise ValueError("Expected a Tailscale IPv4 address")
    if not re.fullmatch("[1-9][0-9]{3,4}", port) or not 1024 <= int(port) <= 65535:
        raise ValueError("Choose an unprivileged TCP port")
    return f"{address}:{port}"


def retention_days(value):
    if not re.fullmatch(r"[1-9][0-9]{0,3}", value) or int(value) > 3650:
        raise ValueError("Retention must be 1 to 3650 days")
    return int(value)


def parse_queues(value):
    names = value.split(",")
    if (len(names) > 32 or len(set(q.lower() for q in names)) != len(names)
            or not all(QUEUE_NAME.fullmatch(q) for q in names)):
        raise ValueError("Choose 1 to 32 distinct CUPS queues")
    return tuple(names)


def private_host(host):
    ip = IPv4Address(host)
    if not any(ip in IPv4Network(n) for n in ("192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8")):
        raise ValueError("Use a private LAN IPv4 address")
    return str(ip)


def scanner_url(value):
    if not value:
        return ""
    endpoint = urlsplit(value)
    if endpoint.scheme not in ("https", "http") or not endpoint.hostname:
        raise ValueError("Use the scanner HTTP or HTTPS origin")
    address = private_host(endpoint.hostname)
    port = endpoint.port
    origin = f"{endpoint.scheme}://{address}" + (f":{port}" if port else "")
    if value not in (origin, origin + "/"):
        raise ValueError("Use only an origin without credentials or a path")
    return origin


def hosts(value, queues):
    result = {}
    for pair in value.split(",") if value else []:
        name, address = pair.split("=")
        if name not in queues or name in result:
            raise ValueError("Unknown or duplicate IPP queue")
        result[name] = private_host(address)
    return result


selected = ContextVar("selected")
