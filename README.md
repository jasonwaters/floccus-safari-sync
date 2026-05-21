# bookmarks-to-safari

Syncs bookmarks from a [floccus](https://floccus.org/) WebDAV source into Safari, with iCloud propagating the result to all Safari devices (iPhone, iPad, other Macs).

floccus keeps Chrome, Firefox, and other browsers in sync via a shared XBEL file on WebDAV. Safari is not supported by floccus. This script bridges that gap.

## How it works

1. Reads connection details from `floccus.export.json` (the file floccus exports from its settings)
2. Fetches `bookmarks.xbel` from the WebDAV server over HTTP Basic Auth
3. Parses the XBEL and converts it to Safari's binary `Bookmarks.plist` format
4. Writes the plist **while Safari is already running** — this is the key: Safari detects the file change as a local edit and pushes it to iCloud rather than pulling from iCloud
5. Calls `show bookmarks` (the only Safari AppleScript command remaining) to nudge Safari into acknowledging the update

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
- A running floccus WebDAV sync (the script reads `floccus.export.json` for connection details)

## Setup

1. Export your floccus sync config: floccus Settings → Export → save as `floccus.export.json` in this directory
2. Make the script executable:
   ```bash
   chmod +x sync_to_safari.py run.sh
   ```
3. Test a manual run:
   ```bash
   uv run sync_to_safari.py
   ```

## Scheduling (daily at 9 AM)

```bash
cp com.waters.bookmarks-to-safari.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.waters.bookmarks-to-safari.plist
```

Output is logged to `sync.log` in this directory. To change the schedule, edit `StartCalendarInterval` in the plist before loading it.

To unload:
```bash
launchctl unload ~/Library/LaunchAgents/com.waters.bookmarks-to-safari.plist
```

## Files

| File | Purpose |
|---|---|
| `sync_to_safari.py` | Main sync script (uv inline script, no venv needed) |
| `floccus.export.json` | floccus WebDAV connection config (contains credentials — keep private) |
| `run.sh` | Shell wrapper used by launchd; finds `uv` in common install locations |
| `com.waters.bookmarks-to-safari.plist` | launchd job definition |
| `backups/` | Rolling backups of `Bookmarks.plist` created before each run |
| `sync.log` | Output from scheduled runs |

## Notes

- **Reading List is preserved** — the script extracts and re-inserts the Reading List from the existing plist before replacing it
- **Backups are cumulative** — each run saves a timestamped copy of the previous plist to `backups/`. Clean them up periodically
- **iCloud sync is required** — the script relies on iCloud to propagate changes to other devices. If iCloud bookmark sync is disabled in System Settings, changes will only apply to this Mac
- **Safari's AppleScript bookmark API was removed** in modern macOS — direct manipulation via AppleScript is no longer possible, which is why the script modifies the plist file directly
