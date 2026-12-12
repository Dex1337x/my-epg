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

Channels with no listings from the provider, or whose provider listings run
out within PROVIDER_MIN_HOURS, are filled in from free public guides
(Freeview UK, i.mjh.nz AU/NZ, epgshare01), matched by channel name.
Duplicate channels (same name, different ID) get a copy of the listings, so
the app shows programmes whichever of the two it picks.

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
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

LOGOS_FILE = "logos_epg.xml"
OUT_FILE = "epg.xml.gz"
EPGSHARE = "https://epgshare01.online/epgshare01/epg_ripper_{}.xml.gz"
EPGPW = "https://epg.pw/xmltv/epg_{}.xml.gz"           # epg.pw, updated daily
MJH = "https://i.mjh.nz/{}.xml.gz"                     # i.mjh.nz (Foxtel, Pluto TV, Samsung TV Plus, Plex…)
# open-epg.com asks for at most one download per file per day, so these are kept in a
# daily cache (CACHE_DIR, restored by the workflow) instead of being fetched every run
OPENEPG = "https://www.open-epg.com/files/{}.xml.gz"
CACHE_DIR = os.environ.get("CACHE_DIR", "")
# filler some guides put on dead channels - not real listings
DUMMY = re.compile(r"^\s*(channel no longer available|no information|no epg|to be announced|tba|"
                   r"off air|sendepause|no programme information)\b", re.I)
