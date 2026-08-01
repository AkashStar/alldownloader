"""
main.py — Entry point for the Pornhub Downloader Telegram Bot.

Starts a long-polling bot that:
  - Responds to /start with a welcome message.
  - Accepts Pornhub video/Short URLs and shows an 18+ confirmation button.
  - On confirmation, downloads the video with yt-dlp and sends the MP4.
  - Handles errors gracefully with user-friendly messages.

Run with:
    python main.py
"""

import asyncio
import logging
import os
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, constants
from telegram.ext import (
    Application,
    CallbackQueryHandler,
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
# Callback data constants for inline buttons
# ---------------------------------------------------------------------------
CB_CONFIRM = "age_confirm"   # user clicked "Yes, I'm 18+"
CB_CANCEL  = "age_cancel"    # user clicked "Cancel"

# Key used to store the pending URL in context.user_data
PENDING_URL_KEY = "pending_url"

# ---------------------------------------------------------------------------
# Welcome message
# ---------------------------------------------------------------------------
WELCOME_MESSAGE = (
    "👋 <b>Welcome to the Pornhub Video Downloader Bot!</b>\n\n"
    "Send me a publicly accessible <b>Pornhub video</b> or <b>Short</b> URL "
    "and I will download it and send it back to you as an MP4 file.\n\n"
    "📋 <b>How to use:</b>\n"
    "1. Copy the video URL from Pornhub (video or Short)\n"
    "2. Paste it here and hit send\n"
    "3. Confirm the 18+ prompt\n"
    "4. Wait while I download and upload it for you\n\n"
    "⚠️ <b>Limitations:</b>\n"
    "• Only <b>public</b> videos are supported (no premium or private content)\n"
    "• Maximum file size: <b>50 MB</b> (Telegram upload limit)\n\n"
    "<i>Powered by yt-dlp</i>"
)

# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the /start command — send a welcome message."""
    user = update.effective_user
    logger.info("/start from user %s (id=%s)", user.username or user.first_name, user.id)
    await update.message.reply_text(WELCOME_MESSAGE, parse_mode=constants.ParseMode.HTML)


# ---------------------------------------------------------------------------
# Message handler — validate URL and ask for 18+ confirmation
# ---------------------------------------------------------------------------

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Receive a text message, validate the URL, then ask the user to confirm
    they are 18+ before proceeding with the download.
    """
    user = update.effective_user
    text = (update.message.text or "").strip()

    logger.info(
        "Message from user %s (id=%s): %s",
        user.username or user.first_name,
        user.id,
        text[:120],
    )

    # Validate the URL first — no point asking for age confirmation on garbage input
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

    # Store the validated URL so the callback handler can retrieve it
    context.user_data[PENDING_URL_KEY] = url

    # Build the 18+ confirmation inline keyboard
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Yes, I'm 18+", callback_data=CB_CONFIRM),
            InlineKeyboardButton("❌ Cancel",        callback_data=CB_CANCEL),
        ]
    ])

    await update.message.reply_text(
        "🔞 <b>Age Verification Required</b>\n\n"
        "This content is intended for adults only.\n\n"
        "By clicking <b>Yes, I'm 18+</b> you confirm that:\n"
        "• You are at least 18 years of age\n"
        "• Accessing adult content is legal in your country\n"
        "• You consent to viewing adult material\n\n"
        "Do you wish to proceed?",
        parse_mode=constants.ParseMode.HTML,
        reply_markup=keyboard,
    )


# ---------------------------------------------------------------------------
# Callback handler — process the 18+ confirmation button press
# ---------------------------------------------------------------------------

async def handle_age_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle inline button presses for the 18+ age confirmation prompt.

    - CB_CONFIRM → proceed with download
    - CB_CANCEL  → abort and remove the keyboard
    """
    query = update.callback_query
    await query.answer()  # acknowledge the button press immediately

    user = update.effective_user

    if query.data == CB_CANCEL:
        logger.info("User %s cancelled the download.", user.id)
        await query.edit_message_text(
            "❌ <b>Cancelled.</b>\n\nSend a Pornhub URL whenever you're ready.",
            parse_mode=constants.ParseMode.HTML,
        )
        context.user_data.pop(PENDING_URL_KEY, None)
        return

    # --- User confirmed they are 18+ ---
    url = context.user_data.pop(PENDING_URL_KEY, None)

    if not url:
        # Edge case: bot was restarted and lost state
        await query.edit_message_text(
            "⚠️ <b>Session expired.</b>\n\nPlease send the URL again.",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    logger.info("User %s confirmed 18+ for: %s", user.id, url)

    # Update the message to show downloading status
    await query.edit_message_text(
        "⏳ <b>Downloading...</b> Please wait.",
        parse_mode=constants.ParseMode.HTML,
    )

    video_path: str | None = None

    try:
        # Run the blocking download in a thread so the bot loop stays responsive
        video_path = await asyncio.get_event_loop().run_in_executor(
            None, download_video, url
        )

        await query.edit_message_text(
            "📤 <b>Uploading video to Telegram...</b>",
            parse_mode=constants.ParseMode.HTML,
        )

        with open(video_path, "rb") as video_file:
            await query.message.reply_video(
                video=video_file,
                caption="✅ Here is your video!",
                supports_streaming=True,
                read_timeout=120,
                write_timeout=120,
                connect_timeout=30,
            )

        # Remove the "Uploading..." status message
        await query.delete_message()
        logger.info("Successfully sent video to user %s", user.id)

    except UnsupportedContentError as exc:
        logger.warning("Unsupported content for %s: %s", user.id, exc)
        await query.edit_message_text(
            f"🚫 <b>Unsupported content</b>\n\n{_escape_html(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )

    except FileTooLargeError as exc:
        logger.warning("File too large for %s: %s", user.id, exc)
        await query.edit_message_text(
            f"📦 <b>File too large</b>\n\n{_escape_html(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )

    except DownloadError as exc:
        logger.error("Download error for %s: %s", user.id, exc, exc_info=True)
        await query.edit_message_text(
            "⚠️ <b>Download failed</b>\n\n"
            "Something went wrong while downloading the video. "
            "Please check that the URL is correct and the video is publicly accessible.",
            parse_mode=constants.ParseMode.HTML,
        )

    except Exception as exc:  # pylint: disable=broad-except
        logger.error("Unexpected error for user %s: %s", user.id, exc, exc_info=True)
        await query.edit_message_text(
            "🔥 <b>Unexpected error</b>\n\nAn unexpected error occurred. Please try again later.",
            parse_mode=constants.ParseMode.HTML,
        )

    finally:
        # Always clean up the temp file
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
        .write_timeout(120)
        .connect_timeout(30)
        .build()
    )

    # Register handlers
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    # Inline button handler — matches both confirm and cancel callback data
    app.add_handler(CallbackQueryHandler(handle_age_confirmation, pattern=f"^({CB_CONFIRM}|{CB_CANCEL})$"))

    logger.info("Bot is running. Press Ctrl-C to stop.")
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
