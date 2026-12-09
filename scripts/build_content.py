#!/usr/bin/env python3
"""Generate daily travel guides, Pinterest pins, and the static site index."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import random
import re
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
TOPICS_PATH = ROOT / "data" / "topics.csv"
PUBLISHED_PATH = ROOT / "data" / "published.json"
SITE_DIR = ROOT / "site"
GUIDES_DIR = SITE_DIR / "guides"
PINS_DIR = SITE_DIR / "assets" / "pins"
MANIFEST_PATH = SITE_DIR / "data" / "guides.json"

CSV_FIELDS = [
    "id",
    "board_slug",
    "destination",
    "title",
    "keywords",
    "affiliate_url",
    "cta_text",
    "status",
]

BOARD_NAMES = {
    "italy": "Italy",
    "japan": "Japan",
    "europe": "Europe",
    "city-tours": "City Tours",
    "travel-tips": "Travel Tips",
}

BOARD_ORDER = list(BOARD_NAMES)

BOARD_PALETTES = {
    "italy": ((198, 92, 52), (74, 30, 27)),
    "japan": ((48, 79, 106), (24, 27, 38)),
    "europe": ((60, 115, 108), (24, 44, 48)),
    "city-tours": ((86, 73, 112), (30, 28, 46)),
    "travel-tips": ((109, 122, 74), (34, 48, 36)),
}

PIN_W, PIN_H = 1000, 1500
WORD_MIN, WORD_MAX = 350, 500

TRAVELPAYOUTS_DRIVE = """<script nowprocket data-noptimize="1" data-cfasync="false" data-wpfc-render="false" seraph-accel-crit="1" data-no-defer="1" data-cmp-ab="2">
  (function () {
      var script = document.createElement("script");
      script.async = 1;
      script.setAttribute("data-cmp-ab","2");
      script.src = 'https://emrldtp.cc/NjEwODUz.js?t=610853';
      document.head.appendChild(script);
  })();
