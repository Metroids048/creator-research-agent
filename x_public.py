"""Collect an X profile and public timeline through the project's existing FxEmbed source."""

from datetime import datetime, timedelta, timezone
import json
import re
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from bilibili_public import BEIJING, csv_write
from youtube_public import fetch


BASE = "https://api.fxtwitter.com/2/profile"
CONVERSATION = "https://api.fxtwitter.com/2/conversation"
UPSTREAM = "https://github.com/FxEmbed/FxEmbed"
DEFAULT_TIMEZONE = "Asia/Shanghai"
METRICS = {"views": "views", "likes": "likes", "replies": "comments",
           "reposts": "shares", "bookmarks": "saves", "quotes": "quotes"}


def number(value):
    return value if type(value) is int and value >= 0 else None


def matches_account(profile, handle, account=None):
    return (isinstance(profile, dict) and str(profile.get("screen_name", "")).casefold() == handle
            and bool(re.fullmatch(r"[0-9]+", str(profile.get("id", ""))))
            and (account is None or str(profile.get("id")) == account))


def post_row(item, handle, account, observed, source):
    if not isinstance(item, dict):
        return None
    author = item.get("author") or {}
    if not isinstance(author, dict) or not isinstance(item.get("url"), str):
        return None
    author_handle = str(author.get("screen_name", "")).casefold()
    is_owner = matches_account(author, handle, account)
    is_repost = matches_account(item.get("reposted_by") or {}, handle, account)
    identifier = str(item.get("id", ""))
    url = urlsplit(item.get("url") or "")
    if (not (is_owner or is_repost) or not re.fullmatch(r"[0-9]+", identifier)
            or not re.fullmatch(r"[a-z0-9_]+", author_handle)
            or (url.scheme, url.netloc, url.path.casefold()) not in {
                ("https", host, f"/{author_handle}/status/{identifier}") for host in ("x.com", "twitter.com")
            }):
        return None
    timestamp = number(item.get("created_timestamp"))
    try:
        published = datetime.fromtimestamp(timestamp, timezone.utc) if timestamp is not None else None
    except (OverflowError, OSError, ValueError):
        published = None
    if published and published > observed:
        published = None
    body = item.get("text") if isinstance(item.get("text"), str) else ""
    kind = ("repost" if is_repost else "reply" if item.get("replying_to_status") or item.get("replying_to")
            else "article" if item.get("article") else "quote" if item.get("quote")
            else "note" if item.get("is_note_tweet") else "post")
    return {
        "platform": "X", "account_id": account, "post_id": identifier,
        "publisher_id": str(author.get("id") or ""), "publisher_handle": author_handle,
        "url": f"https://x.com/{author_handle}/status/{identifier}", "type": kind, "is_repost": is_repost,
        "title": " ".join(body.split())[:110] or f"原帖 {identifier}", "description": body,
        "published_at": published.isoformat() if published else None, "collected_at": observed.isoformat(),
        "source_url": source, **{label: number(item.get(key)) for key, label in METRICS.items()},
    }


def collect_comments(posts, handle, account, observed, output, receipt):
    from creator_workflow import save

    samples = {}
    pages = receipt["comment_pages"] = []
    for post in posts:
        pid = post["post_id"]
        cursor, seen = None, set()
        for page in range(1, 3):
            query = {"ranking_mode": "likes"}
            if cursor:
                query["cursor"] = cursor
            url = f"{CONVERSATION}/{pid}?{urlencode(query)}"
            trace = {"post_id": pid, "page": page, "source": url, "cursor_in": cursor}
            pages.append(trace)
            try:
                payload = json.loads(fetch(url))
                if not isinstance(payload, dict):
                    raise ValueError("FxEmbed 评论回包格式无效。")
                status = payload.get("status")
                replies = payload.get("replies")
                if (payload.get("code") != 200 or not isinstance(status, dict)
                        or str(status.get("id")) != pid or not matches_account(status.get("author"), handle, account)
                        or not isinstance(replies, list)):
                    raise ValueError(f"FxEmbed 评论回包未绑定原帖（服务码 {payload.get('code')}）。")
            except (OSError, ValueError) as exc:
                trace.update(http_status=getattr(exc, "code", None), stop=str(exc))
                break
            save(output / f"FxEmbed评论-{pid}-{page}.json", payload)
            added = 0
            for item in replies:
                if not isinstance(item, dict) or not isinstance(item.get("replying_to"), dict):
                    continue
                author = item.get("author")
                if not isinstance(author, dict) or str(item["replying_to"].get("status")) != pid:
                    continue
                author_handle = str(author.get("screen_name", "")).casefold()
                reply = post_row(item, author_handle, None, observed, url)
                if not reply or not reply["description"].strip() or (pid, reply["post_id"]) in samples:
                    continue
                samples[pid, reply["post_id"]] = {
                    "platform": "X", "account_id": account, "post_id": pid, "post_url": post["url"],
                    "comment_id": reply["post_id"], "comment_url": reply["url"], "text": reply["description"],
                    "likes": reply["likes"], "published_at": reply["published_at"],
                    "sample_method": "FxEmbed 公开热度顺序的一级回复样本",
                }
                added += 1
            seen.add(cursor)
            cursor = (payload.get("cursor") or {}).get("bottom")
            trace.update(http_status=200, received=len(replies), added=added, cursor_out=cursor,
                         post_reply_metric=number(status.get("replies")),
                         original_video_count=len((status.get("media") or {}).get("videos") or []),
                         quoted_video_count=len(((status.get("quote") or {}).get("media") or {}).get("videos") or []))
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                break
    if samples:
        csv_write(output / "评论样本.csv", samples.values(), list(next(iter(samples.values()))))
    return len(samples)


