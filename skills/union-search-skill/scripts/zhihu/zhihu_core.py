#!/usr/bin/env python3
"""
知乎搜索核心模块 - 集成版本（基于 TikHub API）

已修复：
- 不依赖 CWD 的 .env 凭据与代理加载
- 自动过滤 knowledge_ad / education / hot_timing 等广告与空卡片
- 清洗标题与摘要中的 <em> HTML 标签与转义实体
- 还原浏览器可直接打开的 www.zhihu.com / zhuanlan.zhihu.com 原文链接
- 自动翻页去重补足 limit，支持 --json / --limit 且 API 失败返回非零退出码
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tikhub_common import (  # noqa: E402
    DEFAULT_UA,
    check_tikhub_response,
    clean_html_text,
    load_env_candidates,
    resolve_proxy_mode,
    safe_truncate,
    tikhub_request,
)

NON_CONTENT_TYPES = {
    "knowledge_ad",
    "education",
    "hot_timing",
    "ad",
    "banner",
    "market_card",
    "search_result_card",
    "wiki_box",
    "unknown",
    "error",
}
MAX_AUTO_PAGES = 4


class SearchType(Enum):
    """搜索类型枚举"""
    GENERAL = "general"
    PEOPLE = "people"
    TOPIC = "topic"
    COLUMN = "column"
    LIVE = "live"
    ALBUM = "album"
    ARTICLE = "article"


class TimeInterval(Enum):
    """时间筛选枚举"""
    ALL = ""
    ONE_DAY = "a_day"
    ONE_WEEK = "a_week"
    ONE_MONTH = "a_month"
    THREE_MONTHS = "three_months"
    HALF_YEAR = "half_a_year"
    ONE_YEAR = "a_year"


class SearchSource(Enum):
    """搜索来源枚举"""
    NORMAL = "Normal"
    FILTER = "Filter"


class Vertical(Enum):
    """内容类型筛选"""
    ALL = ""
    ANSWER = "answer"
    ARTICLE = "article"
    ZVIDEO = "zvideo"


class SortType(Enum):
    """排序方式"""
    DEFAULT = ""
    UPVOTED = "upvoted_count"
    NEWEST = "created_time"


class ShowAllTopics(Enum):
    """是否显示话题"""
    HIDE = "0"
    SHOW = "1"


def build_zhihu_web_url(obj_type: str, obj: Dict[str, Any]) -> str:
    """将 api.zhihu.com 内部路径规范为浏览器可直接访问的知乎网页 URL。"""
    obj_id = obj.get("id") or obj.get("original_id")
    raw_url = str(obj.get("url") or "").strip()

    if obj_type == "answer":
        question = obj.get("question") if isinstance(obj.get("question"), dict) else {}
        qid = question.get("id")
        if qid and obj_id:
            return f"https://www.zhihu.com/question/{qid}/answer/{obj_id}"
        if obj_id:
            return f"https://www.zhihu.com/answer/{obj_id}"
    elif obj_type == "article" and obj_id:
        return f"https://zhuanlan.zhihu.com/p/{obj_id}"
    elif obj_type == "zvideo" and obj_id:
        return f"https://www.zhihu.com/zvideo/{obj_id}"
    elif obj_type == "question" and obj_id:
        return f"https://www.zhihu.com/question/{obj_id}"
    elif obj_type == "topic" and obj_id:
        return f"https://www.zhihu.com/topic/{obj_id}"
    elif obj_type == "people":
        token = obj.get("url_token") or obj_id
        if token:
            return f"https://www.zhihu.com/people/{token}"

    if raw_url.startswith("http://"):
        raw_url = "https://" + raw_url[len("http://"):]
    return raw_url


class ZhihuExtractor:
    """知乎搜索结果数据提取器"""

    @staticmethod
    def extract_item(item: Dict[str, Any]) -> Dict[str, Any]:
        """提取单个搜索结果的关键信息"""
        try:
            item_type = item.get("type", "unknown")
            obj = item.get("object") if isinstance(item.get("object"), dict) else {}
            highlight = item.get("highlight") if isinstance(item.get("highlight"), dict) else {}

            obj_type = obj.get("type") or item_type
            question = obj.get("question") if isinstance(obj.get("question"), dict) else {}
            raw_title = (
                highlight.get("title")
                or obj.get("title")
                or question.get("title")
                or obj.get("name")
                or ""
            )
            raw_excerpt = highlight.get("description") or obj.get("excerpt") or ""
            web_url = build_zhihu_web_url(obj_type, obj)

            extracted: Dict[str, Any] = {
                "type": obj_type,
                "id": obj.get("id") or obj.get("original_id"),
                "title": clean_html_text(raw_title),
                "excerpt": clean_html_text(raw_excerpt),
                "url": web_url,
                "api_url": obj.get("url", ""),
                "created_time": obj.get("created_time"),
            }

            author = obj.get("author")
            if isinstance(author, dict) and author:
                extracted["author"] = {
                    "name": author.get("name", ""),
                    "url_token": author.get("url_token", ""),
                    "avatar_url": author.get("avatar_url", ""),
                    "headline": clean_html_text(author.get("headline", "")),
                }

            extracted["stats"] = {
                "voteup_count": obj.get("voteup_count", 0),
                "comment_count": obj.get("comment_count", 0),
                "favorite_count": obj.get("favorites_count", 0),
            }

            if obj_type == "answer" and question:
                qid = question.get("id")
                extracted["question"] = {
                    "id": qid,
                    "title": clean_html_text(question.get("title", "")),
                    "url": f"https://www.zhihu.com/question/{qid}" if qid else question.get("url"),
                }
            elif obj_type == "article":
                extracted["column"] = obj.get("column", {})
            elif obj_type == "topic":
                extracted["followers_count"] = obj.get("followers_count", 0)
                extracted["questions_count"] = obj.get("questions_count", 0)

            return extracted

        except Exception as e:
            logger.warning(f"提取数据时出错: {e}")
            return {"type": "error", "error": str(e)}

    @staticmethod
    def is_content_item(extracted: Dict[str, Any]) -> bool:
        """判断提取结果是否为有效内容（剔除广告、电子书推广与空卡片）。"""
        item_type = str(extracted.get("type") or "").lower()
        if item_type in NON_CONTENT_TYPES:
            return False
        url = str(extracted.get("url") or "")
        if "/kvip/sku/" in url:
            return False
        if not extracted.get("title") or not url:
            return False
        return True

    @staticmethod
    def extract_items(items: List[Dict[str, Any]], include_ads: bool = False) -> List[Dict[str, Any]]:
        """批量提取搜索结果（默认过滤广告与空卡片）。"""
        extracted = [ZhihuExtractor.extract_item(item) for item in (items or [])]
        if include_ads:
            return extracted
        return [it for it in extracted if ZhihuExtractor.is_content_item(it)]


class ZhihuAPIClient:
    """知乎搜索 API 客户端（基于 TikHub）"""

    BASE_URL = "https://api.tikhub.io"
    SEARCH_ENDPOINT = "/api/v1/zhihu/web/fetch_article_search_v3"
    DEFAULT_TIMEOUT = 30
    MAX_RETRIES = 3

    def __init__(self, api_token: Optional[str] = None):
        """初始化客户端"""
        load_env_candidates(script_path=__file__)
        if api_token is None:
            api_token = os.getenv("TIKHUB_TOKEN", "").strip()

        if not api_token:
            raise ValueError("未找到 TIKHUB_TOKEN，请在 .env 文件中配置")

        self.api_token = api_token
        self.session = requests.Session()
        proxy_url, force_direct = resolve_proxy_mode()
        if force_direct:
            self.session.trust_env = False
            self.session.proxies = {"http": None, "https": None}
        elif proxy_url:
            self.session.proxies = {"http": proxy_url, "https": proxy_url}
        self.session.headers.update({
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_UA,
        })

    def search(
        self,
        keyword: str,
        offset: int = 0,
        limit: int = 20,
        show_all_topics: ShowAllTopics = ShowAllTopics.HIDE,
        search_source: SearchSource = SearchSource.NORMAL,
        search_hash_id: str = "",
        vertical: Vertical = Vertical.ALL,
        sort: SortType = SortType.DEFAULT,
        time_interval: TimeInterval = TimeInterval.ALL,
        vertical_info: str = "0,0,0,0,0,0,0,0,0,0,0,0",
    ) -> Dict[str, Any]:
        """执行搜索（统一走 tikhub_request 复用严格 HTTPS/代理/重试/脱敏契约）。"""
        params = {
            "keyword": keyword,
            "offset": offset,
            "limit": min(max(limit, 1), 100),
            "show_all_topics": show_all_topics.value,
            "search_source": search_source.value,
            "vertical": vertical.value,
            "sort": sort.value,
            "time_interval": time_interval.value,
            "vertical_info": vertical_info,
        }

        if search_hash_id:
            params["search_hash_id"] = search_hash_id

        logger.info(f"搜索知乎: keyword={keyword}, offset={offset}, limit={limit}")
        data = tikhub_request(
            method="GET",
            host=self.BASE_URL,
            path=self.SEARCH_ENDPOINT,
            token=self.api_token,
            params=params,
            timeout=self.DEFAULT_TIMEOUT,
            max_retries=2,
        )
        ok, err_msg = check_tikhub_response(data, platform="zhihu", extra_secret=self.api_token)
        if not ok:
            logger.error(err_msg)
            raw_code = data.get("code")
            safe_code = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else -1
            return {"code": safe_code, "message": err_msg, "data": None}

        result_data = data.get("data", {})
        items = result_data.get("data", []) if isinstance(result_data, dict) else []
        paging = result_data.get("paging", {}) if isinstance(result_data, dict) else {}

        logger.success(f"搜索成功，返回 {len(items)} 条原始结果")
        return {
            "code": 200,
            "message": "success",
            "data": {
                "items": items,
                "raw_count": len(items),
                "has_more": not paging.get("is_end", True),
                "total": len(items),
            },
        }


class ZhihuSearchCore:
    """知乎搜索核心类 - 提供完整的搜索功能"""

    def __init__(self, api_token: Optional[str] = None):
        """初始化核心搜索类"""
        self.client = ZhihuAPIClient(api_token)
        self.extractor = ZhihuExtractor()
        self.last_error: Optional[str] = None

    def search(
        self,
        keyword: str,
        limit: int = 20,
        vertical: Vertical = Vertical.ALL,
        sort: SortType = SortType.DEFAULT,
        time_interval: TimeInterval = TimeInterval.ALL,
        show_all_topics: ShowAllTopics = ShowAllTopics.HIDE,
        search_source: SearchSource = SearchSource.NORMAL,
        save_response: bool = False,
        output_dir: Optional[str] = None,
        include_ads: bool = False,
    ) -> List[Dict[str, Any]]:
        """执行知乎搜索（默认过滤广告卡片并在不足 limit 时自动翻页补齐；limit==0 直接返回空列表）。"""
        self.last_error = None
        if limit == 0:
            return []

        collected: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        offset = 0
        # 多要一倍以抵消知乎混合广告卡片
        page_size = min(max((limit * 2 if limit > 0 and not include_ads else (limit if limit > 0 else 20)), 20), 50)
        raw_pages: List[Dict[str, Any]] = []

        try:
            for _ in range(MAX_AUTO_PAGES):
                result = self.client.search(
                    keyword=keyword,
                    offset=offset,
                    limit=page_size,
                    show_all_topics=show_all_topics,
                    search_source=search_source,
                    vertical=vertical,
                    sort=sort,
                    time_interval=time_interval,
                )
                if result.get("code") != 200:
                    self.last_error = safe_truncate(
                        f"code={result.get('code')}: {result.get('message')}",
                        240,
                        extra_secret=self.client.api_token,
                    )
                    logger.error(f"搜索失败: {self.last_error}")
                    break

                raw_pages.append(result)
                data_block = result.get("data") or {}
                raw_items = data_block.get("items") or []
                if not raw_items:
                    break

                extracted = self.extractor.extract_items(raw_items, include_ads=include_ads)
                for it in extracted:
                    dedup_key = f"{it.get('type')}:{it.get('id') or it.get('url')}"
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)
                    collected.append(it)
                    if limit > 0 and len(collected) >= limit:
                        break

                if (limit > 0 and len(collected) >= limit) or not data_block.get("has_more"):
                    break
                next_offset = offset + len(raw_items)
                if next_offset <= offset:
                    break
                offset = next_offset

            if save_response and raw_pages:
                payload_to_save = raw_pages[0] if len(raw_pages) == 1 else {"pages": raw_pages}
                self._save_response(payload_to_save, keyword, output_dir)

            final_items = collected[:limit] if limit > 0 else collected
            logger.success(f"成功获取 {len(final_items)} 条有效结果")
            return final_items

        except Exception as e:
            self.last_error = safe_truncate(str(e), 240, extra_secret=self.client.api_token)
            logger.error(f"搜索过程中出错: {self.last_error}")
            return collected

    def _save_response(
        self,
        response_data: dict,
        keyword: str,
        output_dir: Optional[str] = None,
    ):
        """保存API响应到文件"""
        try:
            target_dir = Path(output_dir) if output_dir else Path(__file__).parent / "responses"
            target_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filepath = target_dir / f"{keyword}_{timestamp}.json"
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(response_data, f, ensure_ascii=False, indent=2)
            logger.success(f"响应已保存: {filepath}")
        except Exception as e:
            logger.warning(f"保存响应失败: {e}")


def main() -> int:
    """命令行入口"""
    import argparse

    parser = argparse.ArgumentParser(description="知乎搜索核心模块 (TikHub API)")
    parser.add_argument("keyword", help="搜索关键词")
    parser.add_argument("-n", "--num", "--limit", dest="num", type=int, default=10, help="结果数量（默认 10）")
    parser.add_argument(
        "-v", "--vertical",
        default="all",
        choices=["all", "answer", "article", "zvideo"],
        help="内容类型",
    )
    parser.add_argument(
        "-s", "--sort",
        default="default",
        choices=["default", "upvoted", "newest"],
        help="排序方式",
    )
    parser.add_argument(
        "-t", "--time",
        default="all",
        choices=["all", "day", "week", "month", "3months", "6months", "year"],
        help="时间筛选",
    )
    parser.add_argument("--include-ads", action="store_true", help="保留推广/广告卡片")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出到 stdout")
    parser.add_argument("--pretty", action="store_true", help="美化 JSON 输出")
    parser.add_argument("--save", action="store_true", help="保存原始响应到 responses/")
    parser.add_argument("-o", "--output", help="输出目录（配合 --save）")

    args = parser.parse_args()

    # JSON 模式下把 loguru 日志限定到 stderr，避免污染 stdout JSON
    if args.json:
        logger.remove()
        logger.add(sys.stderr, level="WARNING")

    vertical_map = {
        "all": Vertical.ALL,
        "answer": Vertical.ANSWER,
        "article": Vertical.ARTICLE,
        "zvideo": Vertical.ZVIDEO,
    }
    sort_map = {
        "default": SortType.DEFAULT,
        "upvoted": SortType.UPVOTED,
        "newest": SortType.NEWEST,
    }
    time_map = {
        "all": TimeInterval.ALL,
        "day": TimeInterval.ONE_DAY,
        "week": TimeInterval.ONE_WEEK,
        "month": TimeInterval.ONE_MONTH,
        "3months": TimeInterval.THREE_MONTHS,
        "6months": TimeInterval.HALF_YEAR,
        "year": TimeInterval.ONE_YEAR,
    }

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    try:
        core = ZhihuSearchCore()
    except ValueError as exc:
        if args.json:
            print(json.dumps({"success": False, "source": "zhihu", "error": str(exc), "items": []}, ensure_ascii=False))
        else:
            print(f"错误: {exc}", file=sys.stderr)
        return 2

    results = core.search(
        keyword=args.keyword,
        limit=args.num,
        vertical=vertical_map[args.vertical],
        sort=sort_map[args.sort],
        time_interval=time_map[args.time],
        save_response=args.save,
        output_dir=args.output,
        include_ads=args.include_ads,
    )

    if core.last_error:
        if args.json:
            print(
                json.dumps(
                    {
                        "success": False,
                        "partial": bool(results),
                        "source": "zhihu",
                        "query": args.keyword,
                        "count": len(results),
                        "error": core.last_error,
                        "items": results,
                    },
                    indent=2 if args.pretty else None,
                    ensure_ascii=False,
                )
            )
        else:
            print(f"搜索失败: {core.last_error}", file=sys.stderr)
        return 1

    if args.json:
        payload = {
            "success": True,
            "source": "zhihu",
            "query": args.keyword,
            "count": len(results),
            "items": results,
        }
        print(json.dumps(payload, indent=2 if args.pretty else None, ensure_ascii=False))
    else:
        print(f"\n找到 {len(results)} 条结果:\n")
        for i, item in enumerate(results, 1):
            print(f"[{i}] ({item.get('type')}) {item.get('title', '')[:80]}")
            if item.get("author"):
                print(f"    作者: {item['author'].get('name', '')}")
            print(f"    赞同: {item.get('stats', {}).get('voteup_count', 0)}")
            print(f"    链接: {item.get('url', '')}")
            print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
