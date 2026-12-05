import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup
from youtube_transcript_api import YouTubeTranscriptApi

try:
    from google import genai
except ImportError:
    genai = None

MAX_AGE_DAYS = 5
MAX_CHARS = 750
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = "gemini-2.5-flash"

SOURCES = [
    {
        "id": "ajira",
        "name": "PSRS / Ajira Portal",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/",
        "type": "html",
    },
    {
        "id": "necta",
        "name": "NECTA",
        "category": "Education",
        "url": "https://www.necta.go.tz/",
        "type": "html",
    },
    {
        "id": "tcu",
        "name": "TCU",
        "category": "Education",
        "url": "https://tcu.go.tz/",
        "type": "html",
    },
    {
        "id": "heslb",
        "name": "HESLB",
        "category": "Education",
        "url": "https://www.heslb.go.tz/",
        "type": "html",
    },
    {
        "id": "nactvet",
        "name": "NACTVET",
        "category": "Education",
        "url": "https://nactvet.go.tz/",
        "type": "html",
    },
    {
        "id": "mesp_brainmaster",
        "name": "Brain Master / MESP Exams",
        "category": "Exams",
        "url": "https://darasahuru.ac.tz/mesp-tz-exam-sets-and-series-2026/",
        "type": "html",
    },
    {
        "id": "maswa_yetu",
        "name": "Maswa Yetu",
        "category": "Regional News",
        "url": "https://maswadc.go.tz/",
        "type": "html",
    },
    {
        "id": "bbc",
        "name": "BBC News Swahili",
        "category": "News",
        "url": "https://feeds.bbci.co.uk/swahili/rss.xml",
        "siteUrl": "https://www.bbc.com/swahili",
        "type": "rss",
    },
    {
        "id": "tbc",
        "name": "TBC",
        "category": "News",
        "url": "https://www.tbc.go.tz/",
        "type": "html",
    },
    {
        "id": "tbc_yt",
        "name": "TBC Official YouTube",
        "category": "Videos",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCEz71zXmApKBYiH1fReemeA",
        "siteUrl": "https://www.youtube.com/@tbc_online",
        "type": "rss",
    },
]

