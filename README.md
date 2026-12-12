# my-epg

One TV guide (XMLTV) for Vivate, TiviMate, Televizo or any IPTV app: your provider's channels with
their listings and logos, filled in from free public guides where the provider's listings are missing
or run out. Rebuilt every 2 hours by GitHub Actions.

**Guide link:** `https://raw.githubusercontent.com/Dex1337x/my-epg/epg/epg.xml.gz`

## Where the listings come from

1. Your provider's own guide (secrets `IPTV_HOST`, `IPTV_USER`, `IPTV_PASS`).
2. Logos from `logos_epg.xml`.
3. Free public guides for channels the provider has no (or too short) listings for:
   - UK, Ireland, Poland, Australia, New Zealand and the US from several sources each (Freeview,
     i.mjh.nz, epg.ovh, open-epg, epgshare01), neighbours sharing (UK/IE, AU/NZ).
   - The rest of the world from epgshare01: most of Europe, the Arab world, Israel, Africa (ZA, NG, KE),
     Asia (IN, JP, KR, HK, SG, MY, PH, TH, VN, ID, KZ) and the Americas (CA, MX, BR, AR, CL, CO, PE…).
     A country's guide is downloaded only when your provider has channels marked with that country
     (`DE:`, `|FR|`, `[IT]`, `ES -`, or an id ending `.de`), so runs stay quick.
     In IPTV lists `AR:` means Arabic; Argentina is `ARG:`.
4. Channels still without listings get placeholder blocks with the channel name.

The guide only ever holds your provider's channels, so one link covers every country.
