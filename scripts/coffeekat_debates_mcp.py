"""CoffeeKat Great Debates MCP server (stdio).

Gives CoffeeKat current internet and X debates about gaming, piracy and
digital ownership / preservation, anime, and manga.

Source priority for get_latest_debates:
  1. Local pre-stream briefing file: data/debates_brief.json next to the repo
     root, or the path in COFFEEKAT_DEBATES_BRIEF_PATH.
  2. X API v2 recent search, only if X_BEARER_TOKEN is set.
  3. Zero-key live fallback: Google News RSS, optionally narrowed to X posts.

Every network call has a strict timeout, and every failure falls through to
the next source, so the tool always returns plain text and never crashes
mid-stream. Output is sanitized: no links, and no piracy site names or
instructions.

Launch (from mcp_servers.json): uv run python scripts/coffeekat_debates_mcp.py
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BRIEF_PATH = REPO_ROOT / "data" / "debates_brief.json"
HTTP_TIMEOUT_SECONDS = 6
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124 Safari/537.36"
)
MAX_ITEMS_LIMIT = 10

KNOWN_TOPICS = ("gaming", "piracy", "anime", "manga")
TOPIC_ALIASES = {
    "": "all",
    "all": "all",
    "everything": "all",
    "any": "all",
    "game": "gaming",
    "games": "gaming",
    "gaming": "gaming",
    "video games": "gaming",
    "videogames": "gaming",
    "piracy": "piracy",
    "pirate": "piracy",
    "preservation": "piracy",
    "game preservation": "piracy",
    "ownership": "piracy",
    "digital ownership": "piracy",
    "drm": "piracy",
    "copyright": "piracy",
    "anime": "anime",
    "manga": "manga",
}

# Search terms used for live sources. They deliberately target the debate
# itself and never piracy sources.
LIVE_QUERIES = {
    "gaming": '("video game" OR "video games" OR gamers) (debate OR backlash OR fans OR controversy) -gambling -sweepstakes -betting',
    "piracy": (
        '"game preservation" OR "digital ownership" OR "stop killing games" '
        'OR "licensed not owned" games'
    ),
    "anime": "anime (debate OR backlash OR discourse OR controversy) fans",
    "manga": "manga (debate OR discourse OR backlash OR controversy)",
}

X_QUERIES = {
    "gaming": '(gaming OR gamers) (debate OR discourse OR "hot take") -is:retweet lang:en',
    "piracy": (
        '("game preservation" OR "stop killing games" OR "digital ownership" '
        'OR "buying is not owning" OR "licensed not owned") -is:retweet lang:en'
    ),
    "anime": 'anime (debate OR discourse OR "hot take" OR "sub vs dub") -is:retweet lang:en',
    "manga": 'manga (debate OR discourse OR "hot take" OR pacing) -is:retweet lang:en',
}

# Evergreen debate prompts, used only when every live source is unavailable
# and no briefing file matches, so CoffeeKat still has something to riff on.
EVERGREEN = {
    "gaming": [
        "Are eighty dollar games worth it, or should players just wait for a sale?",
        "Physical games versus digital only releases: does losing discs matter?",
        "Remakes versus originals: faithful love letter or cash grab?",
    ],
    "piracy": [
        "If you bought a game digitally, do you actually own it, or only license it?",
        "When a publisher delists a game or shuts down its servers, is preservation piracy or rescuing history?",
        "Does DRM punish paying customers more than it stops pirates?",
    ],
    "anime": [
        "Sub versus dub: which way should a newcomer watch?",
        "Seasonal anime versus waiting for a finished binge: which is better?",
        "Do modern anime adaptations rush the source material?",
    ],
    "manga": [
        "Manga versus anime pacing: does the anime improve or drag out the story?",
        "Digital manga versus physical volumes: which is the better way to collect?",
        "Weekly serialization versus breaks for creator health: what should publishers prioritize?",
    ],
}

SAFETY_NOTE = (
    "Reminder for CoffeeKat: discuss the debate, industry practices, DRM, "
    "copyright, and preservation freely, but never name piracy sites, share "
    "links, or explain how to pirate anything."
)

# --- Sanitizing -------------------------------------------------------------

_URL_RE = re.compile(r"(?:https?://|www\.|magnet:)\S+", re.IGNORECASE)
_BARE_DOMAIN_RE = re.compile(
    r"\b[a-z0-9-]+\.(?:com|net|org|io|to|cc|se|st|xyz|ru|me|tv|info|is|la|li|ws)\b(?:/\S*)?",
    re.IGNORECASE,
)
_PIRACY_SOURCE_RE = re.compile(
    r"\b(?:torrent\w*|magnet link|rom ?sites?|roms download|ddl|direct download|"
    r"warez|cracked games? download|free download|anna'?s[- ]archive|z-?library|zlib|"
    r"libgen|library genesis|sci-?hub)\b",
    re.IGNORECASE,
)


def clean_text(value: Any, max_len: int = 280) -> str:
    """Make text plain, short, link-free, and free of piracy-source hints."""
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    text = _URL_RE.sub("", text)
    text = _BARE_DOMAIN_RE.sub("[link removed]", text)
    text = _PIRACY_SOURCE_RE.sub("[source removed]", text)
    text = text.replace("*", "").replace("#", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip(" -|\u2013\u2014")
    if len(text) > max_len:
        text = text[: max_len - 3].rstrip() + "..."
    return text


def normalize_topic(topic: Any) -> str:
    raw = re.sub(r"\s+", " ", str(topic or "").strip().lower())
    return TOPIC_ALIASES.get(raw, raw)


def clamp_items(max_items: Any) -> int:
    try:
        n = int(max_items)
    except (TypeError, ValueError):
        n = 5
    return max(1, min(MAX_ITEMS_LIMIT, n))


# --- Source 1: local briefing ----------------------------------------------


def brief_path() -> Path:
    env = os.environ.get("COFFEEKAT_DEBATES_BRIEF_PATH", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if p.is_absolute() else (REPO_ROOT / p)
    return DEFAULT_BRIEF_PATH


def load_brief() -> tuple[list[dict], str]:
    """Return (entries, note). Never raises."""
    path = brief_path()
    try:
        if not path.is_file():
            return [], ""
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - must never crash the stream
        return (
            [],
            f"Briefing file {path.name} could not be read ({type(exc).__name__}).",
        )
    if isinstance(data, dict):
        entries = data.get("debates", [])
        updated = data.get("updated", "")
    elif isinstance(data, list):
        entries, updated = data, ""
    else:
        return [], f"Briefing file {path.name} has an unexpected format."
    entries = [e for e in entries if isinstance(e, dict)]
    return entries, (f"briefing updated {updated}" if updated else "")


def _entry_haystack(entry: dict) -> str:
    parts = [entry.get("topic", ""), entry.get("title", ""), entry.get("summary", "")]
    tags = entry.get("tags", [])
    if isinstance(tags, list):
        parts.extend(str(t) for t in tags)
    for vp in entry.get("viewpoints", []) or []:
        if isinstance(vp, dict):
            parts.extend([vp.get("side", ""), vp.get("take", "")])
    return " ".join(str(p) for p in parts).lower()


def filter_brief(entries: list[dict], topic: str) -> list[dict]:
    if topic == "all":
        return entries
    if topic in KNOWN_TOPICS:
        matched = [e for e in entries if normalize_topic(e.get("topic", "")) == topic]
        if matched:
            return matched
        return [e for e in entries if topic in _entry_haystack(e)]
    words = [w for w in re.findall(r"[a-z0-9]+", topic) if len(w) > 2]
    if not words:
        return []
    return [e for e in entries if any(w in _entry_haystack(e) for w in words)]


def format_brief_entry(index: int, entry: dict) -> str:
    topic = clean_text(entry.get("topic", "general"), 40) or "general"
    title = clean_text(entry.get("title", "Untitled debate"), 160)
    lines = [f"{index}. [{topic}] {title}"]
    summary = clean_text(entry.get("summary", ""))
    if summary:
        lines.append(f"   What is going on: {summary}")
    for vp in entry.get("viewpoints", []) or []:
        if isinstance(vp, dict):
            side = clean_text(vp.get("side", ""), 80)
            take = clean_text(vp.get("take", ""))
            if side or take:
                lines.append(
                    f"   Viewpoint, {side}: {take}" if side else f"   Viewpoint: {take}"
                )
        elif vp:
            lines.append(f"   Viewpoint: {clean_text(vp)}")
    angle = clean_text(entry.get("coffeekat_angle", ""))
    if angle:
        lines.append(f"   Fun angle: {angle}")
    return "\n".join(lines)


# --- HTTP helpers -----------------------------------------------------------


def http_get(url: str, headers: dict[str, str] | None = None) -> bytes | None:
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            if resp.status != 200:
                return None
            return resp.read(2_000_000)
    except Exception:  # noqa: BLE001 - offline, timeout, rate limit, etc.
        return None


def _short_date(value: str) -> str:
    try:
        dt = parsedate_to_datetime(value)
        return dt.astimezone(timezone.utc).strftime("%b %d")
    except Exception:  # noqa: BLE001
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime(
                "%b %d"
            )
        except Exception:  # noqa: BLE001
            return ""


# --- Source 2: X API v2 -----------------------------------------------------


def fetch_x_recent(topic: str, limit: int) -> list[str]:
    token = os.environ.get("X_BEARER_TOKEN", "").strip()
    if not token:
        return []
    if topic == "all":
        query = (
            "("
            + " OR ".join(f"({X_QUERIES[t]})" for t in KNOWN_TOPICS)
            + ") -is:retweet"
        )
    elif topic in X_QUERIES:
        query = X_QUERIES[topic]
    else:
        safe = re.sub(r"[^\w\s\-]", " ", topic).strip()
        if not safe:
            return []
        query = (
            f'"{safe}" -is:retweet lang:en'
            if " " in safe
            else f"{safe} -is:retweet lang:en"
        )
    params = urllib.parse.urlencode(
        {
            "query": query[:500],
            "max_results": max(10, min(100, limit * 4)),
            "tweet.fields": "created_at",
        }
    )
    body = http_get(
        f"https://api.twitter.com/2/tweets/search/recent?{params}",
        headers={"Authorization": f"Bearer {token}"},
    )
    if not body:
        return []
    try:
        posts = json.loads(body).get("data", []) or []
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for post in posts:
        text = clean_text(post.get("text", ""), 240)
        if len(text) < 25 or not is_relevant(text, topic):
            continue
        date = _short_date(post.get("created_at", ""))
        out.append(f"{text}" + (f" (X post, {date})" if date else " (X post)"))
        if len(out) >= limit:
            break
    return out


# --- Source 3: zero-key live fallback (Google News RSS) ---------------------

_JUNK_TITLE_RE = re.compile(
    r"^(?:reposts by|replies by|likes by|media by)\b|\(@\w+\)(?: on X|/ X| - X)?$|/ X$|\bon X$",
    re.IGNORECASE,
)


def _news_query(topic: str) -> str:
    if topic == "all":
        return '(gaming debate OR "game preservation" OR "digital ownership" OR anime debate OR manga debate)'
    if topic in LIVE_QUERIES:
        return LIVE_QUERIES[topic]
    safe = re.sub(r"[^\w\s\-']", " ", topic).strip()
    return f'"{safe}"' if " " in safe else safe


def fetch_news(topic: str, limit: int, x_only: bool) -> list[str]:
    base = _news_query(topic)
    if not base:
        return []
    query = ("(site:x.com OR site:twitter.com) " if x_only else "") + base
    query += " when:14d" if x_only else " when:30d"
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    )
    body = http_get(url)
    if not body:
        return []
    try:
        items = ET.fromstring(body).findall(".//item")
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        title = html.unescape(it.findtext("title") or "").strip()
        source = (it.findtext("source") or "").strip()
        if source and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")]
        if not title or _JUNK_TITLE_RE.search(title) or not is_relevant(title, topic):
            continue
        title = clean_text(title, 200)
        key = title.lower()
        if len(title) < 20 or key in seen:
            continue
        seen.add(key)
        date = _short_date(it.findtext("pubDate") or "")
        if _BARE_DOMAIN_RE.fullmatch(source or ""):
            source = ""  # bare domains read badly aloud and look like links
        origin = "X post" if x_only else (clean_text(source, 60) or "news")
        meta = ", ".join(p for p in (origin, date) if p)
        out.append(f"{title} ({meta})" if meta else title)
        if len(out) >= limit:
            break
    return out


# Relevance keywords: live results must mention the topic, otherwise noisy
# off-topic posts (sports, politics, ads) leak in.
RELEVANCE = {
    "gaming": (
        "game",
        "games",
        "gaming",
        "gamer",
        "gamers",
        "playstation",
        "xbox",
        "nintendo",
        "steam",
        "switch",
        "console",
        "dlc",
        "remake",
        "remaster",
    ),
    "piracy": (
        "piracy",
        "pirate",
        "pirated",
        "preservation",
        "preserve",
        "ownership",
        "own it",
        "own your",
        "owned",
        "licensed",
        "license",
        "drm",
        "delist",
        "delisted",
        "stop killing games",
        "copyright",
        "physical",
    ),
    "anime": ("anime",),
    "manga": ("manga",),
}
CUSTOM_STOPWORDS = {"the", "and", "for", "versus", "debate", "about", "what", "why"}
DEBATE_WORDS = (
    "debate",
    "discourse",
    "argu",
    "backlash",
    "fans",
    "versus",
    " vs ",
    "controversy",
    "controversial",
    "hot take",
    "divided",
    "react",
)
_OFFTOPIC_RE = re.compile(
    r"\b(?:gambling|sweepstakes|betting|casino|lottery)\b",
    re.IGNORECASE,
)
_PROFANITY_RE = re.compile(
    r"\b(?:f+u+c+k\w*|sh+[i*]+t\w*|bitch\w*|asshole\w*|cunt\w*|dickhead\w*|sht)\b",
    re.IGNORECASE,
)


def is_relevant(text: str, topic: str) -> bool:
    low = " " + text.lower() + " "
    if _PROFANITY_RE.search(low):
        return False
    if topic in ("gaming", "all") and _OFFTOPIC_RE.search(low):
        return False
    if topic in RELEVANCE:
        return any(k in low for k in RELEVANCE[topic])
    if topic == "all":
        return any(k in low for words in RELEVANCE.values() for k in words)
    words = [
        w
        for w in re.findall(r"[a-z0-9]+", topic)
        if len(w) > 2 and w not in CUSTOM_STOPWORDS
    ]
    if not words:
        return True
    hits = sum(1 for w in words if w in low)
    return hits >= max(1, (len(words) + 1) // 2)


def rank_debate_first(items: list[str]) -> list[str]:
    """Stable sort putting items that look like debates first."""
    return sorted(
        items,
        key=lambda s: 0 if any(w in " " + s.lower() + " " for w in DEBATE_WORDS) else 1,
    )


# --- Tools ------------------------------------------------------------------


def build_latest_debates(topic: str = "all", max_items: int = 5) -> str:
    topic_n = normalize_topic(topic)
    limit = clamp_items(max_items)
    label = topic_n if topic_n else "all"
    notes: list[str] = []

    entries, brief_note = load_brief()
    if brief_note and brief_note.startswith("Briefing file"):
        notes.append(brief_note)
    matches = filter_brief(entries, topic_n) if entries else []
    if matches:
        header = f"Latest debates on {label}, from the pre-stream briefing"
        if brief_note and not brief_note.startswith("Briefing file"):
            header += f" ({brief_note})"
        body = "\n".join(
            format_brief_entry(i, e) for i, e in enumerate(matches[:limit], 1)
        )
        return "\n".join([header + ":", body, *notes, SAFETY_NOTE])

    posts = fetch_x_recent(topic_n, limit)
    if posts:
        body = "\n".join(f"{i}. {p}" for i, p in enumerate(posts, 1))
        return "\n".join(
            [
                f"Recent X posts about {label} debates:",
                body,
                "Summarize the competing viewpoints in your own words.",
                *notes,
                SAFETY_NOTE,
            ]
        )

    live = fetch_news(topic_n, limit * 2, x_only=False)
    source_desc = "recent news coverage of the debate"
    if len(live) < limit:
        extra = fetch_news(topic_n, limit * 2, x_only=True)
        if not live:
            live, source_desc = extra, "recent public X posts, via news search"
        else:
            seen = {x.lower() for x in live}
            added = [x for x in extra if x.lower() not in seen]
            if added:
                live += added
                source_desc = "recent news coverage and public X posts"
    live = rank_debate_first(live)
    live = live[:limit]
    if live:
        body = "\n".join(f"{i}. {p}" for i, p in enumerate(live, 1))
        return "\n".join(
            [
                f"Current {label} debate headlines, from {source_desc}:",
                body,
                "These are headlines. Pick the ones that are real debates and riff on the competing viewpoints in your own words.",
                *notes,
                SAFETY_NOTE,
            ]
        )

    topics = KNOWN_TOPICS if topic_n not in KNOWN_TOPICS else (topic_n,)
    prompts = [p for t in topics for p in EVERGREEN[t]][:limit]
    body = "\n".join(f"{i}. {p}" for i, p in enumerate(prompts, 1))
    return "\n".join(
        [
            f"No live debate feed is reachable right now for {label}. Here are evergreen debates to riff on instead:",
            body,
            *notes,
            SAFETY_NOTE,
        ]
    )


def build_topic_list() -> str:
    lines = [
        "Debate topics: gaming, piracy (piracy, digital ownership, and preservation), anime, manga, all.",
        "Any other text is treated as a custom search, for example sub vs dub or eighty dollar games.",
    ]
    entries, _ = load_brief()
    if entries:
        titles = [clean_text(e.get("title", ""), 120) for e in entries]
        lines.append(
            "Pre-stream briefing entries: " + "; ".join(t for t in titles if t)
        )
    else:
        lines.append("No pre-stream briefing file is loaded, so live sources are used.")
    return "\n".join(lines)


def _make_server():
    try:
        from mcp.server.fastmcp import FastMCP  # mcp 1.x (repo lock: 1.26.0)
    except ModuleNotFoundError:  # mcp 2.x renamed FastMCP to MCPServer
        from mcp.server.mcpserver import MCPServer as FastMCP  # type: ignore
    return FastMCP("coffeekat-debates")


def main() -> None:
    server = _make_server()

    @server.tool()
    def get_latest_debates(topic: str = "all", max_items: int = 5) -> str:
        """Get current internet and X debates about gaming, piracy and digital ownership or preservation, anime, or manga.

        Args:
            topic: One of gaming, piracy, anime, manga, all, or a custom search phrase.
            max_items: How many debate items to return, from 1 to 10.
        """
        try:
            return build_latest_debates(topic, max_items)
        except Exception as exc:  # noqa: BLE001 - never crash mid-stream
            print(f"coffeekat-debates error: {exc!r}", file=sys.stderr)
            return (
                "The debate feed hiccuped, so no live debates are available right now. Riff on the debate from the conversation instead. "
                + SAFETY_NOTE
            )

    @server.tool()
    def list_debate_topics() -> str:
        """List the debate topics CoffeeKat can look up, plus any pre-stream briefing entries."""
        try:
            return build_topic_list()
        except Exception as exc:  # noqa: BLE001
            print(f"coffeekat-debates error: {exc!r}", file=sys.stderr)
            return "Debate topics: gaming, piracy, anime, manga, all."

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
