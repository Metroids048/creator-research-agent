import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import load_comments, load_posts
from x_public import collect


class XPublicTests(unittest.TestCase):
    def test_formal_collection_binds_direct_replies_across_cursor_pages(self):
        author = {"screen_name": "fixture", "id": "9"}
        timestamp = int(datetime(2026, 11, 20, tzinfo=timezone.utc).timestamp())
        original = {"id": "900", "author": author, "url": "https://x.com/fixture/status/900",
                    "created_timestamp": timestamp, "text": "Original post"}
        reply = {"id": "901", "author": {"screen_name": "reader", "id": "8"},
                 "url": "https://x.com/reader/status/901", "text": "A direct reply",
                 "replying_to": {"status": "900", "screen_name": "fixture"}, "created_timestamp": timestamp}
        another = {**reply, "id": "902", "url": "https://x.com/reader/status/902"}
        wrong = {**reply, "id": "903", "url": "https://x.com/reader/status/903",
                 "replying_to": {"status": "800", "screen_name": "fixture"}}
        wrong_url = {**reply, "id": "904", "url": "https://example.com/reader/status/904"}
        profile = "https://api.fxtwitter.com/2/profile/fixture"
        conversation = "https://api.fxtwitter.com/2/conversation/900?ranking_mode=likes"
        responses = {
            profile: {"code": 200, "user": author},
            profile + "/statuses": {"code": 200, "results": [original], "cursor": None},
            conversation: {"code": 200, "status": original, "replies": [reply, wrong, wrong_url],
                           "cursor": {"bottom": "second"}},
            conversation + "&cursor=second": {"code": 200, "status": original, "replies": [reply, another],
                                               "cursor": None},
        }
        intake = {"account_url": "https://x.com/fixture", "requested_window": ["2026-11-01", "2026-11-25"]}
        with TemporaryDirectory() as folder, patch("x_public.fetch", side_effect=lambda url: json.dumps(responses[url])):
            output = Path(folder)
            collect(intake, output)
            comments, unlinked = load_comments(output, load_posts(output))
            self.assertEqual(unlinked, 0)
            self.assertEqual({(row["post_id"], row["comment_id"]) for row in comments}, {("900", "901"), ("900", "902")})
            receipt = json.loads((output / "公开采集回执.json").read_text())
            self.assertEqual([page["added"] for page in receipt["comment_pages"]], [1, 1])
            self.assertFalse(receipt["window_complete"])
