import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup
from youtube_transcript_api import YouTubeTranscriptApi

MAX_AGE_DAYS = 5
MAX_CHARS = 700

SOURCES = [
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
        "id": "tbc_social",
        "name": "TBC Official YouTube",
        "category": "Social / Trending",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCEz71zXmApKBYiH1fReemeA",
        "siteUrl": "https://www.youtube.com/@tbc_online",
        "type": "rss",
    },
    {
        "id": "reddit_tz",
        "name": "r/Tanzania Trending",
        "category": "Social / Trending",
        "url": "https://www.reddit.com/r/tanzania/hot.json?limit=15",
        "siteUrl": "https://www.reddit.com/r/tanzania/",
        "type": "reddit_json",
    },
]

PRIORITY_KEYWORDS = [
    # Exam results & student selections
    "matokeo", "mtihani", "necta", "psle", "csee", "acsee", "ftna",
    "uchaguzi", "selection", "udahili", "admission", "tcu", "nactvet",
    "heslb", "mkopo", "loan", "nafasi", "chuo", "kidato",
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


def score_priority(heading, body, category, engagement_score=0):
    text_blob = f"{heading} {body}".lower()
    score = 0
    matched_tags = []

    for kw in PRIORITY_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"\b", text_blob):
            score += 10
            matched_tags.append(kw)

    if category == "Education":
        score += 5
    if engagement_score >= 100:
        score += 8
    elif engagement_score >= 25:
        score += 4

    return score, matched_tags[:4]


def extract_article_body(url, title="", source_name="", fallback_desc=""):
    vid = extract_youtube_id(url)
    if vid:
        transcript = transcribe_youtube(vid)
        return build_video_summary(title, source_name, transcript, fallback_desc)

    if url.lower().endswith(".pdf"):
        return summarize_text_short(fallback_desc, max_len=450)

    try:
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return summarize_text_short(fallback_desc, max_len=450)
        text = trafilatura.extract(downloaded, include_comments=False, include_tables=False) or ""
        paragraphs = [p.strip() for p in text.splitlines() if len(p.strip()) > 30]
        joined = "\n\n".join(paragraphs)
        if not joined:
            return summarize_text_short(fallback_desc, max_len=450)
        if len(joined) > MAX_CHARS:
            return joined[:MAX_CHARS].rsplit(" ", 1)[0] + "..."
        return joined
    except Exception:
        return summarize_text_short(fallback_desc, max_len=450)


def build_post(heading, body, link, source_name, category, dt, engagement_score=0):
    prio_score, tags = score_priority(heading, body, category, engagement_score)
    return {
        "heading": heading,
        "body": body,
        "link": link,
        "source": source_name,
        "category": category,
        "published_at": dt.isoformat() if dt else None,
        "dated": dt is not None,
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

    for entry in entries[:12]:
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

        body = extract_article_body(link, title=title, source_name=source_name, fallback_desc=fallback_desc)
        items.append(build_post(title, body, link, source_name, category, dt))

        if len(items) >= 6:
            break

    return items


def parse_reddit_json(raw_text, source_name, category):
    data = json.loads(raw_text)
    posts = data.get("data", {}).get("children", [])
    items = []

    for child in posts:
        post = child.get("data", {})
        if post.get("stickied"):
            continue

        created_utc = post.get("created_utc")
        dt = datetime.fromtimestamp(created_utc, tz=timezone.utc) if created_utc else None
        if dt and not is_within_days(dt):
            continue

        title = " ".join((post.get("title") or "Untitled").split()).strip()
        permalink = post.get("permalink", "")
        link = f"https://www.reddit.com{permalink}" if permalink else (post.get("url") or "#")
        score = post.get("score", 0)
        comments = post.get("num_comments", 0)
        selftext = (post.get("selftext") or "").strip()

        ext_url = post.get("url") or ""
        vid = extract_youtube_id(ext_url)
        video_summary = ""
        if vid:
            transcript = transcribe_youtube(vid)
            video_summary = build_video_summary(title, "YouTube (shared on Reddit)", transcript, selftext)

        stats = f"Trending on Reddit ({score} upvotes, {comments} comments)"
        body_parts = [
            p for p in (video_summary, summarize_text_short(selftext, MAX_CHARS) if selftext else "", stats) if p
        ]
        body = "\n\n".join(body_parts)

        items.append(build_post(title, body, link, source_name, category, dt, engagement_score=score))
        if len(items) >= 6:
            break

    return items


def parse_html(html_text, base_url, source_name, category):
    soup = BeautifulSoup(html_text, "html.parser")
    results = []
    seen = set()

    for a in soup.find_all("a", href=True):
        heading = " ".join(a.get_text().split()).strip()
        href = a["href"].strip()
        if not href or href.startswith("#") or href.startswith("javascript:") or len(heading) < 22:
            continue

        full_url = urljoin(base_url, href)
        if full_url in seen:
            continue
        seen.add(full_url)

        parent = a.find_parent(["article", "li", "div", "tr"])
        parent_text = " ".join(parent.get_text(" ", strip=True).split()) if parent else ""
        fallback_desc = parent_text.replace(heading, "", 1).strip(" :-|")

        body = extract_article_body(full_url, title=heading, source_name=source_name, fallback_desc=fallback_desc)
        results.append(build_post(heading, body, full_url, source_name, category, None))

        if len(results) >= 5:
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
            elif src["type"] == "reddit_json":
                items = parse_reddit_json(raw, src["name"], src["category"])
            else:
                items = parse_html(raw, src["url"], src["name"], src["category"])
            all_posts.extend(items)
        except Exception as e:
            entry["error"] = str(e)
        sources_out.append(entry)

    all_posts.sort(
        key=lambda x: (
            -x.get("priority_score", 0),
            0 if x["dated"] else 1,
            -(parse_date(x["published_at"]).timestamp())
            if x["published_at"] and parse_date(x["published_at"])
            else 0,
        )
    )

    output = {
        "updated_at": now_utc.isoformat(),
        "window_days": MAX_AGE_DAYS,
        "new_updates": all_posts[:35],
        "sources": sources_out,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
