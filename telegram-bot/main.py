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
    "👋 <b>Welcome to the Pornhub Video Downloader Bot!</b>\n\n"
    "Send me a publicly accessible <b>Pornhub video</b> or <b>Short</b> URL "
    "and I will download it and send it back to you as an MP4 file.\n\n"
    "📋 <b>How to use:</b>\n"
    "1. Copy the video URL from Pornhub (video or Short)\n"
    "2. Paste it here and hit send\n"
    "3. Wait while I download and upload it for you\n\n"
    "⚠️ <b>Limitations:</b>\n"
    "• Only <b>public</b> videos are supported (no premium, private, or age-gated content)\n"
    "• Maximum file size: <b>50 MB</b> (Telegram upload limit)\n\n"
    "<i>Powered by yt-dlp</i>"
)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the /start command — send a welcome message."""
    user = update.effective_user
    logger.info("/start from user %s (id=%s)", user.username or user.first_name, user.id)
    await update.message.reply_text(
        WELCOME_MESSAGE,
        parse_mode=constants.ParseMode.HTML,
    )


# ---------------------------------------------------------------------------
# Message handler — core download flow
# ---------------------------------------------------------------------------

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle an incoming text message.

    Flow:
      1. Validate the URL belongs to Pornhub.
      2. Send a "Downloading..." status message.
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
            f"❌ <b>Invalid URL</b>\n\n{_escape_html(str(exc))}\n\n"
            "Please send a direct Pornhub video or Short URL, for example:\n"
            "<code>https://www.pornhub.com/view_video.php?viewkey=ph...</code>",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    # --- Step 2: Send a "Downloading..." placeholder ---
    status_msg = await update.message.reply_text("⏳ <b>Downloading...</b> Please wait.",
                                                  parse_mode=constants.ParseMode.HTML)

    video_path: str | None = None

    try:
        # --- Step 3: Download ---
        video_path = await asyncio.get_event_loop().run_in_executor(
            None, download_video, url
        )

        # --- Step 4: Upload ---
        await status_msg.edit_text(
            "📤 <b>Uploading video to Telegram...</b>",
            parse_mode=constants.ParseMode.HTML,
        )

        with open(video_path, "rb") as video_file:
            await update.message.reply_video(
                video=video_file,
                caption="✅ Here is your video!",
                supports_streaming=True,
                read_timeout=120,
                write_timeout=120,
                connect_timeout=30,
            )

        # Clean up the status message
        await status_msg.delete()
        logger.info("Successfully sent video to user %s", user.id)

    # --- Error handling ---
    except InvalidURLError as exc:
        logger.warning("URL validation failed mid-flow for %s: %s", user.id, exc)
        await status_msg.edit_text(
            f"❌ <b>Invalid URL</b>\n\n{_escape_html(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )

    except UnsupportedContentError as exc:
        logger.warning("Unsupported content for %s: %s", user.id, exc)
        await status_msg.edit_text(
            f"🚫 <b>Unsupported content</b>\n\n{_escape_html(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )

    except FileTooLargeError as exc:
        logger.warning("File too large for %s: %s", user.id, exc)
        await status_msg.edit_text(
            f"📦 <b>File too large</b>\n\n{_escape_html(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )

    except DownloadError as exc:
        logger.error("Download error for %s: %s", user.id, exc, exc_info=True)
        await status_msg.edit_text(
            "⚠️ <b>Download failed</b>\n\n"
            "Something went wrong while downloading the video. "
            "Please check that the URL is correct and the video is publicly accessible.",
            parse_mode=constants.ParseMode.HTML,
        )

    except Exception as exc:  # pylint: disable=broad-except
        logger.error("Unexpected error for user %s: %s", user.id, exc, exc_info=True)
        await status_msg.edit_text(
            "🔥 <b>Unexpected error</b>\n\n"
            "An unexpected error occurred. Please try again later.",
            parse_mode=constants.ParseMode.HTML,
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

def _escape_html(text: str) -> str:
    """Escape HTML special characters so user-facing error text renders safely."""
    return (
        text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    """Build the Application and start long-polling."""
    logger.info("Starting Pornhub Downloader Bot...")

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
