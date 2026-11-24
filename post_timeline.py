"""Join public X archive IDs to verified post details and compare a creator's ordinary posts."""

import argparse
from calendar import monthrange
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from posting_series import WEEK, monday, weeks_in


TIMELINE_FILE = "逐帖时间线.json"
FORMS = {"article": "长文", "quote": "引用帖", "note": "长文字帖", "post": "短帖"}


def format_views(value):
    return f"{value:,.1f}".removesuffix(".0")


def valid_public_url(value):
    url = urlsplit(value)
    return (url.scheme == "https" and url.hostname and url.netloc == url.hostname
            and not re.search(r"[\s()<>]", value))


def read_timeline(path, account_url, account_id, identify_account):
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        start, end = map(date.fromisoformat, data["window"])
        seen = date.fromisoformat(data["observed_on"])
        local = ZoneInfo(data["timezone"])
        account = identify_account(account_url)
        if not (start <= end <= seen and data["account_id"] == account_id
                and identify_account(data["account_url"]) == account
                and all(valid_public_url(data[key]) for key in ("archive_url", "detail_url"))):
            raise ValueError
        ids = set()
        for row in data["posts"]:
            published = datetime.fromisoformat(row["published_at"])
            views = row["views"]
            if (published.utcoffset() is None or not start <= published.astimezone(local).date() <= end
                    or row["form"] not in FORMS or (views is not None and (type(views) is not int or views < 0))
                    or not valid_public_url(row["url"]) or row["id"] in ids):
                raise ValueError
            owner, leaf = row["url"].rsplit("/status/", 1)
            if leaf != row["id"] or not leaf.isascii() or not leaf.isdecimal() or identify_account(owner) != account:
                raise ValueError
            ids.add(row["id"])
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("逐帖时间线的账号归属、原帖、形式、时间或浏览数无效。") from exc
    return data


