"""Offline unit tests for muse-xreader. No network: python3 -m unittest
discover -s tests  (or pytest)."""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import xreader as x  # noqa: E402


class TestParseRef(unittest.TestCase):
    def test_status_url(self):
        self.assertEqual(
            x.parse_ref("https://x.com/Jonnyhlkw/status/2136820205527740764"),
            ("Jonnyhlkw", "2136820205527740764"))

    def test_twitter_and_mobile_and_query(self):
        self.assertEqual(
            x.parse_ref("https://mobile.twitter.com/a_b/status/1234567890?s=46"),
            ("a_b", "1234567890"))

    def test_bare_id(self):
        self.assertEqual(x.parse_ref("2136820205527740764"),
                         (None, "2136820205527740764"))

    def test_rejects_other_hosts(self):
        for bad in ("https://evil.example/Jonnyhlkw/status/2136820205527740764",
                    "https://x.com.evil.example/a/status/1234567890",
                    "https://169.254.169.254/latest/meta-data",
                    "not a url", ""):
            with self.assertRaises(x.XReaderError):
                x.parse_ref(bad)

    def test_handle(self):
        self.assertEqual(x.parse_handle("@Jonnyhlkw"), "Jonnyhlkw")
        self.assertEqual(x.parse_handle("https://x.com/Jonnyhlkw"),
                         "Jonnyhlkw")
        with self.assertRaises(x.XReaderError):
            x.parse_handle("bad handle!")


class TestStripSensitive(unittest.TestCase):
    def test_strips_token_params(self):
        url = "https://example.com/p?utm_source=x&access_token=abc&id=3"
        out = x.strip_sensitive_params(url)
        self.assertNotIn("access_token", out)
        self.assertIn("id=3", out)

    def test_semicolon_smuggling(self):
        url = "https://example.com/p?a=1;session_key=zzz&b=2"
        out = x.strip_sensitive_params(url)
        self.assertNotIn("session_key", out)
        self.assertIn("a=1", out)
        self.assertIn("b=2", out)

    def test_plain_url_unchanged(self):
        self.assertEqual(x.strip_sensitive_params("https://example.com/p"),
                         "https://example.com/p")


RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>search</title>
<item><title>free credits here</title>
<link>https://xcancel.com/someone/status/2136820205527740764#m</link>
<description>&lt;p&gt;hello&lt;/p&gt;</description>
<pubDate>Sat, 26 Dec 2026 13:43:31 GMT</pubDate></item>
<item><title>not a post</title><link>https://xcancel.com/someone</link></item>
</channel></rss>"""


class TestRss(unittest.TestCase):
    def test_parse(self):
        posts = x.parse_rss(RSS, leg="nitter:test")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["id"], "2136820205527740764")
        self.assertEqual(posts[0]["author"], "someone")
        self.assertEqual(posts[0]["leg"], "nitter:test")

    def test_doctype_rejected(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]>' + RSS
        with self.assertRaises(x.XReaderError):
            x.parse_rss(evil, leg="nitter:test")


def _timeline_fixture():
    def entry(tid, text, reply_to=None, handle="alice"):
        legacy = {"id_str": tid, "full_text": text,
                  "created_at": "Sat Dec 26 13:43:31 +0000 2026",
                  "favorite_count": 5, "retweet_count": 1, "reply_count": 2,
                  "entities": {"urls": [
                      {"expanded_url": "https://example.com/?token=zzz&a=1"}]},
                  "extended_entities": {"media": [
                      {"type": "photo",
                       "media_url_https": "https://pbs.twimg.com/media/x.jpg"}]}}
        if reply_to:
            legacy["in_reply_to_status_id_str"] = reply_to
        return {"content": {"itemContent": {"tweet_results": {"result": {
            "legacy": legacy,
            "views": {"count": "1234"},
            "core": {"user_results": {"result": {
                "core": {"screen_name": handle, "name": "Alice"}}}},
        }}}}}
    cursor = {"content": {"cursorType": "Bottom", "value": "abc"}}
    entries = [entry("1111111111", "first"),
               entry("2222222222", "a reply", reply_to="9999999999"),
               cursor]
    inner = {"instructions": [{"entries": entries}]}
    return {"data": {"user": {"result": {"timeline": {"timeline": inner}}}}}


class TestTimelineParse(unittest.TestCase):
    def test_filters_replies_and_cursors(self):
        posts = x.parse_timeline(_timeline_fixture())
        self.assertEqual([p["id"] for p in posts], ["1111111111"])
        self.assertEqual(posts[0]["author"], "alice")
        self.assertEqual(posts[0]["url"],
                         "https://x.com/alice/status/1111111111")
        self.assertNotIn("token", posts[0]["links"][0])

    def test_include_replies(self):
        posts = x.parse_timeline(_timeline_fixture(), include_replies=True)
        self.assertEqual(len(posts), 2)

    def test_garbage(self):
        self.assertEqual(x.parse_timeline({}), [])
        self.assertEqual(x.parse_timeline({"data": None}), [])


class TestMerge(unittest.TestCase):
    def test_dedupe(self):
        posts = [{"id": "1"}, {"id": "2"}, {"id": "1"}, {"id": ""}]
        self.assertEqual([p["id"] for p in x.dedupe_posts(posts)],
                         ["1", "2", ""])

    def test_sort_exact_first(self):
        posts = [{"id": "1", "text": "unrelated", "created_at": ""},
                 {"id": "2", "text": "免费额度来了", "created_at": ""}]
        posts.sort(key=x._post_sort_key("免费额度"))
        self.assertEqual(posts[0]["id"], "2")


class TestEnvelope(unittest.TestCase):
    def test_json_envelope_on_error(self):
        script = os.path.join(os.path.dirname(__file__), "..",
                              "scripts", "xreader.py")
        proc = subprocess.run(
            [sys.executable, script, "read", "https://evil.example/x",
             "--json"], capture_output=True, text=True, timeout=30)
        env = json.loads(proc.stdout)
        self.assertEqual(env["schema_version"], 1)
        self.assertEqual(env["command"], "read")
        self.assertFalse(env["ok"])
        self.assertIn("error", env)
        self.assertNotEqual(proc.returncode, 0)


class TestTrendsParse(unittest.TestCase):
    def test_trends24(self):
        html = ('<ol class=trend-card__list><li><span class=trend-name>'
                '<a href="https://twitter.com/search?q=a" class=trend-link>'
                'TopicA</a><span class=tweet-count data-count=372244>372K'
                '</span></span></li></ol>')
        items = x.parse_trends24(html)
        self.assertEqual(items, [{"name": "TopicA", "volume": 372244}])


if __name__ == "__main__":
    unittest.main()
