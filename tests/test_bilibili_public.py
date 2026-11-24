import json
import unittest
from argparse import Namespace
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent import load_files, source_key
from bilibili_public import (archive_analysis, collection_references, follower_snapshot, playback_shelf,
                             selected_posts, series_posts)
from creator_workflow import catalog_evidence, fill_archive_case, fill_breakout, start


class AccountArchiveTests(unittest.TestCase):
    def test_author_archive_inserts_verified_scope_and_pair_without_rewriting_prose(self):
        source = ("## 为什么能爆\n\n[[已核爆点]]\n\n先到现场试一次。\n\n"
                  "## 附录\n\n[[已核范围]]\n")
        pair = ["| 原作 | 播放 |", "| --- | ---: |", "| 首集 | 100 |", "| 续集 | 200 |"]
        basis = {"archive": {"complete": True}, "required_rows": {
            "代表作品怎么讲": pair, "样本与作品清单": ["| 范围 | 来源 |", "| --- | --- |", "| 投稿 | 公共目录 |"],
        }}
        assembled = fill_archive_case(source, basis)
        self.assertIn("先到现场试一次。\n\n" + "\n".join(pair), assembled)
        self.assertIn("## 附录\n\n| 范围 | 来源 |", assembled)
        self.assertNotIn("[[已核范围]]", assembled)
        self.assertIn("目录内没有对照数值。", fill_breakout(assembled, {"rows": ["目录内没有对照数值。"]}, pair))
        forged = source.replace("先到现场试一次。", "| 首集 | 999 |")
        with self.assertRaisesRegex(ValueError, "数据表由程序填入"):
            fill_breakout(fill_archive_case(forged, basis), {"rows": []}, pair)

    def test_player_shelf_paginates_past_inclusive_boundary_and_checks_public_total(self):
        def item(i, author):
            return {"id": i, "bv_id": f"BV{i:010}", "upper": {"mid": author}, "title": str(i),
                    "pubtime": 1700000000 + i, "duration": 900, "cnt_info": {"play": i}}

        new, middle, old = item(3, 42), item(2, 17), item(1, 42)
        for last_count in (3, 4):
            receipt = {}
            with patch("bilibili_public.public_get", side_effect=[
                ({"video": 3}, "before"), ({"media_list": [new, middle], "has_more": True}, "page1"),
                ({"media_list": [middle, old], "has_more": False}, "page2"), ({"video": last_count}, "after"),
            ]) as get:
                rows = playback_shelf("42", receipt)
            self.assertEqual(get.call_args_list[2].kwargs["oid"], 2)
            self.assertEqual(len(rows), 3)
            self.assertIs(receipt["archive_shelf"]["complete"], last_count == 3)
            summary = archive_analysis(receipt["archive_shelf"], rows, "42", "2026-11-22")
            self.assertEqual((summary["owned"], summary["other_owner"]), (2, 1))
            self.assertEqual(summary["first"]["post_id"], old["bv_id"])

    def test_player_shelf_follows_a_larger_catalogue_past_the_former_page_limit(self):
        count = 26
        pages = [({"media_list": [{"id": i, "bv_id": f"BV{i:010}", "upper": {"mid": 42},
                                   "title": str(i), "pubtime": 1700000000 + i}],
                   "has_more": i > 1}, f"page/{i}") for i in range(count, 0, -1)]
        for before in ({"video": count}, {}):
            with self.subTest(preflight_count=before):
                receipt = {}
                with patch("bilibili_public.public_get", side_effect=[
                    (before, "before"), *pages, ({"video": count}, "after"),
                ]):
                    rows = playback_shelf("42", receipt)
                self.assertEqual(len(rows), count)
                self.assertEqual(receipt["archive_shelf"]["complete"], bool(before))

    def test_symmetric_window_excludes_pivot_day_and_filters_length(self):
        day = date(2023, 8, 3)
        rows = {}
        for i in range(-30, 31):
            rows[str(i)] = {"owner": "42", "post_id": str(i), "published_at": (day + timedelta(days=i)).isoformat(),
                            "views": 20 if i < 0 else 30 if i > 0 else 10000, "duration_seconds": 600}
        rows["same day"] = {**rows["0"], "post_id": "same day", "views": 9000}
        rows["3"]["duration_seconds"] = 15
        shelf = {"source": "https://www.bilibili.com/list/42", "complete": True}
        complete = archive_analysis(shelf, rows, "42", (day + timedelta(days=30)).isoformat(), ["0"])
        self.assertEqual(complete["years"][0]["year"], "2023")
        comparison, = complete["comparisons"]
        self.assertEqual((comparison["days"], comparison["publication_counts"], comparison["counts"],
                          comparison["medians"]), (28, [28, 28], [28, 27], [20.0, 30]))
        partial = archive_analysis({**shelf, "complete": False}, rows, "42", "2023-09-02", ["0"])
        self.assertEqual(partial["comparisons"], [])

    def test_recent_peaks_are_taken_from_the_entire_catalogue(self):
        rows = {str(i): {"owner": "42", "post_id": str(i), "published_at": "2023-03-01",
                         "views": 100 + i, "duration_seconds": 600} for i in range(6)}
        rows["recent"] = {**rows["0"], "post_id": "recent", "published_at": "2026-11-01", "views": 90}
        archive = archive_analysis({"source": "archive", "complete": True}, rows, "42", "2026-11-22")
        self.assertNotIn("recent", [row["post_id"] for row in archive["top"]])
        self.assertEqual([row["post_id"] for row in archive["top_recent"]], ["recent"])

    def test_sparse_catalogue_uses_the_shortest_complete_window_with_enough_works(self):
        day = date(2023, 8, 3)
        offsets = (-80, -56, -42, -12, -8, -4, 0, 3, 7, 11, 37, 52, 61)
        rows = {str(i): {"owner": "42", "post_id": str(i), "published_at": (day + timedelta(days=i)).isoformat(),
                         "views": 20 if i < 0 else 40, "duration_seconds": 600} for i in offsets}
        shelf = {"source": "https://www.bilibili.com/list/42", "complete": True}
        before_close = archive_analysis(shelf, rows, "42", (day + timedelta(days=28)).isoformat(), ["0"])
        self.assertEqual(before_close["comparisons"], [])
        self.assertEqual(before_close["insufficient_comparisons"][0]["measured_counts"], [3, 3])
        complete = archive_analysis(shelf, rows, "42", (day + timedelta(days=75)).isoformat(), ["0"])
        comparison, = complete["comparisons"]
        self.assertEqual((comparison["days"], comparison["counts"], comparison["medians"]), (56, [5, 5], [20, 40]))

    def test_follower_history_uses_snapshot_date_and_uid_not_page_month_or_name(self):
        html = ('<p>数据采集时间为2019年2月1日11点</p><table>'
                '<tr><th>粉丝量</th><th>UP主</th><th>id</th></tr>'
                '<tr><td>10000</td><td>同名</td><td>425</td></tr>'
                '<tr><td>120</td><td>同名</td><td>42</td></tr></table>')
        result = follower_snapshot(html, "42", "https://leptc.github.io/bili/2019/01/all.html")
        self.assertEqual((result["date"], result["count"]), ("2019-02-01", 120))
        self.assertIsNone(follower_snapshot(html, "4", result["url"]))


