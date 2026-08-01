# Pornhub Downloader Telegram Bot

A Telegram bot that accepts Pornhub video and Shorts URLs, downloads them with yt-dlp, and sends the MP4 back to the user.

## Run & Operate

- **Telegram Bot** workflow — `cd telegram-bot && python main.py` (runs continuously)
- Required secret: `BOT_TOKEN` — Telegram bot token from @BotFather

## Stack

- Python 3.11
- python-telegram-bot 22.x (long-polling)
- yt-dlp (video download)
- ffmpeg (system dep — stream merging)

## Where things live

```
telegram-bot/
├── main.py        — bot entry point, handlers
├── downloader.py  — yt-dlp download logic & URL validation
├── config.py      — constants, reads BOT_TOKEN from Secrets
├── requirements.txt
└── downloads/     — temp files (auto-created, deleted after each send)
```

## Architecture decisions

- URL validation rejects non-Pornhub domains before any download attempt.
- Downloads run in a thread executor so the async bot loop is never blocked.
- Temp files are always deleted in a `finally` block regardless of success/failure.
- Max file size capped at 50 MB — Telegram Bot API hard limit for video uploads.
- ffmpeg is installed as a system dependency so yt-dlp can merge video+audio streams.

## User preferences

- Bot token stored in Replit Secrets as `BOT_TOKEN`.

## Pointers

- See the `pnpm-workspace` skill for workspace structure, TypeScript setup, and package details