</script>"""


def base_url(cfg: dict) -> str:
    return str(cfg["base_url"]).rstrip("/")


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def board_name(slug: str) -> str:
    return BOARD_NAMES.get(slug, slug.replace("-", " ").title())


def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as handle:
        cfg = json.load(handle)
    required = ["site_title", "base_url", "pinterest_verify_meta", "daily_publish_limit"]
    missing = [key for key in required if key not in cfg]
    if missing:
        raise SystemExit(f"config.json is missing: {', '.join(missing)}")
    cfg.setdefault("site_description", "Practical, self-guided travel routes.")
    cfg.setdefault("language", "en-US")
    cfg.setdefault("author", cfg["site_title"])
    cfg["daily_publish_limit"] = max(0, int(cfg["daily_publish_limit"]))
    return cfg


def load_topics() -> list[dict]:
    with TOPICS_PATH.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != CSV_FIELDS:
            raise SystemExit(f"data/topics.csv must have these columns: {','.join(CSV_FIELDS)}")
        topics = [dict(row) for row in reader]

    seen = set()
    for topic in topics:
        topic_id = (topic.get("id") or "").strip()
        if not re.fullmatch(r"[a-z0-9-]{1,80}", topic_id):
            raise SystemExit(f"Invalid topic id: {topic_id!r}")
        if topic_id in seen:
            raise SystemExit(f"Duplicate topic id: {topic_id}")
        seen.add(topic_id)
        board_slug = (topic.get("board_slug") or "").strip()
        if not re.fullmatch(r"[a-z0-9-]{1,60}", board_slug):
            raise SystemExit(f"Invalid board_slug for {topic_id}: {board_slug!r}")
        topic["board_slug"] = board_slug
        topic["title"] = (topic.get("title") or "").strip()
        if not topic["title"]:
            raise SystemExit(f"Empty title for topic {topic_id}")
        topic["status"] = (topic.get("status") or "queued").strip().lower()
        if topic["status"] not in {"queued", "published"}:
            raise SystemExit(f"Invalid status for {topic_id}: {topic['status']!r}")
    return topics


def save_topics(topics: list[dict]) -> None:
    with TOPICS_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(topics)


def load_published() -> dict[str, dict]:
    if not PUBLISHED_PATH.exists():
        return {}
    try:
        raw = json.loads(PUBLISHED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    published: dict[str, dict] = {}
    for topic_id, value in raw.items():
        if isinstance(value, str):
            published[topic_id] = {"published_at": value, "description": "", "photo_credit": "", "word_count": 0}
        elif isinstance(value, dict):
            published[topic_id] = {
                "published_at": str(value.get("published_at") or now_iso()),
                "description": str(value.get("description") or ""),
                "photo_credit": str(value.get("photo_credit") or ""),
                "word_count": int(value.get("word_count") or 0),
            }
    return published


def save_published(published: dict[str, dict]) -> None:
    PUBLISHED_PATH.write_text(
        json.dumps(dict(sorted(published.items())), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def keywords_of(topic: dict) -> list[str]:
    return [item.strip() for item in (topic.get("keywords") or "").split(",") if item.strip()]


def join_three(items: list[str]) -> str:
    if len(items) >= 3:
        return f"{items[0]}, {items[1]}, and {items[2]}"
    return ", ".join(items)


def truncate(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return cut + "."


def make_meta_description(topic: dict) -> str:
    destination = topic["destination"].strip() or "your destination"
    k1, k2, k3 = _focus_keywords(topic)
    if topic["board_slug"] == "travel-tips" or destination.lower() == "anywhere":
        text = (
            f"A practical guide to {join_three([k1, k2, k3])} with money-saving steps, "
            "a daily budget routine, and a simple pre-trip checklist."
        )
    else:
        text = (
            f"A practical route through {destination} covering "
            f"{join_three([k1, k2, k3])}, plus where to stay, what to eat, and "
            "which tickets to book ahead."
        )
    return truncate(text, 440)


def _focus_keywords(topic: dict, count: int = 3) -> list[str]:
    destination = topic["destination"].strip().lower()
    items = [kw for kw in keywords_of(topic) if kw.lower() != destination]
    fallbacks = ["local neighborhoods", "signature food", "a sunset viewpoint"]
    while len(items) < count:
        items.append(fallbacks[len(items) % len(fallbacks)])
    return items[:count]


def _destination_template(topic: dict) -> dict:
    destination = topic["destination"].strip() or "your destination"
    k1, k2, k3 = _focus_keywords(topic)
    return {
        "meta_description": make_meta_description(topic),
        "intro": (
            f"This self-guided route through {destination} is built for travelers who want a "
            "clear plan without scheduling every hour. It pairs the essential sights with "
            "slower local moments, so you can cover the highlights and still leave room for the "
            "unexpected. Treat it as a flexible framework: swap days around, keep the anchor "
            "experiences, and match the pace to your energy and budget."
        ),
        "sections": [
            {
                "heading": "Why this route works",
                "paragraphs": [
                    f"This route groups nearby sights into walkable days and keeps transfers short. "
                    f"Instead of chasing every top-ten list, you focus on what defines {destination}: "
                    f"{join_three([k1, k2, k3])}. Mornings go to the busiest landmarks, afternoons to "
                    "neighborhoods and food, and evenings to viewpoints or a relaxed dinner. That "
                    "rhythm cuts queue time and leaves space to enjoy the place rather than photograph "
                    "it from a line."
                ],
                "bullets": [],
            },
            {
                "heading": "Suggested route",
                "paragraphs": [],
                "bullets": [
                    "Day 1 — Arrival and orientation: check in, walk the historic center, and reserve "
                    "your must-see ticket for the next morning.",
                    f"Day 2 — {k1} and {k2}: start early, join a guided or audio tour, then take a long "
                    "lunch before the next stop.",
                    f"Day 3 — Neighborhood day around {k3}: browse markets, follow side streets, and "
                    "claim a sunset viewpoint.",
                    "Extra day — Add a day trip or a slow local morning, and keep one block completely "
                    "unplanned.",
                ],
            },
            {
                "heading": "Where to stay and eat",
                "paragraphs": [
                    "Choose a base within a 15–20 minute walk of the historic core, or beside a direct "
                    "transit line if you prefer quieter nights. Book a refundable rate early, then "
                    "recheck prices two weeks before arrival. For food, follow the locals: busy "
                    "mid-range places with short menus usually beat empty restaurants facing the main "
                    "square. Plan one splurge meal, one market lunch, and one casual neighborhood "
                    "dinner, and leave room for a regional specialty you cannot get at home."
                ],
                "bullets": [],
            },
            {
                "heading": "Practical tips",
                "paragraphs": [],
                "bullets": [
                    "Book timed-entry tickets for the most popular sights at least two weeks ahead.",
                    "Carry a refillable bottle and a small day bag; leave passports and spare cards in "
                    "the hotel safe.",
                    "Buy a transit pass for longer stays and walk anything under 30 minutes.",
                    "Download offline maps and screenshots of reservations before you leave Wi-Fi.",
                    "Check local closing days—many museums shut one weekday and some sights close at "
                    "midday.",
                    "Keep digital and paper copies of your passport, insurance, and emergency contacts.",
                ],
            },
        ],
        "checklist": [
            "Passport valid for at least six months",
            "Travel insurance with medical coverage",
            "Accommodation and first-night directions saved offline",
            "Timed tickets for the headline sights",
            "Transit card or contactless payment ready",
            "Light rain layer and broken-in walking shoes",
        ],
        "cta_line": (
            f"Ready to lock in the details? Compare current prices, tours, and availability for "
            f"{destination} with our travel partner."
        ),
    }


def _tips_template(topic: dict) -> dict:
    k1, k2, k3 = _focus_keywords(topic)
    return {
        "meta_description": make_meta_description(topic),
        "intro": (
            "This practical, no-fluff guide is for travelers who want to spend less and move "
            "smarter. The advice below focuses on decisions you can make before booking and small "
            "habits that pay off every day of the trip. Use the steps in order, adjust them to your "
            "destination, and keep the checklist handy while you plan."
        ),
        "sections": [
            {
                "heading": "Why this approach works",
                "paragraphs": [
                    "Most travel problems start with vague plans: too much luggage, too many bookings, "
                    "or a budget that ignores everyday costs. This guide narrows the choices to the "
                    f"ones that matter—{join_three([k1, k2, k3])}—and turns them into a simple "
                    "routine. You will not need special gear or a complicated spreadsheet. A few "
                    "deliberate decisions before you leave usually save more than any last-minute hack."
                ],
                "bullets": [],
            },
            {
                "heading": "Step-by-step plan",
                "paragraphs": [],
                "bullets": [
                    f"Start with {k1}: set a realistic limit and test it on a short trip or a full "
                    "packing rehearsal.",
                    f"Move to {k2}: compare three options, read recent reviews, and choose the "
                    "simplest one that fits your budget.",
                    f"Handle {k3} next: write down the numbers, set a daily cap, and keep a small "
                    "buffer for surprises.",
                    "Finish with a ten-minute review: remove one item, confirm reservations, and save "
                    "everything offline.",
                ],
            },
            {
                "heading": "What to skip",
                "paragraphs": [
                    "Skip gear you have never used, packages that hide fees, and itineraries that "
                    "leave no room for delays. Avoid paying for convenience twice—once for a pass and "
                    "again for individual tickets—and do not chase loyalty points if they push you "
                    "over budget. If an option sounds too cheap, check the cancellation policy, "
                    "baggage rules, and transfer costs before you commit."
                ],
                "bullets": [],
            },
            {
                "heading": "Practical tips",
                "paragraphs": [],
                "bullets": [
                    "Book the flexible rate when the price difference is small; plans change.",
                    "Use one card for travel purchases and keep a backup payment method separate.",
                    "Screenshot reservations and download offline maps before you leave Wi-Fi.",
                    "Carry a refillable bottle and snacks; airport and station prices add up fast.",
                    "Check local holidays and closing days before you lock in dates.",
                    "Keep digital and paper copies of your passport, insurance, and emergency contacts.",
                ],
            },
        ],
        "checklist": [
            "Passport valid for at least six months",
            "Travel insurance with medical coverage",
            "A realistic budget with a daily cap",
            "Reservations saved offline",
            "One backup payment method",
            "A packing list you have actually tested",
        ],
        "cta_line": "Ready to put the plan to work? Compare current travel deals and gear through our partner.",
    }


def template_article(topic: dict) -> dict:
    if topic["board_slug"] == "travel-tips" or topic["destination"].strip().lower() == "anywhere":
        return _tips_template(topic)
    return _destination_template(topic)


def article_word_count(article: dict) -> int:
    parts = [article.get("intro", "")]
    for section in article.get("sections", []):
        parts.append(section.get("heading", ""))
        parts.extend(section.get("paragraphs", []))
        parts.extend(section.get("bullets", []))
    parts.extend(article.get("checklist", []))
    parts.append(article.get("cta_line", ""))
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", " ".join(parts)))


def fit_article(article: dict) -> bool:
    if article_word_count(article) < WORD_MIN:
        article["sections"].append(
            {
                "heading": "Good to know",
                "paragraphs": [
                    "Prices, opening hours, and transit rules change often, so confirm the details on "
                    "official websites before you book. Build a little slack into each day, keep a "
                    "backup plan for rainy afternoons, and save your reservations offline. A flexible "
                    "schedule usually produces a better trip than a perfect checklist."
                ],
                "bullets": [],
            }
        )

    guard = 0
    while article_word_count(article) > WORD_MAX and guard < 40:
        guard += 1
        removed = False
        for section in reversed(article["sections"]):
            if section.get("bullets"):
                section["bullets"].pop()
                removed = True
                break
        if not removed:
            for section in reversed(article["sections"]):
                if len(section.get("paragraphs", [])) > 1:
                    section["paragraphs"].pop()
                    removed = True
                    break
        if not removed:
            break
    return WORD_MIN <= article_word_count(article) <= WORD_MAX


def _clean_text(value: object) -> str:
    if not isinstance(value, (str, int, float)):
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _extract_json(text: str) -> dict | None:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def llm_article(topic: dict) -> dict | None:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    base = os.getenv("LLM_BASE_URL", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not (api_key and base and model):
        return None

    endpoint = base.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"

    prompt = f"""Write a US-English travel blog article for the route below.
