# floccus-safari-sync

> **One-way sync only.** This tool replaces all Safari bookmarks on every run. Bookmarks added or changed directly in Safari will be overwritten on the next sync. Think of Safari as a read-only mirror of your floccus source.

Syncs bookmarks from a [floccus](https://floccus.org/) WebDAV source into Safari, with iCloud propagating the result to all your Safari devices (iPhone, iPad, other Macs).

floccus keeps Chrome, Firefox, and other browsers in sync via a shared XBEL file on WebDAV. Safari is not supported by floccus. This script bridges that gap.

## How it works

1. Reads WebDAV connection details from a `.env` file, environment variables, or `floccus.export.json`
2. Fetches `bookmarks.xbel` from your WebDAV server over HTTP Basic Auth
3. Parses the XBEL and converts it to Safari's binary `Bookmarks.plist` format
4. Writes the plist **while Safari is already running** — Safari detects the change as a local edit and pushes it to iCloud rather than pulling from iCloud
5. Calls `show bookmarks` (the only Safari AppleScript command remaining in modern macOS) to nudge Safari into acknowledging the update

iCloud then syncs the new bookmarks to all your Safari devices.

## XBEL → Safari folder mapping

| XBEL folder | Safari destination |
|---|---|
| `Bookmarks Bar` | Favorites toolbar (children inlined directly) |
| `Bookmarks Menu` | Root bookmarks / sidebar (children inlined directly) |
| `Other Bookmarks` | Subfolder inside root bookmarks |
| `Mobile Bookmarks` | Subfolder inside root bookmarks |
| Any other folder | Subfolder inside root bookmarks |

floccus separator bookmarks (`separator.floccus.org`) are silently skipped — Safari has no separator concept.

## Prerequisites

- macOS with Safari
- [uv](https://docs.astral.sh/uv/) — `curl -LsSf https://astral.sh/uv/install.sh | sh`
- A floccus WebDAV sync set up in your browser (see [floccus.org](https://floccus.org/))

## Configuration

Choose one of two options:

### Option A: `.env` file (recommended for new setups)

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

```dotenv
WEBDAV_URL=https://your-webdav-server.example.com/bookmarks
WEBDAV_USERNAME=your-username
WEBDAV_PASSWORD=your-password
# WEBDAV_BOOKMARK_FILE=bookmarks.xbel  # optional, default: bookmarks.xbel
```

### Option B: `floccus.export.json` (for existing floccus users)

Export your floccus sync config directly from the browser extension:

> floccus Settings → Export → save as `floccus.export.json` in this directory

The script will detect and use this file automatically.

**Keep both files private — they contain credentials. Neither is committed to version control.**

## Setup

1. Configure credentials (see above)
2. Make the scripts executable:
   ```bash
   chmod +x sync_to_safari.py run.sh
   ```
3. Test a manual run:
   ```bash
   uv run sync_to_safari.py
   ```

## Scheduling (daily at 9 AM)

1. Copy and rename the launchd plist, substituting your macOS username (`echo $USER`):
   ```bash
   cp com.user.floccus-safari-sync.plist com.$(whoami).floccus-safari-sync.plist
   ```
2. Edit the new file and replace both `/path/to/floccus-safari-sync` placeholders with the absolute path to this directory
3. Load the job:
   ```bash
   cp com.$(whoami).floccus-safari-sync.plist ~/Library/LaunchAgents/
   launchctl load ~/Library/LaunchAgents/com.$(whoami).floccus-safari-sync.plist
   ```

Output is logged to `sync.log` in this directory. To change the schedule, edit `StartCalendarInterval` in the plist before loading it.

To unload:
```bash
launchctl unload ~/Library/LaunchAgents/com.$(whoami).floccus-safari-sync.plist
```

## Running tests

```bash
uv run pytest tests/
```

## Files

| File | Purpose |
|---|---|
| `sync_to_safari.py` | Main sync script (uv inline script, no venv needed) |
| `.env` | WebDAV credentials via env vars (create from `.env.example`) |
| `.env.example` | Template for `.env` |
| `floccus.export.json` | Alternative: floccus WebDAV config exported from the browser extension |
| `run.sh` | Shell wrapper used by launchd; finds `uv` in common install locations |
| `com.user.floccus-safari-sync.plist` | launchd job template (copy and customize) |
| `tests/` | Test suite |
| `backups/` | Rolling backups of `Bookmarks.plist` created before each run |
| `sync.log` | Output from scheduled runs |

## Notes

- **Reading List is preserved** — the script extracts and re-inserts the Reading List from the existing plist before replacing it
- **Backups are cumulative** — each run saves a timestamped copy of the previous plist to `backups/`. Clean them up periodically
- **iCloud sync is required** — the script relies on iCloud to propagate changes to other devices. If iCloud bookmark sync is disabled in System Settings, changes will only apply to this Mac
- **Safari's AppleScript bookmark API was removed** in modern macOS — direct manipulation via AppleScript is no longer possible, which is why the script modifies the plist file directly
