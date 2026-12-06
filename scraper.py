import gzip
import json
import os
import re
import shutil
import ssl
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import trafilatura
from bs4 import BeautifulSoup
from youtube_transcript_api import YouTubeTranscriptApi

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "data.json")

MAX_CHARS = 1200
MAX_ITEMS_PER_SOURCE = 3
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = "gemini-3.6-flash"

GEMINI_ERRORS = []
GEMINI_REWRITTEN_COUNT = 0

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

MAIN_HOME_LINKS = [
    {
        "id": "psrs_vacancies",
        "name": "PSRS (Ajira) - Vacancies",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/archive?type=vacancies",
        "type": "html",
    },
    {
        "id": "psrs_interviews",
        "name": "PSRS (Ajira) - Interviews",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/archive?type=interviews",
        "type": "html",
    },
    {
        "id": "psrs_placements",
        "name": "PSRS (Ajira) - Placements",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/archive?type=placements",
        "type": "html",
    },
    {
        "id": "heslb",
        "name": "HESLB",
        "category": "Education",
        "url": "https://www.heslb.go.tz/news/",
        "type": "html",
    },
    {
        "id": "necta",
        "name": "NECTA",
        "category": "Education",
        "url": "https://www.necta.go.tz/news/all",
        "type": "html",
    },
    {
        "id": "tcu",
        "name": "TCU",
        "category": "Education",
        "url": "https://tcu.go.tz/news-centre/public-notices",
        "type": "html",
    },
    {
        "id": "tbc",
        "name": "TBC Tanzania",
        "category": "News & Media",
        "url": "https://www.tbc.go.tz/",
        "type": "html",
    },
    {
        "id": "bbc",
        "name": "BBC News Swahili",
        "category": "News & Media",
        "url": "https://feeds.bbci.co.uk/swahili/rss.xml",
        "type": "rss",
    },
    {
        "id": "aljazeera",
        "name": "Al Jazeera",
        "category": "News & Media",
        "url": "https://www.aljazeera.com/xml/rss/all.xml",
        "type": "rss",
    },
]

LIVE_FOOTBALL_LEAGUES = [
    {"code": "eng.1", "name": "Premier League"},
    {"code": "uefa.champions", "name": "UEFA Champions League"},
    {"code": "esp.1", "name": "LaLiga"},
    {"code": "ita.1", "name": "Serie A"},
    {"code": "ger.1", "name": "Bundesliga"},
    {"code": "fra.1", "name": "Ligue 1"},
    {"code": "caf.champions", "name": "CAF Champions League"},
]

PRIORITY_KEYWORDS = [
    "matokeo", "mtihani", "mitihani", "necta", "psle", "csee", "acsee", "ftna",
    "uchaguzi", "selection", "udahili", "admission", "tcu", "nactvet",
    "heslb", "mkopo", "loan", "nafasi", "chuo", "kidato", "ajira", "usaili",
    "kuitwa", "mwito", "interview", "vacancy", "placement", "kupangiwa",
    "simba", "yanga", "young africans", "azam", "taifa stars", "mpira",
    "ligi", "nbc premier", "caf", "champions league", "goli", "bao",
    "ushindi", "sare", "kipigo", "mechi", "sports", "football", "soka",
    "rais", "hotuba", "waziri", "waziri mkuu", "makamu wa rais",
    "bunge", "ikulu", "tamko", "maagizo", "uzinduzi", "speech", "president",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "application/rss+xml, application/atom+xml, application/xml, "
        "text/xml, text/html, application/xhtml+xml;q=0.9, */*;q=0.8"
    ),
    "Accept-Language": "sw-TZ,sw;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
}

_gemini_client = None


def get_gemini_client():
    global _gemini_client
    if not GEMINI_API_KEY or genai is None:
        return None
    if _gemini_client is None:
        _gemini_client = genai.Client(api_key=GEMINI_API_KEY)
    return _gemini_client


def load_previous_data():
    if not os.path.exists(DATA_FILE):
        return {"new_updates": []}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"new_updates": []}


