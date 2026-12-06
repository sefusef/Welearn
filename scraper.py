import json
import os
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup
from youtube_transcript_api import YouTubeTranscriptApi

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

MAX_CHARS = 1000
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = "gemini-3.5-flash-lite"

GEMINI_ERRORS = []
GEMINI_REWRITTEN_COUNT = 0

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

SOURCES = [
    {
        "id": "ajira",
        "name": "PSRS / Ajira Portal",
        "category": "Jobs & Career",
        "url": "https://www.ajira.go.tz/",
        "fallback_url": "https://www.ajira.go.tz/news",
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
        "url": "https://www.tcu.go.tz/",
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
        "url": "https://www.nactvet.go.tz/",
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
        "fallback_url": "https://maswadc.go.tz/announcements",
        "type": "html",
    },
    {
        "id": "bbc",
        "name": "BBC News Swahili",
        "category": "News",
        "url": "https://feeds.bbci.co.uk/swahili/rss.xml",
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
        "type": "rss",
    },
]

PRIORITY_KEYWORDS = [
    "matokeo", "mtihani", "mitihani", "necta", "psle", "csee", "acsee", "ftna",
    "mock", "pre-necta", "mesp", "brain master", "brainmaster",
    "uchaguzi", "selection", "udahili", "admission", "tcu", "nactvet",
    "heslb", "mkopo", "loan", "nafasi", "chuo", "kidato", "ajira", "usaili",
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
    return parsed._replace(path=clean_path, fragment="").geturl()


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


def summarize_text_short(text, max_len=300):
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


def filter_public_announcements_with_ai(candidates, source_name, category):
    """
    Stage 1 AI Gatekeeper:
    Takes candidate links extracted from a main page and asks Gemini 3.5 Flash-Lite
    to return ONLY indices of genuine public announcements, news, exam releases,
    or job calls — filtering out all institutional/organizational pages.
    """
    if not candidates:
        return []

    client = get_gemini_client()
    if not client:
        return candidates[:4]

    listing_lines = []
    for idx, c in enumerate(candidates):
        listing_lines.append(
            f"[{idx}] Title: {c['raw_title']} | URL: {c['link']} | Context: {c['context'][:120]}"
        )

    prompt = (
        f"You are filtering links found on the website of '{source_name}' (Category: {category}).\n"
        "Select ONLY the indices of links that are genuine PUBLIC ANNOUNCEMENTS, NEWS ARTICLES, "
        "EXAM RELEASES/RESULTS, STUDENT SELECTIONS, LOAN NOTICES, TENDERS, or JOB VACANCIES.\n\n"
        "STRICTLY EXCLUDE all institutional, structural, or navigational pages, such as:\n"
        "- Organisational structure, leadership, board members, management, directorates\n"
        "- About us, vision/mission, history, core functions, almanac, strategic plan\n"
        "- Staff portals, employee self-service, e-office, webmail, repayment/login portals\n"
        "- App download banners, social media links, contact pages, privacy policy, FAQs, homepages\n\n"
        "Return JSON with 'approved_indices' containing up to 4 integer indices of valid public announcements "
        "(or an empty list [] if none are public announcements).\n\n"
        "Candidate Links:\n" + "\n".join(listing_lines)
    )

    schema = {
        "type": "OBJECT",
        "properties": {
            "approved_indices": {
                "type": "ARRAY",
                "items": {"type": "INTEGER"},
            }
        },
        "required": ["approved_indices"],
    }

    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
            ),
        )
        parsed = json.loads((resp.text or "{}").strip())
        indices = parsed.get("approved_indices", [])
        approved = []
        for i in indices:
            if isinstance(i, int) and 0 <= i < len(candidates):
                approved.append(candidates[i])
        return approved[:4]
    except Exception as e:
        GEMINI_ERRORS.append(f"FilterError ({source_name}): {type(e).__name__}: {str(e)[:140]}")
        return candidates[:3]


def extract_article_details(url, title="", source_name="", fallback_desc="", fallback_image=""):
    vid = extract_youtube_id(url)
    if vid:
        yt_thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        transcript = transcribe_youtube(vid)
        context = build_video_context(title, source_name, transcript, fallback_desc)
        return context, yt_thumb

    if url.lower().endswith(".pdf"):
        return (
            f"Official public notice/document ({title}) issued by {source_name}. "
            f"{summarize_text_short(fallback_desc, max_len=450)}"
        ).strip(), fallback_image

    try:
        html_raw = fetch_url(url)
        soup = BeautifulSoup(html_raw, "html.parser")
        image_url = pick_best_image(soup, url) or fallback_image

        extracted = trafilatura.extract(html_raw, include_comments=False, include_tables=False) or ""
        paragraphs = [p.strip() for p in extracted.splitlines() if len(p.strip()) > 30]
        joined = "\n\n".join(paragraphs)
        if not joined:
            joined = fallback_desc or title
        elif len(joined) > MAX_CHARS:
            joined = joined[:MAX_CHARS].rsplit(" ", 1)[0].strip() + "..."
        return joined, image_url
    except Exception:
        return fallback_desc or title, fallback_image


