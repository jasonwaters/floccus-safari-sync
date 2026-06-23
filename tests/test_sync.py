"""
Tests for sync_to_safari.py

Run with:  uv run pytest tests/
"""
import unittest

import base64
import hashlib
import json

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from sync_to_safari import (
    FLOCCUS_IV_LENGTH,
    FLOCCUS_PBKDF2_ITERATIONS,
    _maybe_decrypt,
    _parse_encrypted_payload,
    _to_node,
    build_plist,
    count_bookmarks,
    extract_reading_list,
    parse_xbel,
)


# ── parse_xbel ───────────────────────────────────────────────────────────────


class TestParseXbel(unittest.TestCase):
    def test_parses_bookmark(self):
        xbel = '<xbel><bookmark href="https://example.com"><title>Example</title></bookmark></xbel>'
        items = parse_xbel(xbel)
        self.assertEqual(items, [{"type": "bookmark", "title": "Example", "url": "https://example.com"}])

    def test_parses_folder(self):
        xbel = (
            '<xbel><folder><title>Folder</title>'
            '<bookmark href="https://a.com"><title>A</title></bookmark>'
            "</folder></xbel>"
        )
        items = parse_xbel(xbel)
        self.assertEqual(items[0]["type"], "folder")
        self.assertEqual(items[0]["title"], "Folder")
        self.assertEqual(len(items[0]["children"]), 1)

    def test_skips_separator_bookmarks(self):
        xbel = '<xbel><bookmark href="https://separator.floccus.org/1"><title>sep</title></bookmark></xbel>'
        self.assertEqual(parse_xbel(xbel), [])

    def test_skips_bookmarks_with_no_href(self):
        xbel = "<xbel><bookmark><title>No URL</title></bookmark></xbel>"
        self.assertEqual(parse_xbel(xbel), [])

    def test_strips_doctype_declaration(self):
        xbel = (
            '<!DOCTYPE xbel PUBLIC "+//IDN python.org//DTD XML Bookmark Exchange Language 1.0//EN//XML"'
            ' "http://pyxml.sourceforge.net/topics/dtds/xbel-1.0.dtd"><xbel></xbel>'
        )
        self.assertEqual(parse_xbel(xbel), [])

    def test_empty_title_falls_back_to_url(self):
        xbel = '<xbel><bookmark href="https://example.com"><title></title></bookmark></xbel>'
        items = parse_xbel(xbel)
        self.assertEqual(items[0]["title"], "https://example.com")

    def test_missing_title_element_falls_back_to_url(self):
        xbel = '<xbel><bookmark href="https://example.com"></bookmark></xbel>'
        items = parse_xbel(xbel)
        self.assertEqual(items[0]["title"], "https://example.com")

    def test_missing_folder_title_defaults_to_untitled(self):
        xbel = "<xbel><folder></folder></xbel>"
        items = parse_xbel(xbel)
        self.assertEqual(items[0]["title"], "Untitled")

    def test_parses_nested_folders(self):
        xbel = (
            "<xbel><folder><title>Parent</title>"
            "<folder><title>Child</title></folder>"
            "</folder></xbel>"
        )
        items = parse_xbel(xbel)
        self.assertEqual(items[0]["children"][0]["title"], "Child")

    def test_multiple_bookmarks_preserve_order(self):
        xbel = (
            '<xbel>'
            '<bookmark href="https://a.com"><title>A</title></bookmark>'
            '<bookmark href="https://b.com"><title>B</title></bookmark>'
            '<bookmark href="https://c.com"><title>C</title></bookmark>'
            "</xbel>"
        )
        items = parse_xbel(xbel)
        self.assertEqual([i["title"] for i in items], ["A", "B", "C"])


# ── count_bookmarks ───────────────────────────────────────────────────────────


class TestCountBookmarks(unittest.TestCase):
    def _bookmark(self, url="https://example.com"):
        return {"type": "bookmark", "title": "X", "url": url}

    def _folder(self, children):
        return {"type": "folder", "title": "F", "children": children}

    def test_counts_flat_list(self):
        self.assertEqual(count_bookmarks([self._bookmark(), self._bookmark()]), 2)

    def test_counts_nested(self):
        items = [self._folder([self._bookmark(), self._bookmark()]), self._bookmark()]
        self.assertEqual(count_bookmarks(items), 3)

    def test_empty_list_returns_zero(self):
        self.assertEqual(count_bookmarks([]), 0)

    def test_empty_folder_counts_zero(self):
        self.assertEqual(count_bookmarks([self._folder([])]), 0)

    def test_deeply_nested(self):
        inner = self._folder([self._bookmark(), self._bookmark()])
        outer = self._folder([inner, self._bookmark()])
        self.assertEqual(count_bookmarks([outer]), 3)