PRIORITY_KEYWORDS = [
    # Exam results, exams & student selections
    "matokeo", "mtihani", "mitihani", "necta", "psle", "csee", "acsee", "ftna",
    "mock", "pre-necta", "mesp", "brain master", "brainmaster",
    "uchaguzi", "selection", "udahili", "admission", "tcu", "nactvet",
    "heslb", "mkopo", "loan", "nafasi", "chuo", "kidato", "ajira", "usaili",
    # Sports results & big matches
    "simba", "yanga", "young africans", "azam", "taifa stars", "mpira",
    "ligi", "nbc premier", "caf", "champions league", "goli", "bao",
    "ushindi", "sare", "kipigo", "mechi", "sports", "football", "soka",
    # Leaders & major speeches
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


def fetch_url(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="ignore")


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

    # Match DD/MM/YYYY or DD-MM-YYYY dates common in Tanzanian portals (e.g., 02/12/2026)
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", s)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def is_within_days(dt, days=MAX_AGE_DAYS):
    if not dt:
        return False
    return dt >= (datetime.now(timezone.utc) - timedelta(days=days))


def summarize_text_short(text, max_len=280):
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


def build_video_summary(title, channel_name, transcript="", raw_description=""):
    if transcript:
        short_t = summarize_text_short(transcript, max_len=320)
        return f"Video summary (from captions): {short_t}"

    desc_clean = summarize_text_short(raw_description, max_len=240)
    if desc_clean:
        return f"Video overview ({channel_name}): {desc_clean}"

    return (
        f"Video clip from {channel_name} titled \"{title}\". "
        f"Open the link to watch the full broadcast or clip directly on YouTube."
    )


def pick_best_image(soup, base_url):
    if not soup:
        return ""
    # 1. OpenGraph / Twitter image
    for meta_key in ("og:image", "twitter:image"):
        tag = soup.find("meta", property=meta_key) or soup.find("meta", attrs={"name": meta_key})
        if tag and tag.get("content"):
            img_url = urljoin(base_url, tag["content"].strip())
            if img_url.startswith("http"):
                return img_url

    # 2. Largest/relevant content image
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


def extract_article_details(url, title="", source_name="", fallback_desc="", fallback_image=""):
    vid = extract_youtube_id(url)
    if vid:
        yt_thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        transcript = transcribe_youtube(vid)
        body = build_video_summary(title, source_name, transcript, fallback_desc)
        return body, yt_thumb

    if url.lower().endswith(".pdf"):
        return summarize_text_short(fallback_desc, max_len=450), fallback_image

    try:
        html_raw = fetch_url(url)
        soup = BeautifulSoup(html_raw, "html.parser")
        image_url = pick_best_image(soup, url) or fallback_image

        extracted = trafilatura.extract(html_raw, include_comments=False, include_tables=False) or ""
        paragraphs = [p.strip() for p in extracted.splitlines() if len(p.strip()) > 30]
        joined = "\n\n".join(paragraphs)
        if not joined:
            joined = summarize_text_short(fallback_desc, max_len=450)
        elif len(joined) > MAX_CHARS:
            joined = joined[:MAX_CHARS].rsplit(" ", 1)[0].strip() + "..."
        return joined, image_url
    except Exception:
        return summarize_text_short(fallback_desc, max_len=450), fallback_image


def rewrite_with_gemini(heading, raw_body, source_name, category):
    client = get_gemini_client()
    if not client or not raw_body:
        return heading, raw_body

    prompt = (
        "Rewrite the following news/announcement item for a clean blog feed.\n"
        "Rules:\n"
        "- Keep facts accurate; do not invent details not present in the text.\n"
        "- Write a clear, engaging heading and 1-2 short paragraphs in the same language as the source (Swahili or English).\n"
        "- Do not include meta-talk or disclaimers.\n"
        "- Return STRICT JSON with keys \"rewritten_heading\" and \"rewritten_body\".\n\n"
        f"Source: {source_name} ({category})\n"
        f"Original Heading: {heading}\n"
        f"Original Text: {raw_body}\n"
    )
    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
        )
        txt = (resp.text or "").strip()
        match = re.search(r"\{.*\}", txt, re.DOTALL)
        if match:
            parsed = json.loads(match.group(0))
            new_h = (parsed.get("rewritten_heading") or heading).strip()
            new_b = (parsed.get("rewritten_body") or raw_body).strip()
            return new_h, new_b
    except Exception:
        pass

    return heading, raw_body


def score_priority(heading, body, category):
    text_blob = f"{heading} {body}".lower()
    score = 0
    matched_tags = []

    for kw in PRIORITY_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"\b", text_blob):
            score += 10
            matched_tags.append(kw)

    if category in ("Education", "Exams", "Jobs & Career"):
        score += 4

    return score, matched_tags[:4]


def build_post(heading, body, link, source_name, category, dt, image_url="", order_index=0):
    final_heading, final_body = rewrite_with_gemini(heading, body, source_name, category)
    prio_score, tags = score_priority(final_heading, final_body, category)
    return {
        "heading": final_heading,
        "body": final_body,
        "link": link,
        "image": image_url or "",
        "source": source_name,
        "category": category,
        "published_at": dt.isoformat() if dt else None,
        "dated": dt is not None,
        "order_index": order_index,
        "priority_score": prio_score,
        "is_priority": prio_score >= 10,
        "tags": tags,
    }


