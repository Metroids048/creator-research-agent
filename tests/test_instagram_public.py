from datetime import datetime, timezone
import unittest

from agent import source_key
from creator_workflow import work_key
from instagram_public import media_links, public_comments, public_details


class InstagramPublicTests(unittest.TestCase):
    def test_guest_shelf_accepts_target_prefix_and_rejects_other_accounts(self):
        links = ["https://www.instagram.com/layasthana/p/DAyO-uRt74N/",
                 "https://www.instagram.com/p/DAyO-uRt74N/",
                 "https://www.instagram.com/another/reel/DfkFAiqx86H/",
                 "https://www.instagram.com/layasthana/reel/DffEgJ1uaun/?source=profile"]
        self.assertEqual(media_links(links, "layasthana"), {
            "DAyO-uRt74N": ("p", links[0]),
            "DffEgJ1uaun": ("reel", links[3].partition("?")[0]),
        })

    def test_guest_detail_requires_identity_and_keeps_rounded_counts_unknown(self):
        data = {"canonical": "https://www.instagram.com/layasthana/p/DAyO-uRt74N/",
                "description": '80K likes, 346 comments - layasthana on October 6, 2024: "A painting." ',
                "time": "2024-10-06T13:47:38.000Z"}
        observed = datetime(2026, 11, 26, tzinfo=timezone.utc)
        detail = public_details(data, "layasthana", "DAyO-uRt74N", observed)
        self.assertEqual(detail["published_at"], "2024-10-06T13:47:38+00:00")
        self.assertEqual(detail["comments"], 346)
        self.assertIsNone(detail["likes"])
        self.assertEqual(public_details(data, "another", "DAyO-uRt74N", observed), {})
        self.assertEqual(public_details(data, "layasthana", "different", observed), {})
        self.assertIsNone(public_details({**data, "time": "2024-10-07T13:47:38Z"},
                                         "layasthana", "DAyO-uRt74N", observed)["published_at"])

    def test_exact_work_and_visible_comments_stay_on_the_same_original(self):
        key = "DfzqwIXSiES"
        standalone = f"https://www.instagram.com/p/{key}/"
        owner_link = f"https://www.instagram.com/layasthana/p/{key}/"
        self.assertEqual(work_key(owner_link, source_key), work_key(standalone, source_key))
        rows = [{"href": f"{standalone}c/123/", "text": " A reply. "},
                {"href": "https://www.instagram.com/p/different/c/456/", "text": "Another work."},
                {"href": "https://example.org/c/789/", "text": "Another service."},
                {"href": f"{owner_link}c/123/", "text": "Duplicate."},
                {"href": f"{standalone}c/999/", "text": " "}]
        self.assertEqual(public_comments(rows, key), [{"comment_id": "123", "text": "A reply.",
                                                      "published_at": None, "comment_url": f"{standalone}c/123/"}])