# ── build_plist ───────────────────────────────────────────────────────────────


class TestBuildPlist(unittest.TestCase):
    def _bookmark(self, title="B", url="https://example.com"):
        return {"type": "bookmark", "title": title, "url": url}

    def _folder(self, title, children=None):
        return {"type": "folder", "title": title, "children": children or []}

    def _get_container(self, plist, title):
        return next(c for c in plist["Children"] if c["Title"] == title)

    def test_bookmarks_bar_children_are_inlined(self):
        items = [self._folder("Bookmarks Bar", [self._bookmark("Home", "https://home.com")])]
        bookmarks_bar = self._get_container(build_plist(items), "BookmarksBar")
        self.assertEqual(len(bookmarks_bar["Children"]), 1)
        self.assertEqual(bookmarks_bar["Children"][0]["URLString"], "https://home.com")

    def test_bookmarks_menu_children_are_inlined(self):
        items = [self._folder("Bookmarks Menu", [self._bookmark()])]
        menu = self._get_container(build_plist(items), "BookmarksMenu")
        self.assertEqual(len(menu["Children"]), 1)
        self.assertEqual(menu["Children"][0]["WebBookmarkType"], "WebBookmarkTypeLeaf")

    def test_other_folder_becomes_subfolder_of_menu(self):
        items = [self._folder("Other Bookmarks", [self._bookmark()])]
        menu = self._get_container(build_plist(items), "BookmarksMenu")
        self.assertEqual(len(menu["Children"]), 1)
        self.assertEqual(menu["Children"][0]["Title"], "Other Bookmarks")
        self.assertEqual(menu["Children"][0]["WebBookmarkType"], "WebBookmarkTypeList")

    def test_mobile_bookmarks_becomes_subfolder_of_menu(self):
        items = [self._folder("Mobile Bookmarks", [self._bookmark()])]
        menu = self._get_container(build_plist(items), "BookmarksMenu")
        self.assertEqual(menu["Children"][0]["Title"], "Mobile Bookmarks")

    def test_reading_list_is_appended_when_provided(self):
        reading_list = {"Title": "com.apple.ReadingList", "WebBookmarkType": "WebBookmarkTypeList"}
        plist = build_plist([], reading_list=reading_list)
        titles = [c["Title"] for c in plist["Children"]]
        self.assertIn("com.apple.ReadingList", titles)

    def test_no_reading_list_by_default(self):
        plist = build_plist([])
        titles = [c["Title"] for c in plist["Children"]]
        self.assertNotIn("com.apple.ReadingList", titles)

    def test_root_has_required_fields(self):
        plist = build_plist([])
        self.assertEqual(plist["WebBookmarkFileVersion"], 1)
        self.assertEqual(plist["WebBookmarkType"], "WebBookmarkTypeList")
        self.assertIn("WebBookmarkUUID", plist)
        self.assertIn("Children", plist)

    def test_bar_and_menu_containers_always_present(self):
        plist = build_plist([])
        titles = [c["Title"] for c in plist["Children"]]
        self.assertIn("BookmarksBar", titles)
        self.assertIn("BookmarksMenu", titles)

    def test_top_level_bookmark_goes_into_menu(self):
        items = [self._bookmark("Loose", "https://loose.com")]
        menu = self._get_container(build_plist(items), "BookmarksMenu")
        self.assertEqual(menu["Children"][0]["URLString"], "https://loose.com")


# ── _to_node ──────────────────────────────────────────────────────────────────