Topic title: {topic['title']}
Destination: {topic['destination']}
Pinterest board: {board_name(topic['board_slug'])}
Keywords: {', '.join(keywords_of(topic))}

Return ONLY a valid JSON object with this exact structure:
{{
  "meta_description": "SEO description, at most 155 characters",
  "intro": "one engaging paragraph, 55-75 words",
  "sections": [
    {{"heading": "section heading", "paragraphs": ["paragraph"], "bullets": ["bullet"]}}
  ],
  "checklist": ["six short pre-trip checklist items"],
  "cta_line": "one sentence inviting the reader to book through a travel partner"
}}

Rules:
- 4 sections, 380-450 words total across intro, headings, paragraphs, bullets, checklist, and cta_line.
- Practical, specific, and useful; no fluff and no repeated sentences.
- Include a suggested route, local food or neighborhood advice, and actionable tips.
- Plain text only: no HTML, no markdown, no URLs, no affiliate links, no emojis.
- Do not mention that the text was generated by AI."""

    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a careful travel editor who writes compact, accurate, "
                    "US-English route guides. You always return valid JSON only."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.6,
        "max_tokens": 1800,
    }

    try:
        response = requests.post(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=120,
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        parsed = _extract_json(str(content))
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as exc:
        print(f"[content] LLM unavailable for {topic['id']}: {exc}", flush=True)
        return None

    if not parsed:
        print(f"[content] LLM returned unparseable JSON for {topic['id']}", flush=True)
        return None

    intro = _clean_text(parsed.get("intro"))
    sections: list[dict] = []
    for section in parsed.get("sections") or []:
        if not isinstance(section, dict):
            continue
        heading = _clean_text(section.get("heading"))
        paragraphs = [
            _clean_text(item) for item in (section.get("paragraphs") or []) if _clean_text(item)
        ][:3]
        bullets = [
            _clean_text(item) for item in (section.get("bullets") or []) if _clean_text(item)
        ][:8]
        if heading and (paragraphs or bullets):
            sections.append({"heading": heading, "paragraphs": paragraphs, "bullets": bullets})

    checklist = [
        _clean_text(item) for item in (parsed.get("checklist") or []) if _clean_text(item)
    ][:10]
    if not intro or len(sections) < 2 or len(checklist) < 3:
        print(f"[content] LLM article too thin for {topic['id']}", flush=True)
        return None

    description = _clean_text(parsed.get("meta_description"))
    article = {
        "meta_description": truncate(description, 440)
        if len(description) >= 50
        else make_meta_description(topic),
        "intro": intro,
        "sections": sections[:5],
        "checklist": checklist,
        "cta_line": _clean_text(parsed.get("cta_line"))
        or "Ready to book? Compare current prices and availability with our travel partner.",
    }

    count = article_word_count(article)
    if count < 300 or count > 620:
        print(f"[content] LLM word count {count} outside usable range for {topic['id']}", flush=True)
        return None
    return article


def build_article(topic: dict) -> tuple[dict, str]:
    article = llm_article(topic)
    source = "llm"
    if article is None:
        article = template_article(topic)
        source = "template"
    if not fit_article(article):
        article = template_article(topic)
        fit_article(article)
        source = "template"
    return article, source


FONT_BOLD_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "DejaVuSans-Bold.ttf",
]

FONT_REGULAR_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "DejaVuSans.ttf",
]


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    for path in FONT_BOLD_PATHS if bold else FONT_REGULAR_PATHS:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _mix_color(color: tuple[int, int, int], target: tuple[int, int, int], ratio: float) -> tuple[int, int, int]:
    return tuple(int(color[i] + (target[i] - color[i]) * ratio) for i in range(3))


def _gradient_background(topic: dict) -> Image.Image:
    accent = BOARD_PALETTES.get(
        topic["board_slug"],
        ((62, 96, 90), (22, 34, 32)),
    )[0]
    top = _mix_color(accent, (255, 255, 255), 0.62)
    bottom = _mix_color(accent, (255, 248, 236), 0.90)

    small = Image.new("RGB", (64, 96))
    pixels = small.load()
    for y in range(96):
        ratio = y / 95
        eased = ratio * ratio * (3 - 2 * ratio)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * eased) for i in range(3))
        for x in range(64):
            pixels[x, y] = color
    background = small.resize((PIN_W, PIN_H), Image.Resampling.BICUBIC)

    seed = int(hashlib.sha1(topic["id"].encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)
    decor = Image.new("RGBA", (PIN_W, PIN_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(decor)
    for index in range(7):
        radius = rng.randint(180, 460)
        cx = rng.randint(-120, PIN_W + 120)
        cy = rng.randint(80, 1250)
        if index % 3 == 0:
            color = (*accent, 58)
        elif index % 3 == 1:
            color = (255, 255, 255, 95)
        else:
            color = (*_mix_color(accent, (255, 255, 255), 0.35), 60)
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=color)
    decor = decor.filter(ImageFilter.GaussianBlur(80))
    return Image.alpha_composite(background.convert("RGBA"), decor)


def _split_title(title: str) -> tuple[str, str]:
    title = title.strip()

    def capitalize(text: str) -> str:
        return f"{text[0].upper()}{text[1:]}" if text else text

    if ":" in title:
        headline, tail = title.split(":", 1)
        headline, tail = headline.strip(), tail.strip()
        if headline and tail:
            return headline, capitalize(tail)
    words = title.split()
    if len(words) > 8:
        return " ".join(words[:7]), capitalize(" ".join(words[7:]))
    return title, ""


def _photo_query(topic: dict) -> str:
    query = topic["destination"].strip()
    if query.lower() in {"", "anywhere"}:
        keywords = keywords_of(topic)
        query = keywords[0] if keywords else "travel"
    return query


def _credit_label(credit: str) -> str:
    credit = str(credit or "").strip()
    if not credit:
        return ""
    if " / " in credit or credit in {"Pexels", "Unsplash", "Pixabay"}:
        return credit
    return f"{credit} / Pexels"


def _download_photo(url: str, provider: str, topic_id: str) -> Image.Image | None:
    try:
        image_response = requests.get(url, timeout=60)
        image_response.raise_for_status()
        image = Image.open(io.BytesIO(image_response.content))
        image.load()
    except (requests.RequestException, OSError, ValueError) as exc:
        print(f"[pin] {provider} download failed for {topic_id}: {exc}", flush=True)
        return None
    if image.width < 600 or image.height < 900:
        return None
    fitted = ImageOps.fit(
        image.convert("RGB"),
        (PIN_W, PIN_H),
        method=Image.Resampling.LANCZOS,
    )
    fitted = ImageEnhance.Brightness(fitted).enhance(1.07)
    fitted = ImageEnhance.Color(fitted).enhance(1.07)
    return ImageEnhance.Contrast(fitted).enhance(1.03)


def _provider_credit(name: object, provider: str) -> str:
    name = str(name or "").strip()
    return f"{name} / {provider}" if name else provider


def _pexels_photo(topic: dict) -> tuple[Image.Image, str] | None:
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        response = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": api_key},
            params={"query": _photo_query(topic), "orientation": "portrait", "per_page": 5, "size": "large"},
            timeout=40,
        )
        response.raise_for_status()
        photos = response.json().get("photos") or []
    except (requests.RequestException, ValueError) as exc:
        print(f"[pin] Pexels search failed for {topic['id']}: {exc}", flush=True)
        return None

    for photo in photos:
        if not isinstance(photo, dict):
            continue
        src = photo.get("src") or {}
        for key in ("large2x", "portrait", "original", "large"):
            url = src.get(key)
            if not url:
                continue
            fitted = _download_photo(url, "Pexels", topic["id"])
            if fitted:
                print(f"[pin] using Pexels photo for {topic['id']}", flush=True)
                return fitted, _provider_credit(photo.get("photographer"), "Pexels")
    return None


def _unsplash_photo(topic: dict) -> tuple[Image.Image, str] | None:
    access_key = os.getenv("UNSPLASH_ACCESS_KEY", "").strip()
    if not access_key:
        return None

    try:
        response = requests.get(
            "https://api.unsplash.com/search/photos",
            headers={
                "Authorization": f"Client-ID {access_key}",
                "Accept-Version": "v1",
            },
            params={"query": _photo_query(topic), "orientation": "portrait", "per_page": 5},
            timeout=40,
        )
        response.raise_for_status()
        results = response.json().get("results") or []
    except (requests.RequestException, ValueError) as exc:
        print(f"[pin] Unsplash search failed for {topic['id']}: {exc}", flush=True)
        return None

    for photo in results:
        if not isinstance(photo, dict):
            continue
        url = (photo.get("urls") or {}).get("regular")
        if not url:
            continue
        fitted = _download_photo(url, "Unsplash", topic["id"])
        if fitted:
            print(f"[pin] using Unsplash photo for {topic['id']}", flush=True)
            user = photo.get("user") or {}
            return fitted, _provider_credit(user.get("name"), "Unsplash")
    return None


def _pixabay_photo(topic: dict) -> tuple[Image.Image, str] | None:
    api_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        response = requests.get(
            "https://pixabay.com/api/",
            params={
                "key": api_key,
                "q": _photo_query(topic),
                "image_type": "photo",
                "orientation": "vertical",
                "per_page": 5,
                "safesearch": "true",
            },
            timeout=40,
        )
        response.raise_for_status()
        hits = response.json().get("hits") or []
    except (requests.RequestException, ValueError) as exc:
        print(f"[pin] Pixabay search failed for {topic['id']}: {exc}", flush=True)
        return None

    for photo in hits:
        if not isinstance(photo, dict):
            continue
        url = photo.get("largeImageURL") or photo.get("webformatURL")
        if not url:
            continue
        fitted = _download_photo(url, "Pixabay", topic["id"])
        if fitted:
            print(f"[pin] using Pixabay photo for {topic['id']}", flush=True)
            return fitted, _provider_credit(photo.get("user"), "Pixabay")
    return None


def _photo_background(topic: dict) -> tuple[Image.Image, str] | None:
    for provider in (_pexels_photo, _unsplash_photo, _pixabay_photo):
        photo = provider(topic)
        if photo:
            return photo
    return None


def _pin_background(topic: dict) -> tuple[Image.Image, str]:
    photo = _photo_background(topic)
    if photo:
        background, credit = photo
        return background.convert("RGBA"), credit
    return _gradient_background(topic), ""


def generate_pin(topic: dict, cfg: dict, pin_path: Path) -> str:
    background, credit = _pin_background(topic)
    canvas = background.convert("RGBA")
    draw = ImageDraw.Draw(canvas)

    card_x0, card_x1 = 64, 936
    card_top = 140
    pad_x = 48
    text_width = card_x1 - card_x0 - pad_x * 2
    badge_h = 48
    badge_gap = 34
    sub_gap = 26
    cta_gap = 30
    cta_h = 26
    pad_top = 46
    pad_bottom = 44
    max_card_height = 1040

    headline, subhead = _split_title(topic["title"])
    chosen = None
    for head_size in range(94, 51, -2):
        head_font = _font(head_size, bold=True)
        head_lines = _wrap_text(draw, headline, head_font, text_width)
        if not head_lines or len(head_lines) > 5:
            continue
        head_lh = int(head_size * 1.06)
        for sub_size in (42, 40, 38, 36, 34, 32, 30):
            sub_font = _font(sub_size, bold=False)
            sub_lines = _wrap_text(draw, subhead, sub_font, text_width) if subhead else []
            if len(sub_lines) > 4:
                continue
            sub_lh = int(sub_size * 1.18)
            height = pad_top + badge_h + badge_gap + len(head_lines) * head_lh
            if sub_lines:
                height += sub_gap + len(sub_lines) * sub_lh
            height += cta_gap + cta_h + pad_bottom
            if height <= max_card_height:
                chosen = (head_font, head_lines, head_lh, sub_font, sub_lines, sub_lh, height)
                break
        if chosen:
            break

    if chosen is None:
        head_font = _font(52, bold=True)
        head_lines = _wrap_text(draw, headline, head_font, text_width)[:5]
        head_lh = 55
        sub_font = _font(28, bold=False)
        sub_lines = _wrap_text(draw, subhead, sub_font, text_width)[:3] if subhead else []
        sub_lh = 33
        height = pad_top + badge_h + badge_gap + len(head_lines) * head_lh
        if sub_lines:
            height += sub_gap + len(sub_lines) * sub_lh
        height += cta_gap + cta_h + pad_bottom
        chosen = (head_font, head_lines, head_lh, sub_font, sub_lines, sub_lh, height)

    head_font, head_lines, head_lh, sub_font, sub_lines, sub_lh, card_height = chosen
    card_bottom = card_top + card_height

    shadow = Image.new("RGBA", (PIN_W, PIN_H), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle(
        (card_x0 + 6, card_top + 18, card_x1 + 6, card_bottom + 18),
        radius=44,
        fill=(24, 22, 18, 60),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(26))
    canvas = Image.alpha_composite(canvas, shadow)
    draw = ImageDraw.Draw(canvas)

    draw.rounded_rectangle(
        (card_x0, card_top, card_x1, card_bottom),
        radius=44,
        fill=(255, 250, 242, 232),
        outline=(255, 255, 255, 248),
        width=2,
    )

    accent = BOARD_PALETTES.get(topic["board_slug"], ((198, 92, 52), (0, 0, 0)))[0]
    badge_color = _mix_color(accent, (0, 0, 0), 0.18)
    next_year = datetime.now(timezone.utc).year + 1
    destination = topic["destination"].strip()
    if destination.lower() == "anywhere":
        badge_text = f"{next_year} TRAVEL GUIDE"
    else:
        badge_text = f"{destination.upper()} · {next_year}"

    badge_size = 22
    badge_font = _font(badge_size, bold=True)
    while draw.textlength(badge_text, font=badge_font) > text_width - 44 and badge_size > 16:
        badge_size -= 1
        badge_font = _font(badge_size, bold=True)
    while draw.textlength(badge_text, font=badge_font) > text_width - 44 and len(badge_text) > 4:
        badge_text = badge_text[:-2].rstrip(" ·") + "…"
    badge_w = min(text_width, draw.textlength(badge_text, font=badge_font) + 44)
    badge_x = card_x0 + pad_x
    badge_y = card_top + pad_top
    draw.rounded_rectangle(
        (badge_x, badge_y, badge_x + badge_w, badge_y + badge_h),
        radius=24,
        fill=(*badge_color, 255),
    )
    draw.text(
        (badge_x + badge_w / 2, badge_y + badge_h / 2),
        badge_text,
        font=badge_font,
        fill=(255, 255, 255, 255),
        anchor="mm",
    )

    y = badge_y + badge_h + badge_gap
    for line in head_lines:
        draw.text((card_x0 + pad_x, y), line, font=head_font, fill=(24, 27, 23, 255))
        y += head_lh
    if sub_lines:
        y += sub_gap
        for line in sub_lines:
            draw.text((card_x0 + pad_x, y), line, font=sub_font, fill=(74, 76, 68, 255))
            y += sub_lh
    y += cta_gap
    draw.text(
        (card_x0 + pad_x, y),
        "READ THE FULL GUIDE  →",
        font=_font(21, bold=True),
        fill=(*badge_color, 255),
    )

    domain = cfg["base_url"].split("//", 1)[-1].split("/", 1)[0].strip() or "artekpivov-sketch.github.io"
    credit_text = f"Photo: {_credit_label(credit)}" if credit else ""
    domain_font = _font(25, bold=True)
    credit_size = 16
    credit_font = _font(credit_size, bold=False)
    while credit_text and draw.textlength(credit_text, font=credit_font) > PIN_W - 160 and credit_size > 12:
        credit_size -= 1
        credit_font = _font(credit_size, bold=False)

    pill_w = max(
        340,
        draw.textlength(domain, font=domain_font) + 64,
        draw.textlength(credit_text, font=credit_font) + 64 if credit_text else 0,
    )
    pill_w = min(pill_w, PIN_W - 80)
    pill_h = 80 if credit_text else 62
    pill_x = (PIN_W - pill_w) / 2
    pill_y = 1400 if credit_text else 1412

    pill_shadow = Image.new("RGBA", (PIN_W, PIN_H), (0, 0, 0, 0))
    pill_shadow_draw = ImageDraw.Draw(pill_shadow)
    pill_shadow_draw.rounded_rectangle(
        (pill_x + 4, pill_y + 10, pill_x + pill_w + 4, pill_y + pill_h + 10),
        radius=pill_h / 2,
        fill=(24, 22, 18, 55),
    )
    pill_shadow = pill_shadow.filter(ImageFilter.GaussianBlur(16))
    canvas = Image.alpha_composite(canvas, pill_shadow)
    draw = ImageDraw.Draw(canvas)

    draw.rounded_rectangle(
        (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
        radius=pill_h / 2,
        fill=(255, 251, 244, 234),
        outline=(255, 255, 255, 250),
        width=2,
    )
    if credit_text:
        draw.text((PIN_W / 2, pill_y + 26), domain, font=domain_font, fill=(28, 30, 26, 255), anchor="mm")
        draw.text((PIN_W / 2, pill_y + 56), credit_text, font=credit_font, fill=(98, 98, 88, 255), anchor="mm")
    else:
        draw.text((PIN_W / 2, pill_y + 31), domain, font=domain_font, fill=(28, 30, 26, 255), anchor="mm")

    pin_path.parent.mkdir(parents=True, exist_ok=True)
    output = canvas.convert("RGB")
    output.info.pop("exif", None)
    output.save(pin_path, "JPEG", quality=90, optimize=True, progressive=True)
    try:
        shown_path = pin_path.relative_to(ROOT)
    except ValueError:
        shown_path = pin_path
    print(f"[pin] wrote {shown_path} ({pin_path.stat().st_size} bytes)", flush=True)
    return credit


def pinterest_meta(cfg: dict) -> str:
    value = str(cfg.get("pinterest_verify_meta") or "").strip()
    if not value:
        return ""
    if value.startswith("<meta"):
        return value
    return f'<meta name="p:domain_verify" content="{esc(value)}"/>'


def display_date(iso_value: str) -> str:
    try:
        moment = datetime.fromisoformat(str(iso_value).replace("Z", "+00:00"))
    except ValueError:
        return str(iso_value)
    return f"{moment.strftime('%B')} {moment.day}, {moment.year}"


def page_shell(
    cfg: dict,
    *,
    page_title: str,
    description: str,
    canonical: str,
    body: str,
    prefix: str = "",
    og_type: str = "website",
    og_image: str | None = None,
    extra_head: str = "",
    json_ld: dict | None = None,
) -> str:
    site_title = cfg["site_title"]
    verify_tag = pinterest_meta(cfg)
    og_image_tags = ""
    if og_image:
        og_image_tags = (
            f'<meta property="og:image" content="{esc(og_image)}"/>\n'
            '<meta property="og:image:width" content="1000"/>\n'
            '<meta property="og:image:height" content="1500"/>\n'
            f'<meta name="twitter:image" content="{esc(og_image)}"/>\n'
        )
    json_ld_tag = ""
    if json_ld:
        payload = json.dumps(json_ld, ensure_ascii=False).replace("</", "<\\/")
        json_ld_tag = f'<script type="application/ld+json">{payload}</script>\n'

    favicon = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
        "%3Crect width='64' height='64' rx='14' fill='%23c4552d'/%3E"
        "%3Cpath d='M18 45 L32 17 L46 45' fill='none' stroke='%23fbf7ef' stroke-width='5' "
        "stroke-linecap='round' stroke-linejoin='round'/%3E"
        "%3Cpath d='M24 36 H40' stroke='%23fbf7ef' stroke-width='5' stroke-linecap='round'/%3E"
        "%3C/svg%3E"
    )

    return f"""<!DOCTYPE html>
