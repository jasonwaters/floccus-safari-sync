422936#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = ["cryptography"]
# ///
"""
One-way sync: floccus WebDAV XBEL → Safari Bookmarks.plist

WARNING: All existing Safari bookmarks are replaced on every run.
Changes made directly in Safari will be lost on the next sync.
iCloud propagates the result to all your Safari devices.

Configuration (highest priority first):
  1. Environment variables: WEBDAV_URL, WEBDAV_USERNAME, WEBDAV_PASSWORD,
     WEBDAV_BOOKMARK_FILE (optional, default: bookmarks.xbel)
  2. .env file in the same directory as this script
  3. floccus.export.json exported from the floccus browser extension

See .env.example for a configuration template.
"""

import base64
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

SCRIPT_DIR = Path(__file__).parent
SAFARI_PLIST = Path.home() / "Library/Safari/Bookmarks.plist"
BACKUP_DIR = SCRIPT_DIR / "backups"

SAFARI_LAUNCH_WAIT_SECONDS = 3
SAFARI_ACKNOWLEDGE_WAIT_SECONDS = 1

XBEL_BOOKMARKS_BAR = "Bookmarks Bar"
XBEL_BOOKMARKS_MENU = "Bookmarks Menu"
FLOCCUS_SEPARATOR_URL = "separator.floccus.org"
SAFARI_READING_LIST_TITLE = "com.apple.ReadingList"

# floccus encrypts the bookmark file with a passphrase, uploading
# {"ciphertext": ..., "salt": ...} instead of plain XBEL. Decryption mirrors
# floccus's src/lib/Crypto.ts: PBKDF2-HMAC-SHA256 (the salt string used as raw
# UTF-8 bytes), then AES-256-GCM with a 16-byte IV prepended to the ciphertext.
FLOCCUS_PBKDF2_ITERATIONS = 250000
FLOCCUS_IV_LENGTH = 16

@dataclass
class WebDavConfig:
    url: str
    username: str
    password: str
    bookmark_file: str
    passphrase: str | None = None


# ── config ───────────────────────────────────────────────────────────────────


def load_config() -> WebDavConfig:
    _load_dotenv_into_environ(SCRIPT_DIR / ".env")

    url = os.environ.get("WEBDAV_URL")
    if url:
        return WebDavConfig(
            url=url,
            username=os.environ["WEBDAV_USERNAME"],
            password=os.environ["WEBDAV_PASSWORD"],
            bookmark_file=os.environ.get("WEBDAV_BOOKMARK_FILE", "bookmarks.xbel"),
            passphrase=os.environ.get("WEBDAV_PASSPHRASE") or None,
        )

    return _load_floccus_export_config()


def _load_dotenv_into_environ(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def _load_floccus_export_config() -> WebDavConfig:
    config_file = SCRIPT_DIR / "floccus.export.json"
    if not config_file.exists():
        raise RuntimeError(
            "No config found. Set WEBDAV_URL / WEBDAV_USERNAME / WEBDAV_PASSWORD as env vars, "
            "create a .env file, or export your floccus config as floccus.export.json. "
            "See .env.example for a template."
        )
    with open(config_file, encoding="utf-8") as f:
        profiles = json.load(f)
    for profile in profiles:
        if profile.get("type") == "webdav":
            return WebDavConfig(
                url=profile["url"],
                username=profile["username"],
                password=profile["password"],
                bookmark_file=profile.get("bookmark_file", "bookmarks.xbel"),
                passphrase=profile.get("passphrase") or None,
            )
    raise RuntimeError("No WebDAV profile found in floccus.export.json")


# ── fetch ────────────────────────────────────────────────────────────────────


def fetch_xbel(config: WebDavConfig) -> str:
    url = config.url.rstrip("/") + "/" + config.bookmark_file
    credentials = base64.b64encode(f"{config.username}:{config.password}".encode()).decode()
    request = Request(url, headers={"Authorization": f"Basic {credentials}"})
    with urlopen(request, timeout=30) as response:
        content = response.read().decode("utf-8")
    return _maybe_decrypt(content, config.passphrase)


# ── parse XBEL ───────────────────────────────────────────────────────────────

def _decrypt_aes_gcm(passphrase: str, ciphertext_b64: str, salt: str) -> str:
    # Imported lazily so the module stays importable without cryptography
    # (e.g. the pytest hook env) when no decryption is needed.
    from cryptography.hazmat.primitives.ciphers.aead import (  # pylint: disable=import-outside-toplevel
        AESGCM,
    )

    key = hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode(), salt.encode(), FLOCCUS_PBKDF2_ITERATIONS, dklen=32
    )
    buffer = base64.b64decode(ciphertext_b64)
    iv, ciphertext = buffer[:FLOCCUS_IV_LENGTH], buffer[FLOCCUS_IV_LENGTH:]
    return AESGCM(key).decrypt(iv, ciphertext, None).decode("utf-8")