# (country, url) - checked in this order; the first guide that has a channel wins
SUPPLEMENTS = [
    ("ie", EPGSHARE.format("IE1")),
    ("uk", "https://raw.githubusercontent.com/dp247/Freeview-EPG/master/epg.xml"),
    ("uk", EPGSHARE.format("UK1")),
    ("uk", "https://raw.githubusercontent.com/acidjesuz/EPGTalk/master/UK_guide.xml.gz"),
    ("uk", "https://i.mjh.nz/PlutoTV/gb.xml.gz"),
    ("uk", OPENEPG.format("unitedkingdom")),
    ("pl", EPGSHARE.format("PL1")),
    ("pl", "https://epg.ovh/pltv.xml"),
    ("au", "https://i.mjh.nz/au/Sydney/epg.xml"),
    ("au", EPGSHARE.format("AU1")),
    ("au", OPENEPG.format("australia")),
    ("nz", "https://i.mjh.nz/nz/epg.xml"),
    ("nz", EPGSHARE.format("NZ1")),
    ("nz", "https://i.mjh.nz/SkyGo/epg.xml.gz"),                 # Sky NZ
    ("us", EPGSHARE.format("US2")),
    ("us", EPGSHARE.format("US_SPORTS1")),
    ("us", EPGSHARE.format("US_LOCALS1")),       # local stations, matched by call sign
    ("us", EPGSHARE.format("FANDUEL1")),
    ("any", EPGSHARE.format("RAKUTEN1")),         # free channels in several countries
    # More sources (checked after the ones above; a file that doesn't download is skipped)
    ("ie", EPGPW.format("GB")),
    ("uk", EPGPW.format("GB")),
    ("uk", MJH.format("SamsungTVPlus/gb")), ("uk", MJH.format("Plex/gb")),
    ("au", MJH.format("Foxtel/epg")), ("au", MJH.format("Binge/epg")), ("au", MJH.format("Kayo/epg")),
    ("au", EPGPW.format("AU")), ("au", MJH.format("au/all/epg")), ("nz", EPGPW.format("NZ")), ("nz", MJH.format("nzau/epg")),
    ("us", EPGPW.format("US")), ("us", "https://raw.githubusercontent.com/acidjesuz/EPGTalk/master/US_guide.xml.gz"),
    ("us", MJH.format("PlutoTV/us")), ("us", MJH.format("SamsungTVPlus/us")), ("us", MJH.format("Plex/us")),
    ("us", MJH.format("Roku/all")), ("us", MJH.format("PBS/all")),
    ("any", MJH.format("world/epg")),
]
# The rest of the world (epgshare01, one file or more per country). These are strict: a country's guide is
# downloaded only when the provider has channels marked with that country ("DE:", "|FR|", "[IT]", ".es"),
# and only those channels are filled from it.
WORLD = {
    # Europe
    "de": ["DE1"], "at": ["AT1"], "ch": ["CH1"], "fr": ["FR1"], "be": ["BE2"], "nl": ["NL1"], "lu": ["LU1"],
    "es": ["ES1"], "pt": ["PT1"], "it": ["IT1"], "mt": ["MT1"], "gr": ["GR1"], "cy": ["CY1"], "tr": ["TR1", "TR3"],
    "se": ["SE1"], "no": ["NO1"], "dk": ["DK1"], "fi": ["FI1"], "cz": ["CZ1"], "sk": ["SK1"], "hu": ["HU1"],
    "ro": ["RO1", "RO2"], "bg": ["BG1"], "hr": ["HR1"], "rs": ["RS1"], "ba": ["BA1"], "al": ["AL1"], "ua": ["UA1"],
    "lt": ["LT1"], "lv": ["LV1"],
    # Middle East and Africa
    "arab": ["AE1", "SA2", "ALJAZEERA1"], "il": ["IL1"], "za": ["ZA1"], "ng": ["NG1"], "ke": ["KE1"],
    # Asia
    "in": ["IN1", "IN2", "IN4"], "jp": ["JP1", "JP2"], "kr": ["KR1"], "hk": ["HK1"], "sg": ["SG1"], "my": ["MY1"],
    "ph": ["PH2"], "th": ["TH1"], "vn": ["VN1"], "id": ["ID1"], "kz": ["KZ1"],
    # Americas
    "ca": ["CA2"], "mx": ["MX1"], "br": ["BR1", "BR2"], "ar": ["AR1"], "cl": ["CL1"], "co": ["CO1"], "pe": ["PE1"],
    "ec": ["EC1"], "uy": ["UY1"], "cr": ["CR1"], "pa": ["PA1"], "do": ["DO1"], "jm": ["JM1"],
}
# Beside epgshare01: epg.pw, Pluto TV / Samsung TV Plus (i.mjh.nz) and open-epg.com, where they have the country.
MORE = {
    "de": [EPGPW.format("DE"), MJH.format("PlutoTV/de"), MJH.format("SamsungTVPlus/de"), OPENEPG.format("germany")],
    "at": [OPENEPG.format("austria")],
    "ch": [OPENEPG.format("switzerland")],
    "fr": [EPGPW.format("FR"), MJH.format("PlutoTV/fr"), MJH.format("SamsungTVPlus/fr"), OPENEPG.format("france")],
    "be": [OPENEPG.format("belgium")], "nl": [OPENEPG.format("netherlands")],
    "es": [MJH.format("PlutoTV/es"), MJH.format("SamsungTVPlus/es"), OPENEPG.format("spain")],
    "pt": [OPENEPG.format("portugal")],
    "it": [MJH.format("PlutoTV/it"), MJH.format("SamsungTVPlus/it"), OPENEPG.format("italy")],
    "gr": [OPENEPG.format("greece")], "tr": [OPENEPG.format("turkey")],
    "se": [OPENEPG.format("sweden")],
    "no": [OPENEPG.format("norway")],
    "dk": [OPENEPG.format("denmark")],
    "fi": [OPENEPG.format("finland")],
    "cz": [], "sk": [OPENEPG.format("slovakia")], "hu": [OPENEPG.format("hungary")],
    "ro": [OPENEPG.format("romania")], "bg": [OPENEPG.format("bulgaria")], "hr": [OPENEPG.format("croatia")],
    "rs": [OPENEPG.format("serbia")], "ba": [OPENEPG.format("bosnia")], "al": [OPENEPG.format("albania")],
    "ua": [OPENEPG.format("ukraine")], "lt": [OPENEPG.format("lithuania")], "lv": [OPENEPG.format("latvia")],
    "arab": [], "il": [OPENEPG.format("israel")],
    "za": [EPGPW.format("ZA"), OPENEPG.format("southafrica")],
    "in": [EPGPW.format("IN"), MJH.format("SamsungTVPlus/in"), OPENEPG.format("india")],
    "jp": [EPGPW.format("JP")], "kr": [MJH.format("SamsungTVPlus/kr")], "hk": [EPGPW.format("HK")],
    "sg": [EPGPW.format("SG")], "my": [EPGPW.format("MY")], "ph": [EPGPW.format("PH")],
    "vn": [EPGPW.format("VN")], "id": [EPGPW.format("ID")],
    "tw": [EPGPW.format("TW")], "cn": [EPGPW.format("CN")], "ru": [EPGPW.format("RU"), EPGSHARE.format("viva-russia.ru")],
    "ca": [EPGPW.format("CA"), MJH.format("PlutoTV/ca"), MJH.format("SamsungTVPlus/ca"), OPENEPG.format("canada")],
    "mx": [MJH.format("PlutoTV/mx"), "https://raw.githubusercontent.com/acidjesuz/EPGTalk/master/Latino_guide.xml.gz", OPENEPG.format("mexico")],
    "br": [EPGPW.format("BR"), MJH.format("PlutoTV/br"), MJH.format("SamsungTVPlus/br"), OPENEPG.format("brazil")],
    "ar": [MJH.format("PlutoTV/ar"), OPENEPG.format("argentina")], "cl": [MJH.format("PlutoTV/cl"), OPENEPG.format("chile")],
    "co": [MJH.format("PlutoTV/co"), OPENEPG.format("colombia")], "pe": [MJH.format("PlutoTV/pe"), OPENEPG.format("peru")],
}
WORLD.setdefault("tw", []); WORLD.setdefault("cn", []); WORLD.setdefault("ru", [])
SUPPLEMENTS += [(cc, EPGSHARE.format(f)) for cc, files in WORLD.items() for f in files]
SUPPLEMENTS += [(cc, url) for cc, urls in MORE.items() for url in urls]
# Channels still without listings get placeholder blocks showing the channel name
# (event channels with a title and time in their name get that event).
PLACEHOLDERS = os.environ.get("PLACEHOLDERS", "1") != "0"
BLOCK_HOURS = 3
# a guide for one country may also fill its neighbour's channels
NEIGHBOURS = {"uk": {"uk", "ie"}, "ie": {"ie", "uk"}, "au": {"au", "nz"}, "nz": {"nz", "au"}}
# ex-Yugoslav channels (CineStar, Sport Klub, Arena, Nova, HRT, RTS, BHT…) are shared across the region
NEIGHBOURS.update({cc: {"hr", "rs", "ba"} for cc in ("hr", "rs", "ba")})
# your provider's name -> how public guides call the same channel
ALIASES = {"rtejr": ["rtekidsjr", "rtejunior"], "rtenews": ["rtenewsnow"],
           "tv3ir": ["virginmedia1"], "tv3": ["virginmedia1"], "3e": ["virginmedia2"],
           "utvireland": ["utv"], "rte": ["rte1"], "rtenewsnow": ["rtenews"],
           "virginmedia1": ["tv3"], "cula4": ["cula4"], "oireachtas": ["oireachtastv"],
           # renamed / rebranded UK channels
           "watch": ["w"], "pick": ["skymix"], "h2": ["skyhistory2"], "history": ["skyhistory"],
           "cbsreality": ["cbsjustice"], "truetv": ["trutv"],
           "investigationdiscovery": ["id"], "skydocumentary": ["skydocumentaries"],
           # NZ
           "maori": ["whakaatamaori", "maoritelevision"], "maoritv": ["whakaatamaori"],
           # AU: Fox Sports channel numbers -> names used by the public guides
           "foxsport501": ["foxcricket"], "foxsport502": ["foxleague"],
           "foxsport504": ["foxfooty"], "foxsport507": ["foxsportmore"],
           "foxclassic": ["classics", "foxtelclassics"],
           "abccomedykids": ["abckids", "abcfamily"], "abcme": ["abcentertains"],
           "abcplus": ["abcfamily", "abctvplus"],
           # PL
           "polsatcrimeplusinvestigation": ["cipolsat"], "asta": ["tvasta"],
           # UK Asian channels
           "sab": ["sonysab"], "setmax": ["sonymax"], "sonyentertainment": ["sonytv", "sony"],
           "starplus": ["utsavplus"], "stargold": ["utsavgold"], "starbharat": ["utsavbharat"],
           # UK channels renamed or listed under another name
           "horror": ["legend", "horrorchannel"], "horrorplus1": ["legendplus1"], "horrorchannelplus1": ["legendplus1"],
           "spike": ["5action", "5spike"], "living": ["skywitness"], "livingplus1": ["skywitnessplus1"],
           "tcm": ["tcmmovies"], "tcmmoviesplus1": ["tcmplus1", "tcmmovies1"], "skyweather": ["skynewsweather"],
           "skymoviesshowcase": ["skycinemashowcase", "skycinemapremiere"], "skycinemashowcase": ["skycinemapremiere"],
           "skycinemaanimation": ["skycinemaanimation", "skycinemafamily"], "skyreplay": ["skyreplay"],
           "citv": ["itvxkids", "citv"], "itvxkids": ["citv"], "itvsigned": ["itv1signed"], "eurosport2": ["eurosport2uk"],
           "amc": ["amcuk", "amcbybt"], "fox": ["foxnews"], "e": ["eentertainment", "e!"], "paramountnetwork": ["paramount"],
           "realives": ["reallives"], "hgtv": ["hgtvuk"], "travel": ["travelchanneluk"], "lifetime": ["lifetimeuk"],
           "keepitcountry": ["keepitcountrytv"], "londonlive": ["londonlivetv"], "insight": ["insighttv"],
           "lovenature": ["lovenature4k", "lovenatureuk"], "starjalsha": ["starjalshauk"],
           # AU
           "7news": ["7newsnational", "seven news"], "skynewsextra1": ["skynewsextra"], "foxdocs": ["foxteldocs", "discovery"],
           "cartoonnetwork": ["cartoonnetworkaustralia", "cartoonnetworkau"], "sbsworldwatch": ["sbsworldwatch", "sbsworld"],
           # NZ
           "hbo": ["hbonz", "skyhbo"], "skysportselect": ["skysportselect", "skysport9"]}
