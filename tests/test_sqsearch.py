#!/usr/bin/env python3
"""Offline behavioral & guard tests for production scripts/sqsearch.py."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

KIT_ROOT = Path(__file__).resolve().parent.parent
for p in (
    str(KIT_ROOT),
    str(KIT_ROOT / "scripts"),
    str(KIT_ROOT / "skills" / "union-search-skill" / "scripts" / "union_search"),
):
    if p not in sys.path:
        sys.path.insert(0, p)

import sqsearch  # noqa: E402
import union_search  # noqa: E402
import verify as kit_verify  # noqa: E402


def _resp(status=200, payload=None, text=None):
    m = mock.Mock()
    m.status_code = status
    m.reason = "OK" if status == 200 else "ERR"
    if text is not None:
        m.text = text
        m.json.side_effect = ValueError("not json")
    else:
        m.text = json.dumps(payload, ensure_ascii=False)
        m.json.return_value = payload
    return m


class TestSqsearchCoreBehavior(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.circuit_path = Path(self._tmp.name) / "circuit.json"
        self._orig_env = os.environ.copy()
        os.environ["SQSEARCH_CIRCUIT_FILE"] = str(self.circuit_path)
        os.environ.pop("SQSEARCH_NO_CIRCUIT", None)
        sqsearch._ENV_INITIALIZED = True
        sqsearch._PROXY_CACHED = True
        sqsearch._PROXY_MODE_CACHE = (None, True)
        sqsearch._GH_TOKEN_CACHE = None
        sqsearch._GH_TOKEN_TRIED = False

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._orig_env)
        self._tmp.cleanup()

    def test_jina_exact_402_strips_key_while_500_containing_402_does_not_trip(self):
        os.environ["JINA_API_KEY"] = "jina_expired_secret_token_123456"
        long_md = "# Title\n\n" + ("Clean extracted content. " * 20)

        # HTTP 500 whose body mentions "14027" must NOT trip jina_key circuit
        with mock.patch("requests.get", return_value=_resp(500, text="internal error 14027")):
            with self.assertRaises(sqsearch._HTTPStatusError):
                sqsearch._jina_read_smart("https://example.com/err500")
            self.assertFalse(sqsearch.circuit_is_open("read:jina_key")[0])

        # Exact HTTP 402 strips key -> anon 200 & trips jina_key circuit
        calls = []

        def fake_get(url, **kwargs):
            calls.append(kwargs.get("headers", {}).get("Authorization"))
            if kwargs.get("headers", {}).get("Authorization"):
                return _resp(402, text="Payment Required")
            return _resp(200, text=long_md)

        with mock.patch("requests.get", side_effect=fake_get):
            text1, via1 = sqsearch._jina_read_smart("https://example.com/a")
            self.assertEqual(via1, "jina:anon")
            self.assertIn("Clean extracted content", text1)
            self.assertEqual(len(calls), 2)

            text2, via2 = sqsearch._jina_read_smart("https://example.com/b")
            self.assertEqual(via2, "jina:anon")
            self.assertEqual(len(calls), 3)
            self.assertIsNone(calls[-1])

    def test_gh_cli_token_scrubs_github_token_from_subprocess_env(self):
        os.environ["GITHUB_TOKEN"] = "ghp_dead_env_token_1234567890"
        os.environ["GH_TOKEN"] = "ghp_dead_gh_token_1234567890"
        captured_env = {}

        def fake_run(cmd, **kwargs):
            captured_env.update(kwargs.get("env") or {})
            return mock.Mock(returncode=0, stdout="gho_live_keyring_token_99999\n", stderr="")

        with mock.patch("subprocess.run", side_effect=fake_run):
            tok = sqsearch._get_gh_cli_token()
            self.assertEqual(tok, "gho_live_keyring_token_99999")
            self.assertNotIn("GITHUB_TOKEN", captured_env)
            self.assertNotIn("GH_TOKEN", captured_env)

    def test_reddit_403_strict_host_and_ddg_yahoo_fallback(self):
        with mock.patch.object(sqsearch, "_reddit_yars_raw", side_effect=RuntimeError("Failed to fetch: 403")), \
             mock.patch.object(
                 sqsearch,
                 "_ddg_search_raw",
                 return_value=([
                     {"title": "Real", "url": "https://www.reddit.com/r/rust/comments/abc/axum/", "content": "ok"},
                     {"title": "Spoof", "url": "https://reddit.com.example.org/r/rust/fake", "content": "bad"},
                 ], "ddgs:yahoo"),
             ) as md:
            res = sqsearch.cmd_reddit("rust axum", limit=3)
            self.assertTrue(res["success"])
            self.assertEqual(res["source"], "reddit:ddgs:yahoo_site")
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["results"][0]["url"], "https://www.reddit.com/r/rust/comments/abc/axum/")
            self.assertEqual(md.call_args.kwargs["backend"], "yahoo")

    def test_segmented_read_modes_and_unmatched_section_fails(self):
        doc = "# Intro\nHello\n## Install\nRun pip\n##### DeepNote\nDeep\n## Usage\nDone\n"
        out_h, _, meta_h, err_h = sqsearch._apply_read_mode(doc, "headings", "", 0, 6000)
        self.assertIsNone(err_h)
        self.assertEqual(meta_h["heading_count"], 4)
        self.assertIn("##### DeepNote", out_h)

        out_s, _, _, err_s = sqsearch._apply_read_mode(doc, "section", "Install", 0, 6000)
        self.assertIsNone(err_s)
        self.assertIn("DeepNote", out_s)
        self.assertNotIn("## Usage", out_s)

        _, _, _, err_miss = sqsearch._apply_read_mode(doc, "section", "NonExistent", 0, 6000)
        self.assertIsNotNone(err_miss)

    def test_credentials_sanitized_in_urls_truncation_and_tavily_no_redirect(self):
        os.environ["TAVILY_API_KEY"] = "tvly-secret-key-1234567890"
        # Redirect refused on Tavily POST
        with mock.patch("requests.post", return_value=_resp(307, text="redirect")) as mp:
            with self.assertRaises(sqsearch._HTTPStatusError):
                sqsearch._tavily_search_raw("q", 2, "basic")
            self.assertFalse(mp.call_args.kwargs["allow_redirects"])

        # URL with embedded user:pass redacted in doctor & circuit
        os.environ["SEARXNG_URL"] = "https://alice:superpass123@searx.example.com/search"
        os.environ["SEARCH_PROXY"] = "http://bob:proxypass456@127.0.0.1:7897"
        with mock.patch.object(sqsearch, "_get_gh_cli_token", return_value=None), \
             mock.patch.object(sqsearch, "_port_open", return_value=False):
            doc = sqsearch.cmd_doctor(live=False)
            raw = json.dumps(doc)
            self.assertNotIn("superpass123", raw)
            self.assertNotIn("proxypass456", raw)

        # Snippet redacts BEFORE truncation across boundary
        secret = "tvly-secret-key-1234567890"
        s = sqsearch.trim_snippet(("x" * 15) + secret + "tail", max_chars=25)
        self.assertNotIn("tvly-sec", s)

    def test_concurrent_circuit_trip_preserves_both_entries(self):
        threads = [
            threading.Thread(target=sqsearch.circuit_trip, args=(f"src:{i}", "QUOTA", f"err {i}"))
            for i in range(6)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        loaded = sqsearch._load_circuit()
        self.assertEqual(len(loaded), 6)

    def test_limit_zero_makes_zero_network_and_socket_calls(self):
        sqsearch._PROXY_CACHED = False
        with mock.patch("requests.get") as mg, mock.patch("requests.post") as mp, \
             mock.patch("socket.create_connection") as ms:
            self.assertTrue(sqsearch.cmd_web("q", max_results=0)["success"])
            self.assertTrue(sqsearch.cmd_github("repo", "q", limit=0)["success"])
            self.assertTrue(sqsearch.cmd_reddit("q", limit=0)["success"])
            self.assertTrue(sqsearch.cmd_social("zhihu", "q", limit=0)["success"])
            self.assertTrue(sqsearch.cmd_wechat("keyword", "q", limit=0)["success"])
            self.assertTrue(sqsearch.cmd_union("q", group="dev", limit=0)["success"])
            self.assertEqual(mg.call_count, 0)
            self.assertEqual(mp.call_count, 0)
            self.assertEqual(ms.call_count, 0)

    def test_union_partial_failure_marks_partial_and_unsuccessful(self):
        with mock.patch.object(
            sqsearch, "cmd_github",
            return_value={"success": False, "partial": True, "status": "QUOTA", "results": [{"url": "https://github.com/a/b", "title": "a/b"}], "error": "quota"},
        ), mock.patch.object(
            sqsearch, "cmd_reddit",
            return_value={"success": True, "status": "EMPTY", "results": [], "error": None},
        ):
            res = sqsearch.cmd_union("q", group="dev", limit=3)
            self.assertFalse(res["success"])
            self.assertTrue(res["partial"])
            self.assertEqual(res["status"], "PARTIAL")
            self.assertEqual(res["count"], 1)

    def test_retired_sources_removed_from_union_and_verify(self):
        retired = {"bocha", "volcengine", "baidu", "xiaoyuzhoufm", "metaso"}
        self.assertTrue(retired.isdisjoint(set(union_search.PLATFORM_MODULES.keys())))
        verify_names = {t[0] for t in kit_verify.TESTS}
        self.assertTrue(retired.isdisjoint(verify_names))
        self.assertNotIn("TWITTERAPI_KEY", kit_verify._env_summary())
        self.assertIn("SOCIALDATA_API_KEY", kit_verify._env_summary())
        with mock.patch.object(sqsearch, "_get_gh_cli_token", return_value=None), \
             mock.patch.object(sqsearch, "_port_open", return_value=False):
            doc = sqsearch.cmd_doctor(live=False)
            self.assertNotIn("TWITTERAPI_KEY", doc["credentials"])
            self.assertIn("SOCIALDATA_API_KEY", doc["credentials"])

    def test_twitter_socialdata_primary_and_tikhub_fallback_on_500_or_402(self):
        os.environ["SOCIALDATA_API_KEY"] = "15715|fake_socialdata_secret_key_999"
        os.environ["TIKHUB_TOKEN"] = "tikhub_fake_secret_token_999"

        sd_ok_payload = {
            "next_cursor": None,
            "tweets": [
                {
                    "id_str": "2132557293476823050",
                    "tweet_created_at": "2026-12-14T19:24:14.000000Z",
                    "text": None,
                    "full_text": "Introducing Skydive in ChatGPT.",
                    "user": {"screen_name": "OpenAI", "name": "OpenAI"},
                    "favorite_count": 1200,
                }
            ],
        }
        with mock.patch("requests.get", return_value=_resp(200, payload=sd_ok_payload)) as mg:
            res = sqsearch.cmd_social("twitter", "OpenAI", limit=3, no_cache=True)
            self.assertTrue(res["success"])
            self.assertEqual(res["source"], "twitter:socialdata")
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["results"][0]["url"], "https://x.com/OpenAI/status/2132557293476823050")
            self.assertIn("Skydive", res["results"][0]["snippet"])
            self.assertFalse(mg.call_args.kwargs["allow_redirects"])
            self.assertEqual(
                mg.call_args.kwargs["headers"]["Authorization"],
                "Bearer 15715|fake_socialdata_secret_key_999",
            )

        # SocialData 500 -> trips circuit & falls back transparently to TikHub
        tikhub_ok = {
            "_http_status": 200,
            "code": 200,
            "data": {
                "timeline": [
                    {
                        "screen_name": "OpenAI",
                        "tweet_id": "2131482018211140040",
                        "text": "Fallback tweet from TikHub",
                        "created_at": "Fri Dec 11 20:11:28 +0000 2026",
                    }
                ]
            },
        }
        err_body = '{"status":"error","message":"upstream 500 echo 15715|fake_socialdata_secret_key_999"}'
        with mock.patch("requests.get", return_value=_resp(500, text=err_body)) as mg_err, \
             mock.patch("tikhub_twitter_search.fetch_search_timeline", return_value=tikhub_ok) as m_th:
            res_fb = sqsearch.cmd_social("twitter", "OpenAI", limit=3)
            self.assertTrue(res_fb["success"])
            self.assertEqual(res_fb["source"], "twitter:tikhub")
            self.assertEqual(res_fb["count"], 1)
            self.assertEqual(mg_err.call_count, 1)
            self.assertEqual(m_th.call_count, 1)

            # Circuit must be tripped & secret redacted in circuit.json
            tripped, reason = sqsearch.circuit_is_open("social:twitter:socialdata")
            self.assertTrue(tripped)
            self.assertNotIn("fake_socialdata_secret_key_999", reason)

            # Second call while circuit is open skips SocialData completely
            res_fb2 = sqsearch.cmd_social("twitter", "OpenAI", limit=3)
            self.assertTrue(res_fb2["success"])
            self.assertEqual(res_fb2["source"], "twitter:tikhub")
            self.assertEqual(mg_err.call_count, 1)
            self.assertEqual(m_th.call_count, 2)


if __name__ == "__main__":
    unittest.main()
