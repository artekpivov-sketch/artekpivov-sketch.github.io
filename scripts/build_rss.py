#!/usr/bin/env python3
"""Build Pinterest-compatible RSS 2.0 feeds from published guides."""

from __future__ import annotations

import csv
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
TOPICS_PATH = ROOT / "data" / "topics.csv"
PUBLISHED_PATH = ROOT / "data" / "published.json"
MANIFEST_PATH = ROOT / "site" / "data" / "guides.json"
RSS_DIR = ROOT / "site" / "rss"
GUIDES_DIR = ROOT / "site" / "guides"
PINS_DIR = ROOT / "site" / "assets" / "pins"

MEDIA_NS = "http://search.yahoo.com/mrss/"
BOARD_NAMES = {
    "italy": "Italy",
    "japan": "Japan",
    "europe": "Europe",
    "city-tours": "City Tours",
    "travel-tips": "Travel Tips",
}
BOARD_ORDER = list(BOARD_NAMES)


def board_name(slug: str) -> str:
    return BOARD_NAMES.get(slug, slug.replace("-", " ").title())


def truncate(text: str, limit: int = 450) -> str:
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return cut + "."


def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as handle:
        cfg = json.load(handle)
    cfg.setdefault("site_description", "Practical, self-guided travel routes.")
    cfg.setdefault("language", "en-US")
    cfg.setdefault("author", cfg["site_title"])
    return cfg


def read_topics() -> list[dict]:
    if not TOPICS_PATH.exists():
        return []
    with TOPICS_PATH.open(newline="", encoding="utf-8") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def read_published() -> dict[str, dict]:
    if not PUBLISHED_PATH.exists():
        return {}
    try:
        raw = json.loads(PUBLISHED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    result: dict[str, dict] = {}
    for topic_id, value in raw.items():
        if isinstance(value, str):
            result[topic_id] = {"published_at": value}
        elif isinstance(value, dict):
            result[topic_id] = value
    return result


def meta_description(markup: str) -> str:
    match = re.search(r'<meta name="description" content="([^"]*)"', markup)
    return html.unescape(match.group(1)) if match else ""


def iso_from_mtime(path: Path) -> str:
    return (
        datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def fallback_entries() -> list[dict]:
    """Rebuild feed entries when site/data/guides.json is missing."""
    topics = read_topics()
    published = read_published()
    entries = []
    for topic in topics:
        if (topic.get("status") or "").strip().lower() != "published":
            continue
        topic_id = topic["id"]
        html_path = GUIDES_DIR / f"{topic_id}.html"
        pin_path = PINS_DIR / f"{topic_id}.jpg"
        if not html_path.exists():
            continue
        meta = published.get(topic_id, {})
        description = str(meta.get("description") or "")
        if not description:
            description = (
                meta_description(html_path.read_text(encoding="utf-8"))
                or f"Plan {topic['title']} with a practical route, local tips, and a packing checklist."
            )
        entries.append(
            {
                "id": topic_id,
                "board_slug": topic["board_slug"],
                "destination": topic.get("destination", ""),
                "title": topic["title"].strip(),
                "description": truncate(description),
                "published_at": str(
                    meta.get("published_at")
                    or iso_from_mtime(html_path)
                    or datetime.now(timezone.utc).isoformat()
                ),
                "pin_bytes": pin_path.stat().st_size if pin_path.exists() else 0,
            }
        )
    return entries


def load_entries() -> list[dict]:
    if MANIFEST_PATH.exists():
        try:
            payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
            entries = payload.get("guides")
            if isinstance(entries, list) and entries:
                return entries
        except (OSError, json.JSONDecodeError):
            pass
    return fallback_entries()


def rfc822(value: str) -> str:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return format_datetime(moment.astimezone(timezone.utc), usegmt=True)


def build_feed(
    cfg: dict,
    *,
    title: str,
    description: str,
    link: str,
    entries: list[dict],
    out_path: Path,
) -> None:
    base = str(cfg["base_url"]).rstrip("/")
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = link
    ET.SubElement(channel, "description").text = description
    ET.SubElement(channel, "language").text = str(cfg.get("language", "en-US")).lower()
    ET.SubElement(channel, "lastBuildDate").text = rfc822(
        datetime.now(timezone.utc).isoformat()
    )
    ET.SubElement(channel, "generator").text = "Roam & Reason static travel feed builder"
    ET.SubElement(channel, "docs").text = "https://www.rssboard.org/rss-specification"
    ET.SubElement(channel, "ttl").text = "1440"

    for entry in entries:
        topic_id = entry["id"]
        item_link = f"{base}/guides/{topic_id}.html"
        pin_url = f"{base}/assets/pins/{topic_id}.jpg"
        pin_bytes = int(entry.get("pin_bytes") or 0)

        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = str(entry["title"])
        ET.SubElement(item, "description").text = truncate(entry.get("description") or "")
        ET.SubElement(item, "link").text = item_link
        guid = ET.SubElement(item, "guid", {"isPermaLink": "true"})
        guid.text = item_link
        ET.SubElement(item, "pubDate").text = rfc822(entry.get("published_at") or "")
        ET.SubElement(item, "category").text = board_name(entry.get("board_slug", ""))
        ET.SubElement(
            item,
            "enclosure",
            {"url": pin_url, "type": "image/jpeg", "length": str(pin_bytes)},
        )
        ET.SubElement(
            item,
            f"{{{MEDIA_NS}}}content",
            {
                "url": pin_url,
                "medium": "image",
                "type": "image/jpeg",
                "width": "1000",
                "height": "1500",
            },
        )

    ET.register_namespace("media", MEDIA_NS)
    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tree.write(out_path, encoding="utf-8", xml_declaration=True)

    ET.parse(out_path)
    print(f"[rss] wrote {out_path.relative_to(ROOT)} ({len(entries)} item(s))", flush=True)


def main() -> None:
    cfg = load_config()
    base = str(cfg["base_url"]).rstrip("/")
    entries = load_entries()

    board_slugs: list[str] = []
    for topic in read_topics():
        slug = (topic.get("board_slug") or "").strip()
        if not re.fullmatch(r"[a-z0-9-]{1,60}", slug):
            print(f"[rss] skipping invalid board_slug {slug!r}", flush=True)
            continue
        if slug not in board_slugs:
            board_slugs.append(slug)
    for entry in entries:
        slug = (entry.get("board_slug") or "").strip()
        if not re.fullmatch(r"[a-z0-9-]{1,60}", slug):
            print(f"[rss] skipping invalid board_slug {slug!r}", flush=True)
            continue
        if slug not in board_slugs:
            board_slugs.append(slug)
    board_slugs = [slug for slug in BOARD_ORDER if slug in board_slugs] + [
        slug for slug in board_slugs if slug not in BOARD_ORDER
    ]

    for slug in board_slugs:
        board_entries = [
            entry for entry in entries if entry.get("board_slug") == slug
        ]
        build_feed(
            cfg,
            title=f"{cfg['site_title']} — {board_name(slug)}",
            description=f"New {board_name(slug)} travel routes, day-by-day guides, and practical tips.",
            link=f"{base}/index.html#board-{slug}",
            entries=board_entries,
            out_path=RSS_DIR / f"{slug}.xml",
        )

    build_feed(
        cfg,
        title=f"{cfg['site_title']} — All guides",
        description=str(cfg["site_description"]),
        link=f"{base}/index.html",
        entries=entries,
        out_path=RSS_DIR / "all.xml",
    )
    print(f"[rss] done: {len(board_slugs)} board feed(s), {len(entries)} total item(s)", flush=True)


if __name__ == "__main__":
    main()
