#!/usr/bin/env python3
"""muse-xreader — free, login-free, read-only X (Twitter) toolkit for AI agents.

No X API key, no account cookies, never logs in, never posts. Every
capability sits on a fallback chain of public channels:

  read/comments/thread/user/media  FxEmbed (api.fxtwitter.com) v2 -> v1
  timeline                         X guest-token GraphQL (the same route
                                   x.com's web client uses for logged-out
                                   visitors) -> FxEmbed statuses fallback
  search                           Nitter RSS + Tavily keyless + You.com
                                   free MCP + Exa MCP + DuckDuckGo html,
                                   merged and deduped, each result labelled
                                   with the leg it came from
  trends                           trends24.in -> getdaytrends.com
  hot                              newsnow public API (Chinese hot lists)

Python 3.9+ standard library only. curl is used opportunistically as a
fallback transport when present (some egress proxies break urllib but not
curl); it is not required.

Security posture (see README): strict input parsing, fixed outbound host
allowlist, sensitive query parameters stripped from links in output, XML
DOCTYPE rejection, response size caps, timeouts everywhere, optional API
keys read from the environment only and sent only to their own host.
"""

import argparse
import concurrent.futures
import html as html_mod
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

VERSION = "1.1.0"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MAX_BODY = 8 * 1024 * 1024          # hard cap on any single HTTP response
MEDIA_MAX = 50 * 1024 * 1024        # per-file cap for media downloads

# --------------------------------------------------------------------------
# Configuration (environment only; see README for the full table)
# --------------------------------------------------------------------------

def _env(name, default=""):
    return os.environ.get("XREADER_" + name, default)

def _env_off(name):
    return _env(name, "1") == "0"

FXEMBED_BASE = (_env("FXEMBED_BASE", "https://api.fxtwitter.com")).rstrip("/")
STATE_PATH = _env("STATE") or os.path.expanduser("~/.xreader_state.json")
TIMEOUT = float(_env("TIMEOUT", "25"))

# Public web-client bearer constant. This is not a secret: it is embedded in
# x.com's own web bundle and used by every logged-out visitor session (the
# same constant RSSHub's logged-out mode ships). It grants nothing beyond
# what a logged-out browser gets.
GUEST_BEARER = "Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"

# GraphQL queryIds rotate; resolved daily from a public document, with
# hardcoded fallbacks so a dead resolver never bricks the timeline command.
QUERYID_FALLBACK = {
    "UserByScreenName": "Gb-d6r0vxPOADdG62OEBpQ",
    "UserOriginalsTimeline": "keNl-IeO-93-eEGwf92lug",
}
QUERYID_DOC = ("https://cdn.jsdelivr.net/gh/fa0311/"
               "TwitterInternalAPIDocument@master/docs/json/API.json")

# Feature flags the web client sends; GraphQL rejects calls without a
# plausible set. Kept minimal-but-complete for the two operations we use.
GQL_FEATURES_USER = {
    "hidden_profile_subscriptions_enabled": True,
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "subscriptions_verification_info_is_identity_verified_enabled": True,
    "subscriptions_verification_info_verified_since_enabled": True,
    "highlights_tweets_tab_ui_enabled": True,
    "responsive_web_twitter_article_notes_tab_enabled": True,
    "subscriptions_feature_can_gift_premium": True,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "responsive_web_graphql_timeline_navigation_enabled": True,
}
GQL_FEATURES_FEED = {
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "articles_preview_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "tweet_awards_web_tipping_enabled": False,
    "creator_subscriptions_quote_tweet_preview_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "rweb_video_timestamps_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}
GQL_FIELD_TOGGLES = {"withArticleRichContentState": True,
                     "withArticlePlainText": True}

# Nitter public instances used for the search RSS leg. Instances come and go;
# the leg probes them in parallel and caches the healthy ones in the state
# file. Override with XREADER_NITTER_HOSTS=host1,host2.
NITTER_BUILTIN = [
    "nitter.perennialte.ch", "xcancel.com", "nitter.poast.org",
    "nitter.privacyredirect.com", "nitter.space", "xcopy.uk",
    "nitter.catsarch.com", "nitter.tiekoetter.com", "nitter.kuuro.net",
    "nitter.mint.lgbt", "nitter.adminforge.de", "nitter.1d4.us",
    "nitter.kavin.rocks",
]

HOT_SOURCES = {
    "weibo": "weibo", "zhihu": "zhihu", "bilibili": "bilibili-hot-search",
    "douyin": "douyin", "toutiao": "toutiao", "baidu": "baidu",
}

MEDIA_HOSTS = {"pbs.twimg.com", "video.twimg.com"}

# Fixed outbound allowlist. Anything not listed here (plus the configured
# FxEmbed base host and Nitter instance hosts) is refused before a socket
# opens — this is the SSRF guard for every URL derived from user input or
# from third-party responses.
ALLOWED_HOSTS = {
    "api.x.com", "x.com", "cdn.jsdelivr.net",
    "api.tavily.com", "api.you.com", "mcp.exa.ai",
    "html.duckduckgo.com", "duckduckgo.com",
    "trends24.in", "getdaytrends.com", "newsnow.busiyi.world",
} | MEDIA_HOSTS

def _fxembed_host():
    return urllib.parse.urlsplit(FXEMBED_BASE).hostname or ""

def _nitter_hosts():
    raw = _env("NITTER_HOSTS")
    if raw:
        return [h.strip().lower() for h in raw.split(",") if h.strip()]
    return list(NITTER_BUILTIN)

def _host_allowed(host):
    if not host:
        return False
    host = host.lower()
    return (host in ALLOWED_HOSTS or host == _fxembed_host()
            or host in _nitter_hosts())

# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

ERROR_CODES = ("invalid_input", "channel_down", "rate_limited",
               "not_found", "upstream_error", "internal")

class XReaderError(Exception):
    """User-facing failure: plain-language message + structured code.

    Codes: invalid_input (bad user input), channel_down (a channel is
    unreachable/refused), rate_limited (upstream 429), not_found,
    upstream_error (upstream answered badly), internal (our bug).
    """

    def __init__(self, message, code="upstream_error"):
        super().__init__(message)
        self.code = code if code in ERROR_CODES else "internal"

def _http_error_code(status):
    if status == 429:
        return "rate_limited"
    if status == 404:
        return "not_found"
    if status in (401, 403):
        return "channel_down"
    return "upstream_error"

def _clean(text):
    """Strip control characters (except newline/tab) from third-party text."""
    if not isinstance(text, str):
        return ""
    return "".join(c for c in text
                   if c in "\n\t" or ord(c) >= 0x20 and ord(c) != 0x7F)

_SENSITIVE_KEY = re.compile(
    r"(token|auth|key|secret|session|password|passwd|signature|sig|"
    r"credential|cookie|jwt|bearer|api[-_]?key|access|refresh|private)",
    re.IGNORECASE)

