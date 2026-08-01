"""
main.py — Entry point for the Pornhub Downloader Telegram Bot.

Supports two interaction modes:
  1. Direct URL — paste a Pornhub video/short URL → 18+ confirm → download → send
  2. Search     — type a query like "doggy style shortie" → browse results →
                  tap a result → 18+ confirm → download → send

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
from searcher import (
    SearchType,
    detect_intent,
    search_shorties,
    search_videos,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(level=LOG_LEVEL, format=LOG_FORMAT)
logger = logging.getLogger(__name__)

Path(DOWNLOADS_DIR).mkdir(parents=True, exist_ok=True)
logger.info("Downloads directory ready: %s", DOWNLOADS_DIR)

# ---------------------------------------------------------------------------
# Callback data constants  (all must fit within Telegram's 64-byte limit)
# ---------------------------------------------------------------------------
CB_AGE_CONFIRM = "age_confirm"
CB_AGE_CANCEL  = "age_cancel"
CB_PAGE_NEXT   = "pg:next"
CB_PAGE_PREV   = "pg:prev"
CB_DL_PREFIX   = "dl:"          # followed by viewkey, e.g. "dl:ph5b590847deea1"

# user_data keys
KEY_PENDING_URL  = "pending_url"
KEY_SEARCH_STATE = "search_state"

# Results shown per page
PAGE_SIZE = 5

# ---------------------------------------------------------------------------
# Welcome message
# ---------------------------------------------------------------------------
WELCOME_MESSAGE = (
    "👋 <b>Welcome to the Pornhub Downloader Bot!</b>\n\n"
    "You can use this bot in two ways:\n\n"
    "🔗 <b>Direct URL</b>\n"
    "Paste any public Pornhub video or Shorties URL.\n\n"
    "🔍 <b>Search</b>\n"
    "Just type what you're looking for — I'll search Pornhub for you!\n\n"
    "<b>Search examples:</b>\n"
    "• <code>doggy style shortie</code> — find short clips\n"
    "• <code>lesbian videos</code> — find full videos\n"
    "• <code>new amateur clips</code> — latest short content\n"
    "• <code>best blowjob this month</code> — top rated this month\n\n"
    "⚠️ <b>Limits:</b> Public videos only · Max 50 MB per file\n\n"
    "<i>Powered by yt-dlp &amp; pornhub-api</i>"
)

# Ordering labels for display
ORDERING_LABELS = {
    "mostviewed": "Most Viewed",
    "newest":     "Newest",
    "rating":     "Top Rated",
    "featured":   "Featured",
}

PERIOD_LABELS = {
    "weekly":  "This Week",
    "monthly": "This Month",
    "alltime": "All Time",
}

# ---------------------------------------------------------------------------
# /start
# ---------------------------------------------------------------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    logger.info("/start from %s (id=%s)", user.username or user.first_name, user.id)
    await update.message.reply_text(WELCOME_MESSAGE, parse_mode=constants.ParseMode.HTML)


# ---------------------------------------------------------------------------
# Message handler — route to URL flow or Search flow
# ---------------------------------------------------------------------------

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    text = (update.message.text or "").strip()

    logger.info("Message from %s (id=%s): %s", user.username or user.first_name, user.id, text[:120])

    # --- Route: URL or Search? ---
    is_url = (
        text.startswith(("http://", "https://"))
        or "pornhub.com" in text.lower()
        or "pornhub.org" in text.lower()
    )

    if is_url:
        await _handle_url(update, context, text)
    else:
        await _handle_search(update, context, text)


# ===========================================================================
# URL FLOW
# ===========================================================================

async def _handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Validate a URL and show the 18+ confirmation prompt."""
    try:
        url = validate_pornhub_url(text)
    except InvalidURLError as exc:
        logger.warning("Invalid URL from %s: %s", update.effective_user.id, exc)
        await update.message.reply_text(
            f"❌ <b>Invalid URL</b>\n\n{_esc(str(exc))}\n\n"
            "Send a direct Pornhub video URL, e.g.:\n"
            "<code>https://www.pornhub.com/view_video.php?viewkey=ph...</code>",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    context.user_data[KEY_PENDING_URL] = url
    await update.message.reply_text(
        _age_prompt_text(),
        parse_mode=constants.ParseMode.HTML,
        reply_markup=_age_keyboard(),
    )


# ===========================================================================
# SEARCH FLOW
# ===========================================================================

async def _handle_search(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Run a Pornhub search and display paginated inline results."""
    query, search_type, ordering, period = detect_intent(text)

    if not query:
        await update.message.reply_text(
            "🤔 I couldn't understand that as a search query.\n\n"
            "Try something like: <code>doggy style shortie</code> or "
            "<code>lesbian videos</code>",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    # Show "Searching..." placeholder
    type_label = "Shorties 🎬" if search_type == "shortie" else "Videos 📹"
    status = await update.message.reply_text(
        f"🔍 <b>Searching {type_label}:</b> <i>{_esc(query)}</i>\n"
        f"<code>{ORDERING_LABELS[ordering]} · {PERIOD_LABELS[period]}</code>",
        parse_mode=constants.ParseMode.HTML,
    )

    results = await asyncio.get_event_loop().run_in_executor(
        None,
        lambda: (search_shorties if search_type == "shortie" else search_videos)(
            query, ordering=ordering, period=period, page=1
        ),
    )

    if not results:
        await status.edit_text(
            f"😕 <b>No results found</b> for <i>{_esc(query)}</i>.\n\n"
            "Try different keywords or check the spelling.",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    # Cache search state
    context.user_data[KEY_SEARCH_STATE] = {
        "query":       query,
        "type":        search_type,
        "ordering":    ordering,
        "period":      period,
        "page":        1,
        "results":     results,
        "original_q":  text,
    }

    await status.edit_text(
        **_build_results_message(results, 1, query, search_type, ordering, period),
        reply_markup=_results_keyboard(results, 1),
    )


async def _show_page(query_or_edit, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    """
    Fetch results for *page* and edit the existing message.
    *query_or_edit* is either an Update (for edits) or a CallbackQuery.
    """
    state = context.user_data.get(KEY_SEARCH_STATE, {})
    search_type: SearchType = state.get("type", "video")
    ordering  = state.get("ordering", "mostviewed")
    period    = state.get("period", "weekly")
    query     = state.get("query", "")
    cq        = query_or_edit  # it's always a callback query here

    results = await asyncio.get_event_loop().run_in_executor(
        None,
        lambda: (search_shorties if search_type == "shortie" else search_videos)(
            query, ordering=ordering, period=period, page=page
        ),
    )

    if not results:
        await cq.edit_message_text(
            "😕 No more results found. Try a different query.",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    state["page"]    = page
    state["results"] = results
    context.user_data[KEY_SEARCH_STATE] = state

    await cq.edit_message_text(
        **_build_results_message(results, page, query, search_type, ordering, period),
        reply_markup=_results_keyboard(results, page),
    )


# ===========================================================================
# Callback handlers
# ===========================================================================

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route all inline button presses."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data == CB_AGE_CONFIRM:
        await _do_download(query, context)

    elif data == CB_AGE_CANCEL:
        context.user_data.pop(KEY_PENDING_URL, None)
        await query.edit_message_text(
            "❌ <b>Cancelled.</b> Send a URL or search query whenever you're ready.",
            parse_mode=constants.ParseMode.HTML,
        )

    elif data == CB_PAGE_NEXT:
        state = context.user_data.get(KEY_SEARCH_STATE, {})
        await _show_page(query, context, state.get("page", 1) + 1)

    elif data == CB_PAGE_PREV:
        state = context.user_data.get(KEY_SEARCH_STATE, {})
        await _show_page(query, context, max(1, state.get("page", 1) - 1))

    elif data.startswith(CB_DL_PREFIX):
        # User tapped a search result — store URL then show 18+ prompt
        viewkey = data[len(CB_DL_PREFIX):]
        url = f"https://www.pornhub.com/view_video.php?viewkey={viewkey}"
        context.user_data[KEY_PENDING_URL] = url
        await query.edit_message_text(
            _age_prompt_text(),
            parse_mode=constants.ParseMode.HTML,
            reply_markup=_age_keyboard(),
        )


# ===========================================================================
# Download
# ===========================================================================

async def _do_download(query, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Execute the download after 18+ confirmation."""
    user = query.from_user
    url = context.user_data.pop(KEY_PENDING_URL, None)

    if not url:
        await query.edit_message_text(
            "⚠️ <b>Session expired.</b> Please send the URL or search again.",
            parse_mode=constants.ParseMode.HTML,
        )
        return

    logger.info("User %s confirmed 18+ — downloading %s", user.id, url)
    await query.edit_message_text("⏳ <b>Downloading...</b> Please wait.", parse_mode=constants.ParseMode.HTML)

    video_path: str | None = None
    try:
        video_path = await asyncio.get_event_loop().run_in_executor(None, download_video, url)

        await query.edit_message_text("📤 <b>Uploading to Telegram...</b>", parse_mode=constants.ParseMode.HTML)

        with open(video_path, "rb") as f:
            await query.message.reply_video(
                video=f,
                caption="✅ Here is your video!",
                supports_streaming=True,
                read_timeout=120,
                write_timeout=120,
                connect_timeout=30,
            )

        await query.delete_message()
        logger.info("Sent video to user %s", user.id)

    except UnsupportedContentError as exc:
        await query.edit_message_text(
            f"🚫 <b>Unsupported content</b>\n\n{_esc(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )
    except FileTooLargeError as exc:
        await query.edit_message_text(
            f"📦 <b>File too large</b>\n\n{_esc(str(exc))}",
            parse_mode=constants.ParseMode.HTML,
        )
    except DownloadError as exc:
        logger.error("Download error for %s: %s", user.id, exc, exc_info=True)
        await query.edit_message_text(
            "⚠️ <b>Download failed</b>\n\n"
            "Please check the video is publicly accessible and try again.",
            parse_mode=constants.ParseMode.HTML,
        )
    except Exception as exc:
        logger.error("Unexpected error for %s: %s", user.id, exc, exc_info=True)
        await query.edit_message_text(
            "🔥 <b>Unexpected error</b>\n\nPlease try again later.",
            parse_mode=constants.ParseMode.HTML,
        )
    finally:
        if video_path and os.path.exists(video_path):
            try:
                os.remove(video_path)
            except OSError:
                pass


# ===========================================================================
# UI builders
# ===========================================================================

def _age_prompt_text() -> str:
    return (
        "🔞 <b>Age Verification Required</b>\n\n"
        "This content is for adults only.\n\n"
        "By tapping <b>Yes, I'm 18+</b> you confirm that:\n"
        "• You are at least 18 years old\n"
        "• Adult content is legal in your country\n"
        "• You consent to viewing adult material\n\n"
        "Do you wish to proceed?"
    )


def _age_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Yes, I'm 18+", callback_data=CB_AGE_CONFIRM),
        InlineKeyboardButton("❌ Cancel",        callback_data=CB_AGE_CANCEL),
    ]])


