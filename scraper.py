import json
import urllib.request
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from datetime import datetime, timezone

SOURCES = [
    {"id": "necta", "name": "NECTA (Announcements & Results)", "url": "https://www.necta.go.tz/", "type": "html"},
    {"id": "tcu", "name": "TCU (Universities Commission)", "url": "https://tcu.go.tz/", "type": "html"},
    {"id": "heslb", "name": "HESLB (Loans Board)", "url": "https://www.heslb.go.tz/", "type": "html"},
    {"id": "nactvet", "name": "NACTVET (formerly NACTE)", "url": "https://nactvet.go.tz/", "type": "html"},
    {"id": "bbc", "name": "BBC News Swahili", "url": "https://feeds.bbci.co.uk/swahili/rss.xml", "siteUrl": "https://www.bbc.com/swahili", "type": "rss"},
    {"id": "tbc", "name": "TBC (Tanzania Broadcasting)", "url": "https://www.tbc.go.tz/", "type": "html"},
    {"id": "dw", "name": "DW Kiswahili", "url": "https://rss.dw.com/xml/rss-swa-all", "siteUrl": "https://www.dw.com/sw", "type": "rss"},
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

def fetch_url(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", errors="ignore")

def parse_rss(xml_text):
    root = ET.fromstring(xml_text)
    items = []
    for item in root.findall(".//item")[:12]:
        title = (item.findtext("title") or "Untitled").strip()
        link = (item.findtext("link") or "#").strip()
        items.append({"title": title, "link": link})
    return items

def parse_html(html_text, base_url):
    soup = BeautifulSoup(html_text, "html.parser")
    results = []
    seen = set()
    for a in soup.find_all("a", href=True):
        text = " ".join(a.get_text().split()).strip()
        href = a["href"].strip()
        if not href or href.startswith("#") or href.startswith("javascript:") or len(text) < 22:
            continue
        full_url = urljoin(base_url, href)
        if full_url in seen:
            continue
        seen.add(full_url)
        results.append({"title": text, "link": full_url})
        if len(results) >= 12:
            break
    return results

def main():
    output = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "sources": []
    }

    for src in SOURCES:
        entry = {
            "id": src["id"],
            "name": src["name"],
            "siteUrl": src.get("siteUrl", src["url"]),
            "items": [],
            "error": None
        }
        try:
            raw = fetch_url(src["url"])
            entry["items"] = parse_rss(raw) if src["type"] == "rss" else parse_html(raw, src["url"])
        except Exception as e:
            entry["error"] = str(e)
        output["sources"].append(entry)

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
