#!/usr/bin/env python3
"""Check the app, socket and queue without waking the printer."""
import http.client
import socket

conn = http.client.HTTPConnection(socket.gethostbyname(socket.gethostname()), 8084, timeout=7)
try:
    conn.request("GET", "/api/health")
    raise SystemExit(0 if conn.getresponse().status == 200 else 1)
finally:
    conn.close()
