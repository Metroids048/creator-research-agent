import csv
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock

from douyin_public import author_pages, check_browser_index, index_candidates, merge_douyin_sources


class BrowserShelfTests(unittest.TestCase):
    def setUp(self):
        self.ids = ["7710000000000000004", "7710000000000000003", "7710000000000000002"]
        self.home = "https://www.douyin.com/user/creator"
        self.index = {"homepage": self.home, "observed_at": "2026-11-19T14:40:00.000Z",
                      "displayed_total": 3, "end_text": "暂时没有更多了", "pinned_ids": [],
                      "paths": [f"/video/{k}" for k in self.ids]}
        self.receipt = {"homepage": self.home, "account_id": "creator-uid", "profile_post_count": 3,
                        "window_beijing": ["2026-10-21", "2026-11-19"]}
        self.rows = {k: {"published_at": f"2026-{date}T12:00:00+08:00"}
                     for k, date in zip(self.ids, ["11-19", "10-21", "10-20"])}

    def test_signed_off_window_requires_tail_count_and_dated_boundary(self):
        result = check_browser_index(self.index, self.receipt, self.rows)
        self.assertEqual(result["recent_ids"], self.ids[:2])
        self.assertTrue(result["window_verified"])
        for change in ({"displayed_total": 4}, {"end_text": ""}):
            self.assertFalse(check_browser_index({**self.index, **change}, self.receipt, self.rows)["window_verified"])
        partial = dict(self.rows)
        del partial[self.ids[1]]
        self.assertFalse(check_browser_index(self.index, self.receipt, partial)["window_verified"])
        witness = {"url": "https://www.douyin.com/video/" + self.ids[1], "account_id": "creator-uid",
                   "post_id": self.ids[1], **self.rows[self.ids[1]]}
        self.assertFalse(check_browser_index({**self.index, "date_checks": [witness]}, self.receipt, partial)["window_verified"])

    def test_missing_pin_date_and_unreconciled_order_remain_partial(self):
        partial = dict(self.rows)
        del partial[self.ids[0]]
        self.assertFalse(check_browser_index({**self.index, "pinned_ids": self.ids[:1]}, self.receipt, partial)["window_verified"])
        paths = self.index["paths"]
        index = {**self.index, "paths": [paths[1], paths[0], paths[2]]}
        self.assertFalse(check_browser_index(index, self.receipt, self.rows)["window_verified"])
        self.rows[self.ids[0]], self.rows[self.ids[1]] = self.rows[self.ids[1]], self.rows[self.ids[0]]
        self.assertTrue(check_browser_index(index, self.receipt, self.rows)["window_verified"])

    def test_rejects_duplicates_wrong_homepage_and_stale_dates(self):
        for change in ({"homepage": self.home + "2"}, {"paths": self.index["paths"] * 2},
                       {"observed_at": "2026-11-17T12:00:00Z"}):
            with self.assertRaises(ValueError):
                check_browser_index({**self.index, **change}, self.receipt, self.rows)

    def test_dtk_page_can_rescue_empty_rows_without_certifying_window(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "公开采集回执.json").write_text(json.dumps(self.receipt))
            (folder / "抖音全部已取条目.csv").write_text("post_id,account_id,platform\n")
            k = self.ids[0]
            item = {"content_id": k, "platform": "douyin", "author": {"sec_uid": "creator"},
                    "web_url": "https://www.douyin.com/video/" + k, "stats": {"digg_count": 0},
                    "created_at": "2026-11-19T04:00:00Z", "fetched_at": self.index["observed_at"]}
            export = folder / "export.json"
            page = {"items": [item], "has_more": True, "cursor": "123"}
            export.write_text(json.dumps({"success": True, "data": page}))
            merged = folder / "merged"
            merge_douyin_sources(folder, merged, [export, export], "creator")
            receipt = json.loads((merged / "公开采集回执.json").read_text())
            self.assertEqual(len(receipt["dtk_pages"]), 1)
            self.assertFalse(receipt.get("window_complete", False))
            with (merged / "抖音全部已取条目.csv").open() as f:
                row, = csv.DictReader(f)
            self.assertEqual((row["likes"], row["comments"], row["within_30_days"]), ("0", "", "true"))
            item["author"]["sec_uid"] = "different-creator"
            export.write_text(json.dumps({"success": True, "data": page}))
            with self.assertRaises(ValueError):
                merge_douyin_sources(merged, folder / "bad", [export], "creator")
            self.assertFalse((folder / "bad").exists())


