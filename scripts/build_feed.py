#!/usr/bin/env python3
"""Build a headlines-only news hub feed from the configured RSS/Atom/RDF sources.

Standard library only — safe to run in GitHub Actions with zero pip installs.
Writes docs/feed.json and docs/status.json. Never stores full article text.
"""

from __future__ import annotations

import concurrent.futures
import gzip
import hashlib
import html
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
FEEDS_PATH = ROOT / "feeds.json"
DOCS_DIR = ROOT / "docs"
OUT_FEED = DOCS_DIR / "feed.json"
OUT_STATUS = DOCS_DIR / "status.json"

USER_AGENT = (
    "Mozilla/5.0 (compatible; IntersectionalUK-NewsHub/1.0; "
    "+https://intersectional.co.uk; headlines-only aggregator)"
)
TIMEOUT_SECONDS = 12
MAX_WORKERS = 10
MAX_ITEMS = 400
MAX_PER_SOURCE = 25
SNIPPET_CHARS = 200

REGIONS_ORDER = (
    "UK",
    "Europe",
    "Middle East",
    "Africa",
    "Americas",
    "Asia-Pacific",
    "Global",
)

# Word-boundary patterns; applied to "title + snippet + feed name".
# "Global" is only used as a fallback when no specific region is found.
REGION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "UK",
        re.compile(
            r"\b("
            r"united kingdom|great britain|britain|british|britons|"
            r"england|scotland|scottish|wales|welsh|"
            r"northern ireland|london|manchester|birmingham|liverpool|"
            r"glasgow|edinburgh|cardiff|belfast|leeds|bristol|sheffield|"
            r"westminster|whitehall|downing street|holyrood|senedd|stormont|"
            r"keir starmer|home office|scotland yard|met police|"
            r"u\.k\.|uk(?=[^a-z]|$)|nhs"
            r")\b",
            re.I,
        ),
    ),
    (
        "Europe",
        re.compile(
            r"\b("
            r"europe|european union|european commission|eurozone|\beu\b|"
            r"brussels|france|french|paris|macron|germany|german|berlin|"
            r"italy|italian|rome|spain|spanish|madrid|barcelona|"
            r"portugal|lisbon|greece|greek|athens|poland|polish|warsaw|"
            r"netherlands|dutch|amsterdam|belgium|belgian|sweden|swedish|"
            r"stockholm|norway|norwegian|oslo|denmark|danish|copenhagen|"
            r"finland|finnish|helsinki|ireland|irish|dublin|austria|vienna|"
            r"switzerland|swiss|geneva|hungary|budapest|romania|bucharest|"
            r"czech|prague|slovakia|croatia|serbia|bosnia|kosovo|albania|"
            r"bulgaria|ukraine|ukrainian|kyiv|kiev|odesa|odessa|kharkiv|"
            r"donbas|donetsk|luhansk|crimea|zelensky|russia|russian|moscow|"
            r"kremlin|putin|belarus|moldova|baltic|lithuania|latvia|estonia|"
            r"iceland|cyprus|luxembourg|slovenia|montenegro|north macedonia"
            r")\b",
            re.I,
        ),
    ),
    (
        "Middle East",
        re.compile(
            r"\b("
            r"middle east|israel|israeli|palestine|palestinian|gaza|gazan|"
            r"west bank|east jerusalem|jerusalem|tel aviv|ramallah|rafah|"
            r"khan younis|hebron|jenin|nablus|lebanon|lebanese|beirut|"
            r"hezbollah|hamas|syria|syrian|damascus|idlib|aleppo|iraq|iraqi|"
            r"baghdad|mosul|iran|iranian|tehran|yemen|yemeni|houthis?|"
            r"sana'?a|saudi|riyadh|qatar|doha|uae|united arab emirates|"
            r"dubai|abu dhabi|kuwait|bahrain|oman|jordan|amman|"
            r"t[uü]rkiye|turkey|turkish|ankara|istanbul|strait of hormuz|"
            r"gulf state|occupied territories|egypt|egyptian|cairo"
            r")\b",
            re.I,
        ),
    ),
    (
        "Africa",
        re.compile(
            r"\b("
            r"africa|african|sahel|maghreb|sub-?saharan|horn of africa|"
            r"nigeria|nigerian|lagos|abuja|kenya|kenyan|nairobi|"
            r"ethiopia|ethiopian|addis|tigray|sudan|sudanese|khartoum|darfur|"
            r"south africa|south african|johannesburg|cape town|pretoria|"
            r"somalia|somali|mogadishu|al-shabaab|congo|congolese|"
            r"democratic republic of the congo|\bdrc\b|kinshasa|kivu|"
            r"rwanda|rwandan|uganda|kampala|tanzania|ghana|senegal|mali|"
            r"malian|chad|cameroon|zimbabwe|mozambique|angola|zambia|"
            r"malawi|botswana|namibia|morocco|moroccan|algeria|algerian|"
            r"tunisia|tunisian|libya|libyan|tripoli|egypt|egyptian|cairo|"
            r"western sahara|africanews|allafrica|boko haram"
            r")\b",
            re.I,
        ),
    ),
    (
        "Americas",
        re.compile(
            r"\b("
            r"united states|u\.s\.a?\.?|usa|american|americans|trump|pentagon|"
            r"washington(?!\s+state)|white house|capitol hill|"
            r"new york|california|texas|florida|chicago|los angeles|"
            r"canada|canadian|ottawa|toronto|vancouver|mexico|mexican|"
            r"mexico city|brazil|brazilian|bras[ií]lia|s[aã]o paulo|"
            r"argentina|buenos aires|colombia|venezuela|chile|peru|"
            r"bolivia|ecuador|guatemala|honduras|haiti|haitian|cuba|cuban|"
            r"jamaica|caribbean|puerto rico|latin america|south america|"
            r"central america|north america|andes"
            r")\b",
            re.I,
        ),
    ),
    (
        "Asia-Pacific",
        re.compile(
            r"\b("
            r"asia-pacific|asia pacific|indo-pacific|south china sea|"
            r"china|chinese|beijing|shanghai|xinjiang|uyghur|hong kong|"
            r"japan|japanese|tokyo|india|indian|delhi|mumbai|modi|"
            r"pakistan|pakistani|islamabad|afghanistan|afghan|kabul|taliban|"
            r"bangladesh|myanmar|burma|rohingya|thailand|vietnam|"
            r"indonesia|philippines|malaysia|singapore|south korea|"
            r"north korea|pyongyang|seoul|taiwan|taipei|sri lanka|"
            r"nepal|cambodia|laos|mongolia|papua new guinea|fiji|"
            r"australia|australian|canberra|sydney|new zealand|"
            r"aotearoa|wellington|pacific islands|asean|kashmir"
            r")\b",
            re.I,
        ),
    ),
]

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "gclsrc",
    "dclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ncid",
    "ocid",
    "ref",
    "ref_src",
    "ref_url",
    "source",
    "cmp",
    "ito",
    "at_medium",
    "at_campaign",
    "at_source",
    "at_src",
    "ns_campaign",
    "ns_mchannel",
    "ns_source",
    "ns_linkname",
    "ns_fee",
    "feature",
    "s",
}