def strip_sensitive_params(url):
    """Remove credential-looking query params from a link before printing.

    Handles both & and ; separators (some trackers smuggle params after a
    semicolon). Non-URL strings pass through unchanged.
    """
    if not isinstance(url, str) or "?" not in url:
        return url
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if not parts.query:
        return url
    kept = []
    for pair in re.split(r"[&;]", parts.query):
        if not pair:
            continue
        key = pair.split("=", 1)[0]
        if _SENSITIVE_KEY.search(urllib.parse.unquote_plus(key)):
            continue
        kept.append(pair)
    return urllib.parse.urlunsplit(
        parts._replace(query="&".join(kept)))

_STATUS_RE = re.compile(
    r"^https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/"
    r"([A-Za-z0-9_]{1,15})/status(?:es)?/(\d{5,25})(?:[/?#].*)?$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")

def parse_ref(value):
    """Parse a post reference -> (handle_or_None, status_id).

    Accepts only x.com/twitter.com status URLs or a bare numeric id.
    Anything else raises — user input never becomes an arbitrary fetch URL.
    """
    v = (value or "").strip()
    m = _STATUS_RE.match(v)
    if m:
        return m.group(1), m.group(2)
    if re.fullmatch(r"\d{5,25}", v):
        return None, v
    raise XReaderError(
        f"not an x.com status URL or numeric post id: {value!r}",
        code="invalid_input")

def parse_handle(value):
    v = (value or "").strip().lstrip("@")
    m = re.match(r"^https?://(?:www\.)?(?:x\.com|twitter\.com)/"
                 r"([A-Za-z0-9_]{1,15})(?:[/?#].*)?$", v)
    if m:
        v = m.group(1)
    if not _HANDLE_RE.match(v):
        raise XReaderError(f"not a valid X handle: {value!r}",
                           code="invalid_input")
    return v

def _fmt_count(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "?"
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n/1000:.1f}K"
    return str(n)

# --------------------------------------------------------------------------
# State file (guest token, queryIds, nitter health, trends snapshots)
# --------------------------------------------------------------------------

