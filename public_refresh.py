"""Merge date-bounded evidence from first-party browser page reads."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

BEIJING = timezone(timedelta(hours=8))
ACCOUNTS = {"www.douyin.com": ("抖音", "99840012512"),
            "www.bilibili.com": ("B站", "316183842"),
            "space.bilibili.com": ("B站", "316183842")}


def parse_date(value):
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def add_command(commands):
    command = commands.add_parser("refresh", help="技术爬爬虾原窗口公开页面复测")
    command.add_argument("--baseline", type=Path, required=True)
    command.add_argument("--catalog", type=Path, required=True)
    command.add_argument("--capture", type=Path, action="append", required=True)
    command.add_argument("--question", required=True)
    command.add_argument("--start", type=parse_date, required=True)
    command.add_argument("--end", type=parse_date, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(run=refresh)


def from_timestamp(value):
    return datetime.fromtimestamp(value, BEIJING) if value else None


def within(stamp, start, end):
    return start <= stamp <= end if stamp is not None else None


def key(row):
    return tuple(str(row[field]) for field in ("platform", "account_id", "post_id"))


def comment_key(row):
    return (*key(row), str(row["comment_id"]))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, body):
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def refresh(args):
    from agent import evidence_id, render_coverage, summarize

    if not args.start.tzinfo or not args.end.tzinfo or args.start > args.end:
        raise ValueError("采集窗口需要有效的时区、开始和结束时间。")
    original = load(args.baseline)
    old = load(args.catalog)
    posts = {key(row): row for row in original["posts"]}
    for row in old["posts"]:
        k = key(row)
        if k[:2] not in ACCOUNTS.values() or k in posts:
            continue
        posts[k] = {field: str(value) if value is not None else "" for field, value in row.items()}
        posts[k].update(evidence_id=evidence_id("P", k), sources=[{"capture": str(args.catalog)}])
    for row in posts.values():
        if row.get("within_30_days") or not row.get("published_at"):
            continue
        stamp = parse_date(row["published_at"])
        if stamp.tzinfo:
            row["within_30_days"] = str(within(stamp, args.start, args.end))
    comments = {comment_key(row): row for row in original["comments"]}
    old_posts, old_comments = set(posts), set(comments)
    receipts, inputs = [], []
    for path in (args.baseline, args.catalog, *args.capture):
        inputs.append({"file": str(path.resolve()), "sha256": sha256(path.read_bytes()).hexdigest()})
    for capture in args.capture:
        for name, page in load(capture).items():
            origin = urlsplit(page["url"])
            platform, account_id = ACCOUNTS.get(origin.hostname, (None, None))
            if platform is None:
                continue
            if origin.hostname == "space.bilibili.com" and origin.path.split("/")[1] != account_id:
                raise ValueError("B站投稿页与原账号不一致。")
            post_id = origin.path.strip("/").split("/")[-1] if origin.path.startswith("/video/") else None
            page_key = (platform, account_id, post_id)
            for index, response in enumerate(page["responses"]):
                items, replies = response.get("items", []), response.get("comments", [])
                receipt = {field: response.get(field) for field in ("path", "http", "code", "cursor", "has_more", "page")}
                reference = {"capture": str(capture.resolve()), "page": name, "response_index": index,
                             "url": page["url"], "observed_at": page["checked_at"]}
                dates = [row["created"] for row in items if row.get("created") and not row.get("pinned")]
                receipt.update(reference, platform=platform, item_rows=len(items), comment_rows=len(replies),
                               payload_available=response.get("payload_available", True),
                               earliest=from_timestamp(min(dates)).isoformat() if dates else None,
                               latest=from_timestamp(max(dates)).isoformat() if dates else None,
                               ordered=all(a >= b for a, b in zip(dates, dates[1:])) if dates else None)
                receipts.append(receipt)
                for row in items:
                    k = (platform, account_id, str(row["id"]))
                    stamp = from_timestamp(row.get("created"))
                    if k not in posts and row.get("id"):
                        url = (f"https://www.bilibili.com/video/{k[2]}/" if platform == "B站"
                               else f"https://www.douyin.com/video/{k[2]}")
                        posts[k] = dict(platform=platform, account_id=account_id, post_id=k[2], url=url,
                                        title=row.get("title") or "", published_at=stamp.isoformat() if stamp else "",
                                        within_30_days=str(within(stamp, args.start, args.end)) if stamp else "",
                                        evidence_id=evidence_id("P", k), text_coverage="title_only",
                                        collected_at=page["checked_at"], sources=[])
                    if k in posts:
                        posts[k]["sources"].append(reference)
                if replies and page_key not in posts:
                    raise ValueError(f"评论无法关联到同账号的作品：{page['url']}")
                for row in replies:
                    cid, body = str(row["id"]), (row.get("text") or "").strip()
                    if not body:
                        continue
                    ck = (*page_key, cid)
                    stamp = from_timestamp(row.get("created"))
                    comment = comments.get(ck)
                    if comment and (comment.get("text") or "").strip():
                        continue
                    comments[ck] = dict(platform=platform, account_id=account_id, post_id=post_id, comment_id=cid,
                                        evidence_id=evidence_id("C", ck), post_evidence_id=posts[page_key]["evidence_id"],
                                        text=body, published_at=stamp.isoformat() if stamp else None,
                                        within_window=within(stamp, args.start, args.end),
                                        parent_id=str(row["parent_id"]) if row.get("parent_id") not in (None, "", 0, "0") else None,
                                        collected_at=page["checked_at"], source=reference,
                                        sampling="匿名第一方页面可见样本")
    new = [p for k, p in posts.items() if k not in old_posts]
    new_comments = [c for k, c in comments.items() if k not in old_comments]
    browsers = sorted({r["platform"] for r in receipts})
    delta = {}
    for p in browsers:
        works = [x for x in new if x["platform"] == p]
        lines = [x for x in new_comments if x["platform"] == p]
        delta[p] = {"new_posts": len(works), "new_posts_in_window": sum(x["within_30_days"] == "True" for x in works),
                    "new_posts_outside_window": sum(x["within_30_days"] == "False" for x in works),
                    "new_posts_unknown_window": sum(not x["within_30_days"] for x in works),
                    "new_full_bodies": 0, "new_comments": len(lines),
                    "new_comments_in_window": sum(x["within_window"] is True for x in lines),
                    "new_comments_outside_window": sum(x["within_window"] is False for x in lines),
                    "new_comments_unknown_window": sum(x["within_window"] is None for x in lines),
                    "new_replies_in_window": sum(x["within_window"] is True and bool(x["parent_id"]) for x in lines),
                    "new_comments_by_post": dict(Counter(x["post_id"] for x in lines if x["within_window"] is True))}
    coverage = summarize(posts, list(comments.values()))
    evidence = dict(original, question=args.question, window={"start": args.start.isoformat(), "end": args.end.isoformat()},
                    sources=inputs, coverage=coverage, live_delta=delta, pagination=receipts,
                    posts=list(posts.values()), comments=list(comments.values()))
    args.output.mkdir(parents=True, exist_ok=False)
    write(args.output / "证据册.json", evidence)
    write(args.output / "分页与净增量.json", {"window": evidence["window"], "delta": delta, "receipts": receipts})
    (args.output / "覆盖.md").write_text(render_coverage(coverage, args.question, original["comments_unlinked"], set()),
                                       encoding="utf-8")
    prompt_dir = Path(__file__).with_name("prompts")
    prompt = "\n\n".join(path.read_text(encoding="utf-8") for path in sorted(prompt_dir.glob("*.md")))
    (args.output / "研究提示.md").write_text(f"用户问题 · {args.question}\n\n{prompt}", encoding="utf-8")
    print(json.dumps(delta, ensure_ascii=False))