def save_json_atomic(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".data_", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        shutil.move(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def fetch_url(url, timeout=18):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        raw = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw.decode("utf-8", errors="ignore")


def normalize_url(url):
    parsed = urlparse(url)
    clean_path = parsed.path.rstrip("/") or "/"
    query_pairs = sorted(
        (k, v)
        for k, vals in parse_qs(parsed.query, keep_blank_values=False).items()
        if not k.lower().startswith(("utm_", "fbclid", "gclid"))
        for v in vals
    )
    clean_query = urlencode(query_pairs)
    return urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        clean_path,
        "",
        clean_query,
        "",
    ))


def base_domain(host):
    parts = (host or "").lower().split(".")
    if len(parts) >= 3 and parts[-2] in ("go", "co", "or", "ac"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else (host or "").lower()


def parse_date(date_str):
    if not date_str:
        return None
    s = date_str.strip()
    try:
        dt = parsedate_to_datetime(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", s)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def summarize_text_short(text, max_len=350):
    cleaned = " ".join((text or "").split()).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rsplit(" ", 1)[0].strip() + "..."


def extract_youtube_id(url):
    if not url:
        return None
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        return vid or None
    if "youtube.com" in host:
        if parsed.path == "/watch":
            return parse_qs(parsed.query).get("v", [None])[0]
        for prefix in ("/shorts/", "/live/", "/embed/"):
            if parsed.path.startswith(prefix):
                return parsed.path[len(prefix):].split("/")[0] or None
    return None


def transcribe_youtube(video_id):
    if not video_id:
        return ""
    try:
        ytt_api = YouTubeTranscriptApi()
        fetched = ytt_api.fetch(video_id, languages=["sw", "en"])
        raw_items = fetched.to_raw_data() if hasattr(fetched, "to_raw_data") else list(fetched)
        parts = []
        for seg in raw_items:
            txt = (seg.get("text") if isinstance(seg, dict) else getattr(seg, "text", "")) or ""
            txt = " ".join(txt.replace("\n", " ").split()).strip()
            if txt:
                parts.append(txt)
        return " ".join(parts)
    except Exception:
        return ""


def build_video_context(title, channel_name, transcript="", raw_description=""):
    if transcript:
        return f"Video captions from {channel_name} (topic: {title}): {summarize_text_short(transcript, max_len=650)}"
    if raw_description:
        return f"Video details from {channel_name} (topic: {title}): {summarize_text_short(raw_description, max_len=400)}"
    return f"Video release on {channel_name} covering: {title}"


def pick_best_image(soup, base_url):
    if not soup:
        return ""
    for meta_key in ("og:image", "twitter:image"):
        tag = soup.find("meta", property=meta_key) or soup.find("meta", attrs={"name": meta_key})
        if tag and tag.get("content"):
            img_url = urljoin(base_url, tag["content"].strip())
            if img_url.startswith("http"):
                return img_url

    bad_tokens = ("logo", "icon", "sprite", "avatar", "banner-ad", "flag", "svg")
    for img in soup.find_all("img", src=True):
        src = img.get("src", "").strip()
        if not src or src.startswith("data:"):
            continue
        full_src = urljoin(base_url, src)
        lower = full_src.lower()
        if any(tok in lower for tok in bad_tokens):
            continue
        if full_src.startswith("http"):
            return full_src
    return ""


def extract_page_content(url, html_raw=None, soup=None, title="", source_name="", fallback_desc="", fallback_image=""):
    """Extracts text and image from a single URL without following child links."""
    vid = extract_youtube_id(url)
    if vid:
        yt_thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        transcript = transcribe_youtube(vid)
        context = build_video_context(title, source_name, transcript, fallback_desc)
        return context, yt_thumb

    if url.lower().endswith(".pdf"):
        return (
            f"Official public notice/document ({title}) from {source_name}. "
            f"{summarize_text_short(fallback_desc, max_len=500)}"
        ).strip(), fallback_image

    try:
        if html_raw is None:
            html_raw = fetch_url(url)
        if soup is None:
            soup = BeautifulSoup(html_raw, "html.parser")

        image_url = pick_best_image(soup, url) or fallback_image
        extracted = trafilatura.extract(html_raw, include_comments=False, include_tables=True) or ""
        paragraphs = [p.strip() for p in extracted.splitlines() if len(p.strip()) > 20]
        joined = "\n\n".join(paragraphs)

        if not joined:
            body_copy = BeautifulSoup(str(soup), "html.parser")
            for tag in body_copy(["nav", "header", "footer", "aside", "script", "style", "noscript"]):
                tag.decompose()
            joined = summarize_text_short(body_copy.get_text(" ", strip=True), max_len=MAX_CHARS)

        if not joined:
            joined = fallback_desc or title
        elif len(joined) > MAX_CHARS:
            joined = joined[:MAX_CHARS].rsplit(" ", 1)[0].strip() + "..."

        return joined, image_url
    except Exception:
        return fallback_desc or title, fallback_image


def discover_content_links(soup, home_url, max_links=MAX_ITEMS_PER_SOURCE):
    """Collects up to `max_links` latest content links inside the home page's content area."""
    if not soup:
        return []

    home_norm = normalize_url(home_url)
    home_host = urlparse(home_url).netloc.lower()
    home_base = base_domain(home_host)

    container = (
        soup.find("main")
        or soup.find("article")
        or soup.find(
            "div",
            class_=re.compile(r"(entry-content|post-content|news|announcements|content|structItem|archive|table)", re.I),
        )
        or soup
    )

    skip_schemes = ("#", "javascript:", "mailto:", "tel:")
    skip_words = ("login", "register", "signup", "privacy", "terms", "contact", "about", "faq")

    discovered = []
    seen = {home_norm}

    for a in container.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.lower().startswith(skip_schemes):
            continue

        link_text = " ".join(a.get_text(" ", strip=True).split()).strip()
        if len(link_text) < 6:
            continue

        full_url = urljoin(home_url, href)
        norm_link = normalize_url(full_url)
        if norm_link in seen:
            continue

        parsed = urlparse(full_url)
        if parsed.scheme.lower() not in ("http", "https"):
            continue

        lower_path = parsed.path.lower()
        if any(w in lower_path for w in skip_words):
            continue

        target_host = parsed.netloc.lower()
        if base_domain(target_host) != home_base and not lower_path.endswith(".pdf"):
            continue

        seen.add(norm_link)
        parent = a.find_parent(["article", "li", "div", "tr"])
        parent_text = " ".join(parent.get_text(" ", strip=True).split()) if parent else ""
        context = parent_text.replace(link_text, "", 1).strip(" :-|")
        local_img = pick_best_image(parent, home_url) if parent else ""

        discovered.append({
            "raw_title": link_text,
            "link": norm_link,
            "full_url": full_url,
            "context": context,
            "local_img": local_img,
        })

        if len(discovered) >= max_links:
            break

    return discovered


def replan_with_gemini(raw_title, raw_content, source_name, category):
    """Uses Gemini strictly to replan and rewrite post content."""
    global GEMINI_REWRITTEN_COUNT
    client = get_gemini_client()
    fallback_heading = f"{category} Update: {raw_title}"
    fallback_body = summarize_text_short(raw_content or raw_title, max_len=450)

    if not client:
        if not GEMINI_API_KEY:
            GEMINI_ERRORS.append("GEMINI_API_KEY is missing or empty")
        return fallback_heading, fallback_body

    source_snippet = (raw_content or raw_title or "").strip()
    if not source_snippet:
        return fallback_heading, fallback_body

    prompt = (
        "You are an independent news & education blog editor.\n"
        "Replan and rewrite the public update below into an original, reader-friendly blog post.\n"
        "Rules:\n"
        "- Write a fresh, clear blog headline (do NOT copy the original title word-for-word).\n"
        "- Write 1 to 2 clear paragraphs summarizing the key public announcement or news story.\n"
        "- Stick strictly to the facts provided; do not invent dates, numbers, or claims.\n"
        "- Write in natural Swahili if the source text is mostly Swahili, otherwise natural English.\n\n"
        f"Source: {source_name} ({category})\n"
        f"Original Title: {raw_title}\n"
        f"Extracted Details:\n{source_snippet[:1400]}"
    )

    schema = {
        "type": "OBJECT",
        "properties": {
            "heading": {"type": "STRING"},
            "body": {"type": "STRING"},
        },
        "required": ["heading", "body"],
    }

    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
            ),
        )
        parsed = json.loads((resp.text or "{}").strip())
        new_h = " ".join(str(parsed.get("heading") or "").split()).strip()
        new_b = str(parsed.get("body") or "").strip()

        if new_h and new_b:
            GEMINI_REWRITTEN_COUNT += 1
            return new_h, new_b

        GEMINI_ERRORS.append(f"Empty fields returned for '{raw_title[:40]}'")
        return fallback_heading, fallback_body
    except Exception as e:
        GEMINI_ERRORS.append(f"RewriteError ({GEMINI_MODEL}): {type(e).__name__}: {str(e)[:160]}")
        return fallback_heading, fallback_body