DAYS_AHEAD = 4          # how much of the public guides to copy
# provider listings that run out sooner than this are replaced from the public guides
PROVIDER_MIN_HOURS = int(os.environ.get("PROVIDER_MIN_HOURS", "24"))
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


# Country tags in front of provider channel names ("UK: ", "|PL| ", "[DE] ", "FR - ")
PREFIX = re.compile(r"^\s*[\[(|]?\s*(UK|GB|IE|IRL|PL|AU|AUS|NZ|US|USA|PAC|"
                    r"DE|GER|AT|AUT|CH|SUI|FR|FRA|BE|NL|LU|ES|ESP|PT|POR|IT|ITA|MT|GR|CY|TR|TUR|SE|SWE|NO|NOR|DK|"
                    r"DEN|FI|FIN|CZ|SK|HU|RO|BG|HR|CRO|RS|SRB|EXYU|BA|BH|BIH|MNE|CG|SLO|SI|MK|AL|ALB|UA|LT|LV|AR|ARAB|ARABIC|IL|ZA|NG|KE|AFR|"
                    r"IN|IND|JP|KR|HK|SG|MY|PH|TH|VN|ID|KZ|TW|CN|RU|RUS|CA|CAN|MX|MEX|BR|BRA|ARG|CL|CO|PE|EC|UY|CR|PA|DO|JM|LAT|LATAM)"
                    r"\s*[\])|:\-]+\s*", re.I)