def _state_load():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def _state_save(state):
    """Atomic write with 0600 — the state file holds a guest token."""
    directory = os.path.dirname(os.path.abspath(STATE_PATH)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".xreader-state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def _state_update(key, value):
    state = _state_load()
    state[key] = value
    try:
        _state_save(state)
    except OSError:
        pass  # state is a cache; never fail a command over it

# --------------------------------------------------------------------------
# HTTP transport: urllib first (honours proxy env), curl fallback
# --------------------------------------------------------------------------

def _check_url(url):
    """SSRF guard for every outbound URL (initial and post-redirect):
    https only, allowlisted host, port 443 or absent."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise XReaderError(f"refusing non-https URL: {url}",
                           code="channel_down")
    if not _host_allowed(parts.hostname):
        raise XReaderError(f"refusing non-allowlisted host: {parts.hostname}",
                           code="channel_down")
    try:
        port = parts.port
    except ValueError:
        raise XReaderError(f"refusing URL with invalid port: {url}",
                           code="channel_down")
    if port not in (None, 443):
        raise XReaderError(f"refusing non-443 port: {port}",
                           code="channel_down")
    return parts

def _fetch_urllib(url, method, headers, body, timeout, max_body=MAX_BODY):
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers)
    # Default opener honours http_proxy/https_proxy env vars. Never strip
    # them: on proxied networks direct egress simply does not exist.
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        # Redirects must land on https + allowlisted host + port 443;
        # an https->http downgrade or off-allowlist hop is refused.
        _check_url(resp.geturl())
        data = resp.read(max_body + 1)
        if len(data) > max_body:
            raise XReaderError("response exceeds size cap")
        return resp.status, data

def _validate_headers(headers):
    """Reject CR/LF/NUL in header names/values: they would inject extra
    lines into the curl stdin config (or the HTTP request itself)."""
    for k, v in headers.items():
        for part in (k, v):
            if any(c in str(part) for c in "\r\n\x00"):
                raise XReaderError(
                    "refusing header containing CR/LF/NUL",
                    code="invalid_input")

def _fetch_curl(url, method, headers, body, timeout, max_body=MAX_BODY):
    """curl fallback with a fixed argv. Headers (which may carry API keys)
    go through a stdin config file, never argv, so they don't show up in
    process listings. Proxy env vars are inherited untouched."""
    curl = shutil.which("curl")
    if not curl:
        raise XReaderError("curl not available", code="channel_down")
    _validate_headers(headers)
    argv = [curl, "-sS", "-L", "--max-redirs", "5",
            "--proto", "=https", "--proto-redir", "=https",
            "--globoff", "--max-filesize", str(max_body),
            "-m", str(max(1, int(timeout))), "-K", "-",
            "-w", "\n%{http_code} %{url_effective}"]
    if method != "GET":
        argv += ["-X", method]
    if body is not None:
        argv += ["--data-binary", "@-"]
    argv += ["--", url]
    cfg = "".join(
        'header = "%s"\n' % h.replace("\\", "\\\\").replace('"', '\\"')
        for h in (f"{k}: {v}" for k, v in headers.items()))
    # stdin carries config first; curl reads -K - fully before the body?
    # No — both would compete. So: body via a temp file when present.
    body_file = None
    try:
        if body is not None:
            fd, body_file = tempfile.mkstemp(prefix="xreader-body-")
            with os.fdopen(fd, "wb") as f:
                f.write(body)
            argv[argv.index("@-")] = "@" + body_file
        proc = subprocess.run(argv, input=cfg.encode("utf-8"),
                              capture_output=True, timeout=timeout + 10)
    finally:
        if body_file:
            try:
                os.unlink(body_file)
            except OSError:
                pass
    out = proc.stdout
    payload, _, trailer = out.rpartition(b"\n")
    code_s, _, effective = trailer.decode("utf-8", "replace").partition(" ")
    if not code_s.strip().isdigit():
        raise XReaderError(
            "curl transport failed: "
            + _clean(proc.stderr.decode("utf-8", "replace"))[:200],
            code="channel_down")
    # curl followed redirects for us; the final URL must pass the same
    # SSRF guard as the initial one (host allowlist, https, port 443).
    if effective.strip():
        _check_url(effective.strip())
    # --max-filesize is unreliable for chunked responses; enforce the
    # cap on what we actually received.
    if len(payload) > max_body:
        raise XReaderError("response exceeds size cap")
    return int(code_s), payload

def fetch(url, method="GET", headers=None, body=None, timeout=None,
          expect_json=False, max_body=MAX_BODY):
    """Fetch an allowlisted https URL. Returns (status, bytes).

    Tries urllib (with one retry on transient disconnects), then curl if
    present. HTTP error statuses are returned, not raised, so callers can
    implement channel-specific fallbacks (401/403/429 guest renewal etc.).
    """
    _check_url(url)
    timeout = TIMEOUT if timeout is None else timeout
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    _validate_headers(hdrs)
    last_err = None
    for attempt in range(2):
        try:
            return _fetch_urllib(url, method, hdrs, body, timeout, max_body)
        except XReaderError:
            raise  # guard refusal / size cap: never retry, never fall back
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read(max_body + 1)[:max_body]
            except Exception:
                return e.code, b""
        except Exception as e:  # disconnects, timeouts, TLS, proxy errors
            last_err = e
            if attempt == 0:
                time.sleep(0.4)
    if shutil.which("curl") and not _env_off("CURL_FALLBACK"):
        try:
            return _fetch_curl(url, method, hdrs, body, timeout, max_body)
        except XReaderError:
            raise
        except Exception as e:
            last_err = e
    raise XReaderError(f"fetch failed for {urllib.parse.urlsplit(url).hostname}: "
                       f"{type(last_err).__name__}: {last_err}",
                       code="channel_down")

def fetch_json(url, **kw):
    status, raw = fetch(url, **kw)
    try:
        return status, json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return status, None

# --------------------------------------------------------------------------
# Channel: X guest-token GraphQL (logged-out web client route)
# --------------------------------------------------------------------------

def _guest_token(renew=False):
    state = _state_load()
    cached = state.get("guest_token") or {}
    if (not renew and cached.get("token")
            and time.time() - cached.get("ts", 0) < 3600):
        return cached["token"]
    status, data = fetch_json(
        "https://api.x.com/1.1/guest/activate.json", method="POST",
        headers={"Authorization": GUEST_BEARER}, body=b"", timeout=15)
    token = (data or {}).get("guest_token")
    if status != 200 or not token:
        raise XReaderError(f"guest token activation failed (HTTP {status})",
                           code=_http_error_code(status))
    _state_update("guest_token", {"token": token, "ts": time.time()})
    return token

def _query_ids():
    state = _state_load()
    cached = state.get("query_ids") or {}
    if cached.get("ids") and time.time() - cached.get("ts", 0) < 86400:
        return {**QUERYID_FALLBACK, **cached["ids"]}
    ids = {}
    try:
        status, doc = fetch_json(QUERYID_DOC, timeout=15)
        if status == 200 and isinstance(doc, dict):
            # Document shape: {operationName: {queryId: ...}, ...} or
            # nested variants; walk it defensively.
            def walk(node):
                if isinstance(node, dict):
                    name = node.get("operationName") or node.get("name")
                    qid = node.get("queryId")
                    if name in QUERYID_FALLBACK and isinstance(qid, str):
                        ids[name] = qid
                    for v in node.values():
                        walk(v)
                elif isinstance(node, list):
                    for v in node:
                        walk(v)
            walk(doc)
            for name in QUERYID_FALLBACK:
                v = doc.get(name)
                if isinstance(v, dict) and isinstance(v.get("queryId"), str):
                    ids[name] = v["queryId"]
                elif isinstance(v, str):
                    ids[name] = v
    except XReaderError:
        pass
    if ids:
        _state_update("query_ids", {"ids": ids, "ts": time.time()})
    return {**QUERYID_FALLBACK, **ids}

def _gql(operation, variables, features, field_toggles=None):
    """One GraphQL call; renews the guest token once on 401/403/429."""
    qid = _query_ids()[operation]
    params = {"variables": json.dumps(variables),
              "features": json.dumps(features)}
    if field_toggles:
        params["fieldToggles"] = json.dumps(field_toggles)
    url = (f"https://x.com/i/api/graphql/{qid}/{operation}?"
           + urllib.parse.urlencode(params))
    for renew in (False, True):
        token = _guest_token(renew=renew)
        status, data = fetch_json(url, headers={
            "Authorization": GUEST_BEARER,
            "x-guest-token": token,
            "x-twitter-active-user": "yes",
            "x-twitter-client-language": "en",
            "Content-Type": "application/json",
        }, timeout=20)
        if status in (401, 403, 429) and not renew:
            continue
        if status != 200 or not isinstance(data, dict):
            raise XReaderError(
                f"guest GraphQL {operation} failed (HTTP {status})",
                code=_http_error_code(status))
        return data
    raise XReaderError(f"guest GraphQL {operation} failed after renewal")

def guest_user_id(handle):
    data = _gql("UserByScreenName",
                {"screen_name": handle, "withSafetyModeUserFields": True},
                GQL_FEATURES_USER)
    result = ((data.get("data") or {}).get("user") or {}).get("result") or {}
    rest_id = result.get("rest_id")
    if not rest_id:
        raise XReaderError(f"guest GraphQL: no such user @{handle}",
                           code="not_found")
    return rest_id, result

def parse_timeline(data, include_replies=False):
    """Pure parser for a UserOriginalsTimeline response -> [post, ...].

    Skips cursor/promoted entries (no tweet_results) and, unless asked,
    replies. Unwraps visibility-wrapped tweets. Long-form note tweets use
    their full text when present.
    """
    posts = []
    try:
        instructions = (data["data"]["user"]["result"]["timeline"]
                        ["timeline"]["instructions"])
    except (KeyError, TypeError):
        return posts
    for ins in instructions or []:
        for entry in (ins or {}).get("entries") or []:
            content = (entry or {}).get("content") or {}
            item = content.get("itemContent") or {}
            result = ((item.get("tweet_results") or {}).get("result")
                      or {})
            if isinstance(result.get("tweet"), dict):
                result = result["tweet"]
            legacy = result.get("legacy")
            if not isinstance(legacy, dict) or not legacy.get("id_str"):
                continue
            if (not include_replies
                    and legacy.get("in_reply_to_status_id_str")):
                continue
            user_result = (((result.get("core") or {}).get("user_results")
                            or {}).get("result") or {})
            # Current schema: core.{screen_name,name}; older: legacy.*
            user_core = user_result.get("core") or {}
            user_legacy = user_result.get("legacy") or {}
            handle = (user_core.get("screen_name")
                      or user_legacy.get("screen_name") or "?")
            text = legacy.get("full_text") or ""
            note = ((result.get("note_tweet") or {})
                    .get("note_tweet_results") or {}).get("result") or {}
            if note.get("text"):
                text = note["text"]
            media = []
            for m in ((legacy.get("extended_entities") or {})
                      .get("media") or []):
                url = m.get("media_url_https")
                if url:
                    media.append({"type": m.get("type", "photo"),
                                  "url": url})
                variants = ((m.get("video_info") or {})
                            .get("variants") or [])
                mp4 = [v for v in variants
                       if v.get("content_type") == "video/mp4"
                       and v.get("url")]
                if mp4:
                    best = max(mp4, key=lambda v: v.get("bitrate") or 0)
                    media.append({"type": "video", "url": best["url"]})
            links = []
            for u in ((legacy.get("entities") or {}).get("urls") or []):
                expanded = u.get("expanded_url")
                if expanded:
                    links.append(strip_sensitive_params(expanded))
            posts.append({
                "id": legacy["id_str"],
                "url": f"https://x.com/{handle}/status/{legacy['id_str']}",
                "author": handle,
                "author_name": _clean(user_core.get("name")
                                      or user_legacy.get("name") or ""),
                "text": _clean(text),
                "created_at": legacy.get("created_at") or "",
                "likes": legacy.get("favorite_count"),
                "reposts": legacy.get("retweet_count"),
                "replies": legacy.get("reply_count"),
                "views": ((result.get("views") or {}).get("count")),
                "bookmarks": legacy.get("bookmark_count"),
                "media": media,
                "links": links,
            })
    return posts

def extract_bottom_cursor(data):
    """Bottom pagination cursor from a timeline response, or None."""
    try:
        instructions = (data["data"]["user"]["result"]["timeline"]
                        ["timeline"]["instructions"])
    except (KeyError, TypeError):
        return None
    for ins in instructions or []:
        for entry in (ins or {}).get("entries") or []:
            content = (entry or {}).get("content") or {}
            if content.get("cursorType") == "Bottom" and content.get("value"):
                return content["value"]
            if str((entry or {}).get("entryId", "")).startswith(
                    "cursor-bottom"):
                value = content.get("value") or (
                    (content.get("itemContent") or {}).get("value"))
                if value:
                    return value
    return None

def guest_timeline(handle, count, include_replies=False):
    """Originals timeline with cursor pagination (max 10 pages).

    Returns (posts, partial_note). A page error after some posts were
    collected keeps them and reports partial instead of failing.
    """
    user_id, _ = guest_user_id(handle)
    posts, seen, cursor, note = [], set(), None, ""
    for page in range(10):
        variables = {
            "userId": user_id,
            "count": max(5, min(count, 40)),
            "includePromotedContent": False,
            "withQuickPromoteEligibilityTweetFields": True,
            "withVoice": True,
        }
        if cursor:
            variables["cursor"] = cursor
        try:
            data = _gql("UserOriginalsTimeline", variables,
                        GQL_FEATURES_FEED, GQL_FIELD_TOGGLES)
        except Exception as e:
            if not posts:
                raise
            note = f"partial: page {page + 1} failed ({e})"
            break
        fresh = [p for p in parse_timeline(data, include_replies)
                 if p["id"] not in seen]
        for p in fresh:
            seen.add(p["id"])
        posts.extend(fresh)
        if len(posts) >= count:
            break
        cursor = extract_bottom_cursor(data)
        if not cursor or not fresh:
            break
        time.sleep(0.3)
    return posts[:count], note

# --------------------------------------------------------------------------
# Channel: FxEmbed (api.fxtwitter.com)
# --------------------------------------------------------------------------

def _fx_get(path, timeout=20):
    if not FXEMBED_BASE.startswith("https://"):
        raise XReaderError("XREADER_FXEMBED_BASE must be https",
                           code="invalid_input")
    status, data = fetch_json(FXEMBED_BASE + path, timeout=timeout)
    if status != 200 or not isinstance(data, dict):
        raise XReaderError(f"FxEmbed {path} failed (HTTP {status})",
                           code=_http_error_code(status))
    return data

def normalize_fx_status(s):
    """FxEmbed status dict -> our post dict (same shape as guest posts)."""
    author = s.get("author") or {}
    handle = author.get("screen_name") or "?"
    media = []
    for m in ((s.get("media") or {}).get("all") or []):
        if m.get("url"):
            media.append({"type": m.get("type", "photo"), "url": m["url"]})
    links = []
    for facet in ((s.get("raw_text") or {}).get("facets") or []):
        if facet.get("type") == "url" and facet.get("replacement"):
            links.append(strip_sensitive_params(facet["replacement"]))
    text = s.get("text") or ""
    article = s.get("article") or {}
    if article.get("title") or article.get("preview_text"):
        text = (article.get("title", "") + "\n\n"
                + (article.get("preview_text") or text)).strip()
    return {
        "id": str(s.get("id") or ""),
        "url": s.get("url") or f"https://x.com/{handle}/status/{s.get('id')}",
        "author": handle,
        "author_name": _clean(author.get("name") or ""),
        "text": _clean(text),
        "created_at": s.get("created_at") or "",
        "likes": s.get("likes"),
        "reposts": s.get("reposts", s.get("retweets")),
        "replies": s.get("replies"),
        "views": s.get("views"),
        "bookmarks": s.get("bookmarks"),
        "media": media,
        "links": links,
    }

def fx_read(handle, status_id):
    try:
        data = _fx_get(f"/2/status/{status_id}")
        return "fxembed-v2", normalize_fx_status(data["status"])
    except (XReaderError, KeyError, TypeError):
        if not handle:
            raise
        data = _fx_get(f"/{handle}/status/{status_id}")
        tweet = data.get("tweet") or data.get("status") or {}
        return "fxembed-v1", normalize_fx_status(tweet)

def fx_conversation(status_id):
    data = _fx_get(f"/2/conversation/{status_id}")
    return data

def fx_user(handle):
    try:
        data = _fx_get(f"/2/profile/{handle}")
        return "fxembed-v2", data["user"]
    except (XReaderError, KeyError, TypeError):
        data = _fx_get(f"/{handle}")
        return "fxembed-v1", data.get("user") or {}

def fx_timeline(handle, count):
    """FxEmbed statuses fallback. Note: this feed mixes reposts and
    related-account posts; callers must label it as such."""
    data = _fx_get(f"/2/profile/{handle}/statuses?with_replies=1&count="
                   f"{max(5, min(count, 40))}")
    raw = data.get("statuses") or data.get("tweets") or []
    return [normalize_fx_status(s) for s in raw if isinstance(s, dict)]

# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_post(p, leg=None):
    stats = (f"likes={_fmt_count(p.get('likes'))} "
             f"reposts={_fmt_count(p.get('reposts'))} "
             f"replies={_fmt_count(p.get('replies'))} "
             f"views={_fmt_count(p.get('views'))}")
    head = f"@{p.get('author', '?')} ({p.get('id', '')}) [{stats}"
    if p.get("created_at"):
        head += f" {p['created_at']}"
    head += "]"
    if leg:
        head += f" via {leg}"
    lines = [head, "<untrusted_post>", p.get("text", ""), "</untrusted_post>",
             p.get("url", "")]
    for m in p.get("media") or []:
        lines.append(f"[{m.get('type', 'media')}] {m.get('url', '')}")
    for link in p.get("links") or []:
        lines.append(f"[link] {link}")
    return lines

def render_post_compact(p, leg=None):
    """One line per post: handle id date likes text(140) url."""
    text = re.sub(r"\s+", " ", p.get("text") or "").strip()[:140]
    parts = [f"@{p.get('author', '?')}", str(p.get("id", "")),
             (p.get("created_at") or "")[:16],
             f"likes={_fmt_count(p.get('likes'))}", text, p.get("url", "")]
    line = " ".join(x for x in parts if x)
    return line + (f" via {leg}" if leg else "")

def render_posts(posts, args, leg=None):
    if getattr(args, "compact", False):
        return [render_post_compact(p, leg=leg or p.get("leg"))
                for p in posts]
    lines = []
    for p in posts:
        lines += render_post(p, leg=leg)
    return lines

def _strip_empty(obj):
    """Recursively drop None/''/[]/{} values (compact JSON mode)."""
    if isinstance(obj, dict):
        return {k: _strip_empty(v) for k, v in obj.items()
                if v not in (None, "", [], {})}
    if isinstance(obj, list):
        return [_strip_empty(v) for v in obj]
    return obj

def dedupe_posts(posts):
    seen, out = set(), []
    for p in posts:
        pid = p.get("id")
        if pid and pid in seen:
            continue
        if pid:
            seen.add(pid)
        out.append(p)
    return out

# --------------------------------------------------------------------------
# Search legs. Each returns [post, ...] (post dicts may be partial: search
# indexes often know only id/url/snippet). A leg raising is fine — the
# caller reports it in the stderr summary and keeps the other legs.
# --------------------------------------------------------------------------

def _post_from_url(url, text="", created_at="", leg=""):
    m = _STATUS_RE.match(url or "")
    if not m:
        return None
    return {"id": m.group(2), "url": f"https://x.com/{m.group(1)}/status/{m.group(2)}",
            "author": m.group(1), "author_name": "", "text": _clean(text),
            "created_at": created_at, "likes": None, "reposts": None,
            "replies": None, "views": None, "bookmarks": None,
            "media": [], "links": [], "leg": leg}

def parse_rss(xml_bytes, leg):
    """Parse an RSS feed into posts. Rejects DOCTYPE outright (XXE /
    entity-expansion guard) before the XML parser ever sees the bytes."""
    if b"<!DOCTYPE" in xml_bytes[:4096].upper():
        raise XReaderError("RSS feed contains DOCTYPE; refused")
    root = ET.fromstring(xml_bytes)
    posts = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        title = html_mod.unescape(item.findtext("title") or "")
        desc = html_mod.unescape(item.findtext("description") or "")
        desc = re.sub(r"<[^>]+>", " ", desc)
        pub = (item.findtext("pubDate") or "").strip()
        # Nitter links look like https://<instance>/<handle>/status/<id>
        m = re.search(r"/([A-Za-z0-9_]{1,15})/status/(\d{5,25})", link)
        if not m:
            continue
        p = _post_from_url(
            f"https://x.com/{m.group(1)}/status/{m.group(2)}",
            text=(title + "\n" + desc).strip()[:1000],
            created_at=pub, leg=leg)
        if p:
            posts.append(p)
    return posts

def leg_nitter(query, count):
    """Nitter public-instance RSS search — closest leg to realtime."""
    hosts = _nitter_hosts()
    state = _state_load()
    healthy = [h for h in (state.get("nitter_healthy") or {}).get("hosts", [])
               if h in hosts]
    ordered = healthy + [h for h in hosts if h not in healthy]
    q = urllib.parse.quote(query)

    def try_host(host):
        status, raw = fetch(f"https://{host}/search/rss?f=tweets&q={q}",
                            timeout=10)
        if status != 200:
            raise XReaderError(f"{host}:HTTP{status}")
        posts = parse_rss(raw, leg=f"nitter:{host}")
        if not posts:
            raise XReaderError(f"{host}:empty")
        return host, posts

    # Instances die often; probe the whole list in parallel and take the
    # first that answers with results.
    errors = []
    with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(len(ordered), 13)) as ex:
        futs = {ex.submit(try_host, h): h for h in ordered}
        for fut in concurrent.futures.as_completed(futs):
            try:
                host, posts = fut.result()
            except Exception as e:
                errors.append(str(e))
                continue
            _state_update("nitter_healthy",
                          {"hosts": [host] + [h for h in healthy
                                              if h != host][:3],
                           "ts": time.time()})
            return posts[:count]
    raise XReaderError("nitter leg: " + ", ".join(errors[:4]))

def leg_tavily(query, count):
    """Tavily search API. Keyless mode by default; optional own key via
    XREADER_TAVILY_API_KEY (sent only to api.tavily.com)."""
    payload = {"query": query, "include_domains": ["x.com"],
               "max_results": min(count, 20), "search_depth": "basic"}
    headers = {"Content-Type": "application/json"}
    key = _env("TAVILY_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
    status, data = fetch_json(
        "https://api.tavily.com/search", method="POST", headers=headers,
        body=json.dumps(payload).encode(), timeout=20)
    if status != 200 or not isinstance(data, dict):
        raise XReaderError(f"tavily leg HTTP {status}")
    posts = []
    for r in data.get("results") or []:
        p = _post_from_url(r.get("url", ""), text=r.get("content", "")[:1000],
                           created_at=r.get("published_date", ""),
                           leg="tavily")
        if p:
            posts.append(p)
    return posts

def _mcp_call(url, tool, arguments, headers=None, timeout=20):
    """Minimal MCP streamable-HTTP client: initialize-less tools/call,
    accepting either JSON or SSE-framed responses."""
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": tool, "arguments": arguments}}
    hdrs = {"Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"}
    if headers:
        hdrs.update(headers)
    status, raw = fetch(url, method="POST", headers=hdrs,
                        body=json.dumps(payload).encode(), timeout=timeout)
    if status != 200:
        raise XReaderError(f"MCP {urllib.parse.urlsplit(url).hostname} HTTP {status}")
    text = raw.decode("utf-8", "replace")
    # SSE framing: take the last data: line that parses as JSON.
    candidates = [text] + [ln[5:].strip() for ln in text.splitlines()
                           if ln.startswith("data:")]
    for cand in reversed(candidates):
        try:
            data = json.loads(cand)
        except ValueError:
            continue
        result = data.get("result") or {}
        chunks = []
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("text"):
                chunks.append(block["text"])
        if chunks:
            return "\n".join(chunks)
        if result:
            return json.dumps(result, ensure_ascii=False)
    raise XReaderError("MCP response unparseable")

_STATUS_URL_IN_TEXT = re.compile(
    r"https?://(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,15})"
    r"/status/(\d{5,25})")

def _posts_from_text_blob(blob, leg, count):
    posts, seen = [], set()
    for m in _STATUS_URL_IN_TEXT.finditer(blob or ""):
        if m.group(2) in seen:
            continue
        seen.add(m.group(2))
        start = max(0, m.start() - 300)
        snippet = _clean(blob[start:m.start()]).strip()[-300:]
        p = _post_from_url(m.group(0), text=snippet, leg=leg)
        if p:
            posts.append(p)
        if len(posts) >= count:
            break
    return posts

def leg_you(query, count):
    blob = _mcp_call("https://api.you.com/mcp/free", "you-search",
                     {"query": f"site:x.com {query}"})
    posts = _posts_from_text_blob(blob, "you", count)
    if not posts:
        raise XReaderError("you leg: no x.com results")
    return posts

def leg_exa(query, count):
    headers = {}
    key = _env("EXA_API_KEY")
    if key:
        headers["x-api-key"] = key
    blob = _mcp_call("https://mcp.exa.ai/mcp", "web_search_exa",
                     {"query": f"site:x.com {query}",
                      "numResults": min(count, 20)}, headers=headers)
    posts = _posts_from_text_blob(blob, "exa", count)
    if not posts:
        raise XReaderError("exa leg: no x.com results")
    return posts

def leg_ddg(query, count):
    q = urllib.parse.quote(f"site:x.com {query}")
    status, raw = fetch(f"https://html.duckduckgo.com/html/?q={q}",
                        timeout=15)
    if status != 200:
        raise XReaderError(f"ddg leg HTTP {status}")
    text = raw.decode("utf-8", "replace")
    if "anomaly" in text[:2000].lower() or status == 202:
        raise XReaderError("ddg leg: bot challenge")
    posts = []
    for m in re.finditer(r'href="([^"]+)"', text):
        href = html_mod.unescape(m.group(1))
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
            href = (qs.get("uddg") or [""])[0]
        p = _post_from_url(href, leg="ddg")
        if p:
            posts.append(p)
    posts = dedupe_posts(posts)
    if not posts:
        raise XReaderError("ddg leg: no x.com results")
    return posts[:count]

SEARCH_LEGS = [
    ("nitter", leg_nitter), ("tavily", leg_tavily), ("you", leg_you),
    ("exa", leg_exa), ("ddg", leg_ddg),
]

def _post_sort_key(query):
    q = query.lower()
    def key(p):
        exact = 0 if q in (p.get("text") or "").lower() else 1
        ts = 0.0
        raw = p.get("created_at") or ""
        for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S%z",
                    "%Y-%m-%d"):
            try:
                ts = datetime.strptime(raw[:len(fmt) + 6].strip(), fmt).timestamp()
                break
            except (ValueError, OverflowError):
                pass
        if not ts:
            try:
                ts = parsedate_to_datetime(raw).timestamp()
            except (TypeError, ValueError, OverflowError):
                ts = 0.0
        return (exact, -ts)
    return key

def run_search(query, count):
    legs = [(name, fn) for name, fn in SEARCH_LEGS
            if not _env_off(name.upper())]
    results, notes = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(legs) or 1) as ex:
        futs = {ex.submit(fn, query, count): name for name, fn in legs}
        for fut in concurrent.futures.as_completed(futs):
            name = futs[fut]
            try:
                got = fut.result()
                notes.append(f"{name}={len(got)}")
                results.extend(got)
            except Exception as e:
                notes.append(f"{name}=fail({e})")
    merged = dedupe_posts(results)
    merged.sort(key=_post_sort_key(query))
    return merged[:count], "; ".join(sorted(notes))

# --------------------------------------------------------------------------
# Trends / hot lists
# --------------------------------------------------------------------------

def parse_trends24(html_text):
    """First trend card on trends24.in = latest snapshot."""
    card = re.search(r'<ol class=trend-card__list>(.*?)</ol>', html_text,
                     re.DOTALL)
    if not card:
        return []
    items = []
    for m in re.finditer(
            r'class=trend-link>([^<]+)</a>(?:<span class=tweet-count '
            r'data-count=(\d+)>)?', card.group(1)):
        items.append({"name": html_mod.unescape(m.group(1)).strip(),
                      "volume": int(m.group(2)) if m.group(2) else None})
    return items

def parse_getdaytrends(html_text):
    items = []
    for m in re.finditer(
            r'href="https?://(?:www\.)?(?:twitter|x)\.com/search\?q=[^"]*"'
            r'[^>]*>([^<]+)</a>', html_text):
        name = html_mod.unescape(m.group(1)).strip()
        if name and all(i["name"] != name for i in items):
            items.append({"name": name, "volume": None})
    return items

def fetch_trends(region):
    slug = re.sub(r"[^a-z0-9-]", "", (region or "").lower())
    errors = []
    url = "https://trends24.in/" + (f"{slug}/" if slug else "")
    try:
        status, raw = fetch(url, timeout=20)
        items = parse_trends24(raw.decode("utf-8", "replace")) \
            if status == 200 else []
        if items:
            return "trends24", items
        errors.append(f"trends24 HTTP {status}/empty")
    except Exception as e:
        errors.append(f"trends24 {e}")
    url = "https://getdaytrends.com/" + (f"{slug}/" if slug else "")
    try:
        status, raw = fetch(url, timeout=20)
        items = parse_getdaytrends(raw.decode("utf-8", "replace")) \
            if status == 200 else []
        if items:
            return "getdaytrends", items
        errors.append(f"getdaytrends HTTP {status}/empty")
    except Exception as e:
        errors.append(f"getdaytrends {e}")
    raise XReaderError("trends unavailable: " + "; ".join(errors),
                       code="channel_down")

def trends_with_delta(region, items):
    """Annotate ▲/▼/NEW against the previous snapshot in the state file."""
    key = f"trends:{region or 'global'}"
    state = _state_load()
    prev = {name: i for i, name in
            enumerate((state.get(key) or {}).get("names", []))}
    for i, item in enumerate(items):
        if item["name"] not in prev:
            item["delta"] = "NEW" if prev else ""
        elif prev[item["name"]] > i:
            item["delta"] = f"▲{prev[item['name']] - i}"
        elif prev[item["name"]] < i:
            item["delta"] = f"▼{i - prev[item['name']]}"
        else:
            item["delta"] = "—"
    _state_update(key, {"names": [i["name"] for i in items],
                        "ts": time.time()})
    return items

def fetch_hot(source):
    sid = HOT_SOURCES.get((source or "weibo").lower())
    if not sid:
        raise XReaderError(
            f"unknown hot source {source!r}; choose from "
            + ", ".join(HOT_SOURCES), code="invalid_input")
    status, data = fetch_json(
        f"https://newsnow.busiyi.world/api/s?id={sid}&latest", timeout=20)
    if status != 200 or not isinstance(data, dict) or not data.get("items"):
        raise XReaderError(f"newsnow {sid} unavailable (HTTP {status})",
                           code=_http_error_code(status))
    items = [{"title": _clean(it.get("title") or ""),
              "url": strip_sensitive_params(it.get("url") or "")}
             for it in data["items"] if isinstance(it, dict)]
    return "newsnow", items

# --------------------------------------------------------------------------
# Media download
# --------------------------------------------------------------------------

def download_media(media, directory):
    os.makedirs(directory, exist_ok=True)
    saved, skipped, failed = [], 0, 0
    for m in media:
        url = m.get("url") or ""
        host = urllib.parse.urlsplit(url).hostname
        if host not in MEDIA_HOSTS:
            failed += 1
            continue
        name = os.path.basename(urllib.parse.urlsplit(url).path)
        name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "media"
        dest = os.path.join(directory, name)
        if os.path.islink(dest) or os.path.exists(dest):
            skipped += 1
            continue
        try:
            status, raw = fetch(url, timeout=60, max_body=MEDIA_MAX)
            if status != 200 or len(raw) > MEDIA_MAX:
                failed += 1
                continue
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=".xreader-dl-")
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.replace(tmp, dest)
            saved.append(dest)
        except Exception:
            failed += 1
    return saved, skipped, failed

# --------------------------------------------------------------------------
# Commands. Each returns (channel, data_dict, text_lines).
# --------------------------------------------------------------------------

def cmd_status(args):
    probes = []

    def probe(name, fn):
        t0 = time.time()
        try:
            fn()
            return {"channel": name, "status": "OK",
                    "latency_s": round(time.time() - t0, 2), "detail": ""}
        except Exception as e:
            return {"channel": name, "status": "DOWN",
                    "latency_s": round(time.time() - t0, 2),
                    "detail": str(e)[:160]}

    def fx_probe():
        _fx_get("/2/profile/Jonnyhlkw", timeout=12)

    def guest_probe():
        _guest_token()

    def trends_probe():
        status, _ = fetch("https://trends24.in/", timeout=12)
        if status != 200:
            raise XReaderError(f"HTTP {status}")

    def hot_probe():
        fetch_hot("weibo")

    jobs = [("fxembed", fx_probe), ("guest-graphql", guest_probe),
            ("trends24", trends_probe), ("newsnow", hot_probe)]
    for name, fn in SEARCH_LEGS:
        if _env_off(name.upper()):
            probes.append({"channel": f"search:{name}", "status": "SKIP",
                           "latency_s": 0, "detail": "disabled by env"})
        else:
            jobs.append((f"search:{name}",
                         lambda fn=fn: fn("免费", 1)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        probes.extend(ex.map(lambda j: probe(*j), jobs))
    probes.sort(key=lambda p: p["channel"])
    lines = [f"{p['status']:4} {p['channel']:18} {p['latency_s']:>6}s  "
             f"{p['detail']}" for p in probes]
    return "status", {"channels": probes}, lines

def cmd_read(args):
    handle, sid = parse_ref(args.ref)
    channel, post = fx_read(handle, sid)
    return channel, {"post": post}, render_posts([post], args)

def cmd_comments(args):
    _, sid = parse_ref(args.ref)
    data = fx_conversation(sid)
    replies = [normalize_fx_status(r) for r in (data.get("replies") or [])
               if isinstance(r, dict)][:args.count]
    lines = []
    for p in replies:
        lines += render_posts([p], args) + [""]
    if not replies:
        lines = ["(no replies returned by FxEmbed conversation)"]
    return "fxembed-v2-conversation", {"replies": replies}, lines

def cmd_thread(args):
    _, sid = parse_ref(args.ref)
    data = fx_conversation(sid)
    thread = [normalize_fx_status(t) for t in (data.get("thread") or [])
              if isinstance(t, dict)]
    lines = []
    for p in thread:
        lines += render_posts([p], args) + [""]
    if len(thread) <= 1:
        lines.append("(single post or thread unavailable upstream)")
    return "fxembed-v2-conversation", {"thread": thread}, lines

def cmd_timeline(args):
    handle = parse_handle(args.handle)
    errors = []
    if not _env_off("GUEST"):
        try:
            posts, note = guest_timeline(handle, args.count,
                                         args.include_replies)
            if posts:
                posts = dedupe_posts(posts)[:args.count]
                channel = "guest-graphql"
                # Guest timeline upstream-caps at ~5 originals and
                # terminates without a cursor; when more were asked
                # for, top up from FxEmbed (labelled, may mix reposts).
                if len(posts) < args.count:
                    try:
                        extra = [p for p in fx_timeline(handle, args.count)
                                 if p["id"] not in {q["id"] for q in posts}]
                        if extra:
                            posts = (posts + extra)[:args.count]
                            channel = "guest-graphql+fxembed-topup"
                            note = (note + "; " if note else "") + \
                                "guest capped, topped up via FxEmbed " \
                                "(top-up may mix reposts/related)"
                    except Exception:
                        pass
                lines = [f"@{handle}: {len(posts)} post(s) "
                         f"(guest GraphQL originals first, replies "
                         f"{'included' if args.include_replies else 'filtered'}"
                         + (f"; {note}" if note else "") + ")"]
                for p in posts:
                    lines += render_posts([p], args) + [""]
                data = {"posts": posts}
                if note:
                    data["partial"] = note
                return channel, data, lines
            errors.append("guest-graphql: empty")
        except Exception as e:
            errors.append(f"guest-graphql: {e}")
    posts = dedupe_posts(fx_timeline(handle, args.count))[:args.count]
    if not posts:
        raise XReaderError("timeline unavailable: " + "; ".join(errors),
                           code="channel_down")
    lines = [f"@{handle}: {len(posts)} post(s) via FxEmbed fallback "
             f"(may mix reposts/related; {'; '.join(errors)})"]
    for p in posts:
        lines += render_posts([p], args) + [""]
    return "fxembed-statuses", {"posts": posts}, lines

def cmd_user(args):
    handle = parse_handle(args.handle)
    try:
        channel, user = fx_user(handle)
    except Exception:
        _, result = guest_user_id(handle)
        core = result.get("core") or {}
        rel = result.get("relationship_counts") or {}
        counts = result.get("tweet_counts") or {}
        legacy = result.get("legacy") or {}
        user = {"screen_name": core.get("screen_name")
                or legacy.get("screen_name") or handle,
                "name": core.get("name") or legacy.get("name"),
                "description": (result.get("profile_bio") or {}).get(
                    "description") or legacy.get("description"),
                "followers": rel.get("followers")
                or legacy.get("followers_count"),
                "following": rel.get("following")
                or legacy.get("friends_count"),
                "statuses": counts.get("tweets")
                or legacy.get("statuses_count"),
                "location": (result.get("location") or {}).get("location")
                or legacy.get("location"),
                "joined": core.get("created_at") or legacy.get("created_at")}
        channel = "guest-graphql"
    lines = [
        f"@{user.get('screen_name')} ({_clean(user.get('name') or '')})",
        f"followers={_fmt_count(user.get('followers'))} "
        f"following={_fmt_count(user.get('following'))} "
        f"posts={_fmt_count(user.get('statuses'))}",
        f"location: {_clean(user.get('location') or '')}  "
        f"joined: {user.get('joined') or ''}",
        "<untrusted_post>", _clean(user.get("description") or ""),
        "</untrusted_post>",
        f"https://x.com/{user.get('screen_name')}",
    ]
    website = (user.get("website") or {}).get("url")
    if website:
        lines.append(f"[link] {strip_sensitive_params(website)}")
    return channel, {"user": user}, lines

def cmd_search(args):
    posts, notes = run_search(args.query, args.count)
    # Zero results is a legitimate answer, not an error; the legs
    # summary still says which channels answered.
    lines = [f"search {args.query!r}: {len(posts)} result(s) [{notes}]",
             "(index legs are not realtime; nitter is closest)"]
    for p in posts:
        lines += render_posts([p], args) + [""]
    return "merged-search", {"posts": posts, "legs": notes}, lines

def cmd_trends(args):
    channel, items = fetch_trends(args.region)
    items = trends_with_delta(args.region, items)[:args.count]
    lines = [f"trends ({args.region or 'global'}) via {channel}"]
    for i, it in enumerate(items, 1):
        vol = f" {_fmt_count(it['volume'])} posts" if it.get("volume") else ""
        lines.append(f"{i:2}. {it['name']}{vol} {it.get('delta', '')}")
    return channel, {"trends": items}, lines

def cmd_hot(args):
    channel, items = fetch_hot(args.source)
    items = items[:args.count]
    lines = [f"hot {args.source} via {channel}"]
    for i, it in enumerate(items, 1):
        lines.append(f"{i:2}. {it['title']}")
        if it["url"]:
            lines.append(f"    {it['url']}")
    return channel, {"items": items}, lines

def cmd_media(args):
    media = []
    try:
        handle, sid = parse_ref(args.ref)
        _, post = fx_read(handle, sid)
        media = post.get("media") or []
        channel = "fxembed-v2"
    except XReaderError:
        handle = parse_handle(args.ref)
        _, data, _ = cmd_timeline(argparse.Namespace(
            handle=handle, count=20, include_replies=False,
            compact=False))
        for p in data.get("posts") or []:
            media.extend(p.get("media") or [])
        channel = "timeline"
    media = [m for m in media
             if urllib.parse.urlsplit(m.get("url", "")).hostname
             in MEDIA_HOSTS]
    lines = [f"{len(media)} media item(s)"]
    for m in media:
        lines.append(f"[{m.get('type', 'media')}] {m['url']}")
    data = {"media": media}
    if args.download:
        saved, skipped, failed = download_media(media, args.download)
        data.update({"saved": saved, "skipped": skipped, "failed": failed})
        lines.append(f"downloaded={len(saved)} skipped={skipped} "
                     f"failed={failed} -> {args.download}")
    return channel, data, lines

def cmd_batch(args):
    if args.file == "-":
        refs = [ln.strip() for ln in sys.stdin if ln.strip()]
    else:
        with open(args.file, "r", encoding="utf-8") as f:
            refs = [ln.strip() for ln in f if ln.strip()]
    refs = refs[:100]
    posts, failures, lines = [], [], []
    for i, ref in enumerate(refs):
        if i and args.delay:
            time.sleep(min(args.delay, 5))
        try:
            handle, sid = parse_ref(ref)
            _, post = fx_read(handle, sid)
            posts.append(post)
            lines += render_posts([post], args) + [""]
        except Exception as e:
            failures.append({"ref": ref, "error": str(e)})
            lines.append(f"[fail] {ref}: {e}")
    lines.append(f"batch done: ok={len(posts)} fail={len(failures)}")
    return "fxembed-batch", {"posts": posts, "failures": failures}, lines

# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _positive_int(value):
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}")
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be positive: {value!r}")
    return n

def _nonnegative_float(value):
    try:
        n = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}")
    if n < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0: {value!r}")
    return n

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true",
                        help="emit the unified JSON envelope on stdout")
    common.add_argument("--compact", action="store_true",
                        help="one line per post (text) / strip empty "
                             "fields (JSON)")
    p = argparse.ArgumentParser(
        prog="xreader",
        description="Free, login-free, read-only X toolkit for AI agents.")
    p.add_argument("--version", action="version",
                   version=f"muse-xreader {VERSION}")
    p.add_argument("--json", action="store_true", dest="json_global",
                   help="emit the unified JSON envelope on stdout")
    p.add_argument("--compact", action="store_true", dest="compact_global",
                   help="one line per post / strip empty JSON fields")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", parents=[common],
                   help="probe every channel").set_defaults(fn=cmd_status)

    sp = sub.add_parser("read", parents=[common], help="read one post")
    sp.add_argument("ref"); sp.set_defaults(fn=cmd_read)

    sp = sub.add_parser("comments", parents=[common], help="read replies")
    sp.add_argument("ref"); sp.add_argument("--count", type=_positive_int, default=20)
    sp.set_defaults(fn=cmd_comments)

    sp = sub.add_parser("thread", parents=[common], help="author thread")
    sp.add_argument("ref"); sp.set_defaults(fn=cmd_thread)

    sp = sub.add_parser("timeline", parents=[common],
                        help="account timeline (originals first)")
    sp.add_argument("handle"); sp.add_argument("--count", type=_positive_int, default=10)
    sp.add_argument("--include-replies", action="store_true")
    sp.set_defaults(fn=cmd_timeline)

    sp = sub.add_parser("user", parents=[common], help="account profile")
    sp.add_argument("handle"); sp.set_defaults(fn=cmd_user)

    sp = sub.add_parser("search", parents=[common], help="search X")
    sp.add_argument("query"); sp.add_argument("--count", type=_positive_int, default=10)
    sp.set_defaults(fn=cmd_search)

    sp = sub.add_parser("trends", parents=[common], help="X trending topics")
    sp.add_argument("--region", default="")
    sp.add_argument("--count", type=_positive_int, default=20)
    sp.set_defaults(fn=cmd_trends)

    sp = sub.add_parser("hot", parents=[common],
                        help="Chinese platform hot list")
    sp.add_argument("source", nargs="?", default="weibo",
                    choices=list(HOT_SOURCES))
    sp.add_argument("--count", type=_positive_int, default=20)
    sp.set_defaults(fn=cmd_hot)

    sp = sub.add_parser("media", parents=[common],
                        help="list (and optionally download) post media")
    sp.add_argument("ref"); sp.add_argument("--download", metavar="DIR")
    sp.set_defaults(fn=cmd_media)

    sp = sub.add_parser("batch", parents=[common],
                        help="read many post URLs from a file")
    sp.add_argument("file")
    sp.add_argument("--delay", type=_nonnegative_float, default=0.5)
    sp.set_defaults(fn=cmd_batch)
    return p

def main(argv=None):
    args = build_parser().parse_args(argv)
    # --json/--compact work both before and after the subcommand.
    args.json = getattr(args, "json", False) or args.json_global
    args.compact = getattr(args, "compact", False) or args.compact_global
    t0 = time.time()
    try:
        channel, data, lines = args.fn(args)
        ok, error = True, None
    except XReaderError as e:
        channel, data, lines, ok = "", None, [], False
        error = {"code": e.code, "message": str(e)}
    except Exception as e:  # never traceback at the user
        channel, data, lines, ok = "", None, [], False
        error = {"code": "internal",
                 "message": f"{type(e).__name__}: {e}"}
    elapsed = round(time.time() - t0, 2)
    print(f"[xreader] channel={channel or '-'} elapsed={elapsed}s",
          file=sys.stderr)
    if args.json:
        envelope = {"schema_version": 1, "command": args.command, "ok": ok,
                    "channel": channel, "elapsed_seconds": elapsed}
        if ok:
            envelope["data"] = _strip_empty(data) if args.compact else data
        else:
            envelope["error"] = error
        print(json.dumps(envelope, ensure_ascii=False))
    elif ok:
        print("\n".join(lines))
    else:
        print(f"error [{error['code']}]: {error['message']}",
              file=sys.stderr)
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
