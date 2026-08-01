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
import subprocess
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
# Quality tiers — tried in order until the file fits under 50 MB
# ---------------------------------------------------------------------------

# Each tier is (label, yt-dlp format string).
# We try from best to worst; if the resulting file is still too large we
# move to the next tier.  After all tiers are exhausted we ffmpeg-reencode
# to hit the target size.
_QUALITY_TIERS: list[tuple[str, str]] = [
    (
        "Best quality",
        (
            "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/"
            "bestvideo[height<=1080]+bestaudio/"
            "best[height<=1080]"
        ),
    ),
    (
        "720p",
        (
            "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]/"
            "bestvideo[height<=720]+bestaudio/"
            "best[height<=720]"
        ),
    ),
    (
        "480p",
        (
            "bestvideo[ext=mp4][height<=480]+bestaudio[ext=m4a]/"
            "bestvideo[height<=480]+bestaudio/"
            "best[height<=480]"
        ),
    ),
    (
        "360p",
        (
            "bestvideo[ext=mp4][height<=360]+bestaudio[ext=m4a]/"
            "bestvideo[height<=360]+bestaudio/"
            "best[height<=360]"
        ),
    ),
    (
        "Lowest quality",
        "worstvideo+worstaudio/worst",
    ),
]

# Target slightly below 50 MB to leave room for Telegram's overhead
_TARGET_BYTES = 45 * 1024 * 1024   # 45 MB hard target for re-encode
_LIMIT_BYTES  = MAX_FILE_SIZE_BYTES  # 50 MB absolute ceiling


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def download_video(url: str) -> str:
    """
    Download the video at *url*, automatically stepping down quality tiers
    until the file fits within Telegram's 50 MB upload limit.

    If all tiers still produce an oversized file, ffmpeg re-encodes the
    lowest-quality download to hit a 45 MB target size.

    Returns the absolute path of the final MP4.
    Raises UnsupportedContentError, DownloadError, or FileTooLargeError.
    """
    logger.info("Starting download: %s", url)

    # Common yt-dlp options shared across all tiers
    base_opts: dict = {
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": False,
        "cachedir": False,
        "age_limit": 18,
        "writeinfojson": False,
        "retries": 3,
        "fragment_retries": 3,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        },
        "progress_hooks": [_progress_hook],
    }

    last_downloaded: str | None = None   # path from the most recent successful dl
    last_duration:   float | None = None # video duration in seconds (for re-encode)

    for label, fmt in _QUALITY_TIERS:
        unique_id = uuid.uuid4().hex
        output_template = os.path.join(DOWNLOADS_DIR, f"{unique_id}.%(ext)s")

        ydl_opts = {**base_opts, "format": fmt, "outtmpl": output_template}

        logger.info("Trying quality tier: %s", label)

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except yt_dlp.utils.DownloadError as exc:
            _raise_known_errors(exc)
            raise DownloadError(f"Download failed: {exc}") from exc
        except Exception as exc:
            raise DownloadError(f"Unexpected error during download: {exc}") from exc

        file_path = _find_output_file(unique_id)
        if file_path is None:
            raise DownloadError("Download appeared to succeed but the output file could not be located.")

        file_size = os.path.getsize(file_path)
        logger.info(
            "Tier '%s' → %.1f MB", label, file_size / 1_048_576
        )

        # Cache duration for potential re-encode later
        if info and last_duration is None:
            last_duration = info.get("duration")  # seconds (float)

        if file_size <= _LIMIT_BYTES:
            # ✅ Fits — clean up any previous oversized attempt and return
            if last_downloaded and os.path.exists(last_downloaded):
                os.remove(last_downloaded)
            logger.info("File fits (%.1f MB). Using tier: %s", file_size / 1_048_576, label)
            return file_path

        # Too large — keep this file as fallback for re-encode, try next tier
        if last_downloaded and os.path.exists(last_downloaded):
            os.remove(last_downloaded)  # discard previous oversized copy
        last_downloaded = file_path

    # -----------------------------------------------------------------------
    # All tiers exhausted — re-encode the smallest download with ffmpeg
    # -----------------------------------------------------------------------
    if last_downloaded and os.path.exists(last_downloaded):
        logger.info("All tiers exceeded limit — attempting ffmpeg re-encode to 45 MB")
        reencoded = _reencode_to_target(last_downloaded, last_duration)
        os.remove(last_downloaded)  # remove the oversized source

        if reencoded and os.path.exists(reencoded):
            final_size = os.path.getsize(reencoded)
            if final_size <= _LIMIT_BYTES:
                logger.info("Re-encode succeeded: %.1f MB", final_size / 1_048_576)
                return reencoded
            os.remove(reencoded)

    raise FileTooLargeError(
        "This video could not be compressed below 50 MB even at the lowest quality. "
        "It may be an extremely long video. Try a shorter clip."
    )


