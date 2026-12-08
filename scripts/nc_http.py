"""Minimal HTTPS client for a home Nextcloud, with certificate pinning.

A LAN Nextcloud often has a self-signed certificate and is reached by IP, so
normal verification fails. Set NC_CERT_SHA256 to the SHA-256 fingerprint of
the server certificate (`openssl x509 -noout -fingerprint -sha256`) to accept
exactly that certificate; NC_INSECURE=1 disables verification (not
recommended). With neither, the system trust store is used.
"""
import base64
import hashlib
import http.client
import os
import ssl
import urllib.parse


class PinError(Exception):
    pass


def _context():
    pin = os.environ.get("NC_CERT_SHA256", "").replace(":", "").strip().lower()
    if pin or os.environ.get("NC_INSECURE") == "1":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # checked against the pin below
        return ctx, pin
    return ssl.create_default_context(), ""


def request(method, url, user, password, headers=None, body=None, timeout=60):
    """Return (connection, response). The caller reads the response and closes the connection."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https":
        raise ValueError("Nextcloud URL must use https")
    ctx, pin = _context()
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, context=ctx, timeout=timeout)
    conn.connect()
    if pin:
        der = conn.sock.getpeercert(binary_form=True)
        if hashlib.sha256(der).hexdigest() != pin:
            conn.close()
            raise PinError("Nextcloud certificate does not match NC_CERT_SHA256")
    h = {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}
    h.update(headers or {})
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    conn.request(method, path, body=body, headers=h)
    return conn, conn.getresponse()


def read(method, url, user, password, **kw):
    """Request and return (status, body bytes)."""
    conn, resp = request(method, url, user, password, **kw)
    try:
        return resp.status, resp.read()
    finally:
        conn.close()
