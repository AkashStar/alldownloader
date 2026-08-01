"""
searcher.py — Pornhub search logic using pornhub-api.

Handles:
  - Natural-language intent detection (video vs shortie, ordering, period)
  - Video search via PornhubApi
  - Result normalisation (consistent dict format, fixed domain)
"""

import logging
import re
from typing import Literal

from pornhub_api import PornhubApi  # type: ignore

logger = logging.getLogger(__name__)

# Single shared API client (stateless, safe to reuse)
_api = PornhubApi()

# ---------------------------------------------------------------------------
# Keyword sets for intent detection
# ---------------------------------------------------------------------------

# Words that indicate the user wants short-form content (Shorties)
_SHORTIE_WORDS = {
    "shortie", "shorties", "short", "shorts", "clip", "clips",
    "quick", "brief", "mini",
}

# Words that indicate "newest" ordering
_NEWEST_WORDS = {"new", "newest", "latest", "recent", "fresh"}

# Words that indicate "top rated" ordering
_RATED_WORDS = {"rated", "rating", "top", "best"}

# Words that indicate "featured" ordering
_FEATURED_WORDS = {"featured", "recommended", "picked"}

# Words that indicate a specific period
_PERIOD_MAP = {
    "today":   "weekly",   # Pornhub API has no "daily"; use weekly as closest
    "daily":   "weekly",
    "week":    "weekly",
    "weekly":  "weekly",
    "month":   "monthly",
    "monthly": "monthly",
    "ever":    "alltime",
    "alltime": "alltime",
    "all":     "alltime",
}

# All "stop words" that should be stripped when cleaning the search query
_STOP_WORDS = (
    _SHORTIE_WORDS
    | _NEWEST_WORDS
    | _RATED_WORDS
    | _FEATURED_WORDS
    | set(_PERIOD_MAP.keys())
    | {"video", "videos", "porn", "search", "find", "show", "me", "some", "a", "the"}
)

SearchType    = Literal["video", "shortie"]
OrderingType  = Literal["mostviewed", "newest", "rating", "featured"]
PeriodType    = Literal["weekly", "monthly", "alltime"]

# ---------------------------------------------------------------------------
# Intent detection
# ---------------------------------------------------------------------------

def detect_intent(text: str) -> tuple[str, SearchType, OrderingType, PeriodType]:
    """
    Parse a free-text query into structured search intent.

    Returns:
        (cleaned_query, search_type, ordering, period)

    Examples:
        "doggy style shortie"          → ("doggy style", "shortie", "mostviewed", "weekly")
        "new lesbian videos"           → ("lesbian", "video", "newest", "weekly")
        "best blowjob clips this month"→ ("blowjob", "shortie", "rating", "monthly")
    """
    lower = text.lower()
    words = lower.split()
    word_set = set(words)

    # --- Search type ---
    search_type: SearchType = "shortie" if word_set & _SHORTIE_WORDS else "video"

    # --- Ordering ---
    if word_set & _NEWEST_WORDS:
        ordering: OrderingType = "newest"
    elif word_set & _RATED_WORDS:
        ordering = "rating"
    elif word_set & _FEATURED_WORDS:
        ordering = "featured"
    else:
        ordering = "mostviewed"

    # --- Period ---
    period: PeriodType = "weekly"  # default
    for word, mapped in _PERIOD_MAP.items():
        if word in word_set:
            period = mapped  # type: ignore[assignment]
            break

    # --- Clean query: remove intent words so only the topic remains ---
    cleaned_words = [w for w in text.split() if w.lower() not in _STOP_WORDS]
    cleaned_query = " ".join(cleaned_words).strip()
    # Fall back to original if everything got stripped
    if not cleaned_query:
        cleaned_query = text.strip()

    logger.debug(
        "Intent detected — type=%s ordering=%s period=%s query=%r",
        search_type, ordering, period, cleaned_query,
    )
    return cleaned_query, search_type, ordering, period


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def search_videos(
    query: str,
    ordering: OrderingType = "mostviewed",
    period: PeriodType = "weekly",
    page: int = 1,
) -> list[dict]:
    """
    Search Pornhub for regular videos.

    Returns a list of normalised result dicts:
        {title, viewkey, url, duration, views, thumb}
    """
    logger.info("Searching videos: %r (ordering=%s period=%s page=%d)", query, ordering, period, page)

    try:
        result = _api.search.search_videos(
            query,
            ordering=ordering,
            period=period,
            page=page,
        )
        return [_normalise(v) for v in result]
    except Exception as exc:
        logger.error("Video search failed: %s", exc, exc_info=True)
        return []


def search_shorties(
    query: str,
    ordering: OrderingType = "mostviewed",
    period: PeriodType = "weekly",
    page: int = 1,
) -> list[dict]:
    """
    Search Pornhub for short-form content (Shorties / Shorts).

    The Pornhub API doesn't expose a dedicated shorties endpoint, so we search
    all videos ordered by duration (shortest first) by passing a low max-duration
    tag. In practice we search normally and flag short results.
    Falls back to a regular video search with 'newest' ordering for freshness.
    """
    logger.info("Searching shorties: %r (ordering=%s page=%d)", query, ordering, page)

    # Shorties are typically under 5 minutes — search and prefer short results
    try:
        result = _api.search.search_videos(
            query,
            ordering=ordering,
            period=period,
            page=page,
        )
        items = [_normalise(v) for v in result]
        # Sort: items under 5 min first, then the rest (stable sort)
        items.sort(key=lambda v: (_duration_seconds(v["duration"]) > 300))
        return items
    except Exception as exc:
        logger.error("Shortie search failed: %s", exc, exc_info=True)
        return []


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise(video) -> dict:
    """
    Convert a pornhub-api video object to a plain dict with a clean .com URL.
    """
    raw_url: str = str(video.url)
    # API sometimes returns .org domain — normalise to .com
    clean_url = raw_url.replace("pornhub.org", "pornhub.com")

    # Extract viewkey from URL or use video_id
    m = re.search(r"viewkey=(ph[0-9a-f]+)", clean_url)
    viewkey: str = m.group(1) if m else str(video.video_id)

    return {
        "title":    str(video.title),
        "viewkey":  viewkey,
        "url":      f"https://www.pornhub.com/view_video.php?viewkey={viewkey}",
        "duration": str(video.duration),
        "views":    _fmt_views(video.views),
        "thumb":    str(video.thumb) if video.thumb else "",
    }


def _duration_seconds(duration_str: str) -> int:
    """Convert 'MM:SS' or 'HH:MM:SS' string to total seconds."""
    try:
        parts = [int(p) for p in duration_str.split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except Exception:
        pass
    return 9999


def _fmt_views(views) -> str:
    """Format a view count: 164320901 → '164.3M'."""
    try:
        n = int(views)
        if n >= 1_000_000:
            return f"{n / 1_000_000:.1f}M"
        if n >= 1_000:
            return f"{n / 1_000:.0f}K"
        return str(n)
    except Exception:
        return str(views)
