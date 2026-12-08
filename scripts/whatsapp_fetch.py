#!/usr/bin/env python3
"""Download WhatsApp full backups from Nextcloud over WebDAV.

  whatsapp_fetch.py DEST_DIR

For machines that do not run the Nextcloud desktop client. Lists
WA_REMOTE_DIR (a folder of NC_USER's files, e.g. backup/whatsapp/backups) and
downloads the full backups (msgstore.db.crypt15, msgstore-<date>.N.db.crypt15)
whose ETag changed since the last run, keeping the server's modification time.
Incremental backups are not downloaded (whatsapp_decrypt.sh skips them).
Local full backups that are no longer on the server are removed.

Settings: NC_URL, NC_USER, NC_APP_PASSWORD (or NC_PASSWORD), WA_REMOTE_DIR and,
for a self-signed certificate, NC_CERT_SHA256 (see nc_http.py).
"""
import json
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path

import nc_http

FULL_BACKUP = re.compile(r"^msgstore(\.db|-\d{4}-\d{2}-\d{2}\.\d+\.db)\.crypt15$")
NS = {"d": "DAV:"}
PROPFIND = (b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getetag/>'
            b'<d:getlastmodified/><d:getcontentlength/><d:resourcetype/></d:prop></d:propfind>')


def list_remote(url, user, password, remote_dir):
    """Return {name: (href, etag, mtime_epoch)} of the full backups in remote_dir."""
    folder = "/".join(urllib.parse.quote(p) for p in remote_dir.strip("/").split("/"))
    base = f"{url.rstrip('/')}/remote.php/dav/files/{urllib.parse.quote(user)}/{folder}/"
    status, body = nc_http.read("PROPFIND", base, user, password, body=PROPFIND,
                                headers={"Depth": "1", "Content-Type": "application/xml"})
    if status != 207:
        raise RuntimeError(f"WebDAV PROPFIND returned HTTP {status}")
    return parse_listing(body)


def parse_listing(body):
    out = {}
    for resp in ET.fromstring(body).findall("d:response", NS):
        if resp.find(".//d:resourcetype/d:collection", NS) is not None:
            continue
        href = resp.findtext("d:href", namespaces=NS) or ""
        name = urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1])
        if not FULL_BACKUP.match(name):
            continue
        etag = (resp.findtext(".//d:getetag", namespaces=NS) or "").strip('"')
        modified = resp.findtext(".//d:getlastmodified", namespaces=NS)
        mtime = parsedate_to_datetime(modified).timestamp() if modified else None
        out[name] = (href, etag, mtime)
    return out


def download(url, user, password, href, dest, mtime):
    full = urllib.parse.urlunsplit((*urllib.parse.urlsplit(url)[:2], href, "", ""))
    conn, resp = nc_http.request("GET", full, user, password, timeout=300)
    try:
        if resp.status != 200:
            raise RuntimeError(f"WebDAV GET returned HTTP {resp.status}")
        tmp = dest.with_name(dest.name + ".part")
        with open(tmp, "wb") as fh:
            while chunk := resp.read(1 << 20):
                fh.write(chunk)
    finally:
        conn.close()
    os.chmod(tmp, 0o600)
    if mtime:
        os.utime(tmp, (mtime, mtime))
    os.replace(tmp, dest)


def main(argv):
    if len(argv) != 1:
        sys.exit(__doc__)
    dest = Path(argv[0])
    url, user, remote = (os.environ.get(k, "") for k in ("NC_URL", "NC_USER", "WA_REMOTE_DIR"))
    password = os.environ.get("NC_APP_PASSWORD") or os.environ.get("NC_PASSWORD", "")
    if not (url and user and password and remote):
        sys.exit("Set NC_URL, NC_USER, NC_APP_PASSWORD (or NC_PASSWORD) and WA_REMOTE_DIR.")
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    state_file = dest / ".fetch-state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    remote_files = list_remote(url, user, password, remote)
    got = kept = 0
    for name, (href, etag, mtime) in sorted(remote_files.items()):
        target = dest / name
        if state.get(name) == etag and target.exists():
            kept += 1
            continue
        download(url, user, password, href, target, mtime)
        state[name] = etag
        got += 1
    removed = 0
    for local in dest.iterdir():
        if FULL_BACKUP.match(local.name) and local.name not in remote_files:
            local.unlink()
            state.pop(local.name, None)
            removed += 1
    state_file.write_text(json.dumps(state, sort_keys=True))
    print(f"       fetch: {got} downloaded, {kept} unchanged, {removed} removed -> {dest}")


if __name__ == "__main__":
    main(sys.argv[1:])