def score_priority(heading, body, category):
    text_blob = f"{heading} {body}".lower()
    score = 0
    matched_tags = []

    for kw in PRIORITY_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"\b", text_blob):
            score += 10
            matched_tags.append(kw)

    if category in ("Education", "Jobs & Career"):
        score += 4

    return score, matched_tags[:4]


def process_rss_home_link(home_cfg):
    """Fetches an RSS/Atom feed as the main home link and returns up to MAX_ITEMS_PER_SOURCE items."""
    home_url = home_cfg["url"]
    source_name = home_cfg["name"]
    category = home_cfg["category"]
    home_norm = normalize_url(home_url)

    xml_text = fetch_url(home_url)
    cleaned = xml_text.lstrip("\ufeff \r\n\t")
    if not cleaned.startswith("<"):
        raise ValueError(f"Feed did not return XML (starts with: {cleaned[:60]!r})")

    root = ET.fromstring(cleaned)
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "media": "http://search.yahoo.com/mrss/",
        "content": "http://purl.org/rss/1.0/modules/content/",
    }
    entries = root.findall(".//item") or root.findall(".//atom:entry", ns)
    items = []

    for idx, entry in enumerate(entries):
        if len(items) >= MAX_ITEMS_PER_SOURCE:
            break

        title_el = entry.find("title") if entry.find("title") is not None else entry.find("atom:title", ns)
        raw_title = " ".join((title_el.text or "").split()).strip() if title_el is not None else ""

        link = ""
        link_el = entry.find("link")
        if link_el is not None and (link_el.text or "").strip():
            link = link_el.text.strip()
        elif link_el is not None and link_el.attrib.get("href"):
            link = link_el.attrib.get("href", "").strip()
        else:
            atom_link = entry.find("atom:link[@href]", ns)
            if atom_link is not None:
                link = atom_link.attrib.get("href", "").strip()

        if link:
            link = urljoin(home_url, link)

        norm_link = normalize_url(link) if link else ""
        if not norm_link or not raw_title:
            continue

        date_raw = ""
        for tag in ("pubDate", "published", "updated"):
            el = entry.find(tag) if entry.find(tag) is not None else entry.find(f"atom:{tag}", ns)
            if el is not None and (el.text or "").strip():
                date_raw = el.text.strip()
                break

        dt = parse_date(date_raw)

        desc_el = (
            entry.find("description")
            if entry.find("description") is not None
            else (
                entry.find("content:encoded", ns)
                if entry.find("content:encoded", ns) is not None
                else entry.find("media:group/media:description", ns)
            )
        )
        fallback_desc = (
            BeautifulSoup(desc_el.text, "html.parser").get_text(" ", strip=True)
            if (desc_el is not None and desc_el.text)
            else ""
        )

        media_thumb = entry.find("media:thumbnail", ns) or entry.find("media:content", ns)
        thumb_url = urljoin(home_url, media_thumb.attrib.get("url", "").strip()) if (
            media_thumb is not None and media_thumb.attrib.get("url")
        ) else ""

        raw_content, image_url = extract_page_content(
            link,
            title=raw_title,
            source_name=source_name,
            fallback_desc=fallback_desc,
            fallback_image=thumb_url,
        )

        items.append({
            "raw_title": raw_title,
            "raw_content": raw_content,
            "link": norm_link,
            "home_link": home_norm,
            "image": image_url,
            "source": source_name,
            "category": category,
            "published_at": dt.isoformat() if dt else None,
            "dated": dt is not None,
            "order_index": idx,
        })

    return items[:MAX_ITEMS_PER_SOURCE]