def collect(intake, output):
    from creator_workflow import save

    homepage = intake["account_url"]
    handle = urlsplit(homepage).path.strip("/").casefold()
    profile_url = f"{BASE}/{handle}"
    observed = datetime.now(BEIJING)
    local = ZoneInfo(intake.get("requested_timezone") or DEFAULT_TIMEZONE)
    today = observed.astimezone(local).date()
    window = intake.get("requested_window") or [(today - timedelta(days=29)).isoformat(), today.isoformat()]
    output.mkdir(parents=True, exist_ok=True)
    pages, posts = [], {}
    receipt = {"input": intake, "homepage": homepage, "upstream": UPSTREAM, "collected_at": observed.isoformat(),
               "window_beijing": window if local.key == DEFAULT_TIMEZONE else None, "requested_local_window": window,
               "window_complete": False, "pages": pages}
    receipt_path = output / "公开采集回执.json"
    try:
        data = json.loads(fetch(profile_url))
        profile = data.get("user") or {}
        if data.get("code") != 200 or not matches_account(profile, handle):
            raise ValueError("FxEmbed 回包未确认目标账号。")
    except (OSError, ValueError) as exc:
        receipt["stop"] = {"reason": str(exc), "source": profile_url, "http_status": getattr(exc, "code", None)}
        save(receipt_path, receipt)
        raise
    account = str(profile["id"])
    receipt["profiles"] = [{"account_id": account, "url": homepage, "name": profile.get("name") or handle,
                            "followers": number(profile.get("followers")), "observed_on": observed.date().isoformat(),
                            "source_url": profile_url, "bio": profile.get("description")}]
    receipt["profile_post_count"] = number(profile.get("statuses"))
    save(output / "FxEmbed账号.json", data)
    cursor = None
    cursors = set()
    for page in range(1, 25):
        url = profile_url + "/statuses" + ("?" + urlencode({"cursor": cursor}) if cursor else "")
        result = {"page": page, "source": url, "cursor_in": cursor}
        pages.append(result)
        try:
            data = json.loads(fetch(url))
            items = data.get("results")
            if data.get("code") != 200 or not isinstance(items, list):
                raise ValueError(f"FxEmbed 返回非成功列表（服务码 {data.get('code')}）。")
        except (OSError, ValueError) as exc:
            result.update(http_status=getattr(exc, "code", None), stop=str(exc))
            break
        save(output / f"FxEmbed-{page}.json", data)
        next_cursor = (data.get("cursor") or {}).get("bottom")
        result.update(http_status=200, received=len(items), cursor_out=next_cursor)
        rows = [row for item in items if (row := post_row(item, handle, account, observed, url))]
        new = {row["post_id"]: row for row in rows if row["post_id"] not in posts}
        posts.update(new)
        result.update(bound=len(rows), added=len(new))
        if not new or not isinstance(next_cursor, str) or not next_cursor or next_cursor in cursors:
            result["stop"] = "本页没有新增可核帖，或服务未提供可前进的游标；全窗未核。"
            break
        cursors.add(next_cursor)
        cursor = next_cursor
    else:
        pages[-1]["stop"] = "达到本次 24 页公开取数上限；全窗未核。"
    originals = [row for row in posts.values() if not row["is_repost"]]
    inside = [row for row in originals if row["published_at"] and
              window[0] <= datetime.fromisoformat(row["published_at"]).astimezone(local).date().isoformat() <= window[1]]
    focus = urlsplit(intake.get("requested_work") or "").path.rsplit("/", 1)[-1]
    targets = sorted(inside, key=lambda row: (row["post_id"] == focus, row["published_at"]), reverse=True)[:3]
    comment_count = collect_comments(targets, handle, account, observed, output, receipt)
    receipt.update(verified_ids=list(posts), in_window_count=len(inside), linked_comment_count=comment_count,
                   comment_sample_posts=[row["post_id"] for row in targets],
                   coverage=f"FxEmbed 已核 {len(originals)} 条本人帖（含回复），原窗 {len(inside)} 条；"
                            f"另有 {len(posts) - len(originals)} 条转发和 {comment_count} 条一级评论样本，窗口全量待核。",
                   scope="FxEmbed 游标样本；主页总数含账号历史活动，浏览为原帖公开浏览计数。")
    save(receipt_path, receipt)
    if not originals:
        raise ValueError(f"FxEmbed 未取到目标账号本人的可核原帖，见 {receipt_path.name}。")
    csv_write(output / "全部已取条目.csv", posts.values(), list(next(iter(posts.values()))))
