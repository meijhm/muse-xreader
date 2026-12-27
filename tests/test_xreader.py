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


class TestUrlGuard(unittest.TestCase):
    def test_port_check(self):
        x._check_url("https://api.x.com/1.1/guest/activate.json")
        x._check_url("https://api.x.com:443/x")
        with self.assertRaises(x.XReaderError):
            x._check_url("https://api.x.com:1234/x")
        with self.assertRaises(x.XReaderError):
            x._check_url("https://api.x.com:bad/x")

    def test_scheme_and_host(self):
        with self.assertRaises(x.XReaderError):
            x._check_url("http://api.x.com/x")  # downgrade refused
        with self.assertRaises(x.XReaderError):
            x._check_url("https://evil.example/x")

    def test_redirect_final_url_guard(self):
        # The guard applied to post-redirect effective URLs.
        x._check_url("https://x.com/i/api/graphql/abc/Op")
        with self.assertRaises(x.XReaderError):
            x._check_url("https://169.254.169.254/latest/meta-data")


class TestHeaderValidation(unittest.TestCase):
    def test_crlf_rejected(self):
        for bad in ({"Authorization": "Bearer x\r\ninjected = 1"},
                    {"X-Test": "a\nb"}, {"X-Test": "a\x00b"},
                    {"Bad\rName": "v"}):
            with self.assertRaises(x.XReaderError):
                x._validate_headers(bad)

    def test_clean_headers_ok(self):
        x._validate_headers({"Authorization": "Bearer abc",
                             "Content-Type": "application/json"})


class TestArgTypes(unittest.TestCase):
    def test_positive_int(self):
        self.assertEqual(x._positive_int("5"), 5)
        for bad in ("0", "-3", "abc"):
            with self.assertRaises(Exception):
                x._positive_int(bad)

    def test_nonnegative_float(self):
        self.assertEqual(x._nonnegative_float("0"), 0.0)
        self.assertEqual(x._nonnegative_float("0.5"), 0.5)
        with self.assertRaises(Exception):
            x._nonnegative_float("-1")


class TestCursor(unittest.TestCase):
    def test_extract_bottom_cursor(self):
        self.assertEqual(x.extract_bottom_cursor(_timeline_fixture()), "abc")

    def test_no_cursor(self):
        self.assertIsNone(x.extract_bottom_cursor({}))
        self.assertIsNone(x.extract_bottom_cursor({"data": None}))


class TestCompact(unittest.TestCase):
    def test_compact_line(self):
        p = {"author": "alice", "id": "123", "created_at": "Sat Dec 26 2026",
             "likes": 15000, "text": "hello\n  world " + "x" * 200,
             "url": "https://x.com/alice/status/123"}
        line = x.render_post_compact(p)
        self.assertNotIn("\n", line)
        self.assertTrue(line.startswith("@alice 123"))
        self.assertIn("likes=15.0K", line)
        self.assertIn(p["url"], line)
        self.assertLessEqual(len(line), 260)

    def test_strip_empty(self):
        data = {"a": 1, "b": None, "c": "", "d": [], "e": {"f": None, "g": 2},
                "h": [{"i": None, "j": 3}]}
        self.assertEqual(x._strip_empty(data),
                         {"a": 1, "e": {"g": 2}, "h": [{"j": 3}]})


class TestErrorCodes(unittest.TestCase):
    def test_code_mapping(self):
        self.assertEqual(x._http_error_code(429), "rate_limited")
        self.assertEqual(x._http_error_code(404), "not_found")
        self.assertEqual(x._http_error_code(403), "channel_down")
        self.assertEqual(x._http_error_code(500), "upstream_error")

    def test_invalid_input_code(self):
        try:
            x.parse_ref("https://evil.example/x")
            self.fail("should raise")
        except x.XReaderError as e:
            self.assertEqual(e.code, "invalid_input")

    def test_envelope_error_shape(self):
        script = os.path.join(os.path.dirname(__file__), "..",
                              "scripts", "xreader.py")
        proc = subprocess.run(
            [sys.executable, script, "--json", "read",
             "https://evil.example/x"],
            capture_output=True, text=True, timeout=30)
        env = json.loads(proc.stdout)
        self.assertFalse(env["ok"])
        self.assertEqual(env["error"]["code"], "invalid_input")
        self.assertIn("message", env["error"])
        self.assertEqual(proc.returncode, 1)


class TestSearchEmpty(unittest.TestCase):
    def test_zero_results_ok(self):
        orig = x.run_search
        x.run_search = lambda q, c: ([], "nitter=0; ddg=fail(x)")
        try:
            import argparse as ap
            channel, data, lines = x.cmd_search(
                ap.Namespace(query="zzz", count=5, compact=False))
        finally:
            x.run_search = orig
        self.assertEqual(data["posts"], [])
        self.assertIn("0 result(s)", lines[0])