class SelectedPostsTests(unittest.TestCase):
    def test_history_supplies_old_and_nearby_works_without_expanding_window(self):
        timeline = {str(month): f"2026-{month:02}-01" for month in range(1, 13)}
        inside, reference = selected_posts(timeline, "2026-10-01", "2026-11-22")
        self.assertEqual(inside, ["10", "11"])
        self.assertEqual(reference, ["9", "8", "7", "6", "3", "2", "1"])

    def test_outside_reference_failure_preserves_verified_window_at_intake(self):
        account = "https://space.bilibili.com/25150941"
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            args = Namespace(account=account, platform=[], niche=None, discovery=None,
                             review=None, folder=folder, material=[], output=folder)
            receipt = {"input": {"account_url": account}, "listing_window_complete": True,
                       "window_complete": True, "outside_for_comparison": ["archive"],
                       "detail_errors": {"archive": "原作详情暂不可用"}}
            for expected in (True, False):
                with self.subTest(window_complete=expected):
                    receipt["window_complete"] = expected
                    (folder / "公开采集回执.json").write_text(json.dumps(receipt), encoding="utf-8")
                    intake = start(args, root, source_key, load_files, resume_route="bilibili_public")
                    self.assertEqual(intake["window_complete"], expected)


class SeriesPostsTests(unittest.TestCase):
    def test_null_archive_for_empty_series_preserves_following_collection(self):
        mid = '67079745'
        catalog = {'items_lists': {'page': {'total': 2}, 'series_list': [
            {'meta': {'mid': int(mid), 'name': '空系列', 'series_id': 1, 'total': 0}},
            {'meta': {'mid': int(mid), 'name': '有投稿', 'series_id': 2, 'total': 1}},
        ]}}
        empty = {'archives': None, 'page': {'total': 0}}
        post = {'bvid': 'BV1Lns36REYL', 'pubdate': 1794651851, 'title': '第一期'}
        receipt = {'pages': [], 'catalog_pages': []}
        seen = {}
        with patch('bilibili_public.public_get', side_effect=[
            (catalog, 'catalog'), (empty, 'empty'), ({'archives': [post]}, 'full')
        ]):
            series_posts(mid, receipt, seen)
        self.assertEqual(seen, {post['bvid']: '2026-11-14'})
        self.assertEqual([p['new_ids'] for p in receipt['pages']], [0, 1])
        group, = receipt["collections"]
        self.assertEqual(group["name"], "有投稿")
        self.assertTrue(group["complete"])
        self.assertEqual(group["members"], [{"id": post["bvid"], "day": "2026-11-14", "title": "第一期"}])

    def test_catalogue_references_keep_series_order_and_select_missing_years(self):
        dates = {"early": "2018-06-11", "middle": "2020-05-12", "recent": "2026-11-12",
                 "a": "2026-09-01", "b": "2026-09-05", "c": "2026-09-08"}
        series = {"name": "实地系列", "kind": "season", "id": 8, "complete": True,
                  "url": "https://space.bilibili.com/42/lists/8?type=season",
                  "members": [{"id": pid, "day": dates[pid], "title": pid} for pid in "abc"]}
        followup, bridge = collection_references([series], dates, ["recent"], ["early"], "2026-10-25")
        self.assertIs(followup, series)
        self.assertEqual(bridge, ["middle"])
        verified = {pid: {"url": f"https://www.bilibili.com/video/{pid}/", "published_at": dates[pid]}
                    for pid in ("a", "c", "middle")}
        result = catalog_evidence({"collections": [series], "followup_collection": followup,
                                   "year_reference_ids": bridge}, verified)
        self.assertEqual(result["followup"]["works"], [verified["a"]["url"], verified["c"]["url"]])
        self.assertEqual(result["followup"]["catalog_items"], 3)
        self.assertEqual(result["year_works"], [verified["middle"]["url"]])


