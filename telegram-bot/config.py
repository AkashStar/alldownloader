"""
config.py — Central configuration for the Pornhub Downloader Bot.

All configurable values live here. The BOT_TOKEN is read from Replit Secrets
(environment variable) so it is never hard-coded in source.
"""

import os
import logging

# ---------------------------------------------------------------------------
# Bot token — must be stored as a Replit Secret named BOT_TOKEN
# ---------------------------------------------------------------------------
BOT_TOKEN: str = os.environ.get("BOT_TOKEN", "")

if not BOT_TOKEN:
    raise EnvironmentError(
        "BOT_TOKEN secret is not set. "
        "Add it in Replit Secrets before starting the bot."
    )

# ---------------------------------------------------------------------------
# Download settings
# ---------------------------------------------------------------------------

# Directory where videos are saved temporarily before being sent to Telegram.
# Created automatically by main.py at startup.
DOWNLOADS_DIR: str = os.path.join(os.path.dirname(__file__), "downloads")

# Maximum file size Telegram Bot API allows for video uploads (in bytes).
# The limit for bots without special approval is 50 MB.
MAX_FILE_SIZE_BYTES: int = 50 * 1024 * 1024  # 50 MB

# Allowed Pornhub hostnames (both www and mobile versions).
ALLOWED_HOSTS: tuple[str, ...] = (
    "www.pornhub.com",
    "pornhub.com",
    "rt.pornhub.com",
    "www.pornhubpremium.com",
    "pornhubpremium.com",
)

# yt-dlp format selector: best MP4 that fits inside Telegram's 50 MB limit.
# Falls back to best available if no MP4 found.
YTDLP_FORMAT: str = (
    "bestvideo[ext=mp4][filesize<48M]+bestaudio[ext=m4a]/"
    "bestvideo[ext=mp4]+bestaudio/"
    "best[ext=mp4][filesize<48M]/"
    "best[filesize<48M]/"
    "best"
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL: int = logging.INFO
LOG_FORMAT: str = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
