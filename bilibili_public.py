"""Collect public Bilibili posts from a creator homepage or an explicit discovery file."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
from gzip import GzipFile
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
from itertools import combinations, count
import json
from pathlib import Path
import re
from statistics import median
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from bilibili_browser import chromium_launch_options, read_embedded_players, read_video_pages
from bilibili_media import collect_readings
from posting_series import CAREER_FILE


API = "https://api.bilibili.com"
BEIJING = timezone(timedelta(hours=8))
STATS = {"views": "view", "likes": "like", "comments": "reply", "saves": "favorite",
         "shares": "share", "coins": "coin", "danmaku": "danmaku"}


def series_comparison(posts):
    """Compare numbered installments of the same named subject at one snapshot."""
    groups = {}
    for p in posts:
        title = p.get("title") or ""
        names = re.findall(r"《([^《》]+)》", title)
        episode = re.search(r"【(?:第)?([一二三四五六七八九十百零〇两\d]+)(?:[集期话])?(?:[：:][^】]*)?】\s*$", title)
        if (p.get("type") != "video" or str(p.get("within_30_days")).lower() != "true"
                or len(names) != 1 or not episode or not str(p.get("views", "")).isascii()
                or not str(p.get("views", "")).isdigit() or not p.get("account_id")):
            continue
        try:
            day = datetime.fromisoformat(p["published_at"][:10]).date()
            snapshot = datetime.fromisoformat(p["collected_at"][:10]).date()
        except (ValueError, TypeError, KeyError):
            continue
        if not 0 <= (snapshot - day).days < 30:
            continue
        position = episode[1]
        bookend = position in {"一", "1", "01"} or bool(re.search(r"大结局|全结局|完结|最终回", p["title"]))
        key = p["account_id"], names[0], snapshot
        groups.setdefault(key, []).append((p["post_id"], position, bookend, day, int(p["views"])))

    best, result = None, {}
    for (_, name, _), entries in groups.items():
        for left, right in combinations(entries, 2):
            if left[0] == right[0] or left[1] == right[1] or left[4] == right[4]:
                continue
            high, low = sorted((left, right), key=lambda row: row[4], reverse=True)
            gap = abs((left[3] - right[3]).days)
            score = (not (left[2] or right[2]), gap <= 1, high[4] / max(1, low[4]), -gap)
            if best is None or score > best:
                best = score
                result = {"post_ids": [high[0], low[0]], "shared_terms": [name],
                          "basis": f"标题均标明《{name}》及不同集号，发布日期相隔 {gap} 天，同日累计快照。"}
    return result


def work_comparison(posts):
    """Select a pair from a live response or a previously saved Bilibili table."""
    from douyin_public import compare
    paired = series_comparison(posts)
    if paired:
        return paired
    eligible, subjects = [], {}
    for p in posts:
        views = str(p.get("views", ""))
        title = re.sub(r"到底讲了(?:什么|啥)", "", p.get("title") or "")
        if not (views.isascii() and views.isdigit() and title and p.get("account_id")):
            continue
        try:
            datetime.fromisoformat(p["published_at"])
        except (KeyError, TypeError, ValueError):
            continue
        eligible.append({**p, "title": title, "views": int(views)})
        subjects[p["post_id"]] = (p["account_id"], set(re.findall(r"《([^《》]+)》", title)))
    paired = compare(eligible, metric="views")
    if paired:
        (account_a, names_a), (account_b, names_b) = [subjects[k] for k in paired["post_ids"]]
        if account_a != account_b or (names_a and names_b and names_a.isdisjoint(names_b)):
            return {}
        paired["basis"] = "标题或题材标签有共同词，具体任务和创作差别须据两篇原作复核。"
    return paired


def collect_covers(posts, comparison, folder):
    """Keep the selected works' published artwork when the CDN serves it."""
    covers = []
    for post in posts:
        if post["post_id"] not in comparison.get("post_ids", []):
            continue
        source = urlsplit(post.get("cover") or "")
        if (not re.fullmatch(r"i\d+\.hdslb\.com", source.netloc)
                or not re.fullmatch(r"/bfs/archive/[\da-f]+\.(?:jpg|jpeg|png)", source.path)
                or not re.fullmatch(r"BV[0-9A-Za-z]{10}", post["post_id"])):
            continue
        connection = HTTPSConnection(source.hostname, timeout=8)
        try:
            connection.request("GET", source.path, headers={"Referer": "https://www.bilibili.com/"})
            response = connection.getresponse()
            if response.status != 200:
                continue
            data = response.read(2_000_001)
            if len(data) > 2_000_000 or not data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
                continue
        except (OSError, HTTPException):
            continue
        finally:
            connection.close()
        filename = post["post_id"] + Path(source.path).suffix
        path = folder / "原作封面" / filename
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        covers.append({"post_id": post["post_id"], "source": post["cover"],
                       "file": str(path.relative_to(folder)), "sha256": sha256(data).hexdigest()})
    return covers