<html lang="{esc(cfg.get('language', 'en-US'))}">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{esc(page_title)}</title>
<meta name="description" content="{esc(description)}"/>
<link rel="canonical" href="{esc(canonical)}"/>
<meta name="robots" content="index, follow, max-image-preview:large"/>
<meta name="theme-color" content="#fbf7ef"/>
{verify_tag}
<link rel="icon" href="{favicon}"/>
<link rel="stylesheet" href="{prefix}assets/style.css"/>
<link rel="alternate" type="application/rss+xml" title="{esc(site_title)} — All guides" href="{prefix}rss/all.xml"/>
<meta property="og:type" content="{esc(og_type)}"/>
<meta property="og:site_name" content="{esc(site_title)}"/>
<meta property="og:title" content="{esc(page_title)}"/>
<meta property="og:description" content="{esc(description)}"/>
<meta property="og:url" content="{esc(canonical)}"/>
{og_image_tags}<meta name="twitter:card" content="summary_large_image"/>
<meta name="twitter:title" content="{esc(page_title)}"/>
<meta name="twitter:description" content="{esc(description)}"/>
{extra_head}{json_ld_tag}{TRAVELPAYOUTS_DRIVE}
</head>
<body>
<header class="site-header">
  <div class="wrap header-inner">
    <a class="brand" href="{prefix}index.html">
      <span class="brand-mark">R&amp;R</span>
      <span>{esc(site_title)}</span>
    </a>
    <nav class="site-nav" aria-label="Primary">
      <a href="{prefix}index.html#boards">Boards</a>
      <a href="{prefix}rss/all.xml">RSS</a>
    </nav>
  </div>