QUALITY = re.compile(r"\b(FHD|UHD|HD|SD|4K|HEVC|H\.?265|1080P?|720P?|P50|RAW|VIP|HDR)\b", re.I)
NUMS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
        "seven": "7", "eight": "8", "nine": "9", "ten": "10"}
COUNTRY_OF = {"uk": "uk", "gb": "uk", "ie": "ie", "irl": "ie", "pl": "pl", "au": "au",
              "aus": "au", "nz": "nz", "us": "us", "usa": "us",
              "ger": "de", "aut": "at", "sui": "ch", "fra": "fr", "esp": "es", "por": "pt", "ita": "it",
              "tur": "tr", "swe": "se", "nor": "no", "den": "dk", "fin": "fi", "exyu": "rs", "cro": "hr", "srb": "rs", "bh": "ba", "bih": "ba",
              "mne": "rs", "cg": "rs", "slo": "hr", "si": "hr", "mk": "rs", "alb": "al",
              # in IPTV lists "AR:" is Arabic; Argentina is "ARG"
              "ar": "arab", "arab": "arab", "arabic": "arab", "arg": "ar", "afr": "za",
              "ind": "in", "can": "ca", "mex": "mx", "bra": "br", "rus": "ru", "lat": "mx", "latam": "mx"}
COUNTRY_OF.update({cc: cc for cc in ["de", "at", "ch", "fr", "be", "nl", "lu", "es", "pt", "it", "mt", "gr", "cy",
                                     "tr", "se", "no", "dk", "fi", "cz", "sk", "hu", "ro", "bg", "hr", "rs", "ba",
                                     "al", "ua", "lt", "lv", "il", "za", "ng", "ke", "in", "jp", "kr", "hk", "sg",
                                     "my", "ph", "th", "vn", "id", "kz", "ca", "mx", "br", "cl", "co", "pe", "ec",
                                     "uy", "cr", "pa", "do", "jm", "tw", "cn", "ru"]})


