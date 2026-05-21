# AGENTS.md

Technical reference for AI agents working on this codebase.

## What this project does

One-way sync: pulls bookmarks from a floccus WebDAV XBEL file and writes them into Safari's local `Bookmarks.plist`. iCloud propagates the result to all Safari devices. All existing Safari bookmarks are replaced on every run — there is no merge.

## Architecture

```
floccus WebDAV (XBEL) → fetch → parse → build plist dict → write Bookmarks.plist → iCloud syncs out
```

All logic is in a single file: `sync_to_safari.py`. Zero external dependencies — stdlib only (`plistlib`, `xml.etree.ElementTree`, `urllib.request`, `subprocess`). The script is a uv inline script (PEP 723) and runs with `uv run sync_to_safari.py`.

## Configuration

Config is loaded in priority order by `load_config()`:
1. `WEBDAV_URL` / `WEBDAV_USERNAME` / `WEBDAV_PASSWORD` environment variables
2. `.env` file in the script directory (parsed manually; no dotenv dependency)
3. `floccus.export.json` (native floccus export format; the first `"type": "webdav"` profile is used)

Both credential sources are gitignored. Never add them to version control.

## Key constraints — do not re-litigate these

### Safari AppleScript is gutted
Modern macOS Safari has almost no AppleScript surface. `sdef /Applications/Safari.app` reveals only `show bookmarks` remains. There is no way to create, delete, or enumerate bookmarks via AppleScript. Any approach involving `tell application "Safari" to make bookmark` will fail with a syntax error.

### iCloud sync direction is the core problem
Safari syncs bookmarks via a private CloudKit container. When Safari finds `Bookmarks.plist` has changed, it decides: local edit (push to iCloud) or remote overwrite (pull from iCloud)?

- **Safari closed when you write**: iCloud wins. On next launch Safari fetches the CloudKit copy and overwrites your file.
- **Safari open when you write**: Safari detects the FSEvents notification, treats the change as a local edit, and pushes to iCloud. This is what the script does.

The ordering in `main()` is load-bearing: `ensure_safari_running()` → write plist → `nudge_safari()`. Do not reorder these.

### pyicloud / icloudpy cannot access Safari bookmarks
These libraries use iCloud's web API (icloud.com session cookies). Safari bookmarks live in a private CloudKit container not exposed through that API. There is no Python path to directly write Safari bookmarks to iCloud — the only path is through the local plist file with Safari open.

### chflags uchg does not work
Making the plist immutable (`chflags uchg`) only delays iCloud's overwrite until the lock is removed. It does not prevent the overwrite.

## XBEL → Safari plist mapping

| XBEL folder | Safari structure |
|---|---|
| `Bookmarks Bar` | Children inlined directly into `BookmarksBar` container (Favorites toolbar) |
| `Bookmarks Menu` | Children inlined directly into `BookmarksMenu` container (root/sidebar) |
| Any other folder | Created as a subfolder inside `BookmarksMenu` |

The two named folders are inlined — no wrapper folder is created. Safari expects `BookmarksBar` and `BookmarksMenu` to be flat containers.

## Safari plist structure

Safari's `Bookmarks.plist` is a binary plist. Top-level shape:

```
{
  WebBookmarkFileVersion: 1,
  WebBookmarkType: "WebBookmarkTypeList",
  Title: "",
  WebBookmarkUUID: "<UUID>",
  Children: [
    { Title: "BookmarksBar",          WebBookmarkType: "WebBookmarkTypeList", Children: [...] },
    { Title: "BookmarksMenu",         WebBookmarkType: "WebBookmarkTypeList", Children: [...] },
    { Title: "com.apple.ReadingList", WebBookmarkType: "WebBookmarkTypeList", Children: [...] },
  ]
}
```

Leaf nodes use `WebBookmarkTypeLeaf` with `URLString` + `URIDictionary: {title: "..."}`. Every node needs a unique `WebBookmarkUUID` (uppercase UUID4 string). `_new_uuid()` generates these.

The script extracts and re-inserts `com.apple.ReadingList` from the existing plist to preserve Reading List items across syncs.

## XBEL parsing notes

- XBEL files contain a `<!DOCTYPE>` declaration referencing an external DTD. Strip it with regex before parsing — `xml.etree.ElementTree` will fail or hang trying to fetch the DTD.
- floccus encodes separators as bookmark nodes with `href` containing `separator.floccus.org`. Filter these out — Safari has no separator concept.
- When looking for `<title>` elements, handle both bare `title` and namespaced `{*}title` tags.
- Do not use `or` to chain ElementTree `.find()` calls — Element truth value is deprecated. Use explicit `if el is None` checks.

## Testing

Tests cover all pure functions: `parse_xbel`, `count_bookmarks`, `build_plist`, `_to_node`, `extract_reading_list`. Safari/iCloud interactions (`ensure_safari_running`, `nudge_safari`, `backup_existing_plist`) are not unit-tested as they require the real macOS environment.

Run with: `python -m pytest tests/` or `python -m unittest discover tests/`

## Scheduling

launchd job template at `com.user.floccus-safari-sync.plist`. Users copy, rename (substituting their username), update the absolute paths inside, and load via `launchctl`. `run.sh` locates `uv` in common install paths before invoking the script. Output goes to `sync.log`.

## What to watch for when modifying this script

- **Plist node structure**: every node must have `WebBookmarkType` and `WebBookmarkUUID`, and leaves need `URLString` + `URIDictionary`. Missing fields cause Safari to silently drop bookmarks or fail to open.
- **Safari must be running before the write**: preserve the ordering in `main()`.
- **Backup before write**: the script copies the existing plist to `backups/` before overwriting. This is the only recovery path if the write produces a malformed plist.
- **Reading List preservation**: always extract `com.apple.ReadingList` from the existing plist and pass it to `build_plist()`. Omitting it silently deletes the user's Reading List.
