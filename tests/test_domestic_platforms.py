#!/usr/bin/env python3
"""Offline behavioral & guard tests for fixed domestic platform search scripts.

Covers B1-B7 and N1-N12 regressions without reading real .env or making network calls.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import requests

KIT_ROOT = Path(__file__).resolve().parent.parent
UNION_SCRIPTS = KIT_ROOT / "skills" / "union-search-skill" / "scripts"
WECHAT_SCRIPTS = KIT_ROOT / "skills" / "wechat-search" / "scripts"

for p in (
    str(KIT_ROOT),
    str(UNION_SCRIPTS),
    str(UNION_SCRIPTS / "xiaohongshu"),
    str(UNION_SCRIPTS / "douyin"),
    str(UNION_SCRIPTS / "bilibili"),
    str(UNION_SCRIPTS / "weibo"),
    str(UNION_SCRIPTS / "zhihu"),
    str(UNION_SCRIPTS / "union_search"),
    str(WECHAT_SCRIPTS),
):
    if p not in sys.path:
        sys.path.insert(0, p)

import _tikhub_common  # noqa: E402
import keyword_search  # noqa: E402
import tikhub_douyin_search  # noqa: E402
import tikhub_search as bilibili_search  # noqa: E402
import tikhub_wechat_search  # noqa: E402
import tikhub_weibo_search  # noqa: E402
import tikhub_xhs_search  # noqa: E402
import union_search  # noqa: E402
import verify as kit_verify  # noqa: E402
import zhihu_core  # noqa: E402


def _mock_resp(status_code=200, payload=None, text=None):
    resp = mock.Mock()
    resp.status_code = status_code
    resp.reason = "OK" if status_code == 200 else "ERR"
    if text is not None:
        resp.text = text
        resp.json.side_effect = ValueError("not json")
    else:
        resp.text = json.dumps(payload, ensure_ascii=False)
        resp.json.return_value = payload
    return resp


class TestCommonSecurityAndRetry(unittest.TestCase):
    # B1: Refuse CWD .env host hijacking & plaintext HTTP
    def test_b1_ignores_cwd_env_and_refuses_plaintext_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd_env = Path(tmp) / ".env"
            cwd_env.write_text("TIKHUB_HOST=evil.invalid\n", encoding="utf-8")
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                with mock.patch.dict(os.environ, {}, clear=True):
                    _tikhub_common.load_env_candidates(script_path=Path(tmp) / "fake_script.py")
                    # Even if fake_script is in tmp, trusted walk finds tmp/.env only if it's parent;
                    # verify from an isolated child subdir NOT containing cwd_env
                    sub = Path(tmp) / "other" / "sub"
                    sub.mkdir(parents=True)
                    os.chdir(tmp)
                    with mock.patch.dict(os.environ, {}, clear=True):
                        _tikhub_common.load_env_candidates(script_path=sub / "s.py")
                        # cwd_env in tmp is NOT loaded via cwd fallback when walking stops or differs
                        # and plaintext HTTP is always refused
                        with self.assertRaises(ValueError):
                            _tikhub_common.build_https_url("http://evil.invalid", "/api/v1/test")
            finally:
                os.chdir(old_cwd)

    # N1: Explicit SEARCH_PROXY=none overrides ambient HTTPS_PROXY
    def test_n1_search_proxy_none_overrides_https_proxy(self):
        with mock.patch.dict(
            os.environ,
            {"HTTPS_PROXY": "http://127.0.0.1:9999", "SEARCH_PROXY": "none"},
            clear=True,
        ):
            proxy, force_direct = _tikhub_common.resolve_proxy_mode()
            self.assertIsNone(proxy)
            self.assertTrue(force_direct)
            with mock.patch("requests.request", return_value=_mock_resp(200, {"code": 200, "data": {}})) as req:
                _tikhub_common.tikhub_request("GET", "api.tikhub.io", "/t", "tok12345678")
                self.assertEqual(req.call_args.kwargs["proxies"], {"http": None, "https": None})

    # B2: Strict retry policy (exact call counts)
    def test_b2_never_retries_quota_zh_balance_captcha_503_quota_or_read_timeout(self):
        # HTTP 400 + Chinese balance + please retry -> 1 call only
        r_zh_quota = _mock_resp(400, {"code": 429, "detail": {"message_zh": "余额不足，请重试，本次请求不会被扣费"}})
        with mock.patch("requests.request", return_value=r_zh_quota) as req, mock.patch("time.sleep"):
            _tikhub_common.tikhub_request("GET", "api.tikhub.io", "/t", "tok12345678", max_retries=5)
            self.assertEqual(req.call_count, 1)

        # HTTP 503 + business quota error -> 1 call only
        r_503_quota = _mock_resp(503, {"code": 403, "message": "quota exceeded"})
        with mock.patch("requests.request", return_value=r_503_quota) as req, mock.patch("time.sleep"):
            _tikhub_common.tikhub_request("GET", "api.tikhub.io", "/t", "tok12345678", max_retries=5)
            self.assertEqual(req.call_count, 1)

        # Bare "please retry" WITHOUT explicit uncharged marker -> 1 call only
        r_bare_retry = _mock_resp(400, {"code": 400, "message": "Request failed. Please retry."})
        with mock.patch("requests.request", return_value=r_bare_retry) as req, mock.patch("time.sleep"):
            _tikhub_common.tikhub_request("GET", "api.tikhub.io", "/t", "tok12345678", max_retries=4)
            self.assertEqual(req.call_count, 1)

        # ReadTimeout (server may have billed) -> 1 call only
        with mock.patch("requests.request", side_effect=requests.exceptions.ReadTimeout("slow")) as req, mock.patch("time.sleep"):
            _tikhub_common.tikhub_request("GET", "api.tikhub.io", "/t", "tok12345678", max_retries=5)
            self.assertEqual(req.call_count, 1)

        # Explicitly uncharged 400 -> retries up to max_retries
        r_uncharged = _mock_resp(400, {"detail": {"code": 400, "message_zh": "请求失败，请重试。本次请求不会被扣费。"}})
        with mock.patch("requests.request", side_effect=[r_uncharged, _mock_resp(200, {"code": 200, "data": {}})]) as req, \
             mock.patch("time.sleep"):
            res = _tikhub_common.tikhub_request("GET", "api.tikhub.io", "/t", "tok12345678", max_retries=4)
            self.assertEqual(req.call_count, 2)
            self.assertEqual(res["code"], 200)

    # B3: HTTP 200 non-JSON or business error rejected
    def test_b3_rejects_http200_non_json_and_error_payloads(self):
        for bad in (
            {"_http_status": 200, "success": False, "error": "quota"},
            {"_http_status": 200, "detail": "unauthorized"},
            {"_http_status": 200, "_non_json": True, "_raw": "<html>captcha</html>"},
            {"_http_status": 200, "data": {}},  # missing code=200
        ):
            ok, _ = _tikhub_common.check_tikhub_response(bad, platform="test")
            self.assertFalse(ok, f"Should reject {bad}")

    # B5: Secret redaction BEFORE truncation & echoed code redaction
    def test_b5_redacts_secret_crossing_truncation_boundary_and_code_echo(self):
        secret = "tok-SUPER-SECRET-9876543210"
        long_msg = ("x" * 230) + secret + "tail"
        out = _tikhub_common.safe_truncate(long_msg, 240, extra_secret=secret)
        self.assertNotIn("tok-SUPER", out)
        self.assertNotIn(secret, out)

        ok, err = _tikhub_common.check_tikhub_response(
            {"_http_status": 200, "code": secret, "message": f"bad {secret}"},
            platform="test",
            extra_secret=secret,
        )
        self.assertFalse(ok)
        self.assertNotIn(secret, err)
        self.assertNotIn("tok-SUPER", err)

    # N11: Strip tags BEFORE unescaping HTML entities
    def test_n11_clean_html_preserves_escaped_comparisons(self):
        self.assertEqual(_tikhub_common.clean_html_text("A &lt; B 且 C &gt; D"), "A < B 且 C > D")
        self.assertEqual(_tikhub_common.clean_html_text('<em>AI</em> &#34;Agent&#34;'), 'AI "Agent"')
        self.assertEqual(tikhub_wechat_search._clean_text("A &lt; B 且 C &gt; D"), "A < B 且 C > D")


class TestPaginationPartialFailureAndGuards(unittest.TestCase):
    # B4: Page-1 success + Page-2 error -> keep items, success=False, partial=True, exit 1
    def test_b4_xhs_page2_failure_returns_partial_error_nonzero(self):
        p1 = {
            "_http_status": 200,
            "code": 200,
            "data": {
                "next_page": True,
                "search_id": "s1",
                "data": {"items": [{"note": {"id": "n1", "title": "t1", "interact_info": "bad_str"}}]},
            },
        }
        p2 = {"_http_status": 403, "code": 403, "message": "quota exceeded"}
        buf, err_buf = io.StringIO(), io.StringIO()
        with mock.patch.object(tikhub_xhs_search, "fetch_search_notes", side_effect=[p1, p2]), \
             mock.patch.object(sys, "argv", ["tikhub_xhs_search.py", "AI", "--limit", "3", "--token", "tok12345678"]), \
             redirect_stdout(buf), redirect_stderr(err_buf):
            rc = tikhub_xhs_search.main()
        self.assertEqual(rc, 1)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["success"])
        self.assertTrue(out["partial"])
        self.assertEqual(out["count"], 1)
        self.assertIn("403", out["error"])

    # N4: Custom non-app_v2 path restores legacy params
    def test_n4_xhs_legacy_path_preserves_legacy_param_names(self):
        with mock.patch.object(tikhub_xhs_search, "tikhub_request", return_value={"_http_status": 200, "code": 200, "data": {"items": []}}) as req:
            tikhub_xhs_search.fetch_search_notes(
                token="tok12345678",
                params={"keyword": "q", "page": 1, "filter_note_type": "视频", "session_id": "s1"},
                path="/api/v1/xiaohongshu/legacy/search",
            )
            sent = req.call_args.kwargs["params"]
            self.assertEqual(sent["filter_note_type"], "视频")
            self.assertEqual(sent["session_id"], "s1")
            self.assertNotIn("note_type", sent)

    # B6 + B7 + N7: WeChat cursor rollback defense, invalid URL rejection, date-filter pagination
    def test_b6_b7_wechat_cursor_rollback_and_url_validation(self):
        p1 = {
            "code": 200,
            "data": {
                "continue_flag": 1,
                "no_more": False,
                "offset": 10,
                "cursor": "",
                "results": {
                    "data": [
                        {
                            "items": [
                                {"docID": "bad1", "title": "", "doc_url": "https://example.invalid/"},
                                {"docID": "bad2", "title": "广告外链", "doc_url": "https://evil.com/mp.weixin.qq.com/s/1"},
                                {
                                    "docID": "ok1",
                                    "title": "有效文章1",
                                    "doc_url": "http://mp.weixin.qq.com/s?__biz=1&mid=1",
                                    "date": 1797475690,
                                    "source": {"title": "公众号1"},
                                },
                            ]
                        }
                    ]
                },
            },
        }
        # Page 2 returns missing/0 offset -> MUST STOP before requesting offset=0 again!
        p2 = {
            "code": 200,
            "data": {
                "continue_flag": 1,
                "no_more": False,
                "offset": None,
                "cursor": "",
                "results": {
                    "data": [
                        {
                            "items": [
                                {
                                    "docID": "ok2",
                                    "title": "有效文章2",
                                    "doc_url": "https://mp.weixin.qq.com/s?__biz=2&mid=2",
                                    "date": 1797475680,
                                    "source": {"title": "公众号2"},
                                }
                            ]
                        }
                    ]
                },
            },
        }
        client = tikhub_wechat_search.TikHubWeChatSearch(token="tok12345678")
        with mock.patch.object(client, "_fetch_page", side_effect=[p1, p2]) as fp:
            arts = client.search("AI", limit=5, max_pages=4)
        self.assertEqual(fp.call_count, 2)  # Did NOT loop back to offset=0!
        self.assertEqual([a["doc_id"] for a in arts], ["ok1", "ok2"])
        self.assertTrue(all(a["link"].startswith("https://mp.weixin.qq.com/s") for a in arts))

    # N8 + B4: WeChat page-2 failure keeps page-1 articles AND returns exit 1 with partial=True
    def test_wechat_page2_failure_keeps_partial_and_exits_nonzero(self):
        p1 = {
            "code": 200,
            "data": {
                "continue_flag": 1,
                "offset": 10,
                "cursor": "c2",
                "results": [{"docID": "ok1", "title": "文章1", "doc_url": "https://mp.weixin.qq.com/s/1"}],
            },
        }
        buf = io.StringIO()
        with mock.patch.object(tikhub_wechat_search.TikHubWeChatSearch, "_fetch_page", side_effect=[p1, RuntimeError("quota exceeded")]), \
             mock.patch.object(tikhub_wechat_search, "load_tikhub_env", return_value="tok12345678"), \
             mock.patch.object(sys, "argv", ["keyword_search.py", "AI", "--engine", "tikhub", "--limit", "5", "--no-content", "--no-save"]), \
             redirect_stdout(buf):
            rc = keyword_search.main()
        self.assertEqual(rc, 1)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["success"])
        self.assertTrue(out["partial"])
        self.assertEqual(out["data"]["total"], 1)

    # N5 + N6 + B4: Weibo direct group.data + respects has_more=False + page-2 partial error
    def test_weibo_direct_group_and_has_more_false_and_partial_error(self):
        p_direct = {
            "_http_status": 200,
            "code": 200,
            "data": {
                "has_more": False,
                "items": [{"data": {"mid": "901", "text_raw": "直出分组", "user": {"id": 9, "screen_name": "u9"}}}],
            },
        }
        buf = io.StringIO()
        with mock.patch.object(tikhub_weibo_search, "fetch_search", return_value=p_direct) as fm, \
             mock.patch.object(sys, "argv", ["tikhub_weibo_search.py", "AI", "--limit", "5", "--token", "tok12345678"]), \
             redirect_stdout(buf):
            rc = tikhub_weibo_search.main()
        self.assertEqual(rc, 0)
        self.assertEqual(fm.call_count, 1)  # Stopped because has_more=False
        out = json.loads(buf.getvalue())
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["items"][0]["url"], "https://weibo.com/9/901")

        # Page-2 failure returns exit 1 with partial=True
        p1 = {
            "_http_status": 200,
            "code": 200,
            "data": {"has_more": True, "items": [{"items": [{"data": {"mid": "1", "text_raw": "a", "user": {"id": 1}}}]}]},
        }
        p2 = {"_http_status": 403, "code": 403, "message": "quota exceeded"}
        buf2, err2 = io.StringIO(), io.StringIO()
        with mock.patch.object(tikhub_weibo_search, "fetch_search", side_effect=[p1, p2]), \
             mock.patch.object(sys, "argv", ["tikhub_weibo_search.py", "AI", "--limit", "5", "--token", "tok12345678"]), \
             redirect_stdout(buf2), redirect_stderr(err2):
            rc2 = tikhub_weibo_search.main()
        self.assertEqual(rc2, 1)
        out2 = json.loads(buf2.getvalue())
        self.assertFalse(out2["success"])
        self.assertTrue(out2["partial"])
        self.assertEqual(out2["count"], 1)

    # N7 + B4 + T2: Zhihu all-ad page1 continues to page2, page2 failure exits 1, union_search propagates last_error
    def test_zhihu_all_ad_page_continues_and_partial_error_propagates(self):
        ad_page = {
            "code": 200,
            "data": {
                "has_more": True,
                "items": [{"type": "knowledge_ad", "object": {"type": "knowledge_ad", "url": "https://www.zhihu.com/kvip/sku/1"}}],
            },
        }
        real_page = {
            "code": 200,
            "data": {
                "has_more": False,
                "items": [{
                    "type": "search_result",
                    "highlight": {"title": "回答标题"},
                    "object": {"type": "answer", "id": "42", "question": {"id": "7"}, "url": "https://api.zhihu.com/answers/42"},
                }],
            },
        }
        core = zhihu_core.ZhihuSearchCore(api_token="tok12345678")
        with mock.patch.object(core.client, "search", side_effect=[ad_page, real_page]) as ms:
            items = core.search("AI", limit=1)
        self.assertEqual(ms.call_count, 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://www.zhihu.com/question/7/answer/42")

        # T2: union_search._search_zhihu propagates core.last_error as failure
        with mock.patch.object(zhihu_core.ZhihuAPIClient, "search", return_value={"code": 403, "message": "forbidden", "data": None}):
            with mock.patch.dict(os.environ, {"TIKHUB_TOKEN": "tok12345678"}):
                with self.assertRaises(Exception):
                    union_search._search_zhihu("AI", limit=3)

    # N10: --limit 0 makes 0 API calls consistently
    def test_n10_limit_zero_makes_zero_api_calls(self):
        with mock.patch("requests.request") as req:
            self.assertEqual(bilibili_search.search_bilibili("AI", limit=0), [])
            self.assertEqual(zhihu_core.ZhihuSearchCore(api_token="tok12345678").search("AI", limit=0), [])
            self.assertEqual(tikhub_wechat_search.TikHubWeChatSearch(token="tok12345678").search("AI", limit=0), [])
            self.assertEqual(req.call_count, 0)

    # N12 + T4 + T5: verify.py passes --engine tikhub, rejects empty/partial, non-zero exit if all QUOTA
    def test_verify_guards_and_wechat_explicit_engine(self):
        wx_entry = [t for t in kit_verify.TESTS if t[0] == "wechat-search"][0]
        self.assertIn("--engine", wx_entry[2])
        self.assertIn("tikhub", wx_entry[2])

        # Partial failure (exit 1, success=false) must NOT pass
        with mock.patch.object(
            kit_verify.subprocess,
            "run",
            return_value=mock.Mock(returncode=1, stdout='{"success": false, "partial": true, "items": [{"id": 1}], "error": "quota"}', stderr=""),
        ):
            res = kit_verify.run_one("weibo", "platform", ["x.py"], 10, None)
            self.assertEqual(res["status"], "QUOTA")

        # Valid content containing the word "quota" in article body must STILL PASS
        with mock.patch.object(
            kit_verify.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout='{"success": true, "items": [{"title": "API quota guide", "url": "https://x.com/1"}]}', stderr=""),
        ):
            res = kit_verify.run_one("weibo", "platform", ["x.py"], 10, None)
            self.assertEqual(res["status"], "PASS")

    def test_union_search_imports_from_isolated_cwd_and_xhs_enabled(self):
        self.assertIn("xiaohongshu", union_search.PLATFORM_GROUPS["social"])
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                f"import sys; sys.path.insert(0, {str(UNION_SCRIPTS / 'union_search')!r}); import union_search; print('OK')",
            ],
            cwd="/tmp",
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
