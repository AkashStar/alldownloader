"""
downloader.py — Video download logic using yt-dlp.

Responsibilities:
  - Validate that a URL belongs to an allowed Pornhub host.
  - Download the best available MP4 (within Telegram's file-size limit).
  - Return the local path of the downloaded file.
  - Raise descriptive exceptions so the caller can surface clear error messages.
"""

import logging
import os
import re
from urllib.parse import urlparse
from pathlib import Path
import uuid

import yt_dlp  # type: ignore

from config import ALLOWED_HOSTS, DOWNLOADS_DIR, MAX_FILE_SIZE_BYTES, YTDLP_FORMAT

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------

class InvalidURLError(ValueError):
    """Raised when the provided URL is not a valid Pornhub URL."""


class UnsupportedContentError(RuntimeError):
    """Raised when yt-dlp cannot find a downloadable video."""


class FileTooLargeError(RuntimeError):
    """Raised when the downloaded file exceeds Telegram's upload limit."""


class DownloadError(RuntimeError):
    """Raised for any other yt-dlp download failure."""


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def validate_pornhub_url(url: str) -> str:
    """
    Validate that *url* points to a Pornhub video, Short, or Shortie.

    Also normalises /shorts/ and /shorties/ URLs into the direct
    view_video.php?viewkey= form that yt-dlp handles correctly.

    Returns the (possibly rewritten) URL on success.
    Raises InvalidURLError if the URL is invalid or off-domain.
    """
    url = url.strip()

    # Basic structure check
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    try:
        parsed = urlparse(url)
    except Exception as exc:
        raise InvalidURLError(f"Could not parse URL: {exc}") from exc

    host = parsed.netloc.lower()

    if host not in ALLOWED_HOSTS:
        raise InvalidURLError(
            f"'{host}' is not a recognised Pornhub domain. "
            "Please send a Pornhub video or Shorts URL from pornhub.com."
        )

    path  = parsed.path.lower()
    query = parsed.query.lower()

    # --- Normalise Shorts / Shorties URLs ---
    # e.g. /shorts/ph636df2f641509 or /shorties/ph636df2f641509
    # yt-dlp treats these as playlist pages; convert to the direct viewkey URL.
    if "/shorts/" in path or "/shorties/" in path:
        viewkey_match = re.search(r"(ph[0-9a-f]{8,})", url)
        if viewkey_match:
            viewkey = viewkey_match.group(1)
            url = f"https://www.pornhub.com/view_video.php?viewkey={viewkey}"
            logger.debug("Normalised short URL → %s", url)
            return url
        raise InvalidURLError(
            "Could not extract the video ID from that Shorts URL. "
            "Please copy the full URL directly from the Pornhub page."
        )

    # --- Standard video URL check ---
    if not (
        "view_video.php" in path
        or "viewkey=" in query
        or re.search(r"ph[0-9a-f]{8,}", url)
    ):
        raise InvalidURLError(
            "The URL does not appear to point to a Pornhub video or Short. "
            "Make sure you copy the full video URL."
        )

    logger.debug("URL validated: %s", url)
    return url


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def download_video(url: str) -> str:
    """
    Download the video at *url* using yt-dlp.

    Returns the absolute path of the downloaded MP4 file.
    Raises one of the custom exceptions defined above on failure.
    """
    # Use a unique filename to avoid collisions between concurrent downloads
    unique_id = uuid.uuid4().hex
    output_template = os.path.join(DOWNLOADS_DIR, f"{unique_id}.%(ext)s")

    ydl_opts: dict = {
        "format": YTDLP_FORMAT,
        "outtmpl": output_template,
        # Merge streams into a single MP4 container when possible
        "merge_output_format": "mp4",
        # Suppress yt-dlp's own stdout chatter; we use our logger instead
        "quiet": True,
        "no_warnings": False,
        # Abort if the file is already known to exceed the size limit
        "max_filesize": MAX_FILE_SIZE_BYTES,
        # Do not cache to avoid stale data
        "cachedir": False,
        # --- Age gate bypass ---
        # Tells yt-dlp to treat the user as 18+ and skip age-gate prompts
        "age_limit": 18,
        # Provide a realistic browser User-Agent to avoid bot-detection blocks
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        },
        # Progress hooks (optional — could pipe to Telegram status updates)
        "progress_hooks": [_progress_hook],
        # Write metadata so we can log the video title
        "writeinfojson": False,
        # Retries on transient network errors
        "retries": 3,
        "fragment_retries": 3,
    }

    logger.info("Starting download: %s", url)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.MaxDownloadsReached:
        raise FileTooLargeError(
            "The video exceeds the 50 MB limit that Telegram allows for file uploads. "
            "Try a shorter clip or lower-quality source."
        )
    except yt_dlp.utils.DownloadError as exc:
        err_msg = str(exc).lower()
        if "private" in err_msg:
            raise UnsupportedContentError(
                "This video is private and cannot be downloaded. "
                "Only publicly listed videos are supported."
            )
        if "login" in err_msg or "sign in" in err_msg or "account" in err_msg:
            raise UnsupportedContentError(
                "This video requires a Pornhub account to watch. "
                "Only videos that are freely accessible without login are supported."
            )
        if "not available" in err_msg or "no video" in err_msg or "removed" in err_msg:
            raise UnsupportedContentError(
                "No downloadable video was found at that URL. "
                "The content may have been removed or is not a direct video link."
            )
        raise DownloadError(f"Download failed: {exc}") from exc
    except Exception as exc:
        raise DownloadError(f"Unexpected error during download: {exc}") from exc

    # Locate the output file — yt-dlp may change the extension after merging
    title = info.get("title", "video") if info else "video"
    logger.info("Downloaded: %s", title)

    # Search for the file yt-dlp actually wrote
    downloaded_file = _find_output_file(unique_id)
    if downloaded_file is None:
        raise DownloadError(
            "Download appeared to succeed but the output file could not be located."
        )

    # Final size check (in case max_filesize was bypassed for single-stream downloads)
    file_size = os.path.getsize(downloaded_file)
    if file_size > MAX_FILE_SIZE_BYTES:
        os.remove(downloaded_file)
        raise FileTooLargeError(
            f"The downloaded file ({file_size // (1024 * 1024)} MB) exceeds the "
            "50 MB Telegram upload limit."
        )

    logger.info("Output file: %s (%.1f MB)", downloaded_file, file_size / 1_048_576)
    return downloaded_file


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _progress_hook(d: dict) -> None:
    """yt-dlp progress hook — logs download progress at DEBUG level."""
    if d["status"] == "downloading":
        downloaded = d.get("downloaded_bytes", 0)
        total = d.get("total_bytes") or d.get("total_bytes_estimate", 0)
        if total:
            pct = downloaded / total * 100
            logger.debug("Progress: %.1f%%", pct)
    elif d["status"] == "finished":
        logger.debug("Download finished, merging/converting if needed...")


def _find_output_file(unique_id: str) -> str | None:
    """
    Scan DOWNLOADS_DIR for a file whose stem equals *unique_id*.
    Returns the absolute path or None if nothing is found.
    """
    downloads = Path(DOWNLOADS_DIR)
    for candidate in downloads.iterdir():
        if candidate.stem == unique_id:
            return str(candidate)
    return None