def process_html_home_link(home_cfg):
    """Treats home_cfg['url'] as the main home link and fetches up to MAX_ITEMS_PER_SOURCE items from it."""
    home_url = home_cfg["url"]
    source_name = home_cfg["name"]
    category = home_cfg["category"]
    home_norm = normalize_url(home_url)

    html_raw = fetch_url(home_url)
    soup = BeautifulSoup(html_raw, "html.parser")

    home_title = source_name
    if soup.title and soup.title.string:
        cleaned_title = " ".join(soup.title.string.split()).strip()
        if cleaned_title:
            home_title = cleaned_title

    home_dt = parse_date(soup.get_text(" ", strip=True))
    home_content, home_image = extract_page_content(
        home_url,
        html_raw=html_raw,
        soup=soup,
        title=home_title,
        source_name=source_name,
    )

    followed_links = discover_content_links(soup, home_url, max_links=MAX_ITEMS_PER_SOURCE)
    items = []

    if followed_links:
        for idx, child in enumerate(followed_links[:MAX_ITEMS_PER_SOURCE]):
            child_content, child_image = extract_page_content(
                child["full_url"],
                title=child["raw_title"],
                source_name=source_name,
                fallback_desc=child["context"] or home_content,
                fallback_image=child["local_img"] or home_image,
            )
            child_dt = parse_date(f"{child['raw_title']} {child['context']} {child_content}") or home_dt

            items.append({
                "raw_title": child["raw_title"],
                "raw_content": child_content,
                "link": child["link"],
                "home_link": home_norm,
                "image": child_image,
                "source": source_name,
                "category": category,
                "published_at": child_dt.isoformat() if child_dt else None,
                "dated": child_dt is not None,
                "order_index": idx,
            })
    else:
        items.append({
            "raw_title": home_title,
            "raw_content": home_content,
            "link": home_norm,
            "home_link": home_norm,
            "image": home_image,
            "source": source_name,
            "category": category,
            "published_at": home_dt.isoformat() if home_dt else None,
            "dated": home_dt is not None,
            "order_index": 0,
        })

    return items[:MAX_ITEMS_PER_SOURCE]