def public_get(endpoint, **query):
    url = f"{API}{endpoint}?{urlencode(query)}"
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"})
    with urlopen(request, timeout=12) as response:
        body = json.load(response)
    if body["code"] != 0 or body.get("data") is None:
        raise ValueError(f"{endpoint}: {body['code']}")
    return body["data"], url


def view(bvid):
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
        raise ValueError(f"稿件 ID 无效：{bvid}")
    return public_get("/x/web-interface/view", bvid=bvid)


def date_at(timestamp):
    return datetime.fromtimestamp(timestamp, BEIJING).isoformat()


def csv_write(path, rows, columns=None):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns or rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def playback_shelf(mid, receipt):
    """Read the public player's account playlist in publication order."""
    source = f"https://www.bilibili.com/list/{mid}"
    shelf = {"source": source, "pages": [], "invalid_page_responses": [], "complete": False}
    receipt["archive_shelf"] = shelf
    rows, cursor, used_cursors = {}, 0, {0}
    mid = str(mid)
    try:
        before, count_url = public_get("/x/space/navnum", mid=mid)
        shelf.update(homepage_count=before.get("video"), count_source=count_url)
    except (OSError, ValueError, KeyError):
        pass
    for page in count(1):
        try:
            for _ in range(2):
                payload, url = public_get("/x/v2/medialist/resource/list", type=1, biz_id=mid,
                                          ps=100, oid=cursor, otype=2, sort_field=1)
                batch = payload.get("media_list") if isinstance(payload, dict) else None
                if isinstance(batch, list) and type(payload.get("has_more")) is bool:
                    break
                shelf["invalid_page_responses"].append({"page": page, "cursor_in": cursor, "source": url})
            else:
                raise ValueError("同一游标两次未返回有效列表")
            new_ids = 0
            for item in batch:
                author, pid, stamp = str(item["upper"]["mid"]), item.get("bv_id", ""), item["pubtime"]
                if not re.fullmatch(r"BV[0-9A-Za-z]{10}", pid) or type(stamp) is not int or stamp <= 0:
                    raise ValueError("播放器行缺作者、有效稿件 ID 或日期")
                if pid in rows:
                    if rows[pid]["owner"] != author or rows[pid]["published_at"] != date_at(stamp):
                        raise ValueError("重复稿件的作者或日期不一致")
                    continue
                counts = item.get("cnt_info") or {}
                views = counts.get("play")
                rows[pid] = {"post_id": pid, "owner": author, "published_at": date_at(stamp),
                             "title": item["title"], "duration_seconds": item.get("duration"),
                             "views": views if type(views) is int and views >= 0 else None,
                             "url": f"https://www.bilibili.com/video/{pid}/", "page": page, "source_url": url}
                new_ids += 1
            shelf["pages"].append({"page": page, "cursor_in": cursor, "source": url, "new_ids": new_ids,
                                   "reported_total": payload.get("total_count"), "has_more": payload["has_more"]})
            if not payload["has_more"]:
                shelf["reached_end"] = True
                break
            if not new_ids or not batch or batch[-1]["id"] in used_cursors:
                raise ValueError("未到末页，列表游标未前进")
            cursor = batch[-1]["id"]
            used_cursors.add(cursor)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            shelf["stop"] = str(exc)
            break
    if shelf.get("reached_end"):
        try:
            after, _ = public_get("/x/space/navnum", mid=mid)
            shelf["closing_homepage_count"] = after.get("video")
            dates = [row["published_at"] for row in rows.values()]
            shelf["complete"] = (len(rows) == shelf.get("homepage_count") == after.get("video")
                                 and dates == sorted(dates, reverse=True))
        except (OSError, ValueError, KeyError):
            pass
    if rows:
        shelf["source"] = f"{source}?bvid={next(iter(rows))}"
    return rows