REGIONS = {"lon", "london", "scot", "scotland", "wal", "wales", "ni", "hd", "uhd", "sd",
           "fhd", "east", "west", "eng", "england", "us", "uk", "ie",
           "sydney", "melbourne", "brisbane", "adelaide", "perth", "hobart", "darwin", "canberra",
           "nsw", "vic", "qld", "tas", "act"}
SUFFIX_COUNTRY = {"uk": "uk", "ie": "ie", "pl": "pl", "au": "au", "nz": "nz", "us": "us"}
# channel ids ending ".de", ".fr"… (the world list; ".ar" in ids is Argentina)
SUFFIX_COUNTRY.update({cc: cc for cc in WORLD if len(cc) == 2})
SPELLINGS = [  # (pattern, replacement) on the squashed name, so both sides spell alike
    (r"sports", "sport"), (r"skysp(?:ort)?", "skysport"), (r"mainev(?:ent)?s?", "mainevent"),
    (r"fball", "football"), (r"premierleague", "pl"), (r"skymovies", "skycinema"),
    (r"^uand", ""), (r"^u(?=(dave|gold|alibi|drama|yesterday|eden|w)$)", ""),
    # 'ITVX ITV 1' / 'ITVX CITV' are ITV1 / CITV
    (r"^itvx(?=itv|citv)", ""),
    # 'BBC One 1 HDR 4K' (a 4K copy) is BBC One
    (r"^bbc1\d$", "bbc1"),
    # 'Cartoon Network Australia', 'HBO NZ' as the provider writes them
    (r"(.{4,})(australia|newzealand)$", r"\1"),
]
CALLSIGN = re.compile(r"(?:\(|\b)([KW][A-Z]{2,3})(?:-?(?:DT|TV|LD|CD)(\d?))?(?:\)|\s+TV\b|\s*$|-|\.)")


def key(name):
    """'UK: Sky Sport Main Event FHD' and 'SkySpMainEvHD' -> 'skysportmainevent'"""
    s = PREFIX.sub("", name or "")
    s = re.sub(r"\s{2,}1\s*$", " plus 1", s)            # 'ITV 1  1' is 'ITV 1 +1' with the + lost
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", s)
    s = QUALITY.sub(" ", s).lower().replace("&", " and ").replace("+", " plus ")
    s = unicodedata.normalize("NFKD", s.replace("ł", "l"))     # Māori -> maori, Fabuła -> fabula
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    toks = [NUMS.get(t, t) for t in re.findall(r"[a-z0-9]+", s)]
    if len(toks) > 1:
        toks = [t for t in toks if t not in REGIONS] or toks
    if toks and toks[-1] in ("tv", "channel"):
        toks = toks[:-1]
    k = "".join(toks)
    k = re.sub(r"(hd|uhd|fhd)$", "", k) if len(k) > 5 else k     # 'skypremierehd'
    for pat, rep in SPELLINGS:
        k = re.sub(pat, rep, k)
    return k


def callsign(name):
    """US local stations: 'CBS Boston WBZ TV' / 'WBZ-DT' -> 'cs:wbz'; 'CW 13 (KYUR-DT2)' -> 'cs:kyur-2'"""
    for m in CALLSIGN.finditer(name or ""):
        cs, sub = m.group(1), m.group(2)
        if cs in ("WEST", "WACO", "KIDS", "WILD", "WORLD"):
            continue
        return f"cs:{cs.lower()}" + (f"-{sub}" if sub and sub != "1" else "")
    return None


def keys_of(name, cc=None):
    k = key(name)
    cc = country_of(name) or cc
    out = {k, *ALIASES.get(k, [])} if k else set()
    if "skycinema" in k:                         # 'Sky Movies Drama' is 'Sky Drama' in the guides
        out.add(k.replace("skycinema", "sky"))
    if cc in ("uk", None) and re.match(r"itv(?!\d|be|x|plus|quiz|encore)", k):
        out.add("itv1" + k[3:])                  # 'ITV Granada' is 'ITV1 Granada' in the guides
    if cc == "au":                               # 'FOX Comedy' / 'Movies Family' are Foxtel channels
        if k.startswith("fox") and not k.startswith("foxsport"):
            out.add("foxtel" + k[3:])
            if len(k) >= 6:                      # 'foxcomedy' -> 'comedy', but not 'fox1' -> '1'
                out.add(k[3:])
        if k.startswith("movies"):
            out.add("foxtel" + k)
    cs = callsign(name)
    if cs and cc in ("us", None):
        out.add(cs)
    return {x for x in out if x}