def fetch_live_football_scores():
    """Fetches current day live/upcoming/finished soccer matches across major competitions."""
    matches = []
    for league in LIVE_FOOTBALL_LEAGUES:
        api_url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league['code']}/scoreboard"
        try:
            raw_json = fetch_url(api_url)
            payload = json.loads(raw_json)
            for ev in payload.get("events", []):
                comp = (ev.get("competitions") or [{}])[0]
                competitors = comp.get("competitors") or []
                if len(competitors) < 2:
                    continue
                home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
                away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])
                status_obj = (ev.get("status") or {}).get("type") or {}
                state = status_obj.get("state", "pre")
                detail = status_obj.get("shortDetail") or status_obj.get("description") or ""

                matches.append({
                    "id": ev.get("id", ""),
                    "league": league["name"],
                    "league_code": league["code"],
                    "home_team": (home.get("team") or {}).get("shortDisplayName") or (home.get("team") or {}).get("displayName", ""),
                    "home_logo": (home.get("team") or {}).get("logo", ""),
                    "home_score": str(home.get("score", "0")),
                    "away_team": (away.get("team") or {}).get("shortDisplayName") or (away.get("team") or {}).get("displayName", ""),
                    "away_logo": (away.get("team") or {}).get("logo", ""),
                    "away_score": str(away.get("score", "0")),
                    "state": state,
                    "status_text": detail,
                    "kickoff": ev.get("date", ""),
                })
        except Exception:
            continue

    state_rank = {"in": 0, "pre": 1, "post": 2}
    matches.sort(key=lambda m: (state_rank.get(m["state"], 3), m.get("kickoff", "")))
    return matches[:30]