def parse_rss(xml_text, source_name, category):
    cleaned = xml_text.lstrip("\ufeff \r\n\t")
    if not cleaned.startswith("<"):
        raise ValueError("Feed did not return XML")

    root = ET.fromstring(cleaned)
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "media": "http://search.yahoo.com/mrss/",
    }
    entries = root.findall(".//item") or root.findall(".//atom:entry", ns)
    items = []

    for idx, entry in enumerate(entries[:12]):
        title_el = entry.find("title") if entry.find("title") is not None else entry.find("atom:title", ns)
        title = " ".join((title_el.text or "").split()).strip() if title_el is not None else "Untitled"

        link = "#"
        link_el = entry.find("link")
        if link_el is not None and (link_el.text or "").strip():
            link = link_el.text.strip()
        else:
            atom_link = entry.find("atom:link[@href]", ns)
            if atom_link is not None:
                link = atom_link.attrib.get("href", "#").strip()

        date_raw = ""
        for tag in ("pubDate", "published", "updated"):
            el = entry.find(tag) if entry.find(tag) is not None else entry.find(f"atom:{tag}", ns)
            if el is not None and (el.text or "").strip():
                date_raw = el.text.strip()
                break

        dt = parse_date(date_raw)
        if dt is not None and not is_within_days(dt):
            continue

        desc_el = (
            entry.find("description")
            if entry.find("description") is not None
            else entry.find("media:group/media:description", ns)
        )
        fallback_desc = (
            BeautifulSoup(desc_el.text, "html.parser").get_text(" ", strip=True)
            if (desc_el is not None and desc_el.text)
            else ""
        )

        media_thumb = entry.find("media:thumbnail", ns)
        thumb_url = media_thumb.attrib.get("url", "").strip() if media_thumb is not None else ""

        body, image_url = extract_article_details(
            link, title=title, source_name=source_name, fallback_desc=fallback_desc, fallback_image=thumb_url
        )
        items.append(build_post(title, body, link, source_name, category, dt, image_url=image_url, order_index=idx))

        if len(items) >= 5:
            break

    return items


def parse_html(html_text, base_url, source_name, category):
    soup = BeautifulSoup(html_text, "html.parser")
    page_fallback_img = pick_best_image(soup, base_url)
    results = []
    seen = set()

    for a in soup.find_all("a", href=True):
        heading = " ".join(a.get_text().split()).strip()
        href = a["href"].strip()
        if not href or href.startswith("#") or href.startswith("javascript:") or len(heading) < 20:
            continue

        full_url = urljoin(base_url, href)
        if full_url in seen:
            continue
        seen.add(full_url)

        parent = a.find_parent(["article", "li", "div", "tr"])
        parent_text = " ".join(parent.get_text(" ", strip=True).split()) if parent else ""
        fallback_desc = parent_text.replace(heading, "", 1).strip(" :-|")

        # Try to extract a date if present in the heading or parent block (e.g. 02/12/2026)
        dt = parse_date(f"{heading} {parent_text}")
        if dt is not None and not is_within_days(dt):
            continue

        local_img = ""
        if parent:
            local_img = pick_best_image(parent, base_url)

        body, image_url = extract_article_details(
            full_url,
            title=heading,
            source_name=source_name,
            fallback_desc=fallback_desc,
            fallback_image=local_img or page_fallback_img,
        )
        results.append(
            build_post(heading, body, full_url, source_name, category, dt, image_url=image_url, order_index=len(results))
        )

        if len(results) >= 4:
            break

    return results


def main():
    now_utc = datetime.now(timezone.utc)
    all_posts = []
    sources_out = []

    for src in SOURCES:
        entry = {
            "id": src["id"],
            "name": src["name"],
            "category": src["category"],
            "error": None,
        }
        try:
            raw = fetch_url(src["url"])
            if src["type"] == "rss":
                items = parse_rss(raw, src["name"], src["category"])
            else:
                items = parse_html(raw, src["url"], src["name"], src["category"])
            all_posts.extend(items)
        except Exception as e:
            entry["error"] = str(e)
        sources_out.append(entry)

    # Strictly put the most recent news at the top; older items follow below
    all_posts.sort(
        key=lambda x: (
            0 if x["dated"] else 1,
            -(parse_date(x["published_at"]).timestamp())
            if x["published_at"] and parse_date(x["published_at"])
            else 0,
            x.get("order_index", 0),
        )
    )

    output = {
        "updated_at": now_utc.isoformat(),
        "window_days": MAX_AGE_DAYS,
        "gemini_enabled": bool(get_gemini_client()),
        "new_updates": all_posts[:35],
        "sources": sources_out,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
