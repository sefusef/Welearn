import json
import os
import re
import ssl
import urllib.request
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

MAX_CHARS = 1200
MAX_FOLLOWED_LINKS_PER_HOME = 4
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = "gemini-3.5-flash-lite"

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
    },
    {
        "id": "psrs_interviews",
        "name": "PSRS (Ajira) - Interviews",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/archive?type=interviews",
    },
    {
        "id": "psrs_placements",
        "name": "PSRS (Ajira) - Placements",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/archive?type=placements",
    },
    {
        "id": "jamiiforums",
        "name": "JamiiForums",
        "category": "Trending & Discussions",
        "url": "https://www.jamiiforums.com/whats-new/posts/",
    },
    {
        "id": "heslb",
        "name": "HESLB",
        "category": "Education",
        "url": "https://www.heslb.go.tz/news/",
    },
    {
        "id": "necta",
        "name": "NECTA",
        "category": "Education",
        "url": "https://www.necta.go.tz/news/all",
    },
    {
        "id": "tcu",
        "name": "TCU",
        "category": "Education",
        "url": "https://tcu.go.tz/news-centre/public-notices",
    },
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
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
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
    if not os.path.exists("data.json"):
        return {"new_updates": []}
    try:
        with open("data.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"new_updates": []}


def fetch_url(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=25, context=SSL_CTX) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def normalize_url(url):
    parsed = urlparse(url)
    clean_path = parsed.path.rstrip("/") or "/"
    # Preserve meaningful query params (such as ?type=placements) in sorted order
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


def discover_content_links(soup, home_url, max_links=MAX_FOLLOWED_LINKS_PER_HOME):
    """Collects non-navigation links present inside the home page's content area (no AI filtering)."""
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
    """Uses Gemini strictly to replan and rewrite post content (never for link filtering)."""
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
        "- Write 1 to 2 clear paragraphs summarizing the key public announcement or topic.\n"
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
        GEMINI_ERRORS.append(f"RewriteError: {type(e).__name__}: {str(e)[:160]}")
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


def process_main_home_link(home_cfg):
    """Treats home_cfg['url'] as the main home link, extracts its content, and follows links inside it."""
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

    items = [{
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
    }]

    followed_links = discover_content_links(soup, home_url, max_links=MAX_FOLLOWED_LINKS_PER_HOME)
    for idx, child in enumerate(followed_links, start=1):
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

    return items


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
            items = process_main_home_link(home_cfg)
            collected_raw.extend(items)
        except Exception as e:
            entry["error"] = f"{home_cfg['url']}: {e}"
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

    output = {
        "updated_at": now_utc.isoformat(),
        "model": GEMINI_MODEL,
        "newly_detected_count": newly_detected_count,
        "gemini_enabled": bool(get_gemini_client()),
        "gemini_rewritten_count": GEMINI_REWRITTEN_COUNT,
        "gemini_errors": GEMINI_ERRORS[:10],
        "new_updates": final_posts[:45],
        "sources": sources_out,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(
        f"Model: {GEMINI_MODEL} | Posts: {len(final_posts)} | "
        f"Rewritten: {GEMINI_REWRITTEN_COUNT} | Gemini errors: {len(GEMINI_ERRORS)}"
    )
    for err in GEMINI_ERRORS[:5]:
        print("GEMINI_ERROR:", err)


if __name__ == "__main__":
    main()