def main():
    now_utc = datetime.now(timezone.utc)
    prev_data = load_previous_data()
    previous_links = {
        normalize_url(item.get("link", ""))
        for item in prev_data.get("new_updates", [])
        if item.get("link")
    }

    collected_raw = []
    sources_out = []

    for home_cfg in MAIN_HOME_LINKS:
        entry = {
            "id": home_cfg["id"],
            "name": home_cfg["name"],
            "home_url": home_cfg["url"],
            "category": home_cfg["category"],
            "error": None,
        }
        try:
            if home_cfg.get("type") == "rss":
                items = process_rss_home_link(home_cfg)
            else:
                items = process_html_home_link(home_cfg)
            collected_raw.extend(items[:MAX_ITEMS_PER_SOURCE])
        except Exception as e:
            entry["error"] = f"{home_cfg['url']}: {type(e).__name__}: {e}"
            print("SOURCE_ERROR:", entry["name"], "->", entry["error"])
        sources_out.append(entry)

    final_posts = []
    newly_detected_count = 0

    for item in collected_raw:
        is_new_update = item["link"] not in previous_links
        if is_new_update:
            newly_detected_count += 1

        heading, body = replan_with_gemini(
            item["raw_title"], item["raw_content"], item["source"], item["category"]
        )
        prio_score, tags = score_priority(heading, body, item["category"])

        final_posts.append({
            "heading": heading,
            "body": body,
            "link": item["link"],
            "home_link": item.get("home_link", item["link"]),
            "image": item["image"] or "",
            "source": item["source"],
            "category": item["category"],
            "published_at": item["published_at"],
            "dated": item["dated"],
            "is_new": is_new_update,
            "detected_at": now_utc.isoformat() if is_new_update else None,
            "order_index": item["order_index"],
            "priority_score": prio_score,
            "is_priority": prio_score >= 10,
            "tags": tags,
        })

    final_posts.sort(
        key=lambda x: (
            0 if x.get("is_new") else 1,
            0 if x.get("dated") else 1,
            -(parse_date(x["published_at"]).timestamp())
            if x.get("published_at") and parse_date(x["published_at"])
            else 0,
            x.get("order_index", 0),
        )
    )

    live_football = fetch_live_football_scores()

    output = {
        "updated_at": now_utc.isoformat(),
        "model": GEMINI_MODEL,
        "max_items_per_source": MAX_ITEMS_PER_SOURCE,
        "newly_detected_count": newly_detected_count,
        "gemini_enabled": bool(get_gemini_client()),
        "gemini_rewritten_count": GEMINI_REWRITTEN_COUNT,
        "gemini_errors": GEMINI_ERRORS[:10],
        "live_football": live_football,
        "new_updates": final_posts,
        "sources": sources_out,
    }

    save_json_atomic(DATA_FILE, output)

    failed_sources = sum(1 for s in sources_out if s["error"])
    print(
        f"Saved: {DATA_FILE} | Model: {GEMINI_MODEL} | Posts: {len(final_posts)} | "
        f"Failed Sources: {failed_sources}/{len(sources_out)} | Live Matches: {len(live_football)} | "
        f"Rewritten: {GEMINI_REWRITTEN_COUNT} | Gemini errors: {len(GEMINI_ERRORS)}"
    )
    for err in GEMINI_ERRORS[:5]:
        print("GEMINI_ERROR:", err)


if __name__ == "__main__":
    main()