class SeriesComparisonTests(unittest.TestCase):
    def test_shared_slogan_does_not_beat_same_series_adjacent_episodes(self):
        from bilibili_public import series_comparison
        def post(pid, title, day, views):
            return dict(post_id=pid, title=title, published_at=f"2026-11-{day:02d}",
                        collected_at="2026-11-19", views=str(views), within_30_days="True",
                        type="video", account_id="1")
        posts = [post("start", "《连载甲》到底讲了啥【一】", 1, 9000),
                 post("a", "阵法为何失灵？《连载甲》到底讲了啥【五】", 5, 8000),
                 post("b", "琴声去哪了？《连载甲》到底讲了啥【六】", 6, 4000),
                 post("end", "《连载甲》到底讲了啥【七：全结局】", 7, 2000),
                 post("other", "《另一个游戏》到底讲了啥【二】", 6, 100)]
        self.assertEqual(series_comparison(posts)["post_ids"], ["a", "b"])
        self.assertFalse(series_comparison([posts[1], posts[-1]]))
        self.assertFalse(series_comparison([posts[1], {**posts[2], "account_id":"2"}]))
        self.assertFalse(series_comparison([posts[1], {**posts[2], "views":""}]))

    def test_slogan_alone_cannot_select_two_games_in_the_live_or_imported_fallback(self):
        from bilibili_public import work_comparison
        common = dict(type="video", published_at="2026-11-10", collected_at="2026-11-19",
                      within_30_days=True, account_id="1")
        a = dict(common, post_id="a", title="《黑风城》到底讲了啥", views="200")
        b = dict(common, post_id="b", title="《青石镇》到底讲了啥", views="100")
        self.assertEqual(work_comparison([a, b]), {})
        self.assertEqual(work_comparison([a, {**b, "title": "《黑风城》的城门由来"}])["post_ids"], ["a","b"])
