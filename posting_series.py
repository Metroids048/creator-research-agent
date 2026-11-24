"""Import sourced posting counts without inventing individual posts."""

import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


SERIES_FILE = "发帖周序列.json"
CAREER_FILE = "粉丝历史.json"
DAY = timedelta(days=1)
WEEK = timedelta(days=7)


def monday(day):
    return day - timedelta(days=day.weekday())


def weeks_in(start, end):
    return [monday(start) + WEEK * i for i in range((monday(end) - monday(start)).days // 7 + 1)]


def week_counts(daily, start, end):
    counts = dict.fromkeys(weeks_in(start, end), 0)
    for day, count in daily:
        counts[monday(day)] += count
    return counts


def read_series(path, account_url, identify_account):
    series = json.loads(path.read_text(encoding="utf-8"))
    try:
        start, end = map(date.fromisoformat, series["window"])
        observed = date.fromisoformat(series["observed_on"])
        expected = weeks_in(start, end)
        source = urlsplit(series["source_url"])
        valid = (
            start <= end <= observed and len(expected) >= 2
            and identify_account(series["account_url"]) == identify_account(account_url)
            and source.scheme == "https" and source.hostname and source.username is None and source.port is None
            and not re.search(r"[\s()<>]", series["source_url"])
            and all(re.fullmatch(r"[^\[\]<>\r\n]+", series[key]) for key in ("source_name", "counted"))
            and series.get("unit") in {None, "长视频"}
            and [date.fromisoformat(row["week_start"]) for row in series["weeks"]] == expected
            and all(type(row["count"]) is int and row["count"] >= 0 for row in series["weeks"])
            and type(series["total"]) is int and sum(row["count"] for row in series["weeks"]) == series["total"]
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("发帖周序列的账号、日期、来源或条数无效。") from exc
    if not valid:
        raise ValueError("发帖周序列须与目标账号匹配、每周连续且条数与来源总数一致。")
    if "days" in series:
        try:
            daily = [(date.fromisoformat(row["date"]), row["count"]) for row in series["days"]]
            valid = (
                len(daily) == (end - start).days + 1
                and all(day == start + i * DAY and type(count) is int and count >= 0
                        for i, (day, count) in enumerate(daily))
                and list(week_counts(daily, start, end).values()) == [row["count"] for row in series["weeks"]]
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("逐日发帖的日期或条数无效。") from exc
        if not valid:
            raise ValueError("逐日发帖日期须连续，且条数须与周计数相符。")
    if "career" in series:
        validate_career(series["career"], observed)
    return series


def validate_career(career, observed):
    def public_url(value):
        parsed = urlsplit(value)
        return parsed.scheme == "https" and parsed.hostname and parsed.netloc == parsed.hostname and not re.search(r"[\s()<>]", value)

    def ordered(items):
        return bool(items) and items == sorted(set(items))

    def count(value):
        return type(value) is int and value >= 0

    def follower_day(value):
        return date.fromisoformat(value + "-01" if re.fullmatch(r"\d{4}-\d{2}", value) else value)

    try:
        annual, followers = career.get("annual_posts", []), career.get("followers", [])
        changes, archive = career.get("follower_changes", []), career.get("archive")
        valid = (
            bool(annual or followers or changes or archive) and public_url(career["source_url"])
            and (not annual or ordered([row["year"] for row in annual]))
            and all(type(row["year"]) is int and 1900 <= row["year"] <= observed.year
                    and count(row["posts"])
                    and (row["through"] is None or date(row["year"], 1, 1)
                         <= date.fromisoformat(row["through"]) <= min(date(row["year"], 12, 31), observed))
                    and (row["year"] < observed.year or row["through"] is not None) for row in annual)
            and (not followers or ordered([follower_day(row["date"]) for row in followers]))
            and all(follower_day(row["date"]) <= observed and count(row["count"])
                    and row.get("qualifier", "") in {"", "约", "以上"}
                    and row["kind"] in {"自述", "公开统计", "第三方转引自述", "第三方统计"}
                    and public_url(row["url"]) for row in followers)
        )
        for row in changes:
            first, last = map(datetime.fromisoformat, row["window"])
            valid = (valid and "T" in row["window"][0] and "T" in row["window"][1]
                     and first < last and last.date() <= observed
                     and type(row["net"]) is int and public_url(row["url"])
                     and bool(re.fullmatch(r"[^\[\]<>\r\n]+", row["source_name"])))
        if archive is not None:
            archive_start, archive_end = map(date.fromisoformat, archive["window"])
            valid = (valid and public_url(archive["url"]) and archive_start <= archive_end <= observed
                     and count(archive["records"]) and count(archive["with_views"])
                     and archive["with_views"] <= archive["records"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("账号长程资料的口径、日期、数值或来源无效。") from exc
    if not valid:
        raise ValueError("账号长程资料的口径、日期、数值或来源无效。")


def read_follower_history(path, account_url, identify_account):
    history = json.loads(path.read_text(encoding="utf-8"))
    if identify_account(history["account_url"]) != identify_account(account_url):
        raise ValueError("粉丝历史与目标账号不一致。")
    validate_career(history, date.fromisoformat(history["observed_on"]))
    if not history.get("followers") or history.get("annual_posts") or history.get("archive"):
        raise ValueError("粉丝历史只接受有出处的粉丝记录和变动。")
    return history


def career_evidence(series, posting):
    career = series.get("career", {})
    source = career.get("source_url", series["source_url"])
    annual = career.get("annual_posts", [])
    followers = career.get("followers", [])
    changes = career.get("follower_changes", [])
    archive = career.get("archive")
    history = []
    scope = []
    videos = series.get("unit") == "长视频"
    unit = "长视频" if videos else "主帖"
    if annual:
        history.extend([
            (f"**历年长视频**　按 GraphStats 已收录条目计。 [作品数据来源]({source})" if videos else
             f"**多年主帖**　按公开案例的口径计主帖，未满一年的单列截止日。 [年度计数来源]({source})"),
            "", f"| 年份 | {unit} |", "| --- | ---: |",
            *(f"| {row['year']}{('（截至 ' + row['through'] + '）') if row['through'] else ''} | {row['posts']:,} |"
              for row in annual), "",
        ])
    if followers:
        history.extend([
            "**粉丝快照**　现有资料能对上这几个时间点，无法分出每天涨了多少、由哪篇带来。",
            "", "| 时间 | 粉丝数 | 来源 |", "| --- | ---: | --- |",
        ])
        for row in followers:
            qualifier = row.get("qualifier", "")
            amount = f"{'约 ' if qualifier == '约' else ''}{row['count']:,}{'以上' if qualifier == '以上' else ''}"
            history.append(f"| {row['date']} | {amount} | [{row['kind']}]({row['url']}) |")
        history.append("")
    for row in changes:
        start, end = (datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M %z").rstrip()
                      for value in row["window"])
        history.extend([
            f"[{row['source_name']}]({row['url']}) 另有一段记录，{start} 至 {end} 粉丝净变动 {row['net']:+,}。",
            "",
        ])
    if annual:
        scope.append(f"年份由[公开逐条长视频数据]({source})按北京时间归组，不含 Shorts。" if videos else
                     f"年度发帖取自[公开案例]({source})，计原创、引用和长文，排除回复。")
    if followers:
        scope.append("粉丝快照按表中的来源及日期列出。来源不同的快照各自保留原口径。")
    if archive:
        scope.append(
            f"另从[公开逐帖归档]({archive['url']})核得 {archive['records']:,} 条归档记录，"
            f"日期从 {archive['window'][0]} 到 {archive['window'][1]}，"
            f"其中 {archive['with_views']:,} 条的浏览量大于零。用这个归档可以找原帖。"
            "各年收录范围和取数时间有差别，发帖总数及各年浏览量要另外核对。"
        )
    return {
        "opening": posting.get("daily_row"),
        "history_rows": history[:-1],
        "scope_rows": scope,
        "annual_posts": annual,
        "has_followers": bool(followers),
        "follower_points": followers,
        "source_url": source,
    }


def posting_evidence(series, published_day):
    start, end = map(date.fromisoformat, series["window"])
    if "days" in series:
        daily = {date.fromisoformat(row["date"]): row["count"] for row in series["days"]}
        source = series["source_url"]
        evidence = {
            "scope": f"[{series['source_name']}]({source}) 覆盖 {start} 至 {end}，"
                     f"连续 {len(daily)} 天、{series['total']:,} 条{series['counted']}。"
                     "图上只给每天发了多少条，逐帖时间、内容和浏览另查。",
            "rhythm_rows": [],
        }
        if published_day and start < published_day < end:
            span = min(14, (published_day - start).days, (end - published_day).days)
            before = [daily[published_day - i * DAY] for i in range(1, span + 1)]
            after = [daily[published_day + i * DAY] for i in range(1, span + 1)]
            evidence["daily_row"] = (
                f"**发帖节奏**　以 {published_day.month} 月 {published_day.day} 日那篇为界，"
                f"往前 {span} 天发了 {sum(before):,} 条主帖，有 {sum(n > 0 for n in before)} 天发帖。"
                f"发布当天发了 {daily[published_day]:,} 条。"
                f"往后 {span} 天发了 {sum(after):,} 条，有 {sum(n > 0 for n in after)} 天发帖。"
                f" [逐日发帖图]({source})"
            )
        return evidence
    weeks = {date.fromisoformat(row["week_start"]): row["count"] for row in series["weeks"]}
    partial = "首尾不足整周时按实际覆盖天数计。" if start.weekday() != 0 or end.weekday() != 6 else ""
    scope = (
        f"[{series['source_name']}]({series['source_url']}) 按周统计发帖。{start} 至 {end} 共 "
        f"{len(weeks)} 周、{series['total']:,} 条{series['counted']}。"
        f"{partial}" + ("周数和观看量来自同批逐条视频数据。" if series.get("unit") == "长视频" else
                        "这些数字来自周统计，逐帖浏览另外取数。")
    )
    if not published_day or not start <= published_day <= end:
        return {"scope": scope, "rhythm_rows": []}
    pivot = monday(published_day)
    before = [pivot - i * WEEK for i in range(8, 0, -1)]
    after = [pivot + i * WEEK for i in range(1, 9)]
    comparisons = []
    for group in (before, after):
        comparisons.append([day for day in group if start <= day and day + timedelta(days=6) <= end])
    before, after = comparisons
    rhythm = []
    if len(before) >= 2 and len(before) == len(after):
        a, b = ([weeks[day] for day in group] for group in (before, after))
        rhythm.append(
            f"以代表作发布的那周为界，往前 {len(a)} 个整周发了 {sum(a)} 条，往后同样长的时间发了 {sum(b)} 条。"
            f"每周发帖数的中位数从 {median(a):g} 条变为 {median(b):g} 条。"
            f"发布当周发了 {weeks[pivot]} 条，另算。 [周统计来源]({series['source_url']})"
        )
    return {"scope": scope, "rhythm_rows": rhythm}


def capture_blewup(html, page_url, account_url, start, end, observed_on):
    """Transcribe published count tooltips and verify both rendered charts."""
    account = urlsplit(account_url)
    links = {link.casefold().rstrip("/") for link in re.findall(r'href="([^"]+)"', html)}
    if account.scheme != "https" or account_url.casefold().rstrip("/") not in links:
        raise ValueError("公开图表页面未链接到指定账号。")
    charts = re.findall(r'<svg\b[^>]*aria-label="([^"]*)"[^>]*>(.*?)</svg>', html, re.S)
    series = {
        "account_url": account_url, "source_url": page_url,
        "window": [str(start), str(end)], "observed_on": str(observed_on),
        "counted": "主帖（原创、引用和长文，排除回复）",
        "html_sha256": sha256(html.encode()).hexdigest(),
    }
    daily_charts = []
    weekly_charts = []
    follower_charts = []
    for label, svg in charts:
        daily_heading = re.search(r"(\d+) 天里每天发的主帖条数，最多一天 ([\d,]+) 条", label)
        if daily_heading:
            points = [(date.fromisoformat(day), int(count.replace(",", ""))) for day, count in
                      re.findall(r"<title>(\d{4}-\d{2}-\d{2}) \(([\d,]+)\)</title>", svg)]
            expected = [start + i * DAY for i in range((end - start).days + 1)]
            if (len(points) != int(daily_heading[1]) or [day for day, _ in points] != expected
                    or max(count for _, count in points) != int(daily_heading[2].replace(",", ""))):
                raise ValueError("指定窗口、逐日日期或最高发帖条数与公开图表不符。")
            daily_charts.append(points)
            continue
        if "各平台粉丝随时间的变化" in label:
            points = re.findall(r"<title>X (\d{4}-\d{2}-\d{2}): ([\d,]+(?:\.\d+)?)( 万)? \((自述|实测)\)</title>", svg)
            if len(points) != svg.count("<title>X "):
                raise ValueError("未能读取粉丝图中的全部 X 时间点。")
            follower_charts.append(points)
            continue
        heading = re.search(r"([\d,]+) 条帖子按周排列（(\d+) 周）", label)
        if heading is None:
            continue
        bars = [(date.fromisoformat(day), int(count.replace(",", ""))) for day, count in
                re.findall(r"<title>(\d{4}-\d{2}-\d{2}) 这一周：([\d,]+) 条(?:，|</title>)", svg)]
        total, displayed = int(heading[1].replace(",", "")), int(heading[2])
        if len(bars) != displayed or len(dict(bars)) != displayed or sum(n for _, n in bars) != total:
            raise ValueError("图表柱数或主帖总数与页面说明不一致。")
        weekly_charts.append((total, bars))
    if daily_charts:
        daily = matching_charts(daily_charts, "逐日发帖")
        counts = week_counts(daily, start, end)
        series.update(
            source_name="BlewUp 公开逐日图",
            days=[{"date": str(day), "count": count} for day, count in daily],
            weeks=[{"week_start": str(day), "count": count} for day, count in counts.items()],
            total=sum(counts.values()),
        )
        if follower_charts:
            followers = []
            for day, text, unit, kind in matching_charts(follower_charts, "粉丝"):
                amount = Decimal(text.replace(",", "")) * (10_000 if unit else 1)
                if amount != int(amount):
                    raise ValueError("粉丝图的数值无法换算为人数。")
                followers.append({
                    "date": day, "count": int(amount), "qualifier": "约" if unit else "",
                    "kind": "第三方转引自述" if kind == "自述" else "第三方统计", "url": page_url,
                })
            if followers:
                series["career"] = {"source_url": page_url, "followers": followers}
                validate_career(series["career"], observed_on)
        return series
    if "空隙是停更" not in html:
        raise ValueError("桌面、移动图表或停更口径未能交叉验证。")
    total, bars = matching_charts(weekly_charts, "每周发帖")
    counts = dict(bars)
    weeks = weeks_in(start, end)
    if not set(counts) <= set(weeks) or not counts.get(weeks[0]):
        raise ValueError("指定窗口与图表周柱不符。")
    date_range = rf"{start}\s*到\s*{end}\s*的全部\s*{total:,}\s*条主帖".replace(",", ",?")
    if not re.search(date_range, html):
        raise ValueError("页面没有给出与输入一致的主帖起止日期和总数。")
    return {**series, "source_name": "BlewUp 公开周图", "total": total,
            "weeks": [{"week_start": str(day), "count": counts.get(day, 0)} for day in weeks]}


def matching_charts(charts, name):
    if len(charts) != 2 or charts[0] != charts[1]:
        raise ValueError(f"桌面与移动{name}图表不一致。")
    return charts[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page")
    parser.add_argument("--account", required=True)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--observed-on", required=True, type=date.fromisoformat)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    page = urlsplit(args.page)
    if page.scheme != "https" or page.netloc != "blewup.co" or not page.path.startswith("/zh/cases/"):
        parser.error("请输入 BlewUp 中文公开案例页。")
    if not args.start <= args.end <= args.observed_on:
        parser.error("请核对图表覆盖起止日和统计日。")
    request = Request(args.page, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=15) as response:
        if response.geturl() != args.page:
            raise ValueError("公开图表发生非预期跳转。")
        html = response.read(2_000_001)
    if len(html) > 2_000_000:
        raise ValueError("公开图表页面超过 2 MB。")
    series = capture_blewup(html.decode(), args.page, args.account, args.start, args.end, args.observed_on)
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(series, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