def replan_with_gemini(raw_title, raw_content, source_name, category):
    """
    Stage 2 AI Editor:
    Replans the approved announcement into a fresh, reader-friendly blog headline
    and 1-2 original paragraphs using Gemini 3.5 Flash-Lite structured output.
    """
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
        "Replan and rewrite the public announcement below into an original, reader-friendly blog post.\n"
        "Rules:\n"
        "- Write a fresh, clear, engaging blog headline (do NOT copy the original title word-for-word).\n"
        "- Write 1 to 2 clear, informative paragraphs explaining what was announced and who it affects.\n"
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

    if category in ("Education", "Exams", "Jobs & Career"):
        score += 4

    return score, matched_tags[:4]


def parse_rss(xml_text, source_name, category, source_url):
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

    for idx, entry in enumerate(entries[:8]):
        title_el = entry.find("title") if entry.find("title") is not None else entry.find("atom:title", ns)
        raw_title = " ".join((title_el.text or "").split()).strip() if title_el is not None else ""

        link = ""
        link_el = entry.find("link")
        if link_el is not None and (link_el.text or "").strip():
            link = link_el.text.strip()
        else:
            atom_link = entry.find("atom:link[@href]", ns)
            if atom_link is not None:
                link = atom_link.attrib.get("href", "").strip()

        norm_link = normalize_url(link) if link else ""
        if not norm_link or norm_link == normalize_url(source_url) or len(raw_title) < 15:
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
            else entry.find("media:group/media:description", ns)
        )
        fallback_desc = (
            BeautifulSoup(desc_el.text, "html.parser").get_text(" ", strip=True)
            if (desc_el is not None and desc_el.text)
            else ""
        )

        media_thumb = entry.find("media:thumbnail", ns)
        thumb_url = media_thumb.attrib.get("url", "").strip() if media_thumb is not None else ""

        raw_content, image_url = extract_article_details(
            link, title=raw_title, source_name=source_name, fallback_desc=fallback_desc, fallback_image=thumb_url
        )
        items.append({
            "raw_title": raw_title,
            "raw_content": raw_content,
            "link": norm_link,
            "image": image_url,
            "source": source_name,
            "category": category,
            "published_at": dt.isoformat() if dt else None,
            "dated": dt is not None,
            "order_index": idx,
        })

        if len(items) >= 5:
            break

    return items


def parse_html(html_text, base_url, source_name, category):
    soup = BeautifulSoup(html_text, "html.parser")

    # Strip boilerplate chrome before collecting candidate links
    for tag in soup(["nav", "header", "footer", "aside", "script", "style"]):
        tag.decompose()

    container = (
        soup.find("main")
        or soup.find("article")
        or soup.find("div", class_=re.compile(r"(entry-content|post-content|news|announcements|content)", re.I))
        or soup
    )

    norm_root = normalize_url(base_url)
    root_host = urlparse(base_url).netloc.lower().replace("www.", "")
    allow_external_files = category == "Exams"

    candidates = []
    seen = set()

    for a in container.find_all("a", href=True):
        raw_title = " ".join(a.get_text().split()).strip()
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        if len(raw_title) < 18:
            continue

        full_url = urljoin(base_url, href)
        norm_link = normalize_url(full_url)
        if norm_link == norm_root or norm_link in seen:
            continue

        parsed_full = urlparse(full_url)
        full_host = parsed_full.netloc.lower().replace("www.", "")
        is_exam_file = allow_external_files and (
            full_url.lower().endswith(".pdf") or "drive.google.com" in full_host
        )
        if full_host != root_host and not is_exam_file:
            continue

        path_segments = [seg for seg in parsed_full.path.strip("/").split("/") if seg]
        if not path_segments:
            continue

        seen.add(norm_link)
        parent = a.find_parent(["article", "li", "div", "tr"])
        parent_text = " ".join(parent.get_text(" ", strip=True).split()) if parent else ""
        context = parent_text.replace(raw_title, "", 1).strip(" :-|")
        local_img = pick_best_image(parent, base_url) if parent else ""

        candidates.append({
            "raw_title": raw_title,
            "link": norm_link,
            "full_url": full_url,
            "context": context,
            "local_img": local_img,
        })

        if len(candidates) >= 25:
            break

    # Ask Gemini 3.5 Flash-Lite to keep ONLY public announcements and discard institutional info
    approved_candidates = filter_public_announcements_with_ai(candidates, source_name, category)

    results = []
    for idx, cand in enumerate(approved_candidates):
        dt = parse_date(f"{cand['raw_title']} {cand['context']}")
        raw_content, image_url = extract_article_details(
            cand["full_url"],
            title=cand["raw_title"],
            source_name=source_name,
            fallback_desc=cand["context"],
            fallback_image=cand["local_img"],
        )
        results.append({
            "raw_title": cand["raw_title"],
            "raw_content": raw_content,
            "link": cand["link"],
            "image": image_url,
            "source": source_name,
            "category": category,
            "published_at": dt.isoformat() if dt else None,
            "dated": dt is not None,
            "order_index": idx,
        })

    return results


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
                items = parse_rss(raw, src["name"], src["category"], src["url"])
            else:
                items = parse_html(raw, src["url"], src["name"], src["category"])
                if not items and src.get("fallback_url"):
                    fb_raw = fetch_url(src["fallback_url"])
                    items = parse_html(fb_raw, src["fallback_url"], src["name"], src["category"])
            collected_raw.extend(items)
        except Exception as e:
            entry["error"] = str(e)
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
        "new_updates": final_posts[:35],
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