def archive_analysis(shelf, rows, mid, date, focus=()):
    owned = [row for row in rows.values() if row["owner"] == mid and row["published_at"][:10] <= date]
    dated = sorted(owned, key=lambda row: row["published_at"])
    measured = sorted((row for row in dated if row["views"] is not None),
                      key=lambda row: row["views"], reverse=True)
    years = sorted(Counter(row["published_at"][:4] for row in dated).items())
    annual_best = {}
    for row in measured:
        annual_best.setdefault(row["published_at"][:4], row)
    snapshots = [row["views"] for row in measured]
    recent_start = (datetime.fromisoformat(date).date() - timedelta(days=90)).isoformat()
    top_recent = [row for row in measured if row["published_at"][:10] >= recent_start][:4]
    pairs, insufficient = [], []
    if dated and shelf["complete"]:
        start, end = datetime.fromisoformat(dated[0]["published_at"]).date(), datetime.fromisoformat(date).date()
        for pid in focus:
            peak = rows.get(pid)
            if not peak or peak["owner"] != mid or not peak["duration_seconds"]:
                continue
            day = datetime.fromisoformat(peak["published_at"]).date()
            limit = min(90, (day - start).days, (end - day).days)
            if limit < 7:
                continue
            dated_nearby = []
            for row in dated:
                delta = (datetime.fromisoformat(row["published_at"]).date() - day).days
                if delta and abs(delta) <= limit:
                    dated_nearby.append((delta, row))
            # Use the shortest complete symmetric window with enough duration-matched uploads.
            for span in dict.fromkeys(min(window, limit) for window in (28, 56, 90)):
                sides = [[], []]
                for delta, row in dated_nearby:
                    if abs(delta) <= span:
                        sides[delta > 0].append(row)
                cohort = [[row for row in side if row["duration_seconds"] and
                           peak["duration_seconds"] / 2 <= row["duration_seconds"] <= peak["duration_seconds"] * 2]
                          for side in sides]
                comparison = {"pivot": peak, "days": span, "publication_counts": list(map(len, sides)),
                              "counts": list(map(len, cohort)), "duration": peak["duration_seconds"],
                              "measured_counts": [sum(row["views"] is not None for row in side) for side in cohort]}
                if all(len(side) >= 5 and all(row["views"] is not None for row in side) for side in cohort):
                    pairs.append({**comparison, "medians": [median(row["views"] for row in side) for side in cohort]})
                    break
            else:
                insufficient.append(comparison)
    return {"source": shelf["source"], "complete": shelf["complete"], "homepage_count": shelf.get("homepage_count"),
            "listed": len(rows), "owned": len(dated), "other_owner": sum(row["owner"] != mid for row in rows.values()),
            "measured": len(measured), "snapshot": date, "first": dated[0] if dated else None,
            "last": dated[-1] if dated else None, "years": [{"year": year, "posts": count,
                                                             "highest": annual_best.get(year)}
                                                            for year, count in years],
            "top": measured[:6], "top_recent": top_recent, "recent_start": recent_start,
            "median": median(snapshots) if snapshots else None,
            "top_share": sum(snapshots[:6]) / sum(snapshots) if sum(snapshots) else None,
            "comparisons": pairs, "insufficient_comparisons": insufficient}