def id_name(cid):
    """'RTE.One.HD.ie' -> 'RTE One HD' (public guides often put the name in the ID)"""
    s = re.sub(r"\.[a-z]{2,3}$", "", cid or "")
    return re.sub(r"[._]+", " ", s.replace("&amp;", "&")).strip()


def camel(s):
    """'9GemSydney' -> '9 Gem Sydney', 'ABCNewsSydney' -> 'ABC News Sydney'"""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s or "")
    return re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", s)


def to_utc(stamp):
    """XMLTV time '20261206131000 +0100' -> aware UTC datetime (None if unreadable)"""
    try:
        d = datetime.strptime((stamp or "")[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    m = re.match(r"\s*([+-])(\d\d):?(\d\d)", stamp[14:])
    if m:
        off = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        d = d - off if m.group(1) == "+" else d + off
    return d.replace(tzinfo=timezone.utc)


def prog_line(el):
    """One programme per line (newlines in descriptions escaped), so lines can be filtered later."""
    el.tail = None
    s = ET.tostring(el, encoding="unicode")
    return "  " + s.replace("\r", "").replace("\n", "&#10;") + "\n"


CHAN_ATTR = re.compile(r' channel="([^"]*)"')


def unesc(s):
    return (s.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">")
             .replace("&amp;", "&"))


def country_of(name):
    m = PREFIX.match(name or "")
    return COUNTRY_OF.get(m.group(1).lower()) if m else None


def window_ok(el, now):
    stop, start = to_utc(el.get("stop")), to_utc(el.get("start"))
    if not (stop and start):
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
        cached = (os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9.]+", "_", url))
                  if CACHE_DIR and url.startswith(OPENEPG.split("{")[0]) else None)
        if cached and os.path.exists(cached):
            raw = open(cached, "rb").read()
        else:
            if cached is None and OPENEPG.split("{")[0] in url:
                raise RuntimeError("no daily cache")     # never fetch open-epg every run
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=300) as r:
                raw = r.read()
            if cached:
                os.makedirs(CACHE_DIR, exist_ok=True)
                open(cached, "wb").write(raw)
    if raw[:2] == b"\x1f\x8b":
        return gzip.GzipFile(fileobj=io.BytesIO(raw))
    return io.BytesIO(raw)


def fill_from_public(missing, progs, hints=None):
    """missing: {our_channel_id: [names]} with no (or too short) provider listings.
    hints: {our_channel_id: extra name to match on, e.g. from the provider's ID}.
    Copies programmes from public guides, re-labelled with our channel id."""
    want = {}                                        # (country, key) -> [our ids]
    hints = hints or {}
    for cid, names in missing.items():
        cc = (next((country_of(n) for n in names if country_of(n)), None)
              or SUFFIX_COUNTRY.get(cid.rsplit(".", 1)[-1].lower()))
        labels = [(n, country_of(n) or cc) for n in names]
        if hints.get(cid):
            labels += [(hints[cid], cc), (camel(hints[cid]), cc)]
        for n, c in labels:
            for k in keys_of(n, c):
                if len(k) >= 2 or (len(k) == 1 and c):     # 'Three' -> '3' is fine within NZ
                    want.setdefault((c, k), set()).add(cid)
    filled, now = set(), datetime.now(timezone.utc)
    for country, url in SUPPLEMENTS:
        ok = ({c for c, _ in want} if country == "any"
              else NEIGHBOURS.get(country, {country}) if country in WORLD
              else NEIGHBOURS.get(country, {country}) | {None})
        todo = {k: ids - filled for k, ids in want.items() if k[0] in ok and ids - filled}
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
        try:
            for _, el in ET.iterparse(src, events=("end",)):
                if el.tag == "channel":
                    labels = [d.text for d in el.findall("display-name") if d.text]
                    labels += [id_name(el.get("id")), camel(id_name(el.get("id")))]
                    ks = {key(lab) for lab in labels}
                    if country in ("us", "any"):
                        ks |= {callsign(lab) for lab in labels + [el.get("id", "")]} - {None}
                    for k in ks:
                        ids = by_key.get(k)
                        if ids:
                            mapping.setdefault(el.get("id"), set()).update(ids)
                    el.clear()
                elif el.tag == "programme":
                    ours = mapping.get(el.get("channel"))
                    if ours and window_ok(el, now) and not DUMMY.match(el.findtext("title") or ""):
                        for cid in ours:
                            el.set("channel", cid)
                            progs.write(prog_line(el))
                            copied += 1
                            got.add(cid)
                    el.clear()
        except (ET.ParseError, EOFError, OSError) as e:   # broken download: keep what was read
            print(f"  ({url.rsplit('/', 1)[-1]} stopped early: {type(e).__name__})")
        filled |= got
        print(f"  {url.rsplit('/', 1)[-1]}: listings for {len(got)} more channels "
              f"({copied} programmes, {time.time() - t0:.0f}s)")
    return filled