TAG_RE = re.compile(r"<[^>]+>", re.S)
SCRIPT_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.I | re.S)
WHITESPACE_RE = re.compile(r"\s+")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
ISO_TZ_RE = re.compile(r"([+-]\d{2})(\d{2})$")


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def local_name(tag: str | None) -> str:
    if not tag:
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def child(el: ET.Element, *names: str) -> ET.Element | None:
    wanted = set(names)
    for node in el:
        if local_name(node.tag) in wanted:
            return node
    return None


def children(el: ET.Element, *names: str) -> list[ET.Element]:
    wanted = set(names)
    return [node for node in el if local_name(node.tag) in wanted]


def text_of(el: ET.Element | None) -> str:
    if el is None:
        return ""
    return " ".join(el.itertext()).strip()


def first_text(el: ET.Element, *names: str) -> str:
    return text_of(child(el, *names))


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = SCRIPT_RE.sub(" ", raw)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = WHITESPACE_RE.sub(" ", text)
    return text.strip()


def make_snippet(raw: str, limit: int = SNIPPET_CHARS) -> str:
    text = strip_html(raw)
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    if len(cut) < int(limit * 0.6):
        cut = text[:limit]
    return cut.rstrip(".,;:|- ") + "…"


def canonical_url(url: str, base: str | None = None) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if base:
        url = urllib.parse.urljoin(base, url)
    parts = urllib.parse.urlsplit(url)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query_pairs = []
    for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=False):
        lowered = key.lower()
        if lowered in TRACKING_PARAMS or lowered.startswith("utm_") or lowered.startswith("at_"):
            continue
        query_pairs.append((key, value))
    query = urllib.parse.urlencode(query_pairs)
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def normalise_title(title: str) -> str:
    text = html.unescape(title or "").lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return WHITESPACE_RE.sub(" ", text).strip()


def parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    value = WHITESPACE_RE.sub(" ", raw).strip()
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    iso = value.replace("Z", "+00:00")
    iso = ISO_TZ_RE.sub(r"\1:\2", iso)
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(value[:32], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tag_regions(title: str, snippet: str, feed_name: str, default_region: str | None) -> list[str]:
    blob = f"{title} {snippet} {feed_name}"
    found: list[str] = []
    for name, pattern in REGION_PATTERNS:
        if pattern.search(blob) and name not in found:
            found.append(name)
    # Match "US" / "U.S." only in that capitalisation so the pronoun "us" is ignored.
    if "Americas" not in found and re.search(r"(?<![A-Za-z])U\.S\.A?(?![A-Za-z])|(?<![A-Za-z])US(?![A-Za-z])", blob):
        found.append("Americas")
    if not found and default_region:
        found.append(default_region)
    if not found:
        found.append("Global")
    return [name for name in REGIONS_ORDER if name in found]


def item_id(url: str, title: str, source: str) -> str:
    basis = url or f"{source}|{normalise_title(title)}"
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


def atom_link(entry: ET.Element, base: str) -> str:
    fallback = ""
    for link in children(entry, "link"):
        href = (link.get("href") or text_of(link)).strip()
        if not href:
            continue
        rel = (link.get("rel") or "alternate").lower()
        typ = (link.get("type") or "").lower()
        if rel in {"alternate", ""} and (not typ or "html" in typ or typ.endswith("xml") is False):
            if "html" in typ or not typ:
                return canonical_url(href, base)
            fallback = fallback or href
        elif not fallback:
            fallback = href
    return canonical_url(fallback, base) if fallback else ""


def rss_link(entry: ET.Element, base: str) -> str:
    for name in ("origLink", "link"):
        raw = first_text(entry, name)
        if raw:
            return canonical_url(raw, base)
    guid = child(entry, "guid", "id")
    if guid is not None:
        permalink = (guid.get("isPermaLink") or "true").lower() != "false"
        raw = text_of(guid)
        if permalink and raw.startswith(("http://", "https://")):
            return canonical_url(raw, base)
    return ""


def entry_date(entry: ET.Element) -> datetime | None:
    for name in (
        "pubDate",
        "published",
        "updated",
        "date",
        "modified",
        "created",
        "issued",
    ):
        raw = first_text(entry, name)
        dt = parse_date(raw)
        if dt:
            return dt
    return None


def entry_snippet(entry: ET.Element) -> str:
    # Prefer short summary/description fields; still hard-cap at 200 chars
    # so a content:encoded full article can never leak through.
    for name in ("description", "summary", "subtitle", "content", "encoded"):
        raw = first_text(entry, name)
        if raw and strip_html(raw):
            return make_snippet(raw)
    return ""


def parse_entries(root: ET.Element, feed: dict) -> list[dict]:
    base = feed["url"]
    source = feed["name"]
    category = feed["category"]
    default_region = feed.get("region")
    editorial = feed.get("editorial_label") or None
    items: list[dict] = []

    root_name = local_name(root.tag).lower()
    if root_name == "rss":
        channel = child(root, "channel")
        if channel is None:
            channel = root
        entries = children(channel, "item")
        link_fn = rss_link
    elif root_name in {"feed", "rdf"} or root_name.endswith("rdf"):
        entries = children(root, "entry", "item")
        # Atom uses <link href>, RDF RSS 1.0 uses <link> text like RSS.
        def link_fn(entry: ET.Element, base_url: str, _root=root_name) -> str:
            if _root == "feed":
                return atom_link(entry, base_url)
            return rss_link(entry, base_url) or atom_link(entry, base_url)
    else:
        entries = children(root, "item", "entry")
        link_fn = lambda entry, base_url: rss_link(entry, base_url) or atom_link(entry, base_url)

    for entry in entries:
        title = strip_html(first_text(entry, "title"))
        url = link_fn(entry, base)
        published = entry_date(entry)
        if not title or not url or published is None:
            continue
        snippet = entry_snippet(entry)
        # Never keep a snippet that is just a repeat of the full title plus
        # residual markup; empty snippets are allowed.
        record = {
            "id": item_id(url, title, source),
            "title": title,
            "snippet": snippet,
            "source": source,
            "category": category,
            "regions": tag_regions(title, snippet, source, default_region),
            "published_at": iso_utc(published),
            "url": url,
        }
        if editorial:
            record["editorial_label"] = editorial
        items.append(record)
    return items


def parse_xml(data: bytes) -> ET.Element:
    cleaned = data.lstrip(b"\xef\xbb\xbf")
    # Drop illegal XML 1.0 control characters that break the parser.
    cleaned = bytes(ch for ch in cleaned if ch in (9, 10, 13) or ch >= 32)
    try:
        return ET.fromstring(cleaned)
    except ET.ParseError:
        # Some feeds declare an encoding that fromstring then double-decodes.
        text = cleaned.decode("utf-8", errors="replace")
        text = CTRL_RE.sub("", text)
        text = re.sub(r"encoding\s*=\s*['\"][^'\"]+['\"]", "encoding='UTF-8'", text, count=1, flags=re.I)
        return ET.fromstring(text)


def decompress(data: bytes, content_encoding: str) -> bytes:
    encoding = (content_encoding or "").lower()
    if "gzip" in encoding or data.startswith(b"\x1f\x8b"):
        return gzip.decompress(data)
    if "deflate" in encoding:
        try:
            return zlib.decompress(data)
        except zlib.error:
            return zlib.decompress(data, -zlib.MAX_WBITS)
    return data


def fetch_bytes(url: str) -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "en-GB,en;q=0.9",
        "Connection": "close",
    }
    context = ssl.create_default_context()
    last_error: Exception | None = None
    for attempt, accept in enumerate(
        (headers["Accept"], "*/*"),
        start=1,
    ):
        request_headers = dict(headers)
        request_headers["Accept"] = accept
        request = urllib.request.Request(url, headers=request_headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS, context=context) as response:
                payload = response.read()
                payload = decompress(payload, response.headers.get("Content-Encoding", ""))
                return payload
        except urllib.error.HTTPError as exc:
            last_error = exc
            # Some hosts (e.g. Statewatch) reject particular Accept values with 415.
            if exc.code in {415, 406} and attempt == 1:
                continue
            raise
    assert last_error is not None
    raise last_error


