# Discord Voice Database

A Discord bot that records voice channels on a per-user, opt-in basis, transcribes what was said, and lets members browse, search, play back, download, and favorite clips. Built with [discord.py](https://github.com/Rapptz/discord.py), [discord-ext-voice-recv](https://github.com/imayhaveborkedit/discord-ext-voice-recv), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), and FFmpeg.

## Features

- **Opt-in recording** — Only members who run `/join` are recorded; everyone else in the channel is ignored. `/leave` takes effect immediately, even mid-session. Audio captured before opting out is kept until retention cleanup removes it.
- **Per-user segments** — Each speaker's audio is saved as roughly one-minute mono OGG/Opus segments, indexed in SQLite.
- **Resilient capture** — A per-user jitter buffer reorders late packets, and Opus FEC and packet-loss concealment cover genuine losses, so speakers on spotty connections stay intelligible.
- **DAVE E2EE support** — Records channels that use Discord's end-to-end encrypted voice, via the `davey` library.
- **Self-healing connection** — If audio stops arriving while people are in the channel, the bot refreshes its voice session in place and only does a full reconnect if that doesn't help. Gateway reconnect backoff is capped at about 32 seconds, so the bot comes back quickly after network drops.
- **Auto-join and auto-leave** — The bot joins the busiest voice channel that has at least two people, one of them opted in, and leaves when no opted-in members remain.
- **Transcription** — faster-whisper transcribes each segment in the background. Segments with no recognizable speech are marked `Blank` and hidden from menus, and `/transcribe` backfills anything that was missed.
- **Transcript search** — `/search`, `/searchclips`, and `/searchtext` find segments by what was said.
- **Clip playback and download** — Browse a user's segments by date range, then play a clip in voice or download it as an OGG file, choosing its duration and start offset.
- **Personal favorites** — Save a clip with the ⭐ button without playing it, then replay or re-download it with `/favoritesplay` or `/favoritesclip`.
- **Stats** — `/recordingstatus` shows each member's share of talk time, and `/perfstats` shows how long each processing stage takes.
- **Per-server retention** — Recordings older than the server's retention period (default 7 days) are purged every hour.
- **Role gating** — Optionally limit the voice database commands to members with a specific role.
- **Rotating logs** — Written to `logs/DiscordVoiceDatabase.log`, rotating at 10 MB with 5 backups kept.
- **Docker support** — `docker compose up` builds and runs the bot with persistent volumes.

## Requirements

- Python 3.10+ (CI and the live bot use 3.10; the Docker image uses 3.12)
- [FFmpeg](https://ffmpeg.org/download.html) with the libopus encoder, on `PATH`
- The Opus library for decoding voice: bundled with discord.py on Windows; elsewhere, install it with your package manager (for example `libopus0` on Debian/Ubuntu)
- A Discord bot application (see [Setup](#1-create-the-discord-application))
- Internet access on first start, when faster-whisper downloads the Whisper model

Segments are encoded at 128 kbps, so plan for up to about 1 MB of disk per minute of captured speech per speaker, kept for the retention period.

## Setup

### 1. Create the Discord application

In the [Discord Developer Portal](https://discord.com/developers/applications), create an application with a bot user and enable these privileged intents:

- **Server Members** — resolves members and display names, and tracks who is in each voice channel
- **Message Content** — lets the bot read text commands such as `!help`

Invite the bot with the `bot` and `applications.commands` scopes and at least these permissions: View Channels, Send Messages, Embed Links, Attach Files, Connect, and Speak.

### 2. Install dependencies

```bash
git clone https://github.com/SamElhagDev/DiscordVoiceDatabase.git
cd DiscordVoiceDatabase
python -m pip install -r requirements.txt
```

### 3. Configure the environment

Copy the example file and set your bot token:

```bash
cp .env.example .env
```

```env
DiscordVoiceDatabase_TOKEN=your_discord_bot_token_here
```

Everything else has a default. See [Configuration](#configuration).

### 4. Run the bot

```bash
python bot.py
```

On first start, the Whisper model downloads in the background, and transcription begins once it has loaded.

### 5. Sync slash commands

Slash commands aren't registered automatically. Once the bot is online, the bot's [owner](#owner) sends one of these as an ordinary message in a server:

- `!sync guild` — registers the commands in that server; they appear right away
- `!sync global` — registers them in every server; they can take a while to appear

Choose one scope. Syncing both makes every command appear twice in that server; `!unsync guild` removes the server copy. Text commands work before syncing, and mentioning the bot also works as a prefix (`@Bot help`).

### Docker

```bash
cp .env.example .env    # then set DiscordVoiceDatabase_TOKEN
docker compose up -d --build
```

The image is based on Python 3.12 with FFmpeg and libopus installed. Compose points the database, recordings, and clips paths at the `bot-data`, `bot-recordings`, and `bot-clips` named volumes so they survive rebuilds, keeps the rotating log files in `bot-logs`, and restarts the container unless you stop it. Use `docker compose logs -f` for console output. You still need to [sync slash commands](#5-sync-slash-commands) once.

Each release also publishes a prebuilt image, tagged with its version and `latest`:

```bash
docker pull ghcr.io/samelhagdev/discordvoicedatabase:latest
```

## Configuration

Settings come from environment variables. A `.env` file in the project directory fills in anything that isn't already set. Only `DiscordVoiceDatabase_TOKEN` is required.

| Variable | Default | Description |
|----------|---------|-------------|
| `DiscordVoiceDatabase_TOKEN` | **required** | Discord bot token |
| `DiscordVoiceDatabase_PREFIX` | `!` | Prefix for text commands. Slash commands and mentioning the bot work regardless. |
| `DiscordVoiceDatabase_ROLE_ID` | *(unset)* | Only members with this role can use the voice database commands. See [Access control](#access-control). |
| `DiscordVoiceDatabase_RETENTION_DAYS` | `7` | Days to keep recordings in servers that haven't set their own period with `/retention` |
| `DiscordVoiceDatabase_WHISPER_MODEL` | `tiny` | faster-whisper model: `tiny`, `base`, `small`, `medium`, or `large-v3`. Larger models are more accurate but much slower on CPU. The older unprefixed `WHISPER_MODEL` is still honored. |
| `DiscordVoiceDatabase_DB_PATH` | `data/database.db` | SQLite database file |
| `DiscordVoiceDatabase_RECORDINGS_PATH` | `recordings/` | Segment storage |
| `DiscordVoiceDatabase_CLIPS_PATH` | `clips/` | Scratch space for generated clips, which are deleted after delivery |
| `DiscordVoiceDatabase_LOG_LEVEL` | `INFO` | Console verbosity: `DEBUG`, `INFO`, `WARNING`, or `ERROR`. The log file always records `DEBUG`. |
| `DiscordVoiceDatabase_REMUX_QUEUE_MAX` | `200` | Finished segments that can wait for OGG conversion. When the queue is full, segment rotation waits. Each queued segment keeps a raw `.pcm` file on disk. |
| `DiscordVoiceDatabase_TRANSCRIBE_QUEUE_MAX` | `500` | Segments that can wait for transcription. When the queue is full, OGG conversion waits. |
| `DiscordVoiceDatabase_VERSION` | `1.0.0` | Version shown in the `/help` footer |
| `DiscordVoiceDatabase_INVITE_LINK` | *(unset)* | Stored by the bot but not currently shown anywhere. The Windows deploy workflow still requires it. |

Unset paths default to folders inside the project directory, no matter which directory you launch the bot from. A relative path that you set is resolved against the launch directory. Logs always go to `logs/` inside the project directory.

### Access control

By default, anyone in a server can use the bot. If `DiscordVoiceDatabase_ROLE_ID` is set, every participation, recording, browsing, search, favorites, settings, and transcription command requires that role, and anyone without it gets a short refusal. `/help` and `/ping` stay open to everyone, and owner commands are limited to the bot's owner.

Some commands also require the **Manage Server** permission; the tables below list them. The voice database commands only work in servers, not in DMs.

## Commands

All commands are hybrid, working both as slash commands (`/record`) and with the text prefix (`!record`), except `sync` and `unsync`, which are text-only. In the usage below, `<>` marks required parameters and `[]` optional ones.

Dates are `YYYY-MM-DD`. `date` defaults to today, and `end_date` is inclusive. All dates and times are in US Eastern time (`America/New_York`), which is hard-coded.

### Participation

| Command | Description |
|---------|-------------|
| `/join` | Opt in to recording in this server |
| `/leave` | Opt out of recording; takes effect immediately |
| `/participants` | List opted-in members and when they opted in |

### Recording

| Command | Description | Permission |
|---------|-------------|------------|
| `/record` | Start recording in your voice channel, or in the `/setchannel` channel if you aren't in one | Manage Server |
| `/stoprecord` | Stop recording and disconnect | Manage Server |
| `/recordingstatus` | Recording state, channel, active streams, retention, participant count, and each member's share of talk time for the past week and across all retained recordings | — |

### Browsing, playback & clips

These commands open a paginated menu of a user's segments, 10 per page, with transcript previews. In play and download menus, picking a segment opens a form for the duration (1–60 minutes) and start offset. In transcript menus, picking a segment posts its text. Only the person who ran the command can use the menu, and it expires after 2 minutes.

| Command | Description |
|---------|-------------|
| `/listclips <user> [date] [end_date]` | Browse segments, then **play** one in voice |
| `/clip <user> [date] [end_date]` | Browse segments, then **download** one as an OGG file |
| `/listtext <user> [date] [end_date]` | Browse segments, then **post the transcript** |
| `/playclip <user> <start> [minutes]` | Play from an exact time, with no menu. `start` is `YYYY-MM-DDTHH:MM:SS` in Eastern time, or with an explicit UTC offset. `minutes` is 1–60 (default 10). The user must be opted in. |
| `/stop` | Stop the clip that's playing |

### Search

Search does a case-insensitive text match on a user's transcripts, then opens the same menus. The query can't be empty. With the text prefix, put any dates before the query. If the first words aren't valid dates, they become part of the query, so `!search @user hello world` searches today's transcripts for "hello world".

| Command | Description |
|---------|-------------|
| `/search <user> [date] [end_date] <query>` | Search, then **play** a match |
| `/searchclips <user> [date] [end_date] <query>` | Search, then **download** a match |
| `/searchtext <user> [date] [end_date] <query>` | Search, then **post the transcript** of a match |

### Favorites

| Command | Description |
|---------|-------------|
| `/favoritesclip` | Browse your favorites, then **download** one |
| `/favoritesplay` | Browse your favorites, then **play** one in voice |

To save a favorite, open a play or download menu (`/listclips`, `/clip`, `/search`, or `/searchclips`) and click **⭐ Favorite**. Pick a segment and confirm the duration and offset. Nothing plays or uploads. Transcript menus don't have this button.

Favorites are private to you and tied to the server where you saved them. To delete one, use the **🗑 Remove** toggle in either favorites menu. Favorites are also removed automatically when retention cleanup deletes the recording they point to.

### Settings

| Command | Description | Permission |
|---------|-------------|------------|
| `/setchannel <channel>` | Set the voice channel `/record` uses when the person running it isn't in one | Manage Server |
| `/retention <days>` | Set how many days this server keeps recordings (1–365) | Manage Server |

### Transcription & diagnostics

| Command | Description | Permission |
|---------|-------------|------------|
| `/transcribe` | Transcribe this server's segments that don't have a transcript yet, with live progress | Manage Server |
| `/perfstats [days]` | Average processing time per 60 seconds of audio for each stage (rotate, remux, transcribe) over the last `days` (default 7) and the last 24 hours | — |

### General

| Command | Description |
|---------|-------------|
| `/help` | Grouped command list with parameters; the owner section appears only for the owner |
| `/ping` | Check bot latency |

### Owner

Only the bot's owner can run these, as defined by the application's owner (or owning team) in the Developer Portal.

| Command | Description |
|---------|-------------|
| `!sync <scope>` | Register slash commands. `scope` is `guild` (this server) or `global`. |
| `!unsync <scope>` | Remove slash commands for that scope |
| `/load <cog>`, `/unload <cog>`, `/reload <cog>` | Manage cogs: `general`, `owner`, or `voicedatabase` |
| `/shutdown` | Shut the bot down |

## Architecture

```
DiscordVoiceDatabase/
├── bot.py                  # Entry point: intents, logging, DB and schema init, cog loading
├── config.py               # Settings from the environment and .env, read once at import
├── cogs/
│   ├── general.py          # /help (grouped, with parameters), /ping
│   ├── owner.py            # sync/unsync, load/unload/reload, shutdown
│   └── voicedatabase.py    # Commands, menus, playback, auto-join, voice health checks
├── database/
│   ├── __init__.py         # DatabaseManager: one aiosqlite connection (WAL), serialized writes
│   └── schema.sql          # consent, segments, recording_settings, perf_logs, favorites
├── recording/
│   ├── recorder.py         # VoiceRecorder: per-user capture, DAVE, jitter buffer, FEC/PLC, remux
│   ├── retriever.py        # ClipRetriever: stitches and trims clips with FFmpeg
│   ├── transcriber.py      # Background faster-whisper worker
│   └── cleanup.py          # Hourly retention purge
├── utils/
│   └── reconnect.py        # Caps discord.py's gateway reconnect backoff
├── assets/chimes/          # Chimes played before and after clip playback
├── scripts/
│   └── verify_backoff.py   # Checks that the reconnect backoff cap works
├── tests/                  # pytest suite (no network or bot token needed)
├── specs/                  # Spec Kit feature specs and plans
├── .github/workflows/      # Test and deploy pipelines (see Deployment)
├── .env.example
├── Dockerfile
├── docker-compose.yml
└── requirements.txt        # Pinned dependencies
```

Created at runtime and git-ignored:

```
data/database.db                                # SQLite database (WAL mode)
recordings/<guild_id>/<user_id>/<unix_ms>.ogg   # one file per segment (.pcm until remuxed)
clips/clip_*.ogg                                # temporary clips
logs/DiscordVoiceDatabase.log                   # rotating log file
```

### How recording works

1. Recording starts when someone with Manage Server runs `/record`, or when [auto-join](#auto-join-and-health-checks) picks a channel.
2. The bot connects with a receive-capable voice client from `discord-ext-voice-recv` and attaches a per-user audio sink. Packets from members who haven't opted in are dropped.
3. Each packet is decrypted with DAVE when the channel is end-to-end encrypted, passes through a 240 ms per-user jitter buffer, and is decoded to 48 kHz stereo 16-bit PCM. Lost packets are covered by Opus FEC where possible, then by up to about 200 ms of packet-loss concealment that fades out, then by silence.
4. PCM accumulates in memory for each user. Discord only sends audio while someone is transmitting, and the recorder drops the filler silence packets, so pauses between utterances aren't stored.
5. About every 60 seconds (checked every 5 seconds), each user's buffer is written to a `.pcm` file in a worker thread, which keeps the event loop and gateway heartbeat responsive. A segment row is then added to SQLite.
6. A remux worker converts the `.pcm` file to mono 128 kbps OGG/Opus with FFmpeg, deletes the `.pcm`, and queues the OGG for transcription. Until the conversion finishes, clip retrieval reads the `.pcm` file directly.
7. The transcription worker runs faster-whisper on one segment at a time: English, on CPU with int8, with voice-activity filtering. It saves the text, or `Blank` if there was no speech. Timings for rotation, remux, and transcription are logged for `/perfstats`.
8. Every hour, cleanup deletes segments older than each server's retention period, along with their files, timing logs, and favorites, then removes empty folders.

The remux and transcription queues are bounded, so a slow stage makes the previous stage wait instead of letting the backlog grow without limit.

### Auto-join and health checks

Every 2 minutes the bot checks each server:

- **Not recording** — The bot joins the voice channel with the most members, if that channel has at least two non-bot members and at least one of them has opted in. Auto-join is on in every server, and there's no command to turn it off yet.
- **Recording** — If no audio packets have arrived for 3 minutes while people are in the channel, the bot refreshes its voice session in place by re-joining the same channel. If audio is still missing at the next check, it stops the recorder, reconnects (up to 3 attempts), and starts a new recorder.

When the last opted-in member leaves the channel, recording stops and the bot disconnects.

At startup, the bot also caps discord.py's gateway reconnect backoff at about 32 seconds, down from the default of about 1,024 seconds.

### How browsing & playback work

1. A browse or search command loads the user's segments in the date range and hides `Blank` ones. Search also filters by the transcript match. When results span more than one day, each entry shows its date.
2. A clip starts at the chosen segment, skips the offset, and runs forward for the requested duration, pulling in later segments as needed.
3. FFmpeg joins the segments with 20 ms crossfades, trims to the requested window, removes clicks, adds a very quiet comfort-noise floor, and evens out the volume.
4. **Download** — The clip is posted to the channel as an OGG attachment. Clips over 25 MB are rejected, so choose a shorter duration.
5. **Play** — If the bot is recording, the clip plays in the recording channel and recording pauses until it ends. Otherwise, the bot joins your voice channel and leaves when the clip finishes. A chime plays before and after each clip, and requests in the same server play one at a time.
6. Clip files are deleted after delivery. Any left behind by a crash are removed at startup.

## Continuous integration

**`ci.yml`** runs on every pull request and every push to `main`, on GitHub-hosted runners, so code from a pull request never runs on the machine that hosts the live bot:

- **Build and test** — flake8 (syntax errors and undefined names fail the build), the tests with line and branch coverage, and `scripts/verify_backoff.py`, on Python 3.10.
- **Docker image** — builds the image and checks that every module imports and that the schema, chimes, FFmpeg, and libopus are all present.

`main` only takes changes through pull requests, and both checks must pass. **`coverage-comment.yml`** posts coverage on each pull request (updated on every push and compared with `main`), and a "coverage after merge" comment once it merges. Dependabot opens one grouped pull request a week each for pip, GitHub Actions, and the Docker base image.

## Releases and deployment

Merging to `main` doesn't deploy anything. The live bot runs as a Windows Scheduled Task on a self-hosted runner, and it's updated by publishing a GitHub Release. See [CHANGELOG.md](CHANGELOG.md) for what each version changed.

To cut a release:

1. Open a pull request that bumps the default version in `config.py` (`os.getenv("DiscordVoiceDatabase_VERSION", "X.Y.Z")`) and adds an `## X.Y.Z` entry to `CHANGELOG.md`. CI fails if the entry is missing.
2. Merge it. **`release-draft.yml`** drafts the `vX.Y.Z` release on the merge commit, with the changelog entry as its notes (`python scripts/release_notes.py notes` shows them).
3. Review the draft and publish it.

Publishing starts two workflows:

**`deploy.yml` — Windows Scheduled Task.** A GitHub-hosted job checks that the tag is on `main` and matches `config.py`, then zips the tag and records its SHA-256. The deploy job runs on the self-hosted runner in the `production` environment, which only accepts `main` and `v*` tags. It:

- checks the zip against its hash and backs up the running copy to `C:\apps\DiscordVoiceDatabase\src.previous`
- installs FFmpeg with winget if it's missing
- stops the bot, copies the release to `C:\apps\DiscordVoiceDatabase\src` (keeping `logs\` and any `.env`), and installs dependencies into a Python 3.10 virtual environment
- saves the bot's settings as machine-wide environment variables, with retention set to 365 days and the version taken from the tag
- registers and starts the `DiscordVoiceDatabase` Scheduled Task, which runs as SYSTEM, starts at boot, and restarts on failure
- waits up to four minutes for the new version to log in to Discord and checks it's still running a minute later; if not, it restores the backup and restarts it

It needs the repository secrets `DiscordVoiceDatabase_TOKEN`, `DiscordVoiceDatabase_PREFIX`, and `DiscordVoiceDatabase_INVITE_LINK`, plus `DiscordVoiceDatabase_ROLE_ID` if you use role gating. To redeploy or roll back to an earlier release, run **Deploy** by hand from the Actions tab with that release's tag.

**`release-image.yml` — container image.** Builds the image from the tag and pushes it to `ghcr.io/samelhagdev/discordvoicedatabase`, tagged `X.Y.Z`, `X.Y`, and `latest`.

## Development

Run the same checks as CI:

```bash
python -m pip install -r requirements-dev.txt
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics --exclude=.venv,venv
python -m pytest tests -q --cov
python scripts/verify_backoff.py
```

The tests don't need network access or a bot token. They cover date parsing, the jitter buffer, database queries (segments, favorites, and retention), cleanup path safety, and config parsing. `tests/conftest.py` fails any test that touches the configured database, recordings, or clips paths, so running the tests on a machine that hosts the bot can't damage its data. Use pytest's `tmp_path` instead.

Dependencies are pinned in `requirements.txt` because every release installs exactly those versions on the live bot, and the recorder and reconnect patch use discord.py internals. Dependabot proposes upgrades weekly; before merging one that touches discord.py, discord-ext-voice-recv, or davey, smoke-test a recording.

New features are planned with [Spec Kit](https://github.com/github/spec-kit). Feature specs and plans live in `specs/`, and the tooling lives in `.specify/`.

## License

Licensed under the Apache License 2.0. See [LICENSE.md](LICENSE.md).
