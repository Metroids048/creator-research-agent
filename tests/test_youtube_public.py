"""Regression fixtures for same-topic selection and public source binding."""

from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch

from creator_workflow import CASE_BREAKOUT, CASE_HISTORY, case_summary, fill_case_assets, fill_timeline
import youtube_public
from youtube_public import project_sources, topic_comparison, watch_details


class YouTubeCaseTests(unittest.TestCase):
    def test_recent_question_uses_snapshot_days_and_excludes_historical_leader(self):
        posts = [
            {"post_id": "old", "published_at": "2022-04-21", "views": 8000000},
            {"post_id": "border", "published_at": "2026-10-26", "views": 300000},
            {"post_id": "recent", "published_at": "2026-11-17", "views": 100000},
        ]
        start, selected = youtube_public.research_scope(posts, date(2026, 11, 24), "分析近 30 天的作品")
        self.assertEqual(start, date(2026, 10, 26))
        self.assertEqual([row["post_id"] for row in selected], ["border", "recent"])
        self.assertEqual(youtube_public.research_scope(posts, date(2026, 11, 24), "梳理账号演变")[1], posts)

    def test_login_gate_is_not_misreported_as_an_identity_mismatch(self):
        post = {"url": "https://www.youtube.com/watch?v=testvideo11", "post_id": "testvideo11"}
        page = b'ytInitialPlayerResponse = {"playabilityStatus":{"status":"LOGIN_REQUIRED"}};'
        with patch("youtube_public.fetch", return_value=page):
            with self.assertRaisesRegex(ValueError, "LOGIN_REQUIRED"):
                watch_details(post, "expected-channel")

    def test_matching_description_does_not_prove_video_playback(self):
        post = {"url": "https://www.youtube.com/watch?v=testvideo11", "post_id": "testvideo11"}
        page = (b'ytInitialPlayerResponse = {"playabilityStatus":{"status":"LOGIN_REQUIRED"},'
                b'"videoDetails":{"channelId":"expected-channel","videoId":"testvideo11","shortDescription":"The author describes a pump."}};')
        with patch("youtube_public.fetch", return_value=page):
            detail = watch_details(post, "expected-channel")
            self.assertEqual(detail["description"], "The author describes a pump.")
            self.assertEqual(detail["playability_status"], "LOGIN_REQUIRED")
            with self.assertRaisesRegex(ValueError, "不符"):
                watch_details(post, "other-channel")

    def test_shorts_date_uses_matching_player_identity_and_source_timezone(self):
        page = (b'ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"},'
                b'"videoDetails":{"channelId":"owner","videoId":"oEV3FYaRULQ"},'
                b'"microformat":{"playerMicroformatRenderer":{"publishDate":"2022-11-28T10:02:46-08:00"}}};')
        with patch("youtube_public.fetch", return_value=page) as fetch:
            detail = youtube_public.shorts_details("oEV3FYaRULQ", "owner")
            fetch.assert_called_with("https://www.youtube.com/shorts/oEV3FYaRULQ")
            self.assertEqual(detail["published_at"], "2022-11-28T10:02:46-08:00")
            self.assertEqual(detail["playability_status"], "OK")
            with self.assertRaisesRegex(ValueError, "不符"):
                youtube_public.shorts_details("oEV3FYaRULQ", "other-channel")
            with self.assertRaisesRegex(ValueError, "不符"):
                youtube_public.shorts_details("testvideo11", "owner")

    def test_nearby_sequel_precedes_later_title_match(self):
        posts = [
            {"post_id": "first", "title": "The smallest home weather station", "published_at": "2020-07-05", "views": 10000},
            {"post_id": "sequel", "title": "Smallest home weather station: adding a display",
             "published_at": "2020-07-13", "views": 3400},
            {"post_id": "later", "title": "The smallest home weather station: installation",
             "published_at": "2021-02-15", "views": 2000},
        ]
        pair = topic_comparison(posts)
        self.assertEqual(pair["post_ids"], ["first", "sequel"])
        self.assertEqual(pair["context_post_ids"], ["later"])

    def test_project_site_alias_resolves_to_the_same_channel(self):
        homepage = "https://www.youtube.com/@circuits"
        project = "https://www.workbench.example/clock"
        posts = [
            {"post_id": "first", "url": "https://www.youtube.com/watch?v=first",
             "description": f"Kits and more: {project}"},
            {"post_id": "sequel", "url": "https://www.youtube.com/watch?v=sequel",
             "description": "Author's site: https://workbench.example"},
        ]
        pages = {
            "https://workbench.example": (
                b'<a href="https://www.youtube.com/oldname">Channel</a>'
                b'<h2><a href="/clock">Build a clock</a></h2>'
            ),
            "https://www.youtube.com/oldname/about": (
                b'ytInitialData = {"metadata":{"channelMetadataRenderer":{"externalId":"owner"}}};'
            ),
        }
        with patch("youtube_public.fetch", side_effect=pages.__getitem__):
            resources = project_sources(posts, homepage, [homepage], "owner")
            self.assertEqual(project_sources(posts, homepage, [homepage], "different-owner"), [])
        self.assertTrue(any("已核原作资料" in line and posts[0]["url"] in line and project in line for line in resources))
        self.assertTrue(any("已核账号资源 经营" in line and project in line for line in resources))

    def test_summary_uses_subscriber_captures_strictly_before_release(self):
        points = [
            {"date": "2020-05-01", "count": 2000, "kind": "公开统计", "url": "https://archive.example/1"},
            {"date": "2020-06-01", "count": 15000, "kind": "公开统计", "url": "https://archive.example/2"},
            {"date": "2020-07-05", "count": 22000, "kind": "公开统计", "url": "https://archive.example/3"},
        ]
        breakout = {
            "metric": "views", "metric_label": "观看", "format_label": "长视频", "snapshot_day": "2020-09-01",
            "cohort": [{"published_at": "2020-07-05T10:00:00+08:00", "value": 10000,
                        "url": "https://www.youtube.com/watch?v=first"}],
        }
        summary = case_summary(breakout, {}, {"followers": points}, platform="YouTube")
        self.assertTrue(summary.startswith("代表作发出前"))
        self.assertIn("**2,000**", summary)
        self.assertIn("**15,000**", summary)
        self.assertNotIn("22,000", summary)

    def test_only_recognized_cover_source_is_replaced(self):
        cover = {"source": "https://images.example/original.jpg", "report_path": "covers/original.jpg",
                 "post_url": "https://www.youtube.com/watch?v=first",
                 "embed": "![](<covers/original.jpg>)", "caption": "[首集](https://www.youtube.com/watch?v=first)的封面。"}
        draft = f"{cover['caption']}\n\n![原图]({cover['source']})\n\n## {CASE_BREAKOUT}\n\n![另一张](https://images.example/other.jpg)\n"
        saved = fill_case_assets(draft, {"auto_frames": [], "covers": [cover], "required_rows": {}}, (Path.cwd(),))
        self.assertEqual(saved.count(f"{cover['caption']}\n\n{cover['embed']}"), 1)
        self.assertNotIn(cover["source"], saved)
        self.assertIn("![另一张](https://images.example/other.jpg)", saved)

    def test_timeline_does_not_repeat_a_table_with_the_same_data_and_sources(self):
        row = "| 2020-05-01 | 2,000 | [公开统计](https://archive.example/1) |"
        official = ["| 时间 | 粉丝数 | 来源 |", "| --- | ---: | --- |", row]
        repeated = "\n".join(["| 日期 | 订阅者 | 来源 |", official[1], row.replace("公开统计", "频道归档")])
        distinct = repeated.replace("archive.example/1", "archive.example/2")
        draft = f"## {CASE_HISTORY}\n\n早期的作品。\n\n{repeated}\n\n{distinct}\n"
        saved = fill_timeline(draft, {}, {"history_rows": official})
        self.assertIn("\n".join(official), saved)
        self.assertNotIn(repeated, saved)
        self.assertIn(distinct, saved)
        self.assertIn("早期的作品。", saved)

    def test_growth_story_precedes_statistics_and_continues_after_them(self):
        draft = (f"## {CASE_HISTORY}\n\n他先做入门课。\n\n第一集让读者看见成品。\n\n"
                 "[[已核转折数据]]\n\n后来他把调试写成教程。\n")
        timeline = {"lead": "其他作品的公开播放中位数变化。", "before_formats": {}, "after_formats": {}}
        saved = fill_timeline(draft, timeline, {"history_rows": ["历史订阅快照"]})
        parts = ["他先做入门课。", "第一集让读者看见成品。", timeline["lead"],
                 "| 发帖形式", "后来他把调试写成教程。", "历史订阅快照"]
        self.assertEqual(sorted(parts, key=saved.index), parts)
        self.assertNotIn("[[已核转折数据]]", saved)
        no_data = fill_timeline(draft, {})
        self.assertNotIn("[[已核转折数据]]", no_data)
        self.assertIn("后来他把调试写成教程。", no_data)
        commented = draft.replace("[[已核转折数据]]", "<!-- [[已核转折数据]] -->")
        self.assertEqual(fill_timeline(commented, timeline, {"history_rows": ["历史订阅快照"]}), saved)
        self.assertEqual(fill_timeline(commented, {}), no_data)
