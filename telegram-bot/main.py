"""
main.py — Entry point for the Pornhub Downloader Telegram Bot.

Starts a long-polling bot that:
  - Responds to /start with a welcome message.
  - Accepts Pornhub video/Short URLs, downloads them with yt-dlp, and sends
    the MP4 back to the user.
  - Handles errors gracefully with user-friendly messages.

Run with:
    python main.py
"""

import asyncio
import logging
import os
from pathlib import Path

from telegram import Update, constants
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# Local modules
import config  # validates BOT_TOKEN on import
from config import BOT_TOKEN, DOWNLOADS_DIR, LOG_FORMAT, LOG_LEVEL
from downloader import (
    DownloadError,
    FileTooLargeError,
    InvalidURLError,
    UnsupportedContentError,
    download_video,
    validate_pornhub_url,
)

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logging.basicConfig(level=LOG_LEVEL, format=LOG_FORMAT)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Ensure downloads directory exists
# ---------------------------------------------------------------------------
Path(DOWNLOADS_DIR).mkdir(parents=True, exist_ok=True)
logger.info("Downloads directory ready: %s", DOWNLOADS_DIR)


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

WELCOME_MESSAGE = (
    "👋 *Welcome to the Pornhub Video Downloader Bot!*\n\n"
    "Send me a publicly accessible *Pornhub video* or *Short* URL and I will "
    "download it and send it back to you as an MP4 file.\n\n"
    "📋 *How to use:*\n"
    "1\\. Copy the video URL from Pornhub \\(video or Short\\)\n"
    "2\\. Paste it here and hit send\n"
    "3\\. Wait while I download and upload it for you\n\n"
    "⚠️ *Limitations:*\n"
    "• Only *public* videos are supported \\(no premium, private, or age\\-gated content\\)\n"
    "• Maximum file size: *50 MB* \\(Telegram's upload limit\\)\n\n"
    "_Powered by yt\\-dlp_"
)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the /start command — send a welcome message."""
    user = update.effective_user
    logger.info("/start from user %s (id=%s)", user.username or user.first_name, user.id)
    await update.message.reply_text(
        WELCOME_MESSAGE,
        parse_mode=constants.ParseMode.MARKDOWN_V2,
    )


# ---------------------------------------------------------------------------
# Message handler — core download flow
# ---------------------------------------------------------------------------

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle an incoming text message.

    Flow:
      1. Validate the URL belongs to Pornhub.
      2. Send a "Downloading…" status message.
      3. Download the video with yt-dlp.
      4. Send the MP4 to the user.
      5. Delete the temporary file.
      6. Edit the status message to confirm completion (or show an error).
    """
    user = update.effective_user
    text = (update.message.text or "").strip()

    logger.info(
        "Message from user %s (id=%s): %s",
        user.username or user.first_name,
        user.id,
        text[:120],  # truncate long URLs in the log
    )

    # --- Step 1: Validate the URL ---
    try:
        url = validate_pornhub_url(text)
    except InvalidURLError as exc:
        logger.warning("Invalid URL from %s: %s", user.id, exc)
        await update.message.reply_text(
            f"❌ *Invalid URL*\n\n{exc}\n\n"
            "Please send a direct Pornhub video or Short URL, e.g.:\n"
            "`https://www.pornhub.com/view_video.php?viewkey=ph...`",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )
        return

    # --- Step 2: Send a "Downloading…" placeholder ---
    status_msg = await update.message.reply_text(
        "⏳ *Downloading…* Please wait.",
        parse_mode=constants.ParseMode.MARKDOWN_V2,
    )

    video_path: str | None = None

    try:
        # --- Step 3: Download ---
        video_path = await asyncio.get_event_loop().run_in_executor(
            None, download_video, url
        )

        # --- Step 4: Send the video ---
        await status_msg.edit_text(
            "📤 *Uploading video to Telegram…*",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )

        with open(video_path, "rb") as video_file:
            await update.message.reply_video(
                video=video_file,
                caption="✅ Here is your video\\!",
                parse_mode=constants.ParseMode.MARKDOWN_V2,
                supports_streaming=True,
                read_timeout=120,
                write_timeout=120,
                connect_timeout=30,
            )

        # Edit status to "done" and then clean it up
        await status_msg.delete()
        logger.info("Successfully sent video to user %s", user.id)

    # --- Error handling ---
    except InvalidURLError as exc:
        logger.warning("URL validation failed mid-flow for %s: %s", user.id, exc)
        await status_msg.edit_text(
            f"❌ *Invalid URL*\n\n{_escape_md(str(exc))}",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )

    except UnsupportedContentError as exc:
        logger.warning("Unsupported content for %s: %s", user.id, exc)
        await status_msg.edit_text(
            f"🚫 *Unsupported content*\n\n{_escape_md(str(exc))}",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )

    except FileTooLargeError as exc:
        logger.warning("File too large for %s: %s", user.id, exc)
        await status_msg.edit_text(
            f"📦 *File too large*\n\n{_escape_md(str(exc))}",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )

    except DownloadError as exc:
        logger.error("Download error for %s: %s", user.id, exc, exc_info=True)
        await status_msg.edit_text(
            "⚠️ *Download failed*\n\n"
            "Something went wrong while downloading the video\\. "
            "Please check that the URL is correct and the video is publicly accessible\\.",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )

    except Exception as exc:  # pylint: disable=broad-except
        logger.error(
            "Unexpected error for user %s: %s", user.id, exc, exc_info=True
        )
        await status_msg.edit_text(
            "🔥 *Unexpected error*\n\n"
            "An unexpected error occurred\\. Please try again later\\.",
            parse_mode=constants.ParseMode.MARKDOWN_V2,
        )

    finally:
        # --- Step 5: Delete temporary file ---
        if video_path and os.path.exists(video_path):
            try:
                os.remove(video_path)
                logger.debug("Deleted temp file: %s", video_path)
            except OSError as exc:
                logger.warning("Could not delete temp file %s: %s", video_path, exc)


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _escape_md(text: str) -> str:
    """
    Escape special MarkdownV2 characters in *text* so it renders safely.
    Telegram MarkdownV2 requires escaping: _ * [ ] ( ) ~ ` > # + - = | { } . !
    """
    special = r"\_*[]()~`>#+-=|{}.!"
    return "".join(f"\\{c}" if c in special else c for c in text)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    """Build the Application and start long-polling."""
    logger.info("Starting Pornhub Downloader Bot…")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .read_timeout(30)
        .write_timeout(120)  # large uploads need extra time
        .connect_timeout(30)
        .build()
    )

    # Register handlers
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)
    )

    logger.info("Bot is running. Press Ctrl-C to stop.")
    # run_polling blocks until the process is killed — perfect for Replit
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,  # ignore messages sent while the bot was offline
    )


if __name__ == "__main__":
    main()