</header>
{body}
<footer class="site-footer">
  <div class="wrap footer-inner">
    <div>
      <p class="footer-brand">{esc(site_title)}</p>
      <p class="footer-copy">Independent travel guides with clear routes, honest tips, and no filler.</p>
    </div>
    <div class="footer-links">
      <a href="{prefix}index.html">All guides</a>
      <a href="{prefix}rss/all.xml">RSS</a>
      <p class="footer-disclosure">Disclosure: We may earn a commission at no extra cost to you.</p>
    </div>
  </div>
  <div class="wrap footer-base">
    <span>&copy; {datetime.now().year} {esc(site_title)}</span>
    <span>Made for curious travelers.</span>
  </div>
</footer>
</body>
</html>
"""


def render_card(entry: dict, href_prefix: str = "", asset_prefix: str = "") -> str:
    return f"""<article class="card">
  <a class="card-link" href="{href_prefix}{esc(entry['id'])}.html">
    <img src="{asset_prefix}assets/pins/{esc(entry['id'])}.jpg" alt="{esc(entry['title'])}" width="1000" height="1500" loading="lazy"/>
    <div class="card-body">
      <p class="card-board">{esc(board_name(entry['board_slug']))}</p>
      <h3>{esc(entry['title'])}</h3>
      <p class="card-copy">{esc(entry['description'])}</p>
      <span class="card-more">Read the guide <span aria-hidden="true">→</span></span>
    </div>
  </a>
