#!/usr/bin/env python3
"""Build the phone -> name map used to name WhatsApp chats.

  whatsapp_contacts.py OUT_JSON [VCF_FILE ...]

Sources, in priority order (the first name found for a number wins):
  1. Nextcloud address books over CardDAV, when NC_URL, NC_USER and
     NC_APP_PASSWORD are set (use a Nextcloud app password, not the login one).
  2. Any vCard files given on the command line (e.g. a phone contacts backup).

Numbers are normalised to international format without "+", as WhatsApp
stores them. Numbers without a country code get WA_DEFAULT_CC (default 34).
Only names and numbers are kept; the output is written with mode 600.
Nothing about the contacts is printed, only counts.
"""
import base64
import json
import os
import quopri
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

DEFAULT_CC = os.environ.get("WA_DEFAULT_CC", "34")


def normalise(number, cc=DEFAULT_CC):
    raw = number.strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None
    if raw.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif cc and not digits.startswith(cc) and len(digits) <= 10:
        digits = cc + digits.lstrip("0")
    return digits if 8 <= len(digits) <= 15 else None


def unfold(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n[ \t]", "", text)            # RFC 6350 line folding
    lines, acc = [], None
    for line in text.split("\n"):
        if acc is not None:                        # continuation of a quoted-printable value
            acc += line
        else:
            acc = line
        head = acc.split(":", 1)[0].upper()
        if "QUOTED-PRINTABLE" in head and acc.endswith("="):
            acc = acc[:-1]                         # vCard 2.1 soft line break
            continue
        lines.append(acc)
        acc = None
    if acc is not None:
        lines.append(acc)
    return "\n".join(lines)


def decode_value(params, value):
    params_u = params.upper()
    if "QUOTED-PRINTABLE" in params_u:
        charset = re.search(r"CHARSET=([\w-]+)", params, re.I)
        raw = quopri.decodestring(value.encode("latin-1", "replace"))
        return raw.decode(charset.group(1) if charset else "utf-8", "replace")
    return value.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ")


def parse_vcards(text):
    """Yield (name, [numbers]) for each vCard."""
    for block in re.findall(r"BEGIN:VCARD(.*?)END:VCARD", unfold(text), re.S | re.I):
        fn = n = None
        tels = []
        for line in block.split("\n"):
            if ":" not in line:
                continue
            head, value = line.split(":", 1)
            prop, _, params = head.partition(";")
            prop = prop.split(".")[-1].upper()  # item1.TEL -> TEL
            if prop == "FN":
                fn = decode_value(params, value).strip()
            elif prop == "N":
                parts = [p.strip() for p in decode_value(params, value).split(";")]
                n = " ".join(p for p in (parts[1:2] + parts[0:1]) if p)
            elif prop == "TEL":
                tels.append(value.replace("tel:", ""))
        name = fn or n
        if name and tels:
            yield name, tels


def carddav_exports(url, user, password, timeout=60):
    """Yield the vCard export of every address book of the user."""
    auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    home = f"{url.rstrip('/')}/remote.php/dav/addressbooks/users/{urllib.parse.quote(user)}/"
    req = urllib.request.Request(home, method="PROPFIND", headers={
        "Authorization": auth, "Depth": "1", "Content-Type": "application/xml"},
        data=b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        tree = ET.fromstring(r.read())
    ns = {"d": "DAV:", "card": "urn:ietf:params:xml:ns:carddav"}
    base = urllib.parse.urlsplit(url)
    for resp in tree.findall("d:response", ns):
        if resp.find(".//d:resourcetype/card:addressbook", ns) is None:
            continue
        href = resp.findtext("d:href", namespaces=ns)
        export = urllib.parse.urlunsplit((base.scheme, base.netloc, href, "export", ""))
        with urllib.request.urlopen(urllib.request.Request(export, headers={"Authorization": auth}),
                                    timeout=timeout) as r:
            yield r.read().decode("utf-8", "replace")


def main(argv):
    if not argv:
        sys.exit(__doc__)
    out, files = Path(argv[0]), argv[1:]
    texts = []
    url, user, pw = (os.environ.get(k, "") for k in ("NC_URL", "NC_USER", "NC_APP_PASSWORD"))
    books = 0
    if url and user and pw:
        for t in carddav_exports(url, user, pw):
            texts.append(t)
            books += 1
    for f in files:
        texts.append(Path(f).read_text(encoding="utf-8", errors="replace"))
    if not texts:
        sys.exit("No contact source: set NC_URL/NC_USER/NC_APP_PASSWORD or pass vCard files.")
    mapping, cards = {}, 0
    for t in texts:
        for name, tels in parse_vcards(t):
            cards += 1
            for tel in tels:
                num = normalise(tel)
                if num and num not in mapping:
                    mapping[num] = name
    tmp = out.with_suffix(".tmp")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(mapping, fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, out)
    print(f"       contacts: {books} CardDAV address book(s), {len(files)} file(s), "
          f"{cards} cards, {len(mapping)} numbers -> {out}")


if __name__ == "__main__":
    main(sys.argv[1:])