def historical_followers(mid, first_day, profile, account_url, output):
    """Find the same UID in dated copies of a public Bilibili leaderboard."""
    root = "https://leptc.github.io/bili/"
    snapshots = ("2018/all.html", "2019/01/all.html", "2019/02/", "2019/04/", "2019/08/a.html",
                 "2019/12/a.html", "2020/03/a.html", "2020/06/a.html", "2020/09/a.html")

    def lookup(path):
        url = root + path
        try:
            request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
            deadline = monotonic() + 30
            with urlopen(request, timeout=9) as response:
                stream = (GzipFile(fileobj=response) if response.headers.get("Content-Encoding") == "gzip"
                          else response)
                data = bytearray()
                marker = mid.encode()
                while len(data) < 2_500_000 and monotonic() < deadline:
                    chunk = stream.read1(min(65_536, 2_500_000 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if marker in data and (point := follower_snapshot(data.decode("utf-8", errors="ignore"), mid, url)):
                        return point
        except (EOFError, OSError, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=3) as workers:
        points = [row for row in workers.map(lookup, snapshots)
                  if row and first_day <= row["date"] < profile["observed_on"]]
    if not points:
        return 0
    historical_count = len(points)
    if type(profile.get("followers")) is int and profile["followers"] >= 0:
        points.append({"date": profile["observed_on"], "count": profile["followers"],
                       "kind": "公开统计", "url": profile["source_url"]})
    payload = {"account_url": account_url, "observed_on": profile["observed_on"], "source_url": root,
               "followers": sorted(points, key=lambda row: row["date"])}
    (output / CAREER_FILE).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return historical_count


def follower_snapshot(html, mid, url):
    recorded = re.search(r"数据采集时间为(\d{4})年(\d{1,2})月(\d{1,2})日", html[:20000])
    header = re.search(r"<tr\b[^>]*>((?:(?!</tr>).){0,3000}粉丝量(?:(?!</tr>).){0,3000})</tr>", html[:30000], re.S)
    if not recorded or not header:
        return None
    labels = re.findall(r"<th[^>]*>([^<]*)</th>", header[1])
    if "粉丝量" not in labels:
        return None
    for match in re.finditer(rf"(?:space\.bilibili\.com/{re.escape(mid)}\"|>{re.escape(mid)}</td>)", html):
        start = html.rfind("<tr", max(0, match.start() - 3000), match.start())
        end = html.find("</tr>", match.end(), match.end() + 3000)
        if start == -1 or end == -1:
            continue
        cells = re.findall(r"<td[^>]*>(.*?)</td>", html[start:end], re.S)
        index = labels.index("粉丝量")
        if len(cells) == len(labels) and cells[index].isdigit():
            year, month, day = map(int, recorded.groups())
            return {"date": datetime(year, month, day).date().isoformat(), "count": int(cells[index]),
                    "kind": "第三方统计", "url": url}
    return None


async def ordinary_posts(mid, receipt):
    from playwright.async_api import Error, async_playwright

    url = f"https://space.bilibili.com/{mid}/upload/video"
    seen, dated = {}, []
    start = receipt["window_beijing"][0]
    window_closed_at = None
    async with async_playwright() as runner:
        try:
            browser = await runner.chromium.launch(headless=True, **chromium_launch_options())
        except Error as exc:
            receipt["pages"].append({"source": url, "page": 1, "new_ids": 0,
                                     "stop": f"普通投稿页浏览器无法启动（{type(exc).__name__}）"})
            return seen
        try:
            page = await browser.new_page()
            def matches(response):
                u = urlsplit(response.url)
                return (u.hostname == "api.bilibili.com" and u.path.endswith("/arc/search")
                        and parse_qs(u.query).get("mid") == [mid])
            for pn in range(1, 21):
                log = {"source": url, "page": pn, "new_ids": 0, "date_min": None, "date_max": None}
                receipt["pages"].append(log)
                try:
                    async with page.expect_response(matches, timeout=14000) as event:
                        if pn == 1:
                            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        else:
                            await page.get_by_text("下一页", exact=True).last.click(timeout=3500)
                    response = await event.value
                    log["http"] = response.status
                    order = parse_qs(urlsplit(response.url).query).get("order", ["pubdate"])[0]
                    log["order"] = order
                    if response.status != 200 or order != "pubdate":
                        raise ValueError("普通投稿响应不是按投稿日期返回的成功页")
                    body = await response.json()
                    log["code"] = body.get("code")
                    data = body.get("data") or {}
                    rows = (data.get("list") or {}).get("vlist")
                    meta = data.get("page") or {}
                    if body.get("code") != 0 or not isinstance(rows, list) or meta.get("pn") != pn:
                        raise ValueError("普通投稿响应缺少有效页或页号不符")
                    if not all(str(r.get("mid")) == mid and r.get("bvid") and r.get("created") for r in rows):
                        raise ValueError("投稿行缺作者、日期或 ID")
                    dates = [date_at(r["created"])[:10] for r in rows]
                    new = {r["bvid"]: date_at(r["created"])[:10] for r in rows if r["bvid"] not in seen}
                    seen.update(new)
                    dated.extend(date_at(r["created"])[:10] for r in rows if not r.get("is_top"))
                    log.update(new_ids=len(new), date_min=min(dates, default=None), date_max=max(dates, default=None),
                               reported_total=meta.get("count"))
                    if len(seen) == meta.get("count"):
                        receipt["window_complete"] = True
                        log["stop"] = "已取得列表声明的全部唯一投稿"
                    elif not new:
                        log["stop"] = "空页或重复作品"
                    elif window_closed_at is not None and pn >= window_closed_at + 2:
                        log["stop"] = "取完窗口外参考页"
                    elif window_closed_at is None and dated and dated == sorted(dated, reverse=True) and dated[-1] < start:
                        receipt["window_complete"] = True
                        window_closed_at = pn
                        log["window_boundary"] = "连续投稿页按日期越过下界"
                    if "stop" in log:
                        break
                except (Error, ValueError, OSError) as exc:
                    log["stop"] = f"普通投稿页未能读取（{type(exc).__name__}）"
                    break
            else:
                log["stop"] = "达到本次20页上限"
        finally:
            await browser.close()
    return seen


def series_posts(mid, receipt, seen):
    """Public series and seasons supplement the archive list without closing its window."""
    details = {}
    for index in range(1, 6):
        catalog, source = public_get("/x/polymer/web-space/seasons_series_list", mid=mid, page_num=index, page_size=20)
        lists = catalog["items_lists"]
        receipt["catalog_pages"].append({"source": source, "page": lists["page"]})
        for kind, ep, field in (("series", "/x/series/archives", "series_id"),
                                ("seasons", "/x/polymer/web-space/seasons_archives_list", "season_id")):
            for group in lists.get(kind + "_list") or []:
                meta = group["meta"]
                if str(meta.get("mid")) != mid:
                    continue
                members = {}
                for pn in range(1, 11):
                    params = (dict(pn=pn, ps=30, sort="desc") if kind == "series" else
                              dict(page_num=pn, page_size=30))
                    log = {"collection": meta["name"], "id": meta[field], "page": pn, "source": ep, "new_ids": 0}
                    receipt["pages"].append(log)
                    try:
                        batch, source = public_get(ep, mid=mid, **{field: meta[field]}, **params)
                        archives = batch["archives"]
                        if archives is None and (batch.get("page") or {}).get("total") == 0:
                            archives = []
                        if not isinstance(archives, list):
                            raise ValueError("系列未返回有效投稿列表")
                    except (ValueError, OSError, KeyError) as exc:
                        log["stop"] = str(exc)
                        archives = group.get("archives") or [] if pn == 1 else []
                        source = "系列目录预览"
                    entries = {r["bvid"]: date_at(r["pubdate"])[:10] for r in archives
                               if r.get("pubdate") and r.get("bvid")}
                    log.update(source=source, new_ids=len(entries.keys() - seen.keys()),
                               date_min=min(entries.values(), default=None), date_max=max(entries.values(), default=None))
                    for pid, day in entries.items():
                        seen.setdefault(pid, day)
                    if not entries.keys() - members.keys():
                        log.setdefault("stop", "空页或重复 ID")
                    members.update({row["bvid"]: {"id": row["bvid"], "day": entries[row["bvid"]],
                                                "title": row.get("title") or ""}
                                    for row in archives if row.get("bvid") in entries})
                    # A Bilibili creator collection contains their own submissions.
                    # Series, preview lists, and conflicting identifiers do not establish authorship.
                    batch_meta = batch.get("meta") if "stop" not in log and kind == "seasons" else None
                    if (isinstance(batch_meta, dict) and str(batch_meta.get("mid")) == mid
                            and batch_meta.get("season_id") == meta[field]):
                        for row in archives:
                            pid = row.get("bvid", "")
                            if (not re.fullmatch(r"BV[0-9A-Za-z]{10}", pid)
                                    or not isinstance(row.get("title"), str) or not row["title"].strip()
                                    or any(type(row.get(key)) is not int or row[key] <= 0
                                           for key in ("aid", "pubdate", "duration"))):
                                continue
                            details[pid] = ({
                                "owner": {"mid": int(mid), "name": None}, "bvid": pid,
                                **{key: row[key] for key in ("aid", "pubdate", "duration", "title")},
                                "desc": "", "stat": row.get("stat") or {}, "pic": row.get("pic"),
                                "text_coverage": "作者公开合集标题",
                            }, source)
                    if len(members) == meta.get("total"):
                        log.setdefault("stop", "已达到该系列条目总数")
                    if "stop" in log:
                        break
                else:
                    log["stop"] = "达到本次系列10页上限"
                if members:
                    receipt.setdefault("collections", []).append({
                        "id": meta[field], "kind": "season" if kind == "seasons" else "series",
                        "name": meta["name"], "description": meta.get("description") or "",
                        "complete": len(members) == meta.get("total"),
                        "members": sorted(members.values(), key=lambda post: post["day"]),
                    })
        if index * 20 >= lists["page"]["total"]:
            break
    return details


def selected_posts(seen, start, end):
    inside = [pid for pid, day in seen.items() if start <= day <= end]
    older = sorted((pid for pid, day in seen.items() if day < start), key=seen.get, reverse=True)
    # Nearby references show what the creator was already doing. The oldest
    # references show a different period without implying the account began there.
    reference = list(dict.fromkeys([*older[:4], *older[-3:]]))
    return inside, reference


def collection_references(collections, seen, inside, reference, start):
    """Read a compact follow-up series and bridge gaps between sampled years."""
    short_series = []
    debuts = {}
    for group in collections:
        first, last = group["members"][0], group["members"][-1]
        if group["complete"]:
            debuts[first["id"]] = group
        if (group["complete"] and 3 <= len(group["members"]) <= 6 and last["day"] < start
                and (datetime.fromisoformat(last["day"]) - datetime.fromisoformat(first["day"])).days <= 30):
            short_series.append(group)
    followup = max(short_series, key=lambda group: group["members"][-1]["day"], default=None)
    series_ids = [post["id"] for post in followup["members"]] if followup else []
    covered = {seen[pid][:4] for pid in (*inside, *reference, *series_ids)}
    by_year = {}
    for pid, day in sorted(seen.items(), key=lambda item: (item[0] not in debuts, item[1])):
        if day < start and day[:4] not in covered:
            by_year.setdefault(day[:4], pid)
    years = sorted(by_year)
    if len(years) > 8:
        years = [years[round(i * (len(years) - 1) / 7)] for i in range(8)]
    return followup, [by_year[year] for year in years]


def recent_comparison(posts, collections, baseline):
    recent = {post["post_id"]: post for post in posts if post["within_30_days"]}
    for group in sorted(collections, key=lambda g: g["members"][-1]["day"], reverse=True):
        members = [recent[row["id"]] for row in group["members"] if row["id"] in recent]
        if len(members) < 2:
            continue
        pair = work_comparison(members)
        if pair:
            pair["basis"] = f"同属作者公开合集《{group['name']}》，均用同日累计指标。"
            return pair
    return work_comparison([post for post in posts
                            if post["within_30_days"] or post["post_id"] in baseline])


def embed_targets(posts, observations):
    """Resolve the exact single-part media for an already verified author and work."""
    for post in posts:
        pid = post["post_id"]
        log = observations.setdefault(pid, {"url": post["url"], "frames": []})
        try:
            parts, source = public_get("/x/player/pagelist", bvid=pid)
            if (not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict)):
                raise ValueError("未取得单分 P 对应的播放稿件")
            cid, duration = parts[0].get("cid"), parts[0].get("duration")
            if (type(cid) is not int or cid <= 0 or parts[0].get("page") != 1
                    or type(duration) is not int or duration != post["duration_seconds"]):
                raise ValueError("官方分 P 的稿件或时长与已核作品不符")
            log["embed_parts_source"] = source
            log["verified_part"] = {"cid": cid, "page": 1, "duration": duration}
            yield {**post, "cid": cid}
        except (OSError, ValueError) as exc:
            log["embed_parts_error"] = str(exc)


def live_details(intake, mid, output, time):
    import asyncio

    start = (time.date() - timedelta(days=29)).isoformat()
    end = time.date().isoformat()
    if intake.get("requested_timezone") == "Asia/Shanghai" and intake.get("requested_window"):
        start, end = intake["requested_window"]
    receipt = {"input": intake, "collected_at": time.isoformat(), "window_beijing": [start, end],
               "pages": [], "catalog_pages": [], "window_complete": False, "coverage": "尚无可绑定作品"}
    output.mkdir(parents=True, exist_ok=True)
    try:
        shelf_rows = playback_shelf(mid, receipt)
        shelf = receipt["archive_shelf"]
        archive = archive_analysis(shelf, shelf_rows, mid, end)
        if shelf_rows:
            csv_write(output / "公开视频目录.csv", shelf_rows.values(), list(next(iter(shelf_rows.values()))))
        receipt["archive"] = archive
        try:
            seen = {} if shelf["complete"] else asyncio.run(ordinary_posts(mid, receipt))
        except ImportError:
            seen = {}
            receipt["pages"].append({"stop": "普通投稿页需 Playwright 与 Chrome", "new_ids": 0})
        ordinary = seen.copy()
        for pid, row in shelf_rows.items():
            if row["owner"] == mid:
                seen.setdefault(pid, row["published_at"][:10])
        if shelf["complete"]:
            receipt["window_complete"] = True
            ordinary = seen.copy()
        season_details = {}
        try:
            season_details = series_posts(mid, receipt, seen)
        except (ValueError, OSError, KeyError) as exc:
            receipt["series_error"] = str(exc)
        if not shelf["complete"]:
            groups = receipt.get("collections", [])
            catalog = "栏目作品参考.csv"
            receipt["supplementary_catalog"] = {
                "source": f"https://space.bilibili.com/{mid}/lists",
                "groups": len(groups),
                "discovered_unique_ids": len({item["id"] for group in groups for item in group["members"]}),
                "verified_creator_ids": len(season_details),
                "file": catalog if season_details else None,
            }
            if season_details:
                rows = [{
                    "post_id": row["bvid"], "title": row["title"], "published_at": date_at(row["pubdate"]),
                    "duration_seconds": row["duration"],
                    "url": f"https://www.bilibili.com/video/{row['bvid']}/", "source_url": source,
                } for row, source in season_details.values()]
                rows.sort(key=lambda row: (row["published_at"], row["post_id"]), reverse=True)
                csv_write(output / catalog, rows, list(rows[0]))
        # A supplemental catalogue cannot extend a complete ordinary posting window.
        inside, reference = selected_posts(ordinary if receipt["window_complete"] else seen, start, end)
        receipt["outside_for_comparison"] = reference
        followup, bridges = collection_references(receipt.get("collections", []), seen, inside, reference, start)
        if followup:
            receipt["followup_collection"] = {key: followup[key] for key in ("id", "kind")}
        annual_ids = [row["highest"]["post_id"] for row in archive["years"] if row["highest"]]
        if len(annual_ids) > 12:
            annual_ids = [annual_ids[round(i * (len(annual_ids) - 1) / 11)] for i in range(12)]
        historical = [row["post_id"] for row in (*archive["top"], *archive["top_recent"])]
        bridges = list(dict.fromkeys([*annual_ids, *bridges]))
        receipt["year_reference_ids"] = bridges
        series_ids = [post["id"] for post in followup["members"]] if followup else []
        ids = list(dict.fromkeys([*inside, *reference, *series_ids, *historical, *bridges]))

        def details_for(pid):
            try:
                row, url = view(pid)
                if str(row["owner"]["mid"]) != mid or row["bvid"] != pid:
                    raise ValueError("作者或稿件 ID 不符")
                return row, url
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return None, exc

        with ThreadPoolExecutor(max_workers=4) as workers:
            results = dict(zip(ids, workers.map(details_for, ids)))
        blocked = [pid for pid, (row, error) in results.items()
                   if row is None and isinstance(error, HTTPError) and error.code == 412]
        if blocked:
            receipt["detail_api_errors"] = {pid: str(results[pid][1]) for pid in blocked}
            observations = receipt["watch_page_details"] = {}
            try:
                results.update(asyncio.run(read_video_pages(blocked, mid, observations, output=output,
                                                            frame_ids=inside[:2])))
            except ImportError:
                receipt["watch_page_error"] = "公开播放页取数需 Playwright 与 Chrome"
            from_season = {
                pid: season_details[pid] for pid in blocked
                if results[pid][0] is None and pid in season_details
                and shelf_rows.get(pid, {}).get("owner", mid) == mid
            }
            results.update(from_season)
            receipt["season_detail_fallback"] = {pid: source for pid, (_, source) in from_season.items()}

        details = []
        for pid, (row, value) in results.items():
            if row is None:
                receipt.setdefault("detail_errors", {})[pid] = str(value)
                continue
            detail_day = date_at(row["pubdate"])[:10]
            if detail_day != seen[pid]:
                receipt.setdefault("date_conflicts", {})[pid] = {"list": seen[pid], "detail": detail_day}
            details.append((row, value))
        if not details:
            raise ValueError("普通投稿和公开系列均未取得可绑定作品")
        oldest = min(
            [(row["published_at"][:10], row["post_id"], row.get("source_url") or shelf["source"])
             for row in shelf_rows.values() if row["owner"] == mid]
            + [(date_at(row["pubdate"])[:10], row["bvid"], source)
               for row, source in (*details, *season_details.values())],
            default=None,
        )
        if oldest:
            day, pid, source = oldest
            receipt["earliest_verified_work"] = {"date": day, "post_id": pid, "source": source}
        receipt["listing_window_complete"] = receipt["window_complete"]
        detail_errors = receipt.get("detail_errors", {})
        date_conflicts = receipt.get("date_conflicts", {})
        complete = receipt["listing_window_complete"] and not (
            detail_errors.keys() & set(inside)
            or any(start <= day <= end for conflict in date_conflicts.values() for day in conflict.values())
        )
        receipt["window_complete"] = complete
        receipt["coverage"] = "已覆盖实际窗口" if complete else "已核部分作品"
        receipt["scope"] = ("公开播放器列表读至末页，与主页投稿数相符" if shelf["complete"] else
                            "公开播放器目录部分覆盖" if shelf_rows else
                            "普通投稿列表覆盖观察窗" if complete else "已核普通投稿或公开系列中的部分作品")
        return details, receipt, shelf_rows
    finally:
        (output / "公开采集回执.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False))

def collect(intake, discovery, output):
    account = urlsplit(intake["account_url"])
    if intake["platform"] != "B站" or account.hostname != "space.bilibili.com":
        raise ValueError("该公开来源入口要求 B 站主页")
    target_id = account.path.strip("/").split("/")[0]
    time = datetime.now(BEIJING)
    collected_at = time.isoformat()
    live = discovery is None
    if live:
        details, receipt, shelf_rows = live_details(intake, target_id, output, time)
        start, end = receipt["window_beijing"]
        discovery = {}
    else:
        start, end = discovery["window"]
        seed, _ = view(discovery["target_seed"])
        if str(seed["owner"]["mid"]) != target_id:
            raise ValueError("合集锚点与输入帐号不一致")
        season = seed.get("ugc_season") or {}
        episodes = [e for section in season.get("sections", []) for e in section["episodes"]]
        visible = {e["bvid"]: date_at(e["arc"]["pubdate"]) for e in episodes}
        in_season = [bvid for bvid, published in visible.items() if start <= published[:10] <= end]
        ids = list(dict.fromkeys([*in_season, discovery["target_seed"], *discovery["candidate_posts"]]))
        with ThreadPoolExecutor(max_workers=4) as workers:
            details = list(workers.map(view, ids))
    authors = {d["owner"]["mid"]: None for d, _ in details}
    authors.update({d["owner"]["mid"]: d["owner"]["name"] for d, _ in details if d["owner"]["name"]})
    profiles = []
    for mid, name in authors.items():
        try:
            data, url = public_get("/x/relation/stat", vmid=mid)
            follower, error = data.get("follower"), None
        except (ValueError, OSError) as exc:
            follower, url, error = None, f"{API}/x/relation/stat?vmid={mid}", str(exc)
        profiles.append({"account_id": str(mid), "name": name, "followers": follower,
                         "url": f"https://space.bilibili.com/{mid}", "observed_on": collected_at[:10],
                         "source_url": url, "error": error})
    posts, comments, pages = [], [], []
    comment_fields = ["platform", "account_id", "post_id", "comment_id", "post_url", "text",
                      "published_at", "likes", "sample_method", "source_url", "collected_at"]
    for d, source in details:
        bvid, mid, posted_at = d["bvid"], str(d["owner"]["mid"]), date_at(d["pubdate"])
        url = f"https://www.bilibili.com/video/{bvid}/"
        posts.append({"platform": "B站", "account_id": mid, "post_id": bvid, "type": "video",
                      "url": url, "title": d["title"], "description": d["desc"],
                      "duration_seconds": d["duration"], "published_at": posted_at,
                      "collected_at": collected_at, "within_30_days": start <= posted_at[:10] <= end,
                      "text_coverage": d.get("text_coverage", "标题与作者简介"), "source_url": source,
                      "cover": d.get("pic"), "chapters": "｜".join(p["part"] for p in d.get("pages", [])[:15]),
                      **{key: value if type(value := d["stat"].get(stat)) is int and value >= 0 else None
                         for key, stat in STATS.items()}})
        if mid != target_id and bvid not in discovery.get("comment_posts", []):
            continue
        reply_url = f"{API}/x/v2/reply/main?type=1&oid={d['aid']}&mode=3&next=0"
        try:
            reply, reply_url = public_get("/x/v2/reply/main", type=1, oid=d["aid"], mode=3, next=0)
            rows = {str(item["rpid"]): item for item in (reply.get("replies") or [])
                    if (item.get("content", {}).get("message") or "").strip()}
            pages.append({"post_id": bvid, "url": reply_url, "rows": len(rows),
                          "cursor_is_end": reply.get("cursor", {}).get("is_end")})
        except (ValueError, OSError) as exc:
            pages.append({"post_id": bvid, "url": reply_url, "error": str(exc)})
            continue
        for cid, item in rows.items():
            comments.append(dict(zip(comment_fields, [
                "B站", mid, bvid, cid, url, item["content"]["message"], date_at(item["ctime"]),
                item["like"], "匿名首屏热门一级评论，去重，未展开子回复", reply_url, collected_at,
            ])))
    output.mkdir(parents=True, exist_ok=True)
    csv_write(output / "评论样本.csv", comments, comment_fields)
    if live:
        baseline = set(receipt["outside_for_comparison"])
        pair = recent_comparison(posts, receipt.get("collections", []), baseline)
        main_ids = pair.get("post_ids", [])
        archive = receipt["archive"]
        first_year = (archive.get("first") or {}).get("published_at", "")[:4]
        first_peaks = [row["highest"]["post_id"] for row in archive["years"][:2]
                       if row["highest"] and row["year"] != first_year]
        peak_ids = [row["post_id"] for row in archive["top"][:1]]
        recent_top = next((row["post_id"] for row in archive["top_recent"]
                           if row["post_id"] not in (*main_ids, *peak_ids)), None)
        pivot_ids = dict.fromkeys([*first_peaks, *peak_ids, *([recent_top] if recent_top else []), *main_ids])
        receipt["archive"] = archive_analysis(receipt["archive_shelf"], shelf_rows, target_id, end,
                                               pivot_ids)
        profile = next((row for row in profiles if row["account_id"] == target_id), None)
        oldest = receipt.get("earliest_verified_work")
        if profile and oldest and oldest["date"][:4] <= "2020":
            observed = historical_followers(target_id, oldest["date"], profile, intake["account_url"], output)
            receipt["historical_followers"] = {"earliest_verified_work": oldest, "observations": observed}
        cover_ids = list(dict.fromkeys([*main_ids, *peak_ids, *([recent_top] if recent_top else [])]))
        review = {"comparison": pair, "covers": collect_covers(posts, {"post_ids": cover_ids}, output)}
        watch_ids = main_ids or [p["post_id"] for p in posts if p["within_30_days"]][:2]
        if watch_ids:
            import asyncio

            existing = receipt.get("watch_page_details", {})
            observations = receipt["watch_playback"] = {pid: existing[pid] for pid in watch_ids
                                                         if pid in existing and "frames" in existing[pid]}
            remaining = [pid for pid in watch_ids if pid not in existing or
                         (existing[pid].get("verified") and pid not in observations)]
            if remaining:
                try:
                    asyncio.run(read_video_pages(remaining, target_id, observations, output=output, frame_ids=remaining))
                except ImportError:
                    receipt["watch_playback_error"] = "原片画格需 Playwright 与 Chrome"
            media_details = {row["bvid"]: row for row, _ in details}
            targets = list(embed_targets(
                [p for p in posts if p["post_id"] in watch_ids and (
                    not observations.get(p["post_id"], {}).get("frames")
                    or not media_details[p["post_id"]].get("pages"))],
                observations,
            ))
            missing_playback = [p for p in targets if not observations[p["post_id"]].get("frames")]
            if missing_playback:
                try:
                    asyncio.run(read_embedded_players(missing_playback, output, observations))
                except (ImportError, OSError) as exc:
                    receipt["watch_embed_error"] = type(exc).__name__
            review["frames"] = [frame for page in observations.values()
                                for frame in (page.get("frames") or page.get("official_embed", {}).get("frames", []))]
        (output / "自动复核.json").write_text(json.dumps(review, ensure_ascii=False, indent=2))
        (output / "公开采集回执.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        if watch_ids:
            verified_parts = {pid: page["verified_part"] for pid, page in observations.items()
                              if "verified_part" in page}
            readings = collect_readings(public_get, details, watch_ids, output, verified_parts=verified_parts)
            receipt["original_reading"] = {
                pid: {"segments": len(reading.get("segments", [])),
                      **{key: reading[key] for key in ("cid", "duration_seconds", "kind", "status") if key in reading}}
                for pid, reading in readings.items()
            }
        receipt.update(verified_ids=[p["post_id"] for p in posts], sample_comments=len(comments),
                       sortable_works=sum(p["views"] is not None for p in posts), date_unknown=0)
    else:
        receipt = {"input": intake, "window_beijing": [start, end], "collected_at": collected_at,
                   "season": {"id": season.get("id"), "title": season.get("title"), "visible": len(visible),
                              "in_window": in_season}}
    csv_write(output / "全部已取条目.csv", posts)
    receipt.update(profiles=profiles, comment_requests=pages)
    (output / "公开采集回执.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(f"{len(posts)} 件投稿，{len(comments)} 条评论样本，{len(profiles)} 个账号")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("intake", type=Path)
    parser.add_argument("discovery", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    collect(json.loads(args.intake.read_text()), json.loads(args.discovery.read_text()), args.output)