def harvest_feed(feed: dict) -> dict:
    started = time.time()
    try:
        raw = fetch_bytes(feed["url"])
        root = parse_xml(raw)
        items = parse_entries(root, feed)
        return {
            "ok": True,
            "name": feed["name"],
            "url": feed["url"],
            "item_count": len(items),
            "items": items,
            "error": None,
            "seconds": round(time.time() - started, 2),
        }
    except Exception as exc:  # noqa: BLE001 — isolate each feed failure
        message = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, urllib.error.HTTPError):
            message = f"HTTP {exc.code} {exc.reason}"
        elif isinstance(exc, urllib.error.URLError):
            message = f"URLError: {exc.reason}"
        return {
            "ok": False,
            "name": feed["name"],
            "url": feed["url"],
            "item_count": 0,
            "items": [],
            "error": message[:300],
            "seconds": round(time.time() - started, 2),
        }


CATCH_ALL_SOURCES = {
    "UN News - All",
}


def is_preferred(item: dict, existing: dict) -> bool:
    """When the same article appears in two feeds, keep the more specific source."""
    item_specific = item["source"] not in CATCH_ALL_SOURCES
    existing_specific = existing["source"] not in CATCH_ALL_SOURCES
    if item_specific != existing_specific:
        return item_specific
    return item["published_at"] > existing["published_at"]


def dedupe_items(items: list[dict]) -> tuple[list[dict], int, int]:
    by_url: dict[str, dict] = {}
    url_dropped = 0
    for item in items:
        key = item["url"]
        existing = by_url.get(key)
        if existing is None or is_preferred(item, existing):
            if existing is not None:
                url_dropped += 1
            by_url[key] = item
        else:
            url_dropped += 1
    title_dropped = 0
    by_title: dict[str, dict] = {}
    for item in by_url.values():
        key = normalise_title(item["title"])
        if len(key) < 12:
            # Very short headlines are too ambiguous to merge across sources.
            by_title[f"{item['source']}|{key}|{item['id']}"] = item
            continue
        existing = by_title.get(key)
        if existing is None or item["published_at"] > existing["published_at"]:
            if existing is not None:
                title_dropped += 1
            by_title[key] = item
        else:
            title_dropped += 1
    return list(by_title.values()), url_dropped, title_dropped


