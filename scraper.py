import json
import urllib.request
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
import trafilatura

MAX_AGE_DAYS = 5
MAX_CHARS = 650  # Safe excerpt length; increase only if you have permission to republish full text

SOURCES = [
    {"id": "necta", "name": "NECTA", "category": "Education", "url": "https://www.necta.go.tz/", "type": "html"},
    {"id": "tcu", "name": "TCU", "category": "Education", "url": "https://tcu.go.tz/", "type": "html"},
    {"id": "heslb", "name": "HESLB", "category": "Education", "url": "https://www.heslb.go.tz/", "type": "html"},
    {"id": "nactvet", "name": "NACTVET", "category": "Education", "url": "https://nactvet.go.tz/", "type": "html"},
    {"id": "bbc", "name": "BBC News Swahili", "category": "News", "url": "https://feeds.bbci.co.uk/swahili/rss.xml", "siteUrl": "https://www.bbc.com/swahili", "type": "rss"},
    {"id": "tbc", "name": "TBC", "category": "News", "url": "https://www.tbc.go.tz/", "type": "html"},
    {"id": "tbc_social", "name": "TBC Official YouTube", "category": "Social / Trending", "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCEz71zXmApKBYiH1fReemeA", "siteUrl": "https://www.youtube.com/@tbc_online", "type": "rss"},
    {"id": "reddit_tz", "name": "r/Tanzania Trending", "category": "Social / Trending", "url": "https://www.reddit.com/r/tanzania/hot.json?limit=15", "siteUrl": "https://www.reddit.com/r/tanzania/", "type": "reddit_json"},
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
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

def extract_article_body(url):
    # Skip PDFs and video links
    if url.lower().endswith(".pdf") or "youtube.com/watch" in url:
        return ""
    try:
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return ""
        text = trafilatura.extract(downloaded, include_comments=False, include_tables=False) or ""
        paragraphs = [p.strip() for p in text.splitlines() if len(p.strip()) > 30]
        joined = "\n\n".join(paragraphs)
        if len(joined) > MAX_CHARS:
            return joined[:MAX_CHARS].rsplit(" ", 1)[0] + "..."
        return joined
    except Exception:
        return ""

def parse_rss(xml_text, source_name, category):
    cleaned = xml_text.lstrip("\ufeff \r\n\t")
    if not cleaned.startswith("<"):
        raise ValueError("Feed did not return XML")

    root = ET.fromstring(cleaned)
    ns = {"atom": "http://www.w3.org/2005/Atom", "media": "http://search.yahoo.com/mrss/"}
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

        desc_el = entry.find("description") if entry.find("description") is not None else entry.find("media:group/media:description", ns)
        fallback_desc = BeautifulSoup(desc_el.text, "html.parser").get_text(" ", strip=True) if (desc_el is not None and desc_el.text) else ""

        body = extract_article_body(link) or fallback_desc[:MAX_CHARS]

        items.append({
            "heading": title,
            "body": body,
            "link": link,
            "source": source_name,
            "category": category,
            "published_at": dt.isoformat() if dt else None,
            "dated": dt is not None,
        })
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
        selftext = (post.get("selftext") or "").strip()
        stats = f"Trending on Reddit ({post.get('score', 0)} upvotes, {post.get('num_comments', 0)} comments)"
        body = (selftext[:MAX_CHARS] + "\n\n" + stats).strip() if selftext else stats

        items.append({
            "heading": title,
            "body": body,
            "link": link,
            "source": source_name,
            "category": category,
            "published_at": dt.isoformat() if dt else None,
            "dated": dt is not None,
        })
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

        body = extract_article_body(full_url)
        results.append({
            "heading": heading,
            "body": body,
            "link": full_url,
            "source": source_name,
            "category": category,
            "published_at": None,
            "dated": False,
        })
        if len(results) >= 5:
            break

    return results

def main():
    now_utc = datetime.now(timezone.utc)
    all_posts = []
    sources_out = []

    for src in SOURCES:
        entry = {"id": src["id"], "name": src["name"], "category": src["category"], "error": None}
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
            0 if x["dated"] else 1,
            -(parse_date(x["published_at"]).timestamp()) if x["published_at"] and parse_date(x["published_at"]) else 0,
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