def parse_xbel(content: str) -> list:
    content = re.sub(r"<!DOCTYPE[^[>]*(?:\[[^\]]*\])?>", "", content, flags=re.DOTALL)
    root = ET.fromstring(content)
    return _parse_children(root)


def _parse_children(element) -> list:
    items = []
    for child in element:
        tag = child.tag.split("}")[-1]
        if tag == "folder":
            items.append(_parse_folder(child))
        elif tag == "bookmark":
            bookmark = _parse_bookmark(child)
            if bookmark:
                items.append(bookmark)
    return items


def _parse_encrypted_payload(content: str) -> tuple[str, str] | None:
    """Return (ciphertext_b64, salt) if content is a floccus-encrypted blob, else None."""
    if not content.lstrip().startswith("{"):
        return None
    try:
        obj = json.loads(content)
    except json.JSONDecodeError:
        return None
    if isinstance(obj, dict) and "ciphertext" in obj and "salt" in obj:
        return obj["ciphertext"], obj["salt"]
    return None


def _parse_folder(element) -> dict:
    title = _find_element_title(element) or "Untitled"
    return {"type": "folder", "title": title, "children": _parse_children(element)}


def _parse_bookmark(element) -> dict | None:
    href = element.get("href", "")
    if not href or FLOCCUS_SEPARATOR_URL in href:
        return None
    title = _find_element_title(element) or href
    return {"type": "bookmark", "title": title, "url": href}


def _find_element_title(element) -> str | None:
    title_el = element.find("title")
    if title_el is None:
        title_el = element.find("{*}title")
    if title_el is None or not title_el.text:
        return None
    return title_el.text


def _maybe_decrypt(content: str, passphrase: str | None) -> str:
    payload = _parse_encrypted_payload(content)
    if payload is None:
        return content
    if not passphrase:
        raise RuntimeError(
            "Bookmark file is encrypted but no passphrase is configured. "
            "Set WEBDAV_PASSPHRASE (or the floccus profile's passphrase) to decrypt it."
        )
    ciphertext_b64, salt = payload
    return _decrypt_aes_gcm(passphrase, ciphertext_b64, salt)


def count_bookmarks(items: list) -> int:
    total = 0
    for item in items:
        if item["type"] == "bookmark":
            total += 1
        else:
            total += count_bookmarks(item["children"])
    return total


# ── build Safari plist ───────────────────────────────────────────────────────


def build_plist(items: list, reading_list: dict | None = None) -> dict:
    bar_children: list = []
    menu_children: list = []

    for item in items:
        if item["type"] == "folder" and item["title"] == XBEL_BOOKMARKS_BAR:
            bar_children.extend(_to_node(c) for c in item["children"])
        elif item["type"] == "folder" and item["title"] == XBEL_BOOKMARKS_MENU:
            menu_children.extend(_to_node(c) for c in item["children"])
        else:
            menu_children.append(_to_node(item))

    containers = [
        _make_container("BookmarksBar", bar_children),
        _make_container("BookmarksMenu", menu_children),
    ]
    if reading_list:
        containers.append(reading_list)

    return {
        "WebBookmarkFileVersion": 1,
        "WebBookmarkType": "WebBookmarkTypeList",
        "Title": "",
        "WebBookmarkUUID": _new_uuid(),
        "Children": containers,
    }


