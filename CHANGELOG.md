# Changelog

All notable changes to Discord Voice Database. Versions follow [Semantic Versioning](https://semver.org/),
read for a bot: a major version removes or renames a command or option, or needs manual steps to upgrade
(settings, data, or hosting); a minor version adds something members or operators can use; and a patch
fixes something.

## 1.0.2 (2026-11-29)

A test-only update. Nothing members see changes.

- **Test coverage from 20% to 99%:** new tests cover the voice cog's commands, menus, modals,
  playback, auto-join, and voice-health reconnects; the recorder's packet-loss recovery, DAVE
  handling, segment rotation, and remux; clip retrieval; cleanup; transcription; the database;
  the owner and help cogs; and `bot.py` startup and error replies.
- **No ffmpeg, Opus, Whisper, or Discord needed:** those are replaced with fakes, so the suite runs
  in about 10 seconds on a plain CI runner. Importing `bot.py` in tests creates no directories and
  writes nothing to `logs/`.

## 1.0.1 (2026-11-29)

A release-process update. Nothing members see changes.

- **Merging a release drafts it:** when a pull request that bumps the version in `config.py` merges,
  `release-draft.yml` drafts the `vX.Y.Z` release on the merge commit, with this changelog's entry as
  its notes. Publishing the draft still deploys it.
- **CI checks the changelog:** pull requests fail if `CHANGELOG.md` has no entry for the version in
  `config.py`, so a release can't merge without notes.

## 1.0.0 (2026-11-29)

The first versioned release. It covers the bot as it stands today and starts versioned releases: from
now on the live bot is deployed by publishing a GitHub Release, not by every push to `main`.

### The bot

- **Opt-in recording:** only members who run `/join` are recorded, and `/leave` takes effect immediately,
  even mid-session. Each speaker's audio is saved as roughly one-minute mono OGG/Opus segments, indexed in SQLite.
- **Resilient capture:** a 240 ms per-user jitter buffer reorders late packets, and Opus FEC and
  packet-loss concealment cover genuine losses. Channels using Discord's end-to-end encrypted voice
  (DAVE) are supported.
- **Self-healing connection:** a stalled voice session is refreshed in place before a full reconnect,
  and gateway reconnect backoff is capped at about 32 seconds.
- **Auto-join and auto-leave:** the bot joins the busiest channel with at least two people, one of them
  opted in, and leaves when no opted-in members remain.
- **Transcription and search:** faster-whisper transcribes every segment in the background;
  `/search`, `/searchclips`, and `/searchtext` find segments by what was said.
- **Clips:** browse a member's segments by date range, then play a clip in voice or download it as an
  OGG file, choosing its duration and start offset.
- **Favorites:** save a clip with the ⭐ button without playing it, then replay or re-download it with
  `/favoritesplay` or `/favoritesclip`.
- **Operations:** per-server retention (default 7 days, purged hourly), optional role gating, talk-time
  and pipeline stats, and rotating logs.

### Security

- **aiohttp 3.14.4** (from 3.12.15), the HTTP library discord.py uses for Discord's API and gateway.
  It fixes 49 of the 51 advisories Dependabot reported once alerts were turned on (13 high), among them
  WebSocket message-size and queue-limit bypasses, an out-of-bounds read in the C response parser, and
  unbounded memory or CPU use from crafted input.
- **python-dotenv 1.2.2** (from 1.1.1): fixes a symlink-following file overwrite in `set_key()`. The bot
  only calls `load_dotenv()`, so it was not exposed.
- **PyNaCl stays at 1.5.0:** discord.py 2.7.1, the latest, requires a version below 1.6. Its one advisory
  is in libsodium's Ed25519 point validation, which Discord voice encryption doesn't use.

### Fixed in this release

- **Docker image:** `.dockerignore` excluded `database/`, so the image had no `schema.sql` or
  `database` package and the bot could not start in a container. CI now builds the image on every pull
  request and checks that every module imports and every file the bot reads is present.
- **Docker Compose logs:** the log mount pointed at `/bot/discord.log`, which the bot never writes.
  Compose now keeps `/bot/logs` in a `bot-logs` volume.
- **Server logs survive deploys:** the deploy no longer wipes `logs\` (or a local `.env`) when it
  replaces the code.

### Releases and deployment

- **CI on every pull request and push to `main`:** flake8, the test suite with line and branch coverage,
  the reconnect backoff check, and a Docker image build. It runs on GitHub-hosted runners, so code from
  a pull request never runs on the machine that hosts the live bot.
- **Coverage on pull requests:** posted as a comment, updated on every push and compared with `main`,
  plus a "coverage after merge" comment.
- **Releases deploy:** publishing a GitHub Release (`vX.Y.Z`) checks that the tag is on `main` and matches
  the version in `config.py`, zips that tag, and deploys the zip to the Windows host after checking it
  against its SHA-256. The deploy backs up the running copy, waits for the new version to log in to
  Discord and stay up, and restores the backup automatically if it doesn't. Any earlier release can be
  redeployed by hand.
- **Docker image on GHCR:** each release publishes `ghcr.io/samelhagdev/discordvoicedatabase`
  tagged with the version (`1.0.0`, `1.0`) and `latest`.
- **The remote Docker host deploy is retired:** `docker-image.yml` built and replaced a container on a
  Linux VM on every push. The Windows Scheduled Task is the only deployment.
- **Version from the release:** the bot reports the release's version; it was hard-coded in the workflow.
- **Workflow hardening:** every action pinned to a commit SHA, read-only tokens by default, and a
  `production` environment that only accepts `main` and release tags.
- **Dependencies:** Dependabot opens one grouped pull request a week each for pip, GitHub Actions, and
  the Docker base image. Development tools are pinned in `requirements-dev.txt`.
- **Pull requests:** `main` takes changes only through pull requests, which must pass the
  **Build and test** and **Docker image** checks.