</article>"""


def render_article_html(article: dict) -> str:
    parts = [f'<p class="lede">{esc(article["intro"])}</p>']
    for section in article["sections"]:
        parts.append('<section class="guide-section">')
        parts.append(f'<h2>{esc(section["heading"])}</h2>')
        for paragraph in section.get("paragraphs", []):
            parts.append(f"<p>{esc(paragraph)}</p>")
        if section.get("bullets"):
            parts.append("<ul>")
            for bullet in section["bullets"]:
                parts.append(f"<li>{esc(bullet)}</li>")
            parts.append("</ul>")
        parts.append("</section>")

    if article.get("checklist"):
        parts.append('<section class="guide-section checklist-section">')
        parts.append("<h2>Quick pre-trip checklist</h2>")
        parts.append('<ul class="checklist">')
        for item in article["checklist"]:
            parts.append(
                f'<li><span class="check" aria-hidden="true">✓</span><span>{esc(item)}</span></li>'
            )
        parts.append("</ul>")
        parts.append("</section>")
    return "\n".join(parts)


def render_guide(
    cfg: dict,
    topic: dict,
    article: dict,
    meta: dict,
    related: list[dict],
) -> str:
    base = base_url(cfg)
    topic_id = topic["id"]
    board = board_name(topic["board_slug"])
    title = topic["title"].strip()
    description = meta.get("description") or article["meta_description"]
    published_at = meta.get("published_at") or now_iso()
    word_count = int(meta.get("word_count") or article_word_count(article))
    minutes = max(1, round(word_count / 220))
    url = f"{base}/guides/{topic_id}.html"
    pin_abs = f"{base}/assets/pins/{topic_id}.jpg"

    affiliate = topic["affiliate_url"].strip()
    if not affiliate.startswith(("http://", "https://")):
        affiliate = "#"
    cta_text = (topic.get("cta_text") or "Check tours and hotels").strip()
    board_feed = f"../rss/{topic['board_slug']}.xml"

    credit = meta.get("photo_credit") or ""
    credit_html = (
        f'<p class="photo-credit">Photo: {esc(_credit_label(credit))}</p>' if credit else ""
    )
    if topic["destination"].strip().lower() == "anywhere":
        eyebrow = board
    else:
        eyebrow = f"{board} · {topic['destination']}"

    related_html = ""
    if related:
        cards = "\n".join(render_card(entry, href_prefix="", asset_prefix="../") for entry in related)
        related_html = f"""<section class="related">
  <div class="section-head">
    <div><p class="eyebrow">Keep exploring</p><h2>More {esc(board)} guides</h2></div>
    <a class="rss-link" href="{board_feed}">RSS feed</a>
  </div>
  <div class="related-grid">{cards}</div>