def _build_results_message(
    results: list[dict],
    page: int,
    query: str,
    search_type: SearchType,
    ordering: str,
    period: str,
) -> dict:
    """Return kwargs dict for edit_message_text / reply_text with results listing."""
    type_label = "Shorties 🎬" if search_type == "shortie" else "Videos 📹"
    lines = [
        f"🔍 <b>{type_label}</b> · <i>{_esc(query)}</i>",
        f"<code>{ORDERING_LABELS[ordering]} · {PERIOD_LABELS[period]} · Page {page}</code>",
        "",
    ]
    for i, v in enumerate(results, start=1):
        title = v["title"][:45] + ("…" if len(v["title"]) > 45 else "")
        lines.append(f"{i}. {_esc(title)} <code>({v['duration']} · {v['views']} views)</code>")

    lines += ["", "Tap a result below to download it."]

    return {
        "text": "\n".join(lines),
        "parse_mode": constants.ParseMode.HTML,
    }


def _results_keyboard(results: list[dict], page: int) -> InlineKeyboardMarkup:
    """Build inline keyboard: one button per result + prev/next navigation."""
    rows = []

    for i, v in enumerate(results, start=1):
        label = v["title"]
        # Truncate to keep button text readable (≤ 40 chars + number)
        if len(label) > 38:
            label = label[:37] + "…"
        rows.append([InlineKeyboardButton(
            f"{i}. {label}",
            callback_data=f"{CB_DL_PREFIX}{v['viewkey']}",  # e.g. "dl:ph5b590847deea1"
        )])

    # Navigation row
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀ Previous", callback_data=CB_PAGE_PREV))
    nav.append(InlineKeyboardButton("🔄 More results", callback_data=CB_PAGE_NEXT))
    rows.append(nav)

    return InlineKeyboardMarkup(rows)


# ===========================================================================
# Utility
# ===========================================================================

def _esc(text: str) -> str:
    """Escape HTML special characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ===========================================================================
# Entry point
# ===========================================================================

def main() -> None:
    logger.info("Starting Pornhub Downloader Bot...")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .read_timeout(30)
        .write_timeout(120)
        .connect_timeout(30)
        .build()
    )

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Single callback router — handles age confirm/cancel, pagination, and result selection
    app.add_handler(CallbackQueryHandler(handle_callback))

    logger.info("Bot is running. Press Ctrl-C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