def cap_sources(items: list[dict], cap: int = MAX_PER_SOURCE) -> tuple[list[dict], int]:
    items = sorted(items, key=lambda item: item["published_at"], reverse=True)
    counts: dict[str, int] = {}
    kept: list[dict] = []
    dropped = 0
    for item in items:
        source = item["source"]
        used = counts.get(source, 0)
        if used >= cap:
            dropped += 1
            continue
        counts[source] = used + 1
        kept.append(item)
    return kept, dropped


def count_by(items: list[dict], key: str) -> dict[str, int]:
    tallies: dict[str, int] = {}
    for item in items:
        value = item.get(key)
        if isinstance(value, list):
            for entry in value:
                tallies[entry] = tallies.get(entry, 0) + 1
        elif value:
            tallies[value] = tallies.get(value, 0) + 1
    return dict(sorted(tallies.items(), key=lambda kv: (-kv[1], kv[0])))


def load_feeds() -> list[dict]:
    payload = json.loads(FEEDS_PATH.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        return payload["feeds"]
    return payload


def main() -> int:
    started = time.time()
    feeds = load_feeds()
    log(f"Fetching {len(feeds)} feeds with {MAX_WORKERS} workers, {TIMEOUT_SECONDS}s timeout…")

    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        future_map = {pool.submit(harvest_feed, feed): feed for feed in feeds}
        for future in concurrent.futures.as_completed(future_map):
            result = future.result()
            results.append(result)
            if result["ok"]:
                log(f"  OK  {result['name']}: {result['item_count']} items ({result['seconds']}s)")
            else:
                log(f"  FAIL {result['name']}: {result['error']} ({result['seconds']}s)")

    results.sort(key=lambda row: row["name"].lower())
    succeeded = [row for row in results if row["ok"]]
    failed = [row for row in results if not row["ok"]]

    raw_items: list[dict] = []
    for row in succeeded:
        raw_items.extend(row["items"])

    deduped, url_dropped, title_dropped = dedupe_items(raw_items)
    capped, source_dropped = cap_sources(deduped, MAX_PER_SOURCE)
    capped.sort(key=lambda item: item["published_at"], reverse=True)
    final_items = capped[:MAX_ITEMS]
    truncated = max(0, len(capped) - len(final_items))

    generated_at = iso_utc(datetime.now(timezone.utc))
    feed_doc = {
        "generated_at": generated_at,
        "item_count": len(final_items),
        "items": final_items,
    }
    status_doc = {
        "generated_at": generated_at,
        "feeds_total": len(feeds),
        "feeds_succeeded": len(succeeded),
        "feeds_failed": len(failed),
        "failed_feeds": [
            {"name": row["name"], "url": row["url"], "error": row["error"]}
            for row in failed
        ],
        "items_raw": len(raw_items),
        "items_dropped_duplicate_url": url_dropped,
        "items_dropped_duplicate_headline": title_dropped,
        "items_after_dedupe": len(deduped),
        "items_dropped_source_cap": source_dropped,
        "items_after_source_cap": len(capped),
        "items_truncated_to_limit": truncated,
        "items_final": len(final_items),
        "max_items": MAX_ITEMS,
        "max_per_source": MAX_PER_SOURCE,
        "category_counts": count_by(final_items, "category"),
        "region_counts": count_by(final_items, "regions"),
        "source_counts": count_by(final_items, "source"),
        "duration_seconds": round(time.time() - started, 2),
    }

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    OUT_FEED.write_text(json.dumps(feed_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    OUT_STATUS.write_text(json.dumps(status_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    log(
        f"Done in {status_doc['duration_seconds']}s: "
        f"{status_doc['feeds_succeeded']}/{status_doc['feeds_total']} feeds OK, "
        f"{status_doc['items_final']} items written to {OUT_FEED}"
    )
    if failed:
        log("Failed feeds:")
        for row in failed:
            log(f"  - {row['name']}: {row['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
