#!/usr/bin/env python3
"""
Builds one TV guide with your provider's programme listings AND custom logos.

1. Downloads your provider's guide (xmltv.php) using the IPTV_HOST, IPTV_USER
   and IPTV_PASS secrets.
2. Puts the logo from logos_epg.xml on every matching channel (matched by the
   provider's channel ID, or by channel name).
3. Adds the remaining logo-only channels, so channels without listings still
   get a logo.
4. Writes epg.xml.gz, which the workflow publishes.

Runs on GitHub Actions; only needs Python 3.
"""
import gzip
import io
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

LOGOS_FILE = "logos_epg.xml"
OUT_FILE = "epg.xml.gz"
UA = os.environ.get("IPTV_UA", "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36")


def provider_url():
    if os.environ.get("PROVIDER_EPG"):           # local file or full URL (for testing)
        return os.environ["PROVIDER_EPG"]
    host = os.environ.get("IPTV_HOST", "").strip().rstrip("/")
    user = os.environ.get("IPTV_USER", "").strip()
    pw = os.environ.get("IPTV_PASS", "").strip()
    if not (host and user and pw):
        sys.exit("Missing secrets: set IPTV_HOST, IPTV_USER and IPTV_PASS in the repo settings.")
    if not host.startswith("http"):
        host = "http://" + host
    q = urllib.parse.urlencode({"username": user, "password": pw})
    return f"{host}/xmltv.php?{q}"


def open_provider_guide(src):
    if os.path.exists(src):
        raw = open(src, "rb").read()
    else:
        req = urllib.request.Request(src, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                raw = r.read()
        except Exception as e:                     # never print the URL: it holds the login
            sys.exit(f"Could not download the provider guide ({type(e).__name__}: "
                     f"{getattr(e, 'code', '') or getattr(e, 'reason', '') or e}). "
                     "Check the secrets, or the provider may block GitHub's servers.")
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    if b"<tv" not in raw[:5000]:
        sys.exit("The provider did not return a TV guide (wrong login or no EPG on this account).")
    print(f"Provider guide downloaded: {len(raw) // 1024} KB")
    return io.BytesIO(raw)


def load_logos():
    by_id, by_name, entries = {}, {}, []
    for ch in ET.parse(LOGOS_FILE).getroot().findall("channel"):
        icon = ch.find("icon")
        if icon is None or not icon.get("src"):
            continue
        url, cid = icon.get("src"), ch.get("id", "")
        names = [d.text.strip() for d in ch.findall("display-name") if d.text]
        by_id.setdefault(cid, url)
        for n in names:
            by_name.setdefault(n.lower(), url)
        entries.append((cid, names, url))
    print(f"Logos loaded: {len(entries)} entries")
    return by_id, by_name, entries


def esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def main():
    by_id, by_name, entries = load_logos()
    guide = open_provider_guide(provider_url())

    out = gzip.open(OUT_FILE, "wt", encoding="utf-8")
    out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="my-epg">\n')
    seen_ids, n_chan, n_logo, n_prog = set(), 0, 0, 0
    progs = tempfile.TemporaryFile("w+", encoding="utf-8")   # programmes go after all channels
    for event, el in ET.iterparse(guide, events=("end",)):
        if el.tag == "channel":
            n_chan += 1
            cid = el.get("id", "")
            seen_ids.add(cid)
            names = [d.text.strip() for d in el.findall("display-name") if d.text]
            url = by_id.get(cid) or next((by_name[n.lower()] for n in names
                                          if n.lower() in by_name), None)
            if url:
                for old in el.findall("icon"):
                    el.remove(old)
                ET.SubElement(el, "icon", {"src": url})
                n_logo += 1
            el.tail = "\n"
            out.write("  " + ET.tostring(el, encoding="unicode"))
            el.clear()
        elif el.tag == "programme":
            n_prog += 1
            el.tail = "\n"
            progs.write("  " + ET.tostring(el, encoding="unicode"))
            el.clear()
    # channels the provider guide doesn't have: logo only (matched by ID or name in the app)
    extra = 0
    for cid, names, url in entries:
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        extra += 1
        out.write(f'  <channel id="{esc(cid)}">'
                  + "".join(f"<display-name>{esc(n)}</display-name>" for n in names)
                  + f'<icon src="{esc(url)}"/></channel>\n')
    progs.seek(0)
    while True:
        chunk = progs.read(1 << 20)
        if not chunk:
            break
        out.write(chunk)
    out.write("</tv>\n")
    out.close()
    print(f"Provider channels: {n_chan} (logo added to {n_logo}), programmes: {n_prog}, "
          f"logo-only channels added: {extra}")
    print(f"Wrote {OUT_FILE}: {os.path.getsize(OUT_FILE) // 1024} KB")


if __name__ == "__main__":
    main()