EVENT = re.compile(r"\|\s*(?P<title>.+?)\s*\((?P<when>\d{4}-\d{2}-\d{2} \d{2}:\d{2})(?::\d{2})?\)")


def clean_title(name):
    ev = EVENT.search(name)
    if ev:
        return f"{ev.group('title')} (starts {ev.group('when')[11:]} UTC, {ev.group('when')[5:10]})"
    t = re.sub(r"^\s*PRIME\s+US\s*\d*\s*\|", "", name, flags=re.I)
    t = PREFIX.sub("", t)
    t = re.sub(r"\[[^\]]*\]|\((?:Live During Events Only|FHD|HD)\)", " ", t, flags=re.I)
    t = re.sub(r"\b(FHD|UHD|HD|SD|4K|P50|RAW)\b", " ", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" |:-") or name


def placeholders(missing, progs, after=None):
    """Blocks showing the channel name, so the guide never says 'No information'.
    after: {channel: time} - only add blocks after the provider's own listings end."""
    after = after or {}
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start0 = now - timedelta(hours=now.hour % BLOCK_HOURS) - timedelta(hours=12)
    end = now + timedelta(days=DAYS_AHEAD)
    fmt = lambda d: d.strftime("%Y%m%d%H%M%S +0000")
    n = 0
    for cid, names in missing.items():
        name = names[0] if names else cid
        ev = next((EVENT.search(x) for x in names if EVENT.search(x)), None)
        blocks = []
        if ev:                                       # "PRIME US 12| Chelsea vs Liverpool (2026-12-05 11:58:00)"
            try:
                st = datetime.strptime(ev.group("when"), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
                blocks.append((st, st + timedelta(hours=3), ev.group("title"), "Live event"))
            except ValueError:
                ev = None
        t = start0
        title = clean_title(name)
        while t < end:
            t2 = t + timedelta(hours=BLOCK_HOURS)
            if not any(b[0] < t2 and b[1] > t for b in blocks):
                blocks.append((t, t2, title, "No guide listings for this channel."))
            t = t2
        for st, sp, ti, de in sorted(blocks):
            if cid in after:
                if sp <= after[cid]:
                    continue
                st = max(st, after[cid])
            progs.write(f'  <programme start="{fmt(st)}" stop="{fmt(sp)}" channel="{esc(cid)}">'
                        f'<title>{esc(ti)}</title><desc>{esc(de)}</desc></programme>\n')
            n += 1
    return n


def esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


EVENTISH = re.compile(r"Live During|PPV|Event|\||\bDD \d|NATIONAL LEAGUE|Sky Sport\+ \d|Sky Store|"
                      r"FIXTURES|POP UP|Paramount\+ \d|Stan Sport|AFL Live|RUGBY PASS|DAZN|\bVOD\b|PL: PRO ",
                      re.I)


def main():
    by_id, by_name, entries = load_logos()
    guide = open_provider_guide(provider_url())
    now = datetime.now(timezone.utc)
    good_until = now + timedelta(hours=PROVIDER_MIN_HOURS)
    far = now + timedelta(days=365)

    out = gzip.open(OUT_FILE, "wt", encoding="utf-8")
    out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="my-epg">\n')
    seen_ids, n_chan, n_logo, n_prog = set(), 0, 0, 0
    prov = tempfile.TemporaryFile("w+", encoding="utf-8")    # provider programmes
    extra_progs = tempfile.TemporaryFile("w+", encoding="utf-8")   # public guides + placeholders
    prov_end, all_names, provider_ids = {}, {}, set()
    for event, el in ET.iterparse(guide, events=("end",)):
        if el.tag == "channel":
            n_chan += 1
            cid = el.get("id", "")
            seen_ids.add(cid)
            provider_ids.add(cid)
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
            c = el.get("channel", "")
            stop = to_utc(el.get("stop")) or far
            if stop > prov_end.get(c, stop - timedelta(seconds=1)):
                prov_end[c] = stop
            prov.write(prog_line(el))
            el.clear()
    fresh = {c for c, e in prov_end.items() if e >= good_until}
    stale = set(prov_end) - fresh
    print(f"Provider listings: {len(fresh)} channels cover the next {PROVIDER_MIN_HOURS}h, "
          f"{len(stale)} run out sooner (will try the public guides for those)")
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
    all_names = {c: list(dict.fromkeys(n)) for c, n in all_names.items()}
    covered = lambda done: {n for c in done for n in all_names.get(c, [])}
    have = covered(fresh)
    missing = {cid: n for cid, n in all_names.items() if cid not in fresh and cid not in have}
    # also match on the provider's channel ID ('9HD.au' -> '9HD'), but only for our countries,
    # so e.g. 'Super.it' never picks up a Polish channel's listings
    hints = {}
    for c in missing:
        if c not in provider_ids or ":" in c:
            continue
        own = {country_of(n) for n in missing[c]} - {None}
        foreign = any(re.match(r"^\s*[A-Z]{2,4}\s*:", n) and not country_of(n) for n in missing[c])
        cc = SUFFIX_COUNTRY.get(c.rsplit(".", 1)[-1].lower())
        if not foreign and (own or ({cc} if cc else set())):
            hints[c] = id_name(c)
    print(f"Channels needing listings: {len(missing)} - filling from public guides:")
    filled = fill_from_public(missing, extra_progs, hints)
    print(f"Filled {len(filled)} of them.")

    # same channel name on two IDs: give the empty one a copy of the listings
    owner = {}
    for c in [*sorted(fresh), *sorted(filled)]:
        for n in all_names.get(c, []):
            owner.setdefault(n, c)
    twins = {}
    for c, names in all_names.items():
        if c in fresh or c in filled:
            continue
        src = next((owner[n] for n in names if owner.get(n, c) != c), None)
        if src:
            twins[c] = src
    copies = {}
    for c, src in twins.items():
        copies.setdefault(src, []).append(c)
    drop = stale & (filled | set(twins))           # provider's short listings replaced
    print(f"Duplicate channels given a copy of the listings: {len(twins)}; "
          f"short provider listings replaced: {len(drop)}")

    rest = {c: n for c, n in missing.items() if c not in filled and c not in twins}
    if PLACEHOLDERS:
        after = {c: prov_end[c] for c in rest if c in stale}
        print(f"Placeholder listings added for {len(rest)} channels "
              f"({placeholders(rest, extra_progs, after)} blocks).")
    # names still without real listings, for checking the matching in the log
    unmatched = sorted({n for c in rest if c not in stale for n in all_names[c][:1]
                        if country_of(n) in ("uk", "ie", "pl", "au", "nz") and not EVENTISH.search(n)})
    if unmatched:
        print(f"Still no listings for {len(unmatched)} UK/IE/PL/AU/NZ channels: " + " ; ".join(unmatched[:400]))

    n_out = 0
    for f, is_prov in ((prov, True), (extra_progs, False)):
        f.seek(0)
        for line in f:
            m = CHAN_ATTR.search(line)
            ch = unesc(m.group(1)) if m else ""
            if is_prov and ch in drop:
                continue
            out.write(line)
            n_out += 1
            for twin in copies.get(ch, ()):
                out.write(line.replace(m.group(0), f' channel="{esc(twin)}"', 1))
                n_out += 1
    out.write("</tv>\n")
    out.close()
    print(f"Provider channels: {n_chan} (logo added to {n_logo}), programmes: {n_prog}, "
          f"logo-only channels added: {extra}, programmes written: {n_out}")
    print(f"Wrote {OUT_FILE}: {os.path.getsize(OUT_FILE) // 1024} KB")


if __name__ == "__main__":
    main()