# ---------------------------------------------------------------------------
# ffmpeg re-encode
# ---------------------------------------------------------------------------

def _reencode_to_target(source: str, duration: float | None) -> str | None:
    """
    Re-encode *source* with ffmpeg targeting _TARGET_BYTES (45 MB).

    Uses a two-pass bitrate calculation:
        target_bitrate = (target_size_bits / duration) - audio_bitrate

    Returns the path of the re-encoded file, or None on failure.
    """
    if not duration or duration <= 0:
        # Probe duration from the file itself
        duration = _probe_duration(source)

    if not duration or duration <= 0:
        logger.warning("Cannot re-encode: unknown video duration")
        return None

    audio_bitrate_kbps = 96      # keep audio at 96 kbps
    target_bits        = _TARGET_BYTES * 8
    video_bitrate_kbps = max(
        200,  # minimum viable video bitrate
        int(target_bits / duration / 1000) - audio_bitrate_kbps,
    )

    output_path = source.replace(".mp4", "_reenc.mp4")
    if output_path == source:
        output_path = source + "_reenc.mp4"

    cmd = [
        "ffmpeg", "-y",
        "-i", source,
        "-c:v", "libx264",
        "-b:v", f"{video_bitrate_kbps}k",
        "-c:a", "aac",
        "-b:a", f"{audio_bitrate_kbps}k",
        "-movflags", "+faststart",   # web-optimised MP4
        "-preset", "fast",
        output_path,
    ]

    logger.info(
        "ffmpeg re-encode: video=%dk audio=%dk duration=%.0fs → %s",
        video_bitrate_kbps, audio_bitrate_kbps, duration, output_path,
    )

    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=300,  # 5-minute hard limit
        )
        if result.returncode != 0:
            logger.error("ffmpeg failed:\n%s", result.stderr.decode(errors="replace")[-2000:])
            return None
        return output_path
    except subprocess.TimeoutExpired:
        logger.error("ffmpeg re-encode timed out")
        return None
    except Exception as exc:
        logger.error("ffmpeg re-encode error: %s", exc)
        return None


def _probe_duration(file_path: str) -> float | None:
    """Use ffprobe to read the duration of a video file in seconds."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                file_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        return float(result.stdout.decode().strip())
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Error classification helper
# ---------------------------------------------------------------------------

def _raise_known_errors(exc: Exception) -> None:
    """
    Inspect a yt-dlp DownloadError and raise a more specific exception if
    the cause is identifiable.  Does nothing if the cause is unknown.
    """
    msg = str(exc).lower()
    if "private" in msg:
        raise UnsupportedContentError(
            "This video is private and cannot be downloaded. "
            "Only publicly listed videos are supported."
        )
    if "login" in msg or "sign in" in msg or "account" in msg:
        raise UnsupportedContentError(
            "This video requires a Pornhub account to watch. "
            "Only freely accessible videos are supported."
        )
    if "not available" in msg or "no video" in msg or "removed" in msg:
        raise UnsupportedContentError(
            "No downloadable video was found at that URL. "
            "The content may have been removed."
        )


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