def window(total):
    return {"window_beijing": ["2026-10-18", "2026-11-17"], "window_complete": False,
            "pages": [], "profile_post_count": total}


class DouyinPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_page_and_empty_continuation_are_partial(self):
        sec_id = "creator"
        rows = [
            {"aweme_id": str(i + 1), "author": {"sec_uid": sec_id},
             "create_time": 1794139200 - i * 86400, "is_top": i == 0}
            for i in range(23)
        ]
        initial = [
            ("0", 200, {"status_code": 0, "aweme_list": rows, "has_more": 1, "max_cursor": 42}),
            ("42", 200, {"status_code": 0}),
        ]
        receipt = window(100)
        items = await author_pages(None, initial, sec_id, receipt)
        self.assertFalse(receipt["window_complete"])
        self.assertEqual(len(items), 23)
        self.assertEqual([p["new_ids"] for p in receipt["pages"]], [23, 0])
        self.assertEqual(receipt["author_effective_pages"], 1)
        self.assertIn("无有效列表", receipt["pages"][1]["stop"])
        self.assertIn("无有效列表", receipt["pages"][1]["stop"])

    async def test_tail_reconciles_with_profile_count(self):
        row = {"aweme_id": "123", "author": {"sec_uid": "creator"}, "create_time": 1794139200}
        tail = {"status_code": 0, "aweme_list": [row], "has_more": 0}
        for count, complete in ((1, True), (2, False), (None, False)):
            with self.subTest(count=count):
                receipt = window(count)
                await author_pages(None, [("0", 200, tail)], "creator", receipt)
                self.assertEqual(receipt["window_complete"], complete)
                self.assertEqual(receipt["author_effective_pages"], 1)

    async def test_repeated_continuation_cursor_is_partial(self):
        def response(cursor, pid):
            row = {"aweme_id": pid, "author": {"sec_uid": "creator"}, "create_time": 1794139200}
            return cursor, 200, {"status_code": 0, "aweme_list": [row], "has_more": 1, "max_cursor": 42}
        receipt = window(3)
        rows = await author_pages(None, [response("0", "a"), response("42", "b")], "creator", receipt)
        self.assertEqual(set(rows), {"a", "b"})
        self.assertFalse(receipt["window_complete"])
        self.assertIn("游标重复", receipt["pages"][1]["stop"])

    async def test_empty_duplicate_does_not_mask_a_valid_response_for_the_same_cursor(self):
        row = {"aweme_id": "123", "author": {"sec_uid": "creator"}, "create_time": 1794139200}
        good = ("0", 200, {"status_code": 0, "aweme_list": [row], "has_more": 0})
        empty = ("0", 200, {})
        for events in ([good, empty], [empty, good]):
            receipt = window(1)
            items = await author_pages(None, events, "creator", receipt)
            self.assertEqual(set(items), {"123"})
            self.assertTrue(receipt["window_complete"])


class PublicDirectoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_nonmatching_platform_differs_from_unreadable_search(self):
        try:
            import playwright.async_api
        except ImportError:
            self.skipTest("public browser collector requires Playwright")
        for http, count, state in ((200, 1, "no_matching_douyin_profile"),
                                   (200, 0, "listing_unconfirmed"), (503, 0, "http_error")):
            with self.subTest(http=http, count=count):
                page = MagicMock()
                page.goto = AsyncMock(return_value=MagicMock(status=http))
                cards = page.locator.return_value
                cards.count = AsyncMock(return_value=count)
                cards.filter.return_value.get_by_role.return_value.evaluate_all = AsyncMock(return_value=[])
                context = MagicMock()
                context.new_page = AsyncMock(return_value=page)
                context.close = AsyncMock()
                browser = MagicMock(new_context=AsyncMock(return_value=context))
                log = {}
                self.assertEqual(await index_candidates(browser, "技术爬爬虾", log), [])
                self.assertEqual(log["search_http"], http)
                self.assertEqual(log["search_state"], state)
                if http == 200:
                    self.assertEqual(log["visible_account_cards"], count)
                    self.assertEqual(log["matching_douyin_profiles"], 0)