</section>"""

    extra_head = (
        f'<link rel="alternate" type="application/rss+xml" '
        f'title="{esc(cfg["site_title"])} — {esc(board)}" href="{board_feed}"/>\n'
    )

    json_ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": title,
        "description": description,
        "datePublished": published_at,
        "dateModified": published_at,
        "image": [pin_abs],
        "author": {"@type": "Organization", "name": cfg["author"]},
        "publisher": {"@type": "Organization", "name": cfg["author"]},
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
    }

    body = f"""<main class="wrap guide-main">
  <nav class="crumbs" aria-label="Breadcrumb">
    <a href="../index.html">All guides</a><span aria-hidden="true">/</span><span>{esc(board)}</span>
  </nav>
  <header class="guide-header">
    <p class="eyebrow">{esc(eyebrow)}</p>
    <h1>{esc(title)}</h1>
    <p class="guide-meta">Published {esc(display_date(published_at))} · {word_count} words · {minutes} min read</p>
  </header>
  <div class="guide-layout">
    <article class="guide-article">
      {render_article_html(article)}
      <section class="cta-panel" aria-label="Plan this trip">
        <p class="cta-kicker">Next step</p>
        <h2>Turn this route into a real trip</h2>
        <p>{esc(article['cta_line'])}</p>
        <a class="cta-button" href="{esc(affiliate)}" target="_blank" rel="sponsored nofollow noopener">{esc(cta_text)} <span aria-hidden="true">→</span></a>
        <p class="disclosure">Disclosure: We may earn a commission at no extra cost to you.</p>
      </section>
    </article>
    <aside class="guide-aside">
      <figure class="pin-figure">
        <img src="../assets/pins/{esc(topic_id)}.jpg" alt="{esc(title)}" width="1000" height="1500"/>
        <figcaption>Save this pin to your {esc(board)} board on Pinterest.</figcaption>
      </figure>
      {credit_html}
      <div class="aside-note">
        <p class="eyebrow">Board feed</p>
        <h2>{esc(board)} guides</h2>
        <p>New routes publish daily. Follow the feed to keep up.</p>
        <a class="rss-link" href="{board_feed}">Open RSS feed</a>
      </div>
    </aside>
  </div>
  {related_html}
</main>"""

    return page_shell(
        cfg,
        page_title=f"{title} | {cfg['site_title']}",
        description=description,
        canonical=url,
        body=body,
        prefix="../",
        og_type="article",
        og_image=pin_abs,
        extra_head=extra_head,
        json_ld=json_ld,
    )


def render_index(cfg: dict, guides: list[dict]) -> str:
    base = base_url(cfg)
    site_title = cfg["site_title"]
    board_slugs: list[str] = []
    for entry in guides:
        if entry["board_slug"] not in board_slugs:
            board_slugs.append(entry["board_slug"])
    ordered_boards = [slug for slug in BOARD_ORDER if slug in board_slugs]
    ordered_boards += [slug for slug in board_slugs if slug not in ordered_boards]
    if not ordered_boards:
        ordered_boards = list(BOARD_ORDER)

    by_board: dict[str, list[dict]] = {slug: [] for slug in ordered_boards}
    for entry in guides:
        by_board.setdefault(entry["board_slug"], []).append(entry)

    chips = "\n".join(
        f'<a href="#board-{esc(slug)}">{esc(board_name(slug))} <span>{len(by_board.get(slug, []))}</span></a>'
        for slug in ordered_boards
    )
    chips_html = f'<nav class="board-chips" aria-label="Boards">{chips}</nav>' if guides else ""

    sections = []
    for slug in ordered_boards:
        entries = by_board.get(slug, [])
        if entries:
            cards = "\n".join(render_card(entry, href_prefix="guides/") for entry in entries)
            content = f'<div class="guide-grid">{cards}</div>'
        else:
            content = (
                '<p class="empty-note">New guides for this board are queued and will publish soon.</p>'
            )
        sections.append(
            f"""<section class="board-section" id="board-{esc(slug)}">
  <div class="section-head">
    <div><p class="eyebrow">Pinterest board</p><h2>{esc(board_name(slug))}</h2></div>
    <a class="rss-link" href="rss/{esc(slug)}.xml">RSS feed</a>
  </div>
  {content}
