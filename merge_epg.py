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

Channels with no listings from the provider are filled in from free public
guides (Freeview UK, i.mjh.nz AU/NZ, epgshare01), matched by channel name.

Runs on GitHub Actions; only needs Python 3.
"""
import gzip
import io
import re
import time
from datetime import datetime, timedelta, timezone
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

LOGOS_FILE = "logos_epg.xml"
OUT_FILE = "epg.xml.gz"
EPGSHARE = "https://epgshare01.online/epgshare01/epg_ripper_{}.xml.gz"
# (country, url) - checked in this order; the first guide that has a channel wins
SUPPLEMENTS = [
    ("uk", "https://raw.githubusercontent.com/dp247/Freeview-EPG/master/epg.xml"),
    ("uk", EPGSHARE.format("UK1")),
    ("ie", EPGSHARE.format("IE1")),
    ("pl", EPGSHARE.format("PL1")),
    ("au", "https://i.mjh.nz/au/Sydney/epg.xml"),
    ("au", EPGSHARE.format("AU1")),
    ("nz", "https://i.mjh.nz/nz/epg.xml"),
    ("nz", EPGSHARE.format("NZ1")),
    ("us", EPGSHARE.format("US2")),
]
DAYS_AHEAD = 4          # how much of the public guides to copy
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


PREFIX = re.compile(r"^\s*[\[(|]?\s*(UK|GB|IE|IRL|PL|AU|AUS|NZ|US|USA|PAC)\s*[\])|:\-]+\s*", re.I)
QUALITY = re.compile(r"\b(FHD|UHD|HD|SD|4K|HEVC|H\.?265|1080P?|720P?|P50|RAW|VIP|HDR)\b", re.I)
NUMS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
        "seven": "7", "eight": "8", "nine": "9", "ten": "10"}
COUNTRY_OF = {"uk": "uk", "gb": "uk", "ie": "ie", "irl": "ie", "pl": "pl", "au": "au",
              "aus": "au", "nz": "nz", "us": "us", "usa": "us"}


def key(name):
    """'UK: BBC One FHD' and 'BBC One HD' -> 'bbc1'"""
    s = PREFIX.sub("", name or "")
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", s)
    s = QUALITY.sub(" ", s).lower().replace("&", " and ").replace("+", " plus ")
    s = s.translate(str.maketrans("ąćęłńóśźżéáíú", "acelnoszzeaiu"))
    toks = re.findall(r"[a-z0-9]+", s)
    toks = [NUMS.get(t, t) for t in toks]
    if toks and toks[-1] in ("tv", "channel"):
        toks = toks[:-1]
    return "".join(toks)


def country_of(name):
    m = PREFIX.match(name or "")
    return COUNTRY_OF.get(m.group(1).lower()) if m else None


def window_ok(el, now):
    try:
        stop = datetime.strptime(el.get("stop", "")[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        start = datetime.strptime(el.get("start", "")[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return stop > now - timedelta(hours=12) and start < now + timedelta(days=DAYS_AHEAD)


def fetch_guide(url):
    local = os.environ.get("SUPPLEMENT_DIR")
    if local:
        path = os.path.join(local, re.sub(r"[^A-Za-z0-9.]+", "_", url))
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        raw = open(path, "rb").read()
    else:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=300) as r:
            raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return io.BytesIO(raw)


def fill_from_public(missing, progs):
    """missing: {our_channel_id: [names]} with no provider listings.
    Copies programmes from public guides, re-labelled with our channel id."""
    want = {}                                        # (country, key) -> [our ids]
    for cid, names in missing.items():
        for n in names:
            k = key(n)
            if len(k) >= 2:
                want.setdefault((country_of(n), k), set()).add(cid)
    filled, now = set(), datetime.now(timezone.utc)
    for country, url in SUPPLEMENTS:
        todo = {k: ids - filled for k, ids in want.items()
                if k[0] in (country, None) and ids - filled}
        if not todo:
            continue
        by_key = {}
        for (c, k), ids in todo.items():
            by_key.setdefault(k, set()).update(ids)
        try:
            t0 = time.time()
            src = fetch_guide(url)
        except Exception as e:
            print(f"  (skipped {url.rsplit('/', 1)[-1]}: {type(e).__name__})")
            continue
        mapping, copied, got = {}, 0, set()
        for _, el in ET.iterparse(src, events=("end",)):
            if el.tag == "channel":
                for d in el.findall("display-name"):
                    ids = by_key.get(key(d.text))
                    if ids:
                        mapping.setdefault(el.get("id"), set()).update(ids)
                el.clear()
            elif el.tag == "programme":
                ours = mapping.get(el.get("channel"))
                if ours and window_ok(el, now):
                    for cid in ours:
                        el.set("channel", cid)
                        el.tail = "\n"
                        progs.write("  " + ET.tostring(el, encoding="unicode"))
                        copied += 1
                        got.add(cid)
                el.clear()
        filled |= got
        print(f"  {url.rsplit('/', 1)[-1]}: listings for {len(got)} more channels "
              f"({copied} programmes, {time.time() - t0:.0f}s)")
    return filled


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
    has_listings, all_names = set(), {}
    for event, el in ET.iterparse(guide, events=("end",)):
        if el.tag == "channel":
            n_chan += 1
            cid = el.get("id", "")
            seen_ids.add(cid)
            names = [d.text.strip() for d in el.findall("display-name") if d.text]
            all_names.setdefault(cid, []).extend(names)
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
            has_listings.add(el.get("channel", ""))
            el.tail = "\n"
            progs.write("  " + ET.tostring(el, encoding="unicode"))
            el.clear()
    # channels the provider guide doesn't have: logo only (matched by ID or name in the app)
    extra = 0
    for cid, names, url in entries:
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        all_names.setdefault(cid, []).extend(names)
        extra += 1
        out.write(f'  <channel id="{esc(cid)}">'
                  + "".join(f"<display-name>{esc(n)}</display-name>" for n in names)
                  + f'<icon src="{esc(url)}"/></channel>\n')
    for cid, names, _ in entries:                  # logo names = your app's channel names
        if cid in all_names:
            all_names[cid].extend(names)
    missing = {cid: list(dict.fromkeys(n)) for cid, n in all_names.items()
               if cid not in has_listings}
    print(f"Channels without provider listings: {len(missing)} - filling from public guides:")
    filled = fill_from_public(missing, progs)
    print(f"Filled {len(filled)} of them; {len(missing) - len(filled)} still without listings "
          "(mostly event/PPV channels).")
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