class TestToNode(unittest.TestCase):
    def test_bookmark_node_has_required_fields(self):
        item = {"type": "bookmark", "title": "Example", "url": "https://example.com"}
        node = _to_node(item)
        self.assertEqual(node["WebBookmarkType"], "WebBookmarkTypeLeaf")
        self.assertEqual(node["URLString"], "https://example.com")
        self.assertEqual(node["URIDictionary"]["title"], "Example")
        self.assertIn("WebBookmarkUUID", node)

    def test_folder_node_has_required_fields(self):
        item = {"type": "folder", "title": "My Folder", "children": []}
        node = _to_node(item)
        self.assertEqual(node["WebBookmarkType"], "WebBookmarkTypeList")
        self.assertEqual(node["Title"], "My Folder")
        self.assertEqual(node["Children"], [])

    def test_folder_children_are_converted(self):
        item = {
            "type": "folder",
            "title": "Parent",
            "children": [{"type": "bookmark", "title": "Child", "url": "https://c.com"}],
        }
        node = _to_node(item)
        self.assertEqual(len(node["Children"]), 1)
        self.assertEqual(node["Children"][0]["WebBookmarkType"], "WebBookmarkTypeLeaf")

    def test_each_node_gets_a_unique_uuid(self):
        item = {"type": "bookmark", "title": "A", "url": "https://a.com"}
        uuids = {_to_node(item)["WebBookmarkUUID"] for _ in range(20)}
        self.assertEqual(len(uuids), 20)


# ── extract_reading_list ──────────────────────────────────────────────────────


class TestExtractReadingList(unittest.TestCase):
    def test_extracts_reading_list(self):
        plist_data = {
            "Children": [
                {"Title": "BookmarksBar"},
                {"Title": "com.apple.ReadingList", "WebBookmarkType": "WebBookmarkTypeList"},
            ]
        }
        result = extract_reading_list(plist_data)
        self.assertIsNotNone(result)
        self.assertEqual(result["Title"], "com.apple.ReadingList")

    def test_returns_none_when_absent(self):
        self.assertIsNone(extract_reading_list({"Children": [{"Title": "BookmarksBar"}]}))

    def test_returns_none_for_empty_children(self):
        self.assertIsNone(extract_reading_list({"Children": []}))

    def test_returns_none_for_missing_children_key(self):
        self.assertIsNone(extract_reading_list({}))


# ── decryption (floccus passphrase) ──────────────────────────────────────────


def _floccus_encrypt(passphrase: str, plaintext: str, salt: str) -> str:
    """Encrypt exactly as floccus does, to build fixtures for the decrypt tests."""
    key = hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode(), salt.encode(), FLOCCUS_PBKDF2_ITERATIONS, dklen=32
    )
    iv = b"\x00" * FLOCCUS_IV_LENGTH  # fixed IV is fine for a deterministic test
    ciphertext = AESGCM(key).encrypt(iv, plaintext.encode(), None)
    return base64.b64encode(iv + ciphertext).decode()


class TestMaybeDecrypt(unittest.TestCase):
    XBEL = '<xbel><bookmark href="https://example.com"><title>Example</title></bookmark></xbel>'

    def test_passes_through_plain_xbel(self):
        self.assertEqual(_maybe_decrypt(self.XBEL, None), self.XBEL)

    def test_detects_encrypted_payload(self):
        blob = json.dumps({"ciphertext": "abc", "salt": "def"})
        self.assertEqual(_parse_encrypted_payload(blob), ("abc", "def"))

    def test_plain_xbel_not_treated_as_encrypted(self):
        self.assertIsNone(_parse_encrypted_payload(self.XBEL))

    def test_unrelated_json_not_treated_as_encrypted(self):
        self.assertIsNone(_parse_encrypted_payload('{"foo": "bar"}'))

    def test_raises_when_encrypted_without_passphrase(self):
        blob = json.dumps({"ciphertext": "abc", "salt": "def"})
        with self.assertRaises(RuntimeError):
            _maybe_decrypt(blob, None)

    def test_round_trip_decrypts(self):
        salt = "a" * 128
        blob = json.dumps({"ciphertext": _floccus_encrypt("hunter2", self.XBEL, salt), "salt": salt})
        self.assertEqual(_maybe_decrypt(blob, "hunter2"), self.XBEL)

    def test_round_trip_then_parses(self):
        salt = "deadbeef"
        blob = json.dumps({"ciphertext": _floccus_encrypt("pw", self.XBEL, salt), "salt": salt})
        items = parse_xbel(_maybe_decrypt(blob, "pw"))
        self.assertEqual(items[0]["url"], "https://example.com")


if __name__ == "__main__":
    unittest.main()