def _make_container(title: str, children: list) -> dict:
    return {
        "WebBookmarkType": "WebBookmarkTypeList",
        "Title": title,
        "WebBookmarkUUID": _new_uuid(),
        "Children": children,
    }


def _to_node(item: dict) -> dict:
    if item["type"] == "folder":
        return {
            "WebBookmarkType": "WebBookmarkTypeList",
            "Title": item["title"],
            "WebBookmarkUUID": _new_uuid(),
            "Children": [_to_node(c) for c in item["children"]],
        }
    return {
        "WebBookmarkType": "WebBookmarkTypeLeaf",
        "URLString": item["url"],
        "URIDictionary": {"title": item["title"]},
        "WebBookmarkUUID": _new_uuid(),
    }


def _new_uuid() -> str:
    return str(uuid.uuid4()).upper()


def extract_reading_list(plist_data: dict) -> dict | None:
    for child in plist_data.get("Children", []):
        if child.get("Title") == SAFARI_READING_LIST_TITLE:
            return child
    return None


# ── backup ───────────────────────────────────────────────────────────────────


def backup_existing_plist() -> dict | None:
    """Back up Bookmarks.plist and return its parsed contents, or None if absent."""
    if not SAFARI_PLIST.exists():
        return None
    BACKUP_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BACKUP_DIR / f"Bookmarks.{timestamp}.plist"
    shutil.copy2(SAFARI_PLIST, backup_path)
    print(f"Backed up existing plist → backups/{backup_path.name}")
    with open(SAFARI_PLIST, "rb") as f:
        return plistlib.load(f)


# ── Safari / iCloud helpers ──────────────────────────────────────────────────


def ensure_safari_running() -> None:
    result = subprocess.run(
        ["osascript", "-e", 'tell application "Safari" to return running'],
        capture_output=True, text=True, check=False,
    )
    if result.stdout.strip() != "true":
        subprocess.run(["open", "-a", "Safari"], check=False)
        time.sleep(SAFARI_LAUNCH_WAIT_SECONDS)


def nudge_safari() -> None:
    # Safari must be open when we write the plist so it treats the file change
    # as a local edit and pushes to iCloud rather than pulling from it.
    # `show bookmarks` is the only remaining Safari AppleScript command.
    subprocess.run(
        ["osascript", "-e", 'tell application "Safari" to activate'],
        check=False, capture_output=True,
    )
    time.sleep(SAFARI_ACKNOWLEDGE_WAIT_SECONDS)
    subprocess.run(
        ["osascript", "-e", 'tell application "Safari" to show bookmarks'],
        check=False, capture_output=True,
    )


# ── main ─────────────────────────────────────────────────────────────────────


def main() -> None:
    print("Loading config...")
    config = load_config()

    print(f"Fetching {config.bookmark_file} from {config.url} ...")
    xbel_content = fetch_xbel(config)

    print("Parsing XBEL...")
    items = parse_xbel(xbel_content)
    print(f"  {len(items)} top-level items, {count_bookmarks(items)} bookmarks total")

    existing_plist = backup_existing_plist()
    reading_list = extract_reading_list(existing_plist) if existing_plist else None
    if reading_list:
        print("  Preserving Reading List")

    print("Step 1/3 — Ensuring Safari is open...")
    ensure_safari_running()

    print("Step 2/3 — Writing bookmarks (Safari stays open)...")
    new_plist = build_plist(items, reading_list)
    with open(SAFARI_PLIST, "wb") as f:
        plistlib.dump(new_plist, f, fmt=plistlib.FMT_BINARY)  # pylint: disable=no-member

    print("Step 3/3 — Nudging Safari to acknowledge the updated bookmarks...")
    nudge_safari()

    print("Done — iCloud should sync the new bookmarks to your other devices within a few seconds.")


if __name__ == "__main__":
    main()