def timeline_evidence(data, winner, weekly):
    start, end = map(date.fromisoformat, data["window"])
    local = ZoneInfo(data["timezone"])
    timed = [(datetime.fromisoformat(row["published_at"]).astimezone(timezone.utc), row)
             for row in data["posts"]]
    scope = [
        f"逐帖数据采用 [公开归档]({data['archive_url']}) 提供的原帖清单，并用 "
        f"[公开帖文详情]({data['detail_url']}) 核对时间、形式和浏览量。归档样本核查窗口为 {start} 至 {end}"
        f"（{local.key}），共 {len(timed)} 条主帖，累计浏览快照取于 {data['observed_on']}。"
    ]
    result = {"scope": scope}
    cut = next((stamp for stamp, row in timed if winner and winner["id"] == row["id"]), None)
    if cut is None:
        scope.append("逐帖数据未找到正文代表作，无法用同一作品划定前后窗口。")
        return result

    pivot = monday(cut.astimezone(local).date())
    pairs = min(8, (pivot - start).days // 7, (end - pivot - timedelta(days=6)).days // 7)
    if pairs < 2:
        scope.append("代表作前后各不足两个完整周，逐帖数据无法支持对称的浏览比较。")
        return result
    left, right = pivot - pairs * WEEK, pivot + (pairs + 1) * WEEK - timedelta(days=1)
    preceding, following = cut - pairs * WEEK, cut + pairs * WEEK
    before = [row for stamp, row in timed if preceding <= stamp < cut]
    after = [row for stamp, row in timed if cut <= stamp < following and row["id"] != winner["id"]]
    since, middle, until = (stamp.isoformat(sep=" ", timespec="seconds").removesuffix("+00:00")
                            for stamp in (preceding, cut, following))
    scope.append(
        f"浏览比较以 {middle} UTC 的发帖时刻为界，前段从 {since} UTC 起，"
        f"后段截至 {until} UTC（不含）。只剔除代表作，同周其他主帖按发布时间入组。"
        "累计数受作品上线时长影响，前后差异只描述观察到的结果。"
    )
    if weekly:
        control = {date.fromisoformat(row["week_start"]): row["count"] for row in weekly["weeks"]}
        control_start, control_end = map(date.fromisoformat, weekly["window"])
        counts = Counter(monday(stamp.astimezone(local).date()) for stamp, _ in timed)
        comparison = [
            {"week_start": str(day), "posts": counts[day], "published_count": control[day]}
            for day in weeks_in(left, right)
            if control_start <= day and day + timedelta(days=6) <= control_end
        ]
        result["weekly_cross_check"] = comparison
        mismatch = [row for row in comparison if row["posts"] != row["published_count"]]
        if comparison:
            verdict = (f"有 {len(mismatch)} 周的条数不同" if mismatch else "可比周的条数逐周一致")
            scope.append(
                f"用 [公开周计数]({weekly['source_url']}) 交叉检查了 {len(comparison)} 个可比周，{verdict}。"
                "周计数用于核查覆盖，浏览中位数只用已核逐帖样本。"
            )

    sources = f" [原帖归档]({data['archive_url']}) · [逐帖浏览来源]({data['detail_url']})"
    stats = {}
    for key, exclude_articles in (("main_posts", False), ("non_articles", True)):
        groups = [[row for row in group if not exclude_articles or row["form"] != "article"]
                  for group in (before, after)]
        measured = [[row["views"] for row in group if row["views"] is not None] for group in groups]
        stats[key] = {
            "totals": list(map(len, groups)), "measured": list(map(len, measured)),
            "medians": [median(values) if values else None for values in measured],
        }
        if any(len(values) < 3 for values in measured):
            if not exclude_articles:
                scope.append("前后至少一段的有效浏览快照少于三条，未据此判断普通帖浏览变化。")
            continue
        a, b = stats[key]["medians"]
        def coverage(i):
            m, n = len(measured[i]), len(groups[i])
            return f"{m} 条" if m == n else f"{n} 条中有 {m} 条取得浏览量"
        if a == b:
            comparison_line = f"累计浏览中位数前后都是 {format_views(a)}"
        else:
            direction = "升到" if a < b else "降到"
            multiple = f"{b / a:.2f}".rstrip("0").rstrip(".") if a and b else None
            change = f"，约为之前的 {multiple} 倍" if multiple else ""
            comparison_line = f"累计浏览中位数从 {format_views(a)} {direction} {format_views(b)}{change}"
        counts = f"（前 {coverage(0)}，后 {coverage(1)}）"
        if not exclude_articles:
            result["lead"] = (f"以这篇作品发出的时间为界，前后各看 {pairs * 7} 天。"
                              f"只算同期的其他主帖。单帖{comparison_line}{counts}。{sources}")
        else:
            result["followup"] = f"同一段时间里，如果只看非长文帖，{comparison_line}{counts}。"
    result.update(stats=stats, pairs=pairs, focal_id=winner["id"],
                  before_formats=dict(Counter(row["form"] for row in before)),
                  after_formats=dict(Counter(row["form"] for row in after)))
    if result.get("lead"):
        result.update(view_distribution(timed, cut, winner["id"], start, end, local, sources))
    return result


def view_distribution(timed, cut, focal_id, start, end, local, sources):
    measured = [row for _, row in timed if row["views"] is not None]
    ranked = sorted((row["views"] for row in measured), reverse=True)
    total = sum(ranked)
    rows = []
    weekly = {}
    works = []
    for stamp, row in timed:
        day = stamp.astimezone(local).date()
        work = {"date": str(day), "form": FORMS[row["form"]], "url": row["url"],
                "views": row["views"], "featured": row["id"] == focal_id}
        weekly.setdefault(monday(day), []).append(work)
        if work["views"] is not None:
            works.append(work)
    weekly_peaks = []
    for week in weeks_in(start, end):
        if week < start or week + timedelta(days=6) > end:
            continue
        posts = weekly.get(week, [])
        observed = [row for row in posts if row["views"] is not None]
        peak = max(observed, key=lambda row: row["views"], default={"views": None})
        weekly_peaks.append({**peak, "week_start": str(week), "posts": len(posts), "measured": len(observed)})
    info = {"weekly_peaks": weekly_peaks} if any(row["measured"] for row in weekly_peaks) else {}
    if len(works) >= 6:
        ordered = sorted(works, key=lambda row: (row["views"], row["date"], row["url"]))
        info["extremes"] = {"high": ordered[:-4:-1], "low": ordered[:3]}
    if total and len(measured) >= 5:
        focal = next((row["views"] for row in measured if row["id"] == focal_id), None)
        top = [(size, sum(ranked[:size]) / total) for size in (5, 20) if size * 2 <= len(ranked)]
        info["concentration"] = {"measured": len(ranked), "focal_share": focal / total if focal is not None else None}
        pieces = [f"浏览最高的 {size} 条占 {share:.1%}" for size, share in top]
        if focal is not None:
            pieces.insert(0, f"单是代表作就占 {focal / total:.1%}")
        if pieces:
            coverage = f"其中 {len(ranked)} 条查得到浏览量，" if len(ranked) < len(timed) else ""
            rows.append(f"从 {start} 到 {end} 共查了 {len(timed)} 条主帖。{coverage}累计浏览合计 {total:,}。"
                        f"{'，'.join(pieces)}。{sources}")

    groups = {}
    for stamp, row in timed:
        day = stamp.astimezone(local).date()
        first = day.replace(day=1)
        last = day.replace(day=monthrange(day.year, day.month)[1])
        if start <= first and last <= end and row["id"] != focal_id:
            groups.setdefault(str(first)[:7], []).append(row["views"])
    monthly = []
    month = cut.astimezone(local).date().replace(day=1)
    following = (month + timedelta(days=32)).replace(day=1)
    for label, values in sorted(groups.items()):
        observed = [value for value in values if value is not None]
        if len(observed) >= 3:
            monthly.append({"month": label, "median": median(observed), "measured": len(observed),
                            "total": len(values), "event": label == str(month)[:7]})
    by_month = {row["month"]: row for row in monthly}
    primary, next_month = by_month.get(str(month)[:7]), by_month.get(str(following)[:7])
    if primary and next_month and primary["median"]:
        change = next_month["median"] / primary["median"] - 1
        info["month_change"] = change
        direction = "少" if change < 0 else "多"
        label = f"比上月{direction} {abs(change):.1%}" if change else "与上月持平"
        rows.append(
            f"只看同期其他主帖，{primary['month']} 的单帖累计浏览中位数是 "
            f"{format_views(primary['median'])}（{primary['measured']} 条）。到了 {next_month['month']}，"
            f"这个数是 {format_views(next_month['median'])}（{next_month['measured']} 条），{label}。"
            f"这里按整月分组，所有浏览量在同一天记录。{sources}"
        )
    if len(monthly) >= 2:
        info["monthly"] = monthly
    return {"distribution": info, "distribution_rows": rows}


def join_x_details(archive, details, handle, account_id, start, end, zone):
    rows, rejects = [], []
    for entry in archive:
        archived = datetime.fromisoformat(entry["time"].replace("Z", "+00:00"))
        if archived.utcoffset() is None:
            raise ValueError("归档发帖时间缺少时区。")
        if not start <= archived.astimezone(zone).date() <= end:
            continue
        pid = entry["id"]
        post_url = f"https://x.com/{handle}/status/{pid}"
        if not re.fullmatch(r"[0-9]+", pid) or entry["url"].casefold() != post_url.casefold():
            raise ValueError("归档行的账号链接或帖子 ID 不匹配。")
        path = details / f"{pid}.json"
        if not path.is_file():
            raise ValueError(f"归档帖子缺少详情回包：{pid}")
        data = json.loads(path.read_bytes())
        post = data.get("tweet")
        if data.get("code") != 200 or not post:
            raise ValueError(f"未能核实归档帖子详情：{pid}")
        author = post["author"]
        published = datetime.fromtimestamp(post["created_timestamp"], timezone.utc)
        if (post["id"] != pid or post["url"].casefold() != post_url.casefold()
                or author["screen_name"].casefold() != handle.casefold() or author["id"] != account_id
                or published != archived):
            raise ValueError(f"归档和详情的发帖人、作品或发布时间不一致：{pid}")
        if post.get("replying_to_status") or post.get("replying_to") or post.get("reposted_by"):
            reason = "repost" if post.get("reposted_by") else "reply"
            rejects.append({"id": pid, "reason": reason})
            continue
        form = ("article" if post.get("article") else "quote" if post.get("quote") else
                "note" if post.get("is_note_tweet") else "post")
        views = post.get("views")
        rows.append({"id": pid, "url": post_url, "published_at": published.isoformat(), "form": form,
                     "views": views if type(views) is int and views > 0 else None})
    return sorted(rows, key=lambda row: (row["published_at"], row["id"])), rejects


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("details", type=Path)
    parser.add_argument("--archive-url", required=True)
    parser.add_argument("--handle", required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--observed-on", required=True, type=date.fromisoformat)
    parser.add_argument("--timezone", required=True, type=ZoneInfo)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not (re.fullmatch(r"[A-Za-z0-9_]+", args.handle) and args.account_id.isdecimal()
            and args.start <= args.end <= args.observed_on and valid_public_url(args.archive_url)):
        parser.error("请核对账号、公开归档链接、核查起止日和详情快照日。")
    archived = args.archive.read_bytes()
    posts, rejects = join_x_details(json.loads(archived), args.details, args.handle, args.account_id,
                                    args.start, args.end, args.timezone)
    ids = [row["id"] for row in [*posts, *rejects]]
    if not ids or len(set(ids)) != len(ids):
        parser.error("窗口内没有可核作品或归档有重复的帖子 ID。")
    result = {
        "account_url": f"https://x.com/{args.handle}", "account_id": args.account_id,
        "archive_url": args.archive_url, "archive_sha256": sha256(archived).hexdigest(),
        "detail_url": "https://github.com/FxEmbed/FxEmbed",
        "detail_hashes": {pid: sha256((args.details / f"{pid}.json").read_bytes()).hexdigest() for pid in sorted(ids)},
        "window": [str(args.start), str(args.end)], "observed_on": str(args.observed_on),
        "timezone": args.timezone.key, "posts": posts, "excluded": rejects,
    }
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
