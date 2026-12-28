# TrueNAS AI Fleet

Self-hosted multi-agent Discord AI bot built to run 24/7 in Docker on TrueNAS SCALE.

A small Python service that runs a team of AI bot personas behind **Discord** and/or **Telegram**. It keeps persistent memory, runs scheduled routines, has read-only tool hooks, and uses an **OpenRouter multi-model router** (free models, then Gemini, then optional paid models).

Each Discord channel can be mapped to one bot, for example **#main** (A1 Main Bot), **#coding** (C2 Coding), and **#infra** (C7 Arch and Home Lab). All 17 personas are registered in `orchestrator/personas.py`. Add more channels with `CHANNEL_MAP`.

## Architecture

```
Discord / Telegram / CLI
        |
        v
   frontends/          reads the channel or command and picks a bot
        |
        v
   orchestrator/       builds the prompt: persona + memory + tool results
        |       \
        |        \--> tools/      calendar, gmail, notion, web search (read-only)
        |        \--> memory/     SQLite history + Markdown notes
        v
   router/             tries models in order: free, Gemini, paid
        |
        v
   scheduler/          daily check-in and weekly review
```

```
truenas-ai-fleet/
├── main.py                    # entrypoint: --check, --dry-run, --frontend, --cli, --run-routine
├── config.py                  # loads .env (python-dotenv) and sets defaults
├── orchestrator/
│   ├── personas.py            # bot personas and channel routing
│   ├── core.py                # memory + tools + router, chat commands
│   ├── homelab_tools.py       # read-only homelab status for /homelab and /brief
│   └── study_notes_tools.py   # flashcards and quick notes for /study and /note
├── memory/store.py            # SQLite (data/memory.db) + Markdown (data/memory/*.md)
├── scheduler/routines.py      # daily check-in, weekly review
├── router/openrouter.py       # free / gemini / paid tiers, fallback, per-bot overrides
├── tools/                     # calendar, gmail, notion, web search (read-only, stub until configured)
├── frontends/                 # discord_bot.py, telegram_bot.py
├── data/                      # memory.db + memory/*.md (kept on a mounted volume, not committed)
├── requirements.txt
├── .env.example
├── Dockerfile
├── docker-compose.yml
└── docker-compose.truenas.yml
```

## Quick walkthrough

1. `main.py` starts the chosen chat front ends and the scheduler.
2. A front end looks at the channel name (or command) and picks the matching bot persona.
3. `orchestrator/core.py` adds that bot's persona, saved memory, and any tool results to the prompt.
4. `router/openrouter.py` sends the prompt to the first model that answers, falling back down the list.
5. The reply goes back to the chat, and the conversation is saved in `data/` so it survives restarts.

## 1. Configure .env

```bash
cp .env.example .env
chmod 600 .env
```

Edit `.env` (never commit it):

- **OWNER_NAME**: your display name (default `YOUR_NAME`).
- **OpenRouter**: create a key at https://openrouter.ai/keys and put it in `OPENROUTER_API_KEY`. Free models are listed at https://openrouter.ai/models?q=free; update `FREE_MODELS` if a model ID is retired.
- **Gemini (optional, direct)**: key from https://aistudio.google.com/apikey goes in `GEMINI_API_KEY`. It is used for the `gemini` tier when no OpenRouter key is set.
- **Tiers**: `DEFAULT_TIER=free|gemini|paid`, per-bot overrides like `BOT_TIER_OVERRIDES=ronri=paid`, and `FALLBACK_TIERS`. By default paid models are never used as an automatic fallback, so it stays free unless you choose the paid tier.
- **Channels**: `CHANNEL_MAP` maps channel names to bots, for example `CHANNEL_MAP=main:sora,coding:ronri,infra:kaku`. `DEFAULT_BOT` answers in unmapped channels.
- **Allow-list**: set `ALLOWED_USER_IDS` to the numeric user IDs allowed to talk to the bot. Leave it empty only if you trust everyone in the server.

## 2. Discord

1. Open https://discord.com/developers/applications, choose **New Application**, then **Bot**, then **Reset Token**, and copy it to `DISCORD_BOT_TOKEN`.
2. Under **Bot**, enable **Message Content Intent**.
3. Under **OAuth2**, open **URL Generator**, pick the `bot` scope and the *View Channels*, *Send Messages*, and *Read Message History* permissions. Open the URL and invite the bot to your private server.
4. Create text channels such as `#main`, `#coding`, and `#infra`, matching your `CHANNEL_MAP`.