</section>"""
        )

    latest = guides[0] if guides else None
    latest_link = (
        f'<a class="text-link" href="guides/{esc(latest["id"])}.html">Read the latest guide <span aria-hidden="true">→</span></a>'
        if latest
        else ""
    )

    if guides:
        boards_content = "\n".join(sections)
    else:
        boards_content = (
            '<div class="empty-state"><h3>The first guides are on the way</h3>'
            "<p>Routes, pins, and RSS feeds appear here automatically after the next daily build.</p></div>"
        )

    body = f"""<main>
  <section class="hero">
    <div class="wrap hero-grid">
      <div class="hero-copy">
        <p class="eyebrow">Independent travel guides</p>
        <h1>{esc(site_title)}</h1>
        <p class="hero-lede">{esc(cfg["site_description"])}</p>
        <div class="hero-actions">
          <a class="button" href="#boards">Browse guides</a>
          {latest_link}
        </div>
      </div>
      <div class="hero-stats">
        <div class="stat"><b>{len(guides)}</b><span>Guides published</span></div>
        <div class="stat"><b>{len([s for s in ordered_boards if by_board.get(s)])}</b><span>Pinterest boards</span></div>
        <div class="stat"><b>{cfg["daily_publish_limit"]}</b><span>New guides daily</span></div>
      </div>
    </div>
  </section>
  <section class="wrap boards" id="boards">
    <div class="section-head">
      <div><p class="eyebrow">Browse by board</p><h2>Plan your next route</h2></div>
      <a class="rss-link" href="rss/all.xml">All guides RSS</a>
    </div>
    {chips_html}
    {boards_content}
  </section>
</main>"""

    json_ld = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": site_title,
        "url": f"{base}/index.html",
        "description": cfg["site_description"],
    }

    return page_shell(
        cfg,
        page_title=f"{site_title} — Practical Travel Routes",
        description=cfg["site_description"],
        canonical=f"{base}/index.html",
        body=body,
        og_type="website",
        og_image=(
            f"{base}/assets/pins/{latest['id']}.jpg" if latest else None
        ),
        json_ld=json_ld,
    )


def extract_meta_description(markup: str) -> str:
    match = re.search(r'<meta name="description" content="([^"]*)"', markup)
    return html.unescape(match.group(1)) if match else ""


def iso_from_mtime(path: Path) -> str:
    moment = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_manifest(topics: list[dict], published: dict[str, dict]) -> list[dict]:
    entries: list[dict] = []
    for topic in topics:
        if topic["status"] != "published":
            continue
        topic_id = topic["id"]
        meta = published.get(topic_id, {})
        html_path = GUIDES_DIR / f"{topic_id}.html"
        pin_path = PINS_DIR / f"{topic_id}.jpg"

        description = str(meta.get("description") or "")
        if not description and html_path.exists():
            description = extract_meta_description(html_path.read_text(encoding="utf-8"))
        if not description:
            description = make_meta_description(topic)

        entries.append(
            {
                "id": topic_id,
                "board_slug": topic["board_slug"],
                "destination": topic["destination"],
                "title": topic["title"].strip(),
                "description": truncate(description, 450),
                "published_at": str(meta.get("published_at") or now_iso()),
                "word_count": int(meta.get("word_count") or 0),
                "photo_credit": str(meta.get("photo_credit") or ""),
                "pin_path": f"assets/pins/{topic_id}.jpg",
                "pin_bytes": pin_path.stat().st_size if pin_path.exists() else 0,
            }
        )

    entries.sort(key=lambda item: (item["published_at"], item["id"]), reverse=True)
    return entries


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def main() -> None:
    cfg = load_config()
    topics = load_topics()
    published = load_published()

    for directory in (GUIDES_DIR, PINS_DIR, MANIFEST_PATH.parent):
        directory.mkdir(parents=True, exist_ok=True)
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")

    topics_by_id = {topic["id"]: topic for topic in topics}
    limit = cfg["daily_publish_limit"]
    queued = [topic for topic in topics if topic["status"] == "queued"][:limit]
    print(f"[content] publishing up to {limit} queued topic(s); found {len(queued)}", flush=True)

    articles: dict[str, dict] = {}

    for topic in queued:
        topic_id = topic["id"]
        article, source = build_article(topic)
        word_count = article_word_count(article)
        credit = generate_pin(topic, cfg, PINS_DIR / f"{topic_id}.jpg")
        topic["status"] = "published"
        articles[topic_id] = article
        published[topic_id] = {
            "published_at": now_iso(),
            "description": article["meta_description"],
            "photo_credit": credit,
            "word_count": word_count,
        }
        print(f"[content] {topic_id}: {source}, {word_count} words", flush=True)

    for topic in topics:
        if topic["status"] != "published":
            continue
        topic_id = topic["id"]
        html_path = GUIDES_DIR / f"{topic_id}.html"
        pin_path = PINS_DIR / f"{topic_id}.jpg"
        entry = published.setdefault(
            topic_id,
            {
                "published_at": iso_from_mtime(html_path) if html_path.exists() else now_iso(),
                "description": "",
                "photo_credit": "",
                "word_count": 0,
            },
        )
        if not entry.get("published_at"):
            entry["published_at"] = iso_from_mtime(html_path) if html_path.exists() else now_iso()

        if not pin_path.exists():
            entry["photo_credit"] = generate_pin(topic, cfg, pin_path)

        if not html_path.exists():
            article = articles.get(topic_id)
            if article is None:
                article, source = build_article(topic)
                articles[topic_id] = article
                print(f"[content] rebuilt missing page {topic_id} ({source})", flush=True)
            entry["description"] = article["meta_description"]
            entry["word_count"] = article_word_count(article)
        else:
            if not entry.get("description"):
                entry["description"] = (
                    extract_meta_description(html_path.read_text(encoding="utf-8"))
                    or make_meta_description(topic)
                )
            entry.setdefault("word_count", 0)

    valid_ids = set(topics_by_id)
    published = {key: value for key, value in published.items() if key in valid_ids}

    save_topics(topics)
    save_published(published)

    guides = build_manifest(topics, published)
    write_text(
        MANIFEST_PATH,
        json.dumps({"generated_at": now_iso(), "guides": guides}, ensure_ascii=False, indent=2) + "\n",
    )

    for topic_id, article in articles.items():
        topic = topics_by_id[topic_id]
        related = [
            entry
            for entry in guides
            if entry["board_slug"] == topic["board_slug"] and entry["id"] != topic_id
        ][:3]
        page = render_guide(cfg, topic, article, published[topic_id], related)
        write_text(GUIDES_DIR / f"{topic_id}.html", page)
        print(f"[content] wrote site/guides/{topic_id}.html", flush=True)

    index_page = render_index(cfg, guides)
    write_text(SITE_DIR / "index.html", index_page)
    print(
        f"[content] done: {len(queued)} new guide(s), {len(guides)} published total",
        flush=True,
    )


if __name__ == "__main__":
    main()
