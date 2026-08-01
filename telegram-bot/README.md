# Pornhub Downloader Telegram Bot

A Telegram bot that downloads publicly accessible Pornhub videos and Shorts using yt-dlp and sends them back as MP4 files.

## Project structure

```
telegram-bot/
├── main.py          # Bot entry point, command/message handlers
├── downloader.py    # yt-dlp download logic & URL validation
├── config.py        # Configuration & constants (reads BOT_TOKEN from Secrets)
├── requirements.txt # Python dependencies
└── downloads/       # Temporary download directory (auto-created at startup)
```

## Setup

### 1. Add your Telegram Bot Token

Store your bot token in **Replit Secrets** under the key `BOT_TOKEN`.  
Get a token by chatting with [@BotFather](https://t.me/BotFather) on Telegram.

### 2. Install dependencies

```bash
pip install -r telegram-bot/requirements.txt
```

### 3. Run the bot

The **"Telegram Bot"** workflow starts it automatically.  
You can also run it manually:

```bash
cd telegram-bot && python main.py
```

## Usage

1. Start a chat with your bot on Telegram.
2. Send `/start` to see the welcome message.
3. Paste any **public** Pornhub video or Shorts URL.
4. The bot downloads the video and sends it back as an MP4.

## Limitations

| Constraint | Detail |
|---|---|
| Max file size | 50 MB (Telegram Bot API limit) |
| Content type | Public videos only — no premium, private, or age-gated content |
| Format | MP4 (best available quality within the size limit) |

## Error handling

| Error | Bot response |
|---|---|
| Non-Pornhub URL | "Invalid URL" message |
| Private / age-gated video | "Unsupported content" message |
| File > 50 MB | "File too large" message |
| Download failure | "Download failed" message |
| Unexpected error | Generic error message + logged server-side |