## 3. Telegram (optional)

1. Message **@BotFather**, send `/newbot`, and copy the token to `TELEGRAM_BOT_TOKEN`.
2. Talk to it in a DM with `/sora hello`, `/ronri ...`, or make one group per bot, or one group with Topics enabled and one topic per bot.
3. To skip Telegram, set `ENABLE_TELEGRAM=false` (the TrueNAS compose file already does this).

## 4. Run locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py --check              # verify config, dependencies, and modules
.venv/bin/python main.py                      # front ends from FRONTENDS in .env + scheduler
.venv/bin/python main.py --frontend discord   # one front end only
.venv/bin/python main.py --cli --bot ronri    # terminal chat
.venv/bin/python main.py --dry-run            # local simulation, no network
.venv/bin/python main.py --run-routine weekly_review
```

### Discord slash commands

Slash commands are owner-only and sync to your server when DISCORD_GUILD_ID is set:

| Command | What it does |
| :--- | :--- |
| /homelab | Live homelab status embed (service checks, storage pool, RAM, Blackbox) with a Refresh button |
| /brief | Instant snapshot of homelab, calendar, study progress, and quick notes |
| /study | One flashcard with Reveal, Easy, Hard, and Next buttons (Japanese, Mandarin, Python, Networking, Cloud) |
| /note add, /note list, /note search | Quick notes saved on TrueNAS |
| /fleet | Specialist bots and every command |
| /help | Same as /fleet |

The status checks read HOMELAB_NAS_IP, HOMELAB_ARCH_LAN_IP, HOMELAB_ARCH_TAILSCALE_IP, and HOMELAB_POOL_MOUNT from the environment, and fall back to placeholders.

### Chat commands

`/help`, `/bots`, `/remember <fact>`, `/memory`, `/reset`, `/tier free|gemini|paid`, `/tool <calendar|gmail|notion|search> [args]`, or `!search <query> <question>` to give the bot tool results.

## 5. Docker and TrueNAS SCALE

Local Docker:

```bash
docker compose up -d --build
docker compose logs -f
```

On TrueNAS SCALE:

1. Copy this folder to a dataset, for example `/mnt/YOUR_POOL/homes/YOUR_USER/ai-fleet`.
2. Create `.env` in that folder from `.env.example` and fill in your tokens.
3. Make sure the `data/` folder is writable by UID 3000, the user the container runs as. If your TrueNAS user has a different UID, change `3000` in the `Dockerfile`.
4. Deploy it as a Custom App using `docker-compose.truenas.yml` (edit the `/mnt/YOUR_POOL/homes/YOUR_USER/ai-fleet` paths to match yours), or run `docker compose -f docker-compose.truenas.yml up -d --build`.

The `data/` folder is mounted so memory survives restarts and updates. The bot only makes outbound connections, so no ports are exposed. You can manage it remotely over SSH or a VPN such as Tailscale.

## 6. Tools

Tools are **read-only** and start in safe stub mode:

- `calendar`: live once `GOOGLE_CALENDAR_ICS_URL` (private iCal link) or `GOOGLE_ACCESS_TOKEN` is set.
- `gmail`: live once `GOOGLE_ACCESS_TOKEN` holds a Google OAuth token with read-only scopes.
- `notion`: live once `NOTION_TOKEN` is set and pages are shared with the integration.
- `search`: DuckDuckGo Instant Answer by default (no key), or `brave` / `tavily` with `WEB_SEARCH_API_KEY`.

## 7. Memory

- `data/memory.db`: conversation history and facts (SQLite).
- `data/memory/<bot>.md`: durable facts saved with `/remember`; `shared.md` applies to every bot. You can edit these Markdown files by hand.

## 8. Routines

- Daily morning check-in: `MORNING_CHECKIN_TIME` (default 07:30 Asia/Manila).
- Weekly review: `WEEKLY_REVIEW_DAY` / `WEEKLY_REVIEW_TIME` (default Sunday 19:00 Asia/Manila).

Briefs are appended to `data/memory/routines.md` and posted to Discord `#briefings` (or `#main`), and to your Telegram DM once you have messaged the bot.

## Privacy

This repo contains placeholders only. Keep real tokens, IDs, and IP addresses in your local `.env`, which is ignored by git.
