"""Intake and evidence checks for the single-creator report."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bilibili_media import READINGS_FILE, minute_text
from diagnosis import qualifies_breakthrough
from post_timeline import FORMS, TIMELINE_FILE, format_views, read_timeline, timeline_evidence
from posting_series import CAREER_FILE, SERIES_FILE, career_evidence, posting_evidence, read_follower_history, read_series


PLATFORMS = {
    "B站": ({"space.bilibili.com"}, "公开稿件和合集；完整投稿或后台数据需另核授权或导出"),
    "抖音": ({"douyin.com", "www.douyin.com"}, "公开账号和作品；作者授权导出或合规数据服务"),
    "YouTube": ({"youtube.com", "www.youtube.com", "m.youtube.com"}, "公开页面或 Data API 列表与评论；字幕和后台需相应授权"),
    "X": ({"x.com", "www.x.com", "twitter.com", "www.twitter.com"}, "FxEmbed 公开资料、原帖或已核导入"),
    "Instagram": ({"instagram.com", "www.instagram.com"}, "Instagram 游客公开页、原作或已核导入"),
}
RANGE_LINE = "**证据范围：{}。**"
POINT_FIELDS = ("post_id", "seconds", "observation", "url")
VIEW_MENTION = re.compile(
    r"(?:\d[\d,.]*\s*[万亿]?\s*(?:次\s*)?(?:播放|浏览|观看)|"
    r"(?:播放|浏览|观看)(?:量|数)?\s*(?:约|为|达|共|[:：])?\s*\d)"
)
CHINESE_DATE = re.compile(r"\b\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日")
FACTS_SECTION = "先说发现"
WORKS_SECTION = "这些作品各有什么可学"
FEEDBACK_SECTION = "观众在问什么"
IDEAS_SECTION = "备选题目"
ACTION_SECTION = "可以直接用的稿子"
DATA_SECTION = "这次的数据有多少"
DEVELOPMENT_SECTION = "近期内容怎么展开"
RESEARCH_TEMPLATE_NAME = "06-单博主十项拆解模板.md"
DISTILL_TEMPLATE_NAME = "09-单博主读者报告.md"
BREAKOUT_HEADING = "爆点"
BREAKOUT_SLOT = "[[已核爆点]]"
SCOPE_HEADING = "数据范围"
CASE_OVERVIEW = "摘要"
CASE_HISTORY = "发生了什么"
CASE_BREAKOUT = "为什么能爆"
CASE_PITFALLS = "踩过的坑"
CASE_APPLICATION = "你怎么照着做"
CASE_STEPS = "带走这三步"
CASE_SCOPE = "附录"
CASE_RESOURCES = {"历程": CASE_HISTORY, "经营": "钱和品牌", "其他渠道": "平台全景"}
CASE_SECTIONS = (CASE_OVERVIEW, CASE_HISTORY, CASE_BREAKOUT, CASE_PITFALLS, CASE_APPLICATION,
                 CASE_RESOURCES["经营"], CASE_RESOURCES["其他渠道"], CASE_STEPS, CASE_SCOPE)
NICHE_SECTION = "同赛道还能看谁"
NICHE_CONCLUSION = "看完这些，再回头判断这位博主"
NICHE_GAP = "这次还没核到能一起打开的同行主页和原作。"
DISTILL_SECTIONS = {
    WORKS_SECTION: "代表作品怎么讲",
    DATA_SECTION: "样本与作品清单",
}
SHEET_FIELDS = ("标题", "时长", "准备", "机位与站位", "素材清单", "怎么分组", "怎么判分", "怎么决定")


def save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def identify(url, source_key):
    p = urlsplit(url)
    platform = next((name for name, (hosts, _) in PLATFORMS.items() if p.hostname in hosts), None)
    path = p.path.rstrip("/")
    patterns = {
        "B站": r"/[0-9]+(?:/video)?",
        "抖音": r"/user/[^/]+",
        "YouTube": r"/(?:@[^/]+|(?:channel|c|user)/[^/]+)(?:/videos|/shorts)?",
        "X": r"/[A-Za-z0-9_]+",
        "Instagram": r"/[A-Za-z0-9_.]+(?:/reels)?",
    }
    if (p.scheme != "https" or p.username is not None or p.password is not None or p.port is not None
            or not platform or not re.fullmatch(patterns[platform], path)):
        raise ValueError("请提供五个平台支持的公开 https 账号主页地址。")
    host, key = source_key(url)
    if platform == "X":
        host, key = "x.com", key.casefold()
    if platform in {"Instagram", "YouTube"}:
        key = re.sub(r"/(?:videos|shorts|reels)$", "", key)
        if platform == "YouTube":
            host = "youtube.com"
        if platform == "Instagram" or key.startswith("/@"):
            key = key.casefold()
    if platform == "B站":
        key = key.removesuffix("/video")
    return platform, (host, key)


def explicit_scope(args):
    start = getattr(args, "window_start", None)
    end = getattr(args, "window_end", None)
    timezone = getattr(args, "timezone", None)
    scope = {}
    if start or end:
        if not (start and end and re.fullmatch(r"\d{4}-\d{2}-\d{2}", start)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end) and date.fromisoformat(start) <= date.fromisoformat(end)):
            raise ValueError("请提供有效的起止日期，格式 YYYY-MM-DD。")
        scope["requested_window"] = [start, end]
    if timezone or start:
        timezone = timezone or "Asia/Shanghai"
        try:
            ZoneInfo(timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("无法识别所给时区，请用 IANA 时区名称。") from exc
        scope["requested_timezone"] = timezone
    if work := getattr(args, "work_url", None):
        url = urlsplit(work)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.port:
            raise ValueError("请提供 HTTPS 作品原链。")
        scope["requested_work"] = work
    return scope


def window_date(value, timezone):
    if not value:
        return None
    if len(value) == 10:
        return value if timezone == "Asia/Shanghai" else None
    try:
        published = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if published.tzinfo is None:
        return published.date().isoformat() if timezone == "Asia/Shanghai" else None
    return published.astimezone(ZoneInfo(timezone)).date().isoformat()


def start(args, root, source_key, load_files, *, resume_route=None):
    import asyncio
    from bilibili_public import collect
    from douyin_public import collect as collect_douyin, merge_douyin_sources, public_dtk_pages
    from instagram_public import collect as collect_instagram
    from x_public import collect as collect_x
    from youtube_public import collect as collect_youtube

    platform, key = identify(args.account, source_key)
    dtk_pages = getattr(args, "dtk_page", [])
    browser_index = getattr(args, "douyin_index", None)
    supplement = bool(dtk_pages or browser_index)
    if supplement and (platform != "抖音" or getattr(args, "live", False)):
        raise ValueError("抖音补证参数只用于目标抖音主页，--live 单测不混入已有回执。")
    if args.platform and args.platform != [platform]:
        raise ValueError("所填平台与账号链接不一致。")
    if not (args.niche or "").strip():
        if getattr(args, "shooting_sheet", False):
            raise ValueError("请提供这个账号要研究的赛道。")
        args.niche = DEFAULT_CASE_NICHE
    if getattr(args, "live", False) and (args.discovery or args.folder or args.review):
        raise ValueError("--live 仅使用主页现场采集，不能混用导入、发现或复核材料。")
    if args.discovery and (args.folder or platform != "B站"):
        raise ValueError("--discovery 用于 B 站本轮现场采集，可直接回放已有作品目录。")
    if not args.folder and args.material and not args.discovery:
        raise ValueError("已有补证材料请与作品目录或 B 站公开发现记录一起输入。")
    args.platform = [platform]
    scope = explicit_scope(args)
    if scope.get("requested_work") and work_key(scope["requested_work"], source_key)[0] not in POST_HOSTS[platform]:
        raise ValueError("作品链接和已核主页的平台不一致。请核对原链接。")
    request = {"platform": platform, "niche": args.niche, "account_url": args.account, **scope}
    result = {**request, "kind": "single_creator_workflow", "route": "host_discovery_needed",
              "authorized_source": PLATFORMS[platform][1]}
    indexed = None
    collection_prompt = root / "prompts/07-五平台单博主采集.md"
    result["collection_prompt_sha256"] = sha256(collection_prompt.read_bytes()).hexdigest()
    if args.discovery:
        args.folder = args.output / "采集"
        discovery = json.loads(args.discovery.read_text(encoding="utf-8"))
        result.update(route="bilibili_public", discovery=str(args.discovery.resolve()))
        try:
            collect(request, discovery, args.folder)
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            result["source_error"] = str(exc)
            result["route"] = "public_collection_failed"
            return result
    elif args.folder:
        result["route"] = resume_route or "evidence_import"
    else:
        index = json.loads((root / "已核来源/链接索引.json").read_text(encoding="utf-8"))
        for entry in index:
            for alias in entry["links"]:
                try:
                    if identify(alias, source_key) == (platform, key):
                        indexed = entry
                        break
                except ValueError:
                    continue
            if indexed is not None:
                break
        if indexed and not getattr(args, "live", False) and not supplement:
            args.folder = root / indexed["folder"]
            args.material = [root / path for path in indexed["materials"]]
            result.update(route="indexed_evidence", source_id=indexed["id"])
        else:
            folder = args.output / "采集"
            try:
                if platform == "B站":
                    collect(request, None, folder)
                elif platform == "抖音":
                    asyncio.run(collect_douyin(request, folder))
                elif platform == "X":
                    collect_x(request, folder)
                elif platform == "Instagram":
                    collect_instagram(request, folder)
                else:
                    collect_youtube({**request, "question": getattr(args, "question", None)}, folder)
                    args.material = [folder / "公开补证.md"]
            except (OSError, ValueError) as exc:
                receipt = folder / "公开采集回执.json"
                if receipt.is_file():
                    result["source_receipt"] = str(receipt.resolve())
                return {**result, "route": "public_collection_failed", "source_error": str(exc)}
            else:
                args.folder = folder
                result["route"] = {"B站": "bilibili_public", "抖音": "douyin_public", "YouTube": "youtube_public",
                                   "X": "x_fxembed_public", "Instagram": "instagram_guest_public"}[platform]

    if args.folder is None:
        if platform in {"X", "Instagram"}:
            result["next_collection"] = {
                "kind": "authorized_timeline_import" if platform == "X" else "authorized_media_import",
                "homepage": args.account,
                "reason": PLATFORMS[platform][1],
                "resume_argument": "--folder",
            }
        return result
    if result["route"] == "douyin_public" and not supplement:
        native = json.loads((args.folder / "公开采集回执.json").read_text(encoding="utf-8"))
        if not native.get("window_complete"):
            directory = args.output / "Evil0ctal公开分页"
            sec_id = urlsplit(args.account).path.rstrip("/").split("/")[-1]
            dtk_pages = asyncio.run(public_dtk_pages(sec_id, directory))
            result["dtk_probe"] = str((directory / "分页记录.json").resolve())
    if dtk_pages or browser_index:
        merged = args.output / "抖音合并采集"
        try:
            merge_douyin_sources(args.folder, merged, dtk_pages, urlsplit(args.account).path.rstrip("/").split("/")[-1], browser_index)
        except (KeyError, TypeError, ValueError) as exc:
            if supplement:
                raise ValueError(f"抖音补证无法核验：{exc}") from exc
            result["dtk_import_error"] = str(exc)
        else:
            args.folder = merged
            result["route"] = "douyin_public_with_browser_index" if browser_index else "douyin_public_with_dtk"
    receipt = args.folder / "公开采集回执.json"
    public = json.loads(receipt.read_text(encoding="utf-8")) if receipt.is_file() else {}
    if public.get("input", {}).get("account_url") and identify(public["input"]["account_url"], source_key) != (platform, key):
        raise ValueError("采集回执的主页与请求不一致。")
    result["coverage"] = public.get("coverage")
    result["window"] = public.get("window_beijing")
    if platform == "YouTube" and "catalog_window_beijing" in public:
        result["catalog_window"] = public["catalog_window_beijing"]
        result["in_window_count"] = public.get("in_window_count")
        result["original_coverage"] = public.get("original_coverage")
        if "shorts_shelf" in public:
            result["shorts_shelf"] = public["shorts_shelf"]
    # The Bilibili collector already checks failures and date conflicts against the window.
    bili_window_checked = platform == "B站" and public.get("listing_window_complete") is True
    result["window_complete"] = public.get("window_complete") is True and (
        bili_window_checked or not (public.get("detail_errors") or public.get("date_conflicts"))
    )
    if requested := scope.get("requested_window"):
        coverage_window = result["window"]
        observed_on = window_date(public.get("collected_at"), scope["requested_timezone"])
        result["collected_window_beijing"] = coverage_window
        result["window_complete"] = bool(
            result["window_complete"] and scope["requested_timezone"] == "Asia/Shanghai"
            and coverage_window and coverage_window[0] <= requested[0] <= requested[1] <= coverage_window[1]
            and observed_on and requested[1] <= observed_on
        )
        if scope["requested_timezone"] == "Asia/Shanghai":
            result["window"] = requested
    if public:
        if platform == "抖音" and not public.get("window_complete"):
            result["next_collection"] = {"kind": "douyin_native_author_shelf",
                                         "homepage": public.get("homepage") or args.account,
                                         "reason": "作品窗口仍待核，需从原站作品栏继续",
                                         "source_dir": str(args.folder.resolve()), "resume_argument": "--douyin-index"}
            if public.get("verified_ids") == []:
                return {**result, "route": "public_collection_failed", "source_error": "已核主页，尚无可归属作品。"}
        if public.get("browser_index"):
            result["browser_index"] = public["browser_index"]
        season = public.get("season") or {}
        if public.get("scope"):
            result["scope"] = public["scope"]
            result["profile_post_count"] = public.get("profile_post_count")
        elif season.get("title"):
            result["season"] = season
            result["scope"] = "公开稿件详情与锚点合集，主页全量未核"
        else:
            result["scope"] = "公开检索候选稿件详情，合集及主页全量未核"
        result["collected_at"] = public.get("collected_at")
        result["comment_requests"] = public.get("comment_requests", [])
        if platform == "X" and "pages" in public:
            result["timeline_pages"] = public["pages"]
        if platform == "Instagram" and "visible_shelf" in public:
            result["visible_shelf"] = public["visible_shelf"]
        if result["route"] == "youtube_public":
            result["archive_probes"] = public["archive_probes"]
            result["original_coverage"] = public["original_coverage"]
    profiles = [{
        "account_id": row["account_id"], "url": row["profile_url"], "name": row["name"],
        "followers": row.get("follower_count"), "observed_on": row.get("collected_at", "")[:10],
        "source_url": row.get("source_url") or row["profile_url"], "bio": row.get("bio"),
    } for row, _ in load_files(args.folder, "*账号.csv")
        if row.get("platform") == platform and row.get("profile_url")]
    profiles.extend(public.get("profiles", []))
    if platform == "B站":
        result["target"] = key[1].strip("/")
        if public.get("input", {}).get("account_url") and result["route"] in {"bilibili_public", "evidence_import"}:
            if result["route"] == "evidence_import":
                result["route"] = "bilibili_public_replay"
                result["source_snapshot"] = public.get("collected_at")
            result["collections"] = [
                {**group, "url": f"https://space.bilibili.com/{result['target']}/lists/{group['id']}?type={group['kind']}"}
                for group in public.get("collections", [])
                if type(group.get("id")) is int and group["id"] > 0
                and group.get("kind") in {"season", "series"}
                and isinstance(group.get("name"), str) and group["name"].strip()
                and group.get("members")
            ]
            result["followup_collection"] = public.get("followup_collection") or {}
            result["year_reference_ids"] = public.get("year_reference_ids", [])
            result["archive"] = public.get("archive") or {}
            if shelf := public.get("archive_shelf"):
                result["profile_post_count"] = shelf.get("homepage_count")
                if not shelf.get("complete"):
                    result["next_collection"] = {
                        "kind": "bilibili_original_upload_catalog",
                        "homepage": args.account.rstrip("/") + "/upload/video",
                        "reason": shelf.get("stop") or "主页投稿目录未闭合",
                    }
            if catalog := public.get("supplementary_catalog"):
                result["supplementary_catalog"] = catalog
            readings = args.folder / READINGS_FILE
            if readings.is_file():
                result["original_readings"] = json.loads(readings.read_text(encoding="utf-8"))
    else:
        matches = {str(row["account_id"]) for row in profiles
                   if identify(row["url"], source_key) == (platform, key)}
        if result["route"] == "indexed_evidence":
            dossier = args.folder / "单博主标注.json"
            if dossier.is_file():
                matches.add(str(json.loads(dossier.read_text())["target"]))
        if len(matches) != 1:
            raise ValueError("导入材料未能把输入主页唯一绑定到平台账号 ID。请核对账号表。")
        result["target"] = matches.pop()
    result["profiles"] = profiles
    result["source_dir"] = str(args.folder.resolve())
    series_path = args.folder / SERIES_FILE
    if series_path.is_file():
        result["posting_series"] = read_series(series_path, args.account, lambda url: identify(url, source_key))
    career_path = args.folder / CAREER_FILE
    if career_path.is_file():
        result["follower_history"] = read_follower_history(career_path, args.account, lambda url: identify(url, source_key))
    timeline_path = args.folder / TIMELINE_FILE
    if timeline_path.is_file():
        if platform != "X":
            raise ValueError("逐帖时间线目前支持 X 原帖。")
        result["post_timeline"] = read_timeline(timeline_path, args.account, result["target"],
                                                lambda url: identify(url, source_key))
    return result


def observed_date(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def comparable_ages(posts):
    observed = {observed_date(p.get("collected_at")) for p in posts}
    published = {observed_date(p.get("published_at")) for p in posts}
    if not published or len(observed) != 1 or None in observed or None in published:
        return False
    return max(published) <= next(iter(observed)) and (max(published) - min(published)).days <= 30


def historical_peer_match(profiles, high, peer, metric_value):
    days = [observed_date(p.get("published_at")) for p in (high, peer)]
    if None in days:
        return False
    latest = min(days) + timedelta(days=30)
    snapshots = defaultdict(dict)
    for row in profiles:
        day = observed_date(row.get("observed_on"))
        fans = metric_value(row.get("followers"))
        if day and fans and row.get("source_url") and max(days) <= day <= latest:
            snapshots[str(row["account_id"])][day] = fans
    target, other = (snapshots[p["account_id"]] for p in (high, peer))
    return any(0.5 <= other[day] / target[day] <= 2 for day in target.keys() & other.keys())


def point_evidence(rows, posts, source_key, review_path):
    result, counts = {}, Counter()
    seconds_seen = set()
    for row in rows:
        pid, seconds, observation, url = (row.get(k) for k in POINT_FIELDS)
        post = posts.get(pid)
        second_text = parse_qs(urlsplit(url or "").query).get("t", [""])[0]
        if (not post or type(seconds) is not int or seconds < 0 or not observation or not url
                or source_key(url) != source_key(post["url"]) or second_text not in {str(seconds), f"{seconds}s"}
                or row.get("kind") not in {"画面", "作者字幕", "授权转写", "公开转写", "原音", "作者章节"}
                or (str(post.get("duration_seconds")).isdigit() and seconds >= int(post["duration_seconds"]))
                or (pid, seconds) in seconds_seen or "\n" in observation):
            raise ValueError("片内记录需要同一作品、不重复的观测和可复查的秒点链接。")
        if row.get("frame"):
            frame = (review_path.parent / row["frame"]).resolve() if review_path else None
            if (not frame or not frame.is_relative_to(review_path.parent.resolve()) or not frame.is_file()
                    or sha256(frame.read_bytes()).hexdigest() != row.get("sha256")):
                raise ValueError(f"原片画面回执不匹配：{pid} @ {seconds} 秒")
        seconds_seen.add((pid, seconds))
        counts[pid] += 1
        result[url] = f"- [原片 {seconds // 60:02d}:{seconds % 60:02d}]({url}) · {observation}"
    return result, counts


def public_comment_url(platform, url, comment_id):
    if platform == "B站":
        return f"{url}#reply{comment_id}"
    if platform == "YouTube" and re.fullmatch(r"Ug[A-Za-z0-9_-]{8,80}", comment_id):
        parts = urlsplit(url)
        video_ids = parse_qs(parts.query).get("v", [])
        if (parts.scheme == "https" and parts.netloc in {"youtube.com", "www.youtube.com", "m.youtube.com"}
                and parts.path == "/watch" and len(video_ids) == 1 and re.fullmatch(r"[\w-]+", video_ids[0], re.ASCII)):
            return f"https://www.youtube.com/watch?v={video_ids[0]}&lc={comment_id}"
    return url


def comment_evidence(themes, related, target_posts, platform):
    repeated = []
    for theme in themes:
        references = {(r["post_id"], str(r["comment_id"])): r for r in theme["references"]}
        counterexamples = {(r["post_id"], str(r["comment_id"])): r for r in theme.get("counterexamples", [])}
        if (not (references.keys() | counterexamples.keys()) <= related.keys()
                or references.keys() & counterexamples.keys()):
            raise ValueError("评论分类含其他账号、空正文、缺失 ID 或重复用作正反例的评论。")
        if len({pid for pid, _ in references}) < 2 or not theme.get("label"):
            continue
        group = {"label": theme["label"]}
        for role, annotations in (("examples", references), ("counterexamples", counterexamples)):
            group[role] = []
            for (pid, cid), annotation in annotations.items():
                source = related[pid, cid]
                excerpt = " ".join((annotation.get("excerpt") or source["text"][:42]).split())
                if not excerpt or excerpt not in " ".join(source["text"].split()):
                    raise ValueError(f"评论摘录和已取原文不符：{pid} / {cid}")
                url = target_posts[pid]["url"]
                comment_url = public_comment_url(platform, url, cid)
                group[role].append({"post_id": pid, "comment_id": cid, "post_url": url,
                                    "link": comment_url, "excerpt": excerpt, "sample_method": source["sampling"]})
        repeated.append(group)
    return repeated


def link_title(post):
    title = " ".join((post.get("title") or "原作").split()).replace("[", "［").replace("]", "］")
    if post.get("platform") == "抖音" and not title.startswith("#"):
        title = re.sub(r"(?:\s+#[^\s#]+)+$", "", title)
    if len(title) > 34:
        title = title[:33].rstrip(" ，。！？") + "…"
    return title


def work_row(post, role, metric_names, metric_value, *, rank_metric=None):
    title = link_title(post)
    if rank_metric not in (None, "views") and (count := metric_value(post.get(rank_metric))) is not None:
        readout = f"{metric_names[rank_metric]} {count:,}"
    elif (views := metric_value(post.get("views"))) is not None:
        if views >= 100_000_000:
            count = f"约 {views / 100_000_000:.2f} 亿"
        else:
            count = f"约 {views / 10_000:.1f} 万" if views >= 10_000 else f"{views:,}"
        readout = f"{count} 次{metric_names['views']}"
    elif post.get("views_text"):
        readout = " ".join(post["views_text"].split())
        readout = f"{metric_names['views']}「{readout}」"
    else:
        readout = next((f"{label} {value:,}" for field, label in metric_names.items()
                        if (value := metric_value(post.get(field))) is not None), "公开指标未取得")
    label = f"**{role}** " if role else ""
    return f"- {label}[{title}]({post['url']})，{readout}。"


def in_verified_window(post, bounds, window_status):
    published = observed_date(post.get("published_at"))
    return bool(published and bounds[0] <= published <= bounds[1]
                and window_status(post) != "outside" and not post.get("window_conflict"))


def breakout_evidence(posts, intake, metric_value, window_status, metric_names, *, preferred=None):
    """Compare the highest observation with the other works in one comparable cohort."""
    by_day = defaultdict(list)
    requested = intake.get("requested_window")
    window = requested or intake.get("window")
    timezone = intake.get("requested_timezone", "Asia/Shanghai") if requested else "Asia/Shanghai"
    bounds = tuple(map(observed_date, window)) if isinstance(window, (list, tuple)) and len(window) == 2 else ()
    profile = next((p for p in intake["profiles"] if str(p["account_id"]) == intake["target"]), {})
    name = " ".join((profile.get("name") or "目标账号").split()).replace("[", "［").replace("]", "］")
    scope = ("这段时间的普通投稿已查齐。" if intake.get("window_complete") else
             "这里对照的是能查到的作品，主页同期其他作品可能未收录。")
    rows = []
    result = {"window": window, "window_complete": intake.get("window_complete", False), "rows": rows}
    if not bounds or not all(bounds) or bounds[0] > bounds[1]:
        rows.append(f"[{name}]({intake['account_url']})的作品缺少可核对的日期，无法按同一段时间比较。")
        return result
    label = "北京时间" if timezone == "Asia/Shanghai" else timezone
    rows.append(f"比较范围是 {bounds[0]} 到 {bounds[1]}（{label}）发出的作品。{scope}")
    for post in posts:
        kind = post.get("type")
        snapshot = observed_date(post.get("collected_at"))
        published = observed_date(post.get("published_at"))
        inside = window_status(post) == "inside" if requested else in_verified_window(post, bounds, window_status)
        if kind and inside and snapshot and published and snapshot >= published:
            if intake["platform"] == "B站" and kind == "video" and re.match(
                r"^\s*[【\[]直播回放[】\]]", post.get("title") or ""
            ):
                kind = "live_replay"
            by_day[kind, snapshot].append(post)
    cohorts = []
    for (kind, day), group in by_day.items():
        for field in ("views", "likes"):
            values = [(post, value) for post in group if (value := metric_value(post.get(field))) is not None]
            if len(values) >= 3:
                cohorts.append((kind, day, field, values, len(group)))
    if not cohorts:
        rows.append("同一种形式里，同一天能查到同项数据的作品少于三条，无法比较代表作和其他作品的中位数。")
        return result
    selected = [item for item in cohorts if preferred and any(post["post_id"] == preferred for post, _ in item[3])]
    eligible = selected or cohorts
    field = "views" if any(item[2] == "views" for item in eligible) else "likes"
    eligible = [item for item in eligible if item[2] == field]
    sample_counts = Counter()
    for _, day, _, values, _ in eligible:
        sample_counts[day] += len(values)
    day = max(sample_counts, key=lambda day: (sample_counts[day], day))
    kind, _, _, values, group_size = max(
        (item for item in eligible if item[1] == day),
        key=lambda item: max(count for _, count in item[3]),
    )
    values.sort(key=lambda item: (-item[1], item[0]["post_id"]))
    winner, value = next((item for item in values if selected and item[0]["post_id"] == preferred), values[0])
    controls = [item for item in values if item[0]["post_id"] != winner["post_id"]]
    baseline = median(count for _, count in controls)
    multiple = round(value / baseline, 2) if baseline > 0 else None
    sample_total = sum(count for _, count in values)
    if field == "views" and sample_total:
        result["sample_view_share"] = value / sample_total
    peer, peer_value = min(controls, key=lambda item: abs(item[1] - baseline))
    metric = metric_names[field]
    format_label = {"video": "视频", "note": "图文", "live_replay": "直播回放",
                    "reel": "Reels", "post": "帖子", "X长文": "X 长文"}.get(kind, kind)
    coverage = f"查到 {group_size} 条{format_label}，其中 " if group_size != len(values) else ""
    cohort = f"{len(values)} 条有公开数据" if coverage else f"{len(values)} 条{format_label}有公开数据"
    rows.append(f"{day} 取数时，{coverage}{cohort}。各作品发布至取数的时间可能不同。")
    outcome = f"的累计{metric}为" if selected else f"的累计{metric}最高，为"
    tie = "（并列）" if any(value == count for _, count in controls) else ""
    ratio = f"，这篇是其他作品中位数的 **{multiple:.2f} 倍**" if multiple is not None else "，无法按零计算倍数"
    result["outcome_row"] = (f"在查到的 {len(values)} 条{format_label}里，"
                             f"[首看作品]({winner['url']}){outcome} **{value:,}**{tie}。"
                             f"其他 {len(controls)} 条的{metric}中位数是 **{format_views(baseline)}**{ratio}。")
    rows.append(f"[{link_title(winner)}]({winner['url']})发布于 {observed_date(winner['published_at'])}。")
    rows.append(f"最接近这个中位数的是 [{link_title(peer)}]({peer['url']})，{metric} **{peer_value:,}**。")

    def readable(post):
        return bool((post.get("body") or "").strip() and post.get("text_coverage") in {
            "full_article_text", "single_post_text", "linked_article_body", "full_text",
        })

    text_peers = [p for p, _ in controls if readable(p)]
    reading_links = [winner["url"], *(p["url"] for p in text_peers)] if readable(winner) and text_peers else []

    bookmark_comparison = []
    if metric_value(winner.get("saves")) is not None or any(metric_value(p.get("saves")) is not None for p, _ in controls):
        saves_label = metric_names.get("saves", "收藏")
        view_label = metric_names["views"]
        table = [f"| 同形式原作 | {view_label} | 点赞 | {saves_label} | {saves_label}／千次{view_label} |",
                 "| --- | ---: | ---: | ---: | ---: |"]
        focal_views, focal_saves = [metric_value(winner.get(key)) for key in ("views", "saves")]
        for post, _ in [(winner, value), *controls[:4]]:
            views, likes, saves = [metric_value(post.get(key)) for key in ("views", "likes", "saves")]
            per_thousand = f"{saves / views * 1000:.2f}" if saves is not None and views else "—"
            views_text = f"{views:,}" if views is not None else "—"
            likes_text = f"{likes:,}" if likes is not None else "—"
            saves_text = f"{saves:,}" if saves is not None else "—"
            table.append(f"| [{link_title(post)}]({post['url']}) | {views_text} | {likes_text} | {saves_text} | {per_thousand} |")
            if post is not winner and saves is not None and focal_saves is not None:
                totals = "代表作收藏更多" if focal_saves > saves else "代表作收藏更少" if focal_saves < saves else "收藏总量相同"
                rates = "无法比较每千次浏览收藏"
                if focal_views and views:
                    a, b = focal_saves * views, saves * focal_views
                    rates = ("代表作每千次浏览收藏更高" if a > b else "代表作每千次浏览收藏更低" if a < b
                             else "每千次浏览收藏相同")
                bookmark_comparison.append({"peer": post["url"], "total": totals, "per_thousand_views": rates})
        result["comparison_table"] = "\n".join(table)
        rows.append(result["comparison_table"])
        likes, saves = [metric_value(winner.get(key)) for key in ("likes", "saves")]
        if likes and saves is not None:
            rows.append(f"代表作的{saves_label}是点赞的 **{saves / likes:.2f} 倍**。")
    result.update(format=kind, format_label=format_label, snapshot_day=str(day), metric=field, metric_label=metric, n=len(values),
                  baseline_n=len(values) - 1, median=baseline, value=value, multiple=multiple,
                  winner={"id": winner["post_id"], "url": winner["url"],
                          "published_at": str(observed_date(winner["published_at"]))},
                  reading_links=reading_links, bookmark_comparison=bookmark_comparison,
                  cohort=[{"id": post["post_id"], "url": post["url"], "value": count,
                           "published_at": str(observed_date(post["published_at"])),
                           "saves": metric_value(post.get("saves"))} for post, count in [(winner, value), *controls]])
    if reading_links:
        ranks = {metric: 1 + sum(count > value for _, count in controls)}
        if len(bookmark_comparison) == len(controls):
            ranks["收藏"] = 1 + sum(row["total"] == "代表作收藏更少" for row in bookmark_comparison)
            if all(row["per_thousand_views"] != "无法比较每千次浏览收藏" for row in bookmark_comparison):
                ranks[f"每千次{view_label}收藏"] = 1 + sum(
                    row["per_thousand_views"] == "代表作每千次浏览收藏更低" for row in bookmark_comparison
                )
        result["representative_rank"] = {"样本数": len(values), "名次（1 为最高，相同数值并列）": ranks}
    return result


def reach_save_counterexample(breakout, target_posts, saves_label):
    cohort = breakout.get("cohort", [])
    if breakout.get("metric") != "views" or not cohort:
        return {}
    focal, *controls = cohort
    if focal["saves"] is None or not focal["value"]:
        return {}
    peer = max((row for row in controls if row["saves"] is not None and 0 < row["value"] < focal["value"]
                and row["saves"] * focal["value"] > focal["saves"] * row["value"]),
               key=lambda row: (row["saves"], row["value"]), default=None)
    if not peer:
        return {}
    metric = breakout["metric_label"]
    rows = [f"**{metric}和{saves_label}给出的两个结果**", "",
            f"| 同窗口、同形式原作 | 累计{metric} | {saves_label} | 每千次{metric}的{saves_label} |",
            "| --- | ---: | ---: | ---: |"]
    for row in (focal, peer):
        title = link_title(target_posts[row["id"]])
        rows.append(f"| [{title}]({row['url']}) | {row['value']:,} | {row['saves']:,} | "
                    f"{1_000 * row['saves'] / row['value']:.2f} |")
    rows.extend(("", f"{breakout['snapshot_day']} 同快照。累计数据，作品从发布到取数的时间可能不同。"))
    return {"url": peer["url"], "focal_url": focal["url"], "higher_total_saves": peer["saves"] > focal["saves"],
            "rows": rows}


def read_review_frames(intake, review, posts, review_path=None):
    source = (review_path.parent if review_path else Path(intake["source_dir"])).resolve()
    auto_frames = []
    for frame in review.get("frames", []):
        post = posts.get(frame["post_id"])
        asset = (source / frame["frame"]).resolve()
        second = frame["seconds"]
        if (not post or type(second) is not int or not 0 <= second < int(post["duration_seconds"])
                or not asset.is_relative_to(source / "原片画格")
                or asset.stem != f"{post['post_id']}-{second}s" or not asset.is_file()
                or sha256(asset.read_bytes()).hexdigest() != frame["sha256"]):
            raise ValueError("原片画格的作品、秒点或文件与回执不一致。")
        path = asset.relative_to(source.parent).as_posix()
        stamp = f"{second // 60:02d}:{second % 60:02d}"
        alt = f"原片画格 {stamp}"
        auto_frames.append({"path": path, "post_url": post["url"], "post_id": post["post_id"],
                            "seconds": second, "stamp": stamp, "embed": f"![{alt}](<{path}>)", "sha256": frame["sha256"],
                            "caption": f"[{link_title(post)}]({post['url']})的原片 {stamp}。" })
    return auto_frames


def public_review(intake, review, posts, comments, metric_value, by_section, *, distill=False):
    """Turn the automatically collected materials into reader-facing evidence."""
    works, feedback = by_section[WORKS_SECTION], by_section[FEEDBACK_SECTION]
    comparison = review.get("comparison") or {}
    ids = comparison.get("post_ids", [])
    pair = [posts[pid] for pid in ids if pid in posts]
    if not distill and len(ids) == 2 and len(pair) == 2 and len(set(ids)) == 2:
        works.extend(("**两条原作对照**",
                      "| 原作 | 发布日期 | 点赞 | 评论 | 收藏 | 分享 |",
                      "| --- | --- | ---: | ---: | ---: | ---: |"))
        for p in pair:
            raw_title = p.get("title") or "原作"
            title = re.sub(r"[\[\]|]", " ", raw_title)[:40].strip()
            values = [metric_value(p.get(key)) for key in ("likes", "comments", "saves", "shares")]
            counts = " | ".join(f"{n:,}" if n is not None else "—" for n in values)
            works.append(f"| [{title}]({p['url']}) | {p['published_at'][:10]} | {counts} |")

    auto_frames = read_review_frames(intake, review, posts)
    works.extend(frame["embed"] for frame in auto_frames)

    comment_posts = list(dict.fromkeys([*ids, *(pid for pid, _ in comments)])) if distill else (
        ids or list(dict.fromkeys(pid for pid, _ in comments))
    )
    for pid in comment_posts:
        matching = [c for (post_id, _), c in comments.items() if post_id == pid and len(c["text"].strip()) >= 7]
        ranked = sorted(matching, key=lambda c: (
            bool(re.search(r"[？?]|怎么|什么|多少|多大|多久|能不能", c["text"])),
            metric_value(c.get("likes")) or 0,
        ), reverse=True)
        for c in ranked[:2]:
            text = " ".join(c["text"].split())
            excerpt = (text[:30].rstrip("「」") + "…") if len(text) > 30 else text
            feedback.append(f"- 「{excerpt}」[原作评论区]({posts[pid]['url']})")
        if distill and len(feedback) >= 4:
            break

    dates = sorted({p["published_at"][:10] for p in posts.values()})
    day = intake["collected_at"][:10]
    coverage = "、".join(f"{label} {sum(metric_value(p.get(field)) is not None for p in posts.values())}/{len(posts)}"
                        for field, label in (("likes", "点赞"), ("comments", "评论"), ("saves", "收藏"), ("shares", "分享")))
    dates_label = dates[0] if len(dates) == 1 else f"{dates[0]} 至 {dates[-1]}"
    observed_frames = {(f["post_id"], f["seconds"]) for f in auto_frames}
    observed_frames.update((m["post_id"], m["seconds"]) for m in review.get("moments", []) if m.get("frame"))
    by_section[DATA_SECTION].extend([
        "| 这次查了什么 | 实际范围 |",
        "| --- | --- |",
        f"| 作品 | {dates_label} 发布的 {len(posts)} 条。{intake['scope']} |",
        f"| 公开指标 | {day} 累计快照。{coverage} |",
        f"| 原片画格 | {len({pid for pid, _ in observed_frames})} 条作品，共 {len(observed_frames)} 张 |",
    ])
    return auto_frames


def accept_evidence(record, intake, review, metric_value, window_status, source_key, metric_names, review_path=None,
                    *, distill=False):
    target, platform = intake["target"], intake["platform"]
    platform_posts = [p for p in record["posts"] if p["platform"] == platform and p.get("url")]
    target_posts = {p["post_id"]: p for p in platform_posts if p["account_id"] == target
                    and str(p.get("is_repost", "")).lower() not in {"true", "1"}}
    if not target_posts:
        raise ValueError("导入作品与输入账号的身份不一致或没有作品原链。")
    if any(source_key(p["url"])[0] not in POST_HOSTS[platform] for p in platform_posts):
        raise ValueError("作品原链与所属平台不一致。")
    posts_by_id = {p["post_id"]: p for p in platform_posts}
    if distill and (len(posts_by_id) != len(platform_posts)
                    or len({source_key(p["url"]) for p in platform_posts}) != len(platform_posts)):
        raise ValueError("同平台稿件 ID 或原作链接被绑定到多条记录，无法确认归属。")
    if distill:
        for post in platform_posts:
            path = source_key(post["url"])[1]
            if ((platform == "抖音" and not re.fullmatch(r"/(?:video|note)/\d+", path))
                    or (platform == "B站" and not path.startswith("/video/"))):
                raise ValueError("作品证据须链接到作品原页，不能使用搜索或聚合页面。")
            pid = post["post_id"]
            if ((platform == "抖音" and re.fullmatch(r"\d{17,20}", pid))
                    or (platform == "B站" and re.fullmatch(r"BV[0-9A-Za-z]{10}", pid))):
                if path.rsplit("/", 1)[-1] != pid:
                    raise ValueError("作品 ID 与原作链接不一致。")
    bounds = tuple(map(observed_date, intake.get("window") or []))
    inside = [p for p in target_posts.values()
              if (in_verified_window(p, bounds, window_status)
                  if distill and not intake.get("requested_window") and len(bounds) == 2 and all(bounds)
                  else window_status(p) == "inside")]

    selection = review.get("selection", {})
    high = target_posts.get(selection.get("high"))
    controls = [target_posts.get(pid) for pid in selection.get("controls", [])]
    if selection and (not high or len(controls) < 2 or not all(controls)
                      or len({p["post_id"] for p in [high, *controls]}) != len(controls) + 1):
        raise ValueError("选片必须是同账号一条候选与至少两条不同对照。")
    counter = target_posts.get(selection.get("counterexample"))
    if selection.get("counterexample") and (not counter or counter in [high, *controls]):
        raise ValueError("反例必须是同账号另一条作品。")
    floor = selection.get("views_floor")
    if floor is not None and (type(floor) is not int or floor <= 0):
        raise ValueError("绝对播放门槛必须为正整数。")
    qualified = bool(high and comparable_ages([high, *controls])
                     and all(window_status(p) == "inside" for p in [high, *controls])
                     and floor and selection.get("floor_basis")
                     and qualifies_breakthrough(high, controls, floor, metric_value))
    peer = posts_by_id.get(review.get("peer_work"))
    if review.get("peer_work") and (not peer or peer["account_id"] == target
                                   or str(peer.get("is_repost", "")).lower() in {"true", "1"}):
        raise ValueError("同行必须是同平台另一账号且提供可用作品。")
    profiles = {}
    for item in sorted(intake["profiles"], key=lambda p: p.get("observed_on") or ""):
        if metric_value(item.get("followers")) is not None:
            profiles[str(item["account_id"])] = item
    profile = profiles.get(target, {})
    peer_profile = profiles.get(peer["account_id"], {}) if peer else {}
    fans, other_fans = (metric_value(p.get("followers")) for p in (profile, peer_profile))
    ratio = other_fans / fans if fans and other_fans is not None else None
    peer_same_size = bool(peer and ratio is not None and 0.5 <= ratio <= 2 and profile.get("observed_on")
                          and profile["observed_on"] == peer_profile.get("observed_on"))
    peer_stage = bool(high and peer_same_size and review.get("stage_evidence")
                      and historical_peer_match(intake["profiles"], high, peer, metric_value)
                      and window_status(peer) == window_status(high) == "inside")

    pair_ids = (review.get("comparison") or {}).get("post_ids", [])
    public_pair = [target_posts[pid] for pid in pair_ids if pid in target_posts]
    max_comparison = 5 if distill else 2
    if (not 2 <= len(public_pair) <= max_comparison or len(public_pair) != len(pair_ids)
            or len(set(pair_ids)) != len(pair_ids)
            or (intake.get("requested_window") and any(p not in inside for p in public_pair))):
        public_pair = []
    examples = [high, *controls] if high else public_pair or sorted(
        target_posts.values(), key=lambda p: (window_status(p) != "inside", not p.get("title"))
    )[:2]
    required = [p["url"] for p in [*examples, counter, peer] if p] if high else [peer["url"]] if peer else []
    peer_rows = []
    if distill and peer:
        peer_urls = [item["url"] for item in intake["profiles"]
                     if str(item["account_id"]) == peer["account_id"] and item.get("url")]
        for url in peer_urls:
            if identify(url, source_key)[0] == platform:
                peer_rows.append(f"- [同行主页]({url}) · [{link_title(peer)}]({peer['url']})。")
        if not peer_rows:
            required = [url for url in required if url != peer["url"]]
    points = review.get("moments", [])
    point_posts = (target_posts | ({peer["post_id"]: peer} if peer_rows else {})) if distill else posts_by_id
    point_source = review_path or (Path(intake["source_dir"]) / "自动复核.json" if points else None)
    point_rows, point_counts = point_evidence(points, point_posts, source_key, point_source)
    observed_pair = [high, *controls] if high else public_pair
    moment_pair = bool(observed_pair and point_counts[observed_pair[0]["post_id"]] >= 2
                       and any(point_counts[p["post_id"]] >= 2 for p in observed_pair[1:]))
    all_comments = {(c["post_id"], c["comment_id"]): c for c in record["comments"]
                    if c["platform"] == platform and c["post_id"] in posts_by_id
                    and c["account_id"] == posts_by_id[c["post_id"]]["account_id"] and (c["text"] or "").strip()}
    related = {key: c for key, c in all_comments.items() if key[0] in target_posts}
    repeated = comment_evidence(review.get("comment_themes", []), related, target_posts, platform)
    sample_posts = len({pid for pid, _ in related})

    groups = defaultdict(list)
    for p in inside:
        name = review.get("groups", {}).get(p["post_id"])
        if name and metric_value(p.get("views")) is not None:
            groups[name].append(p)
    eligible = {name: posts for name, posts in groups.items() if len(posts) >= 3}
    comparable_groups = len(eligible) >= 2 and comparable_ages([p for posts in eligible.values() for p in posts])
    group_stats = {}
    if comparable_groups:
        for name, posts in eligible.items():
            values = [metric_value(p["views"]) for p in posts]
            group_stats[name] = {"n": len(values), "median": median(values), "min": min(values), "max": max(values),
                                 "posts": [p["post_id"] for p in posts]}
    by_section = defaultdict(list)
    scope, works, feedback = FACTS_SECTION, WORKS_SECTION, FEEDBACK_SECTION
    metric_names = {**metric_names, "views": {"YouTube": "观看", "X": "浏览"}.get(platform, "播放"),
                    "comments": "评论", "shares": "分享"}
    if platform == "X":
        metric_names.update(comments="回复", shares="转发", saves="书签")
    use_public_review = review_path is None and bool(review.get("comparison") or review.get("frames"))
    rank_metric = "likes" if use_public_review else "views"
    rank_pool = list(target_posts.values())
    if distill:
        types = defaultdict(list)
        for post in rank_pool:
            types[post.get("type") or "形式未标"].append(post)
        # The leaderboard uses the type and public metric with widest numeric coverage.
        rank_kind, rank_metric = max(
            ((kind, metric) for kind in types for metric in metric_names),
            key=lambda pair: sum(metric_value(p.get(pair[1])) is not None for p in types[pair[0]]),
        )
        rank_pool = types[rank_kind]
        if len(types) > 1:
            type_names = {"video": "视频", "note": "图文"}
            counts = "、".join(f"{len(posts)} 条{type_names.get(kind, kind)}"
                              for kind, posts in types.items())
            by_section[DATA_SECTION].append(f"样本含{counts}。")
    row_metric = rank_metric if distill else None
    if requested := intake.get("requested_window"):
        timezone = intake["requested_timezone"]
        by_section[scope].append(f"本次指定 {requested[0]} 至 {requested[1]}（{timezone}）。"
                                 f"已核窗内 {len(inside)} 条。"
                                 + ("该窗口已核齐。" if intake.get("window_complete") else "该窗口尚未核齐。"))
    elif intake.get("season") and intake.get("window"):
        start, end = intake["window"]
        season = intake["season"]
        by_section[scope].append(
            f"{start} 至 {end}（北京时间），「{season['title']}」公开合集内查到 "
            f"{len(season['in_window'])} 条，目标账号同期共查到 {len(inside)} 条。主页全部投稿未核。"
        )
    elif review.get("window_evidence"):
        by_section[scope].append(review["window_evidence"])
    elif distill and use_public_review and intake.get("coverage"):
        # The public review table already records the window and how it was verified.
        pass
    elif intake.get("coverage") and intake.get("window"):
        start, end = intake["window"]
        by_section[scope].append(
            f"{start} 至 {end}（北京时间），已核窗内 {len(inside)} 条。{intake['scope'].rstrip('。')}。"
        )
    elif intake.get("window"):
        start, end = intake["window"]
        by_section[scope].append(
            f"{start} 至 {end}（北京时间）的公开检索样本里有 {len(inside)} 条目标投稿。主页全部投稿未核。"
        )
    roles = {}
    if high:
        roles[high["post_id"]] = "账号历史突破作" if qualified else "样本里表现较高"
        roles.update((p["post_id"], "普通对照") for p in controls)
        if counter:
            roles[counter["post_id"]] = "反例"
        by_section[works].extend(work_row(target_posts[pid], role, metric_names, metric_value, rank_metric=row_metric)
                                 for pid, role in roles.items())
        if qualified:
            multiple = metric_value(high["views"]) / max(metric_value(p["views"]) for p in controls)
            by_section[works].append(f"这条的{metric_names['views']}约是普通对照里最高一条的 {multiple:.1f} 倍。")
    optional_works = [work_row(p, None, metric_names, metric_value, rank_metric=row_metric)
                      for pid, p in target_posts.items() if pid not in roles]
    ranked_posts = sorted(
        (p for p in rank_pool if metric_value(p.get(rank_metric)) is not None),
        key=lambda p: metric_value(p[rank_metric]), reverse=True,
    )
    ranked_rows = [work_row(p, roles.get(p["post_id"]), metric_names, metric_value, rank_metric=row_metric)
                   for p in ranked_posts[:10]]
    distinct_titles = {" ".join(p["title"].split()) for p in target_posts.values() if (p.get("title") or "").strip()}
    comment_totals = [count for p in target_posts.values()
                      if (count := metric_value(p.get("comments"))) is not None]
    measured_links = [p["url"] for p in rank_pool if p.get("views_text")
                      or any(metric_value(p.get(field)) is not None for field in metric_names)]
    shown_points = []
    for post in [high, *controls, counter]:
        if post:
            point = next((p for p in points if p["post_id"] == post["post_id"]), None)
            if point:
                shown_points.append(point["url"])
    if not shown_points:
        shown_points = ([p["url"] for p in points if p["post_id"] in target_posts][:2]
                        if distill else list(point_rows)[:2])
    by_section[works].extend(point_rows[url] for url in shown_points)
    for name, stats in group_stats.items():
        mid = f"{stats['median']:,.1f}".removesuffix(".0")
        by_section[works].append(
            f"- 「{name}」{stats['n']} 条，累计{metric_names['views']}的中位数为 {mid}，范围 {stats['min']:,}–{stats['max']:,}。"
        )
    if not distill and related:
        sampling = "；".join(sorted({c["sampling"] for c in related.values()}))
        by_section[feedback].append(f"从这个账号的 {sample_posts} 条投稿里查到 {len(related)} 条评论正文。{sampling.rstrip('。')}。")
    elif not distill:
        by_section[feedback].append("这次没查到观众的评论原文，重复追问暂时无法确认。")
    for theme in repeated:
        if not distill:
            question = theme["label"].strip()
            if not question.endswith(("。", "？", "！", "?", "!")):
                question += "。"
            by_section[feedback].append(f"**不同作品下都有人问** {question}")
        for key in ("examples", "counterexamples"):
            for row in theme[key]:
                label = "原评论" if row["link"] != row["post_url"] else "原作评论区"
                by_section[feedback].append(f"- 「{row['excerpt']}」[{label}]({row['link']})"
                                            + ("（不同体验）" if key == "counterexamples" else ""))
                if not distill:
                    required.append(row["link"])
    if not distill and sample_posts >= 2 and not repeated:
        if not use_public_review:
            by_section[feedback].append("目前还没确认同一个问题在不同作品下重复出现。")

    if use_public_review:
        auto_frames = public_review(intake, review, target_posts, related, metric_value, by_section, distill=distill)
        required.extend(target_posts[pid]["url"] for pid in (review.get("comparison") or {}).get("post_ids", [])
                        if pid in target_posts)
    else:
        auto_frames = read_review_frames(intake, review, target_posts, review_path) if review.get("frames") else []
        by_section[works].extend(frame["embed"] for frame in auto_frames)
    if distill:
        comparison = review.get("comparison") or {}
        scoped_format_pair = (platform == "YouTube" and intake.get("catalog_window") != intake.get("window")
                              and comparison.get("same_topic") is False and bool(public_pair))
        breakout_posts = ([target_posts[pid] for pid in comparison.get("post_ids", []) if pid in target_posts]
                          if scoped_format_pair else target_posts.values())
        breakout = breakout_evidence(breakout_posts, intake, metric_value, window_status, metric_names,
                                     preferred=high["post_id"] if high else None)
        posting = {}
        career = {}
        if intake.get("posting_series"):
            posting = posting_evidence(intake["posting_series"], observed_date(breakout.get("winner", {}).get("published_at")))
            by_section[DATA_SECTION].append(posting["scope"])
            career = career_evidence(intake["posting_series"], posting)
        if intake.get("follower_history"):
            history = intake["follower_history"]
            series = intake.get("posting_series", {})
            series_career = series.get("career", {})
            source = series_career.get("source_url", series.get("source_url", history["source_url"]))
            career = career_evidence({"source_url": source, "unit": series.get("unit"),
                                      "career": {**series_career, **history, "source_url": source}}, posting)
        archive = intake.get("archive", {})
        if archive.get("owned"):
            archive_history, archive_scope = archive_report_rows(archive, len(target_posts))
            career["history_rows"] = [*archive_history, "", *career.get("history_rows", [])]
            career["scope_rows"] = [*career.get("scope_rows", []), *archive_scope]
        timeline = (timeline_evidence(intake["post_timeline"], breakout.get("winner"), intake.get("posting_series"))
                    if intake.get("post_timeline") else {})
        comment_rows = list(dict.fromkeys(by_section.pop(FEEDBACK_SECTION, [])))
        window_posts = inside if intake.get("window") else target_posts.values()
        grouped = defaultdict(list)
        group_labels = review.get("groups", {})
        for post in window_posts:
            group = group_labels.get(post["post_id"])
            if group and (post.get("type") or "形式未标") == rank_kind:
                grouped[group].append(post)
        grouped = {name: posts for name, posts in grouped.items() if len(posts) >= 2}
        if len(grouped) >= 2:
            fields = [field for field in dict.fromkeys((rank_metric, "saves", "comments"))
                      if all(metric_value(post.get(field)) is not None
                             for posts in grouped.values() for post in posts)]
            if fields and comparable_ages([post for posts in grouped.values() for post in posts]):
                labels = " | ".join(metric_names[field] + "中位数" for field in fields)
                by_section[DEVELOPMENT_SECTION].extend((
                    "| 同期已分组内容 | 作品数 | " + labels + " |",
                    "| --- | ---: | " + " | ".join(["---:"] * len(fields)) + " |",
                ))
                for name, posts in grouped.items():
                    name = " ".join(name.replace("|", "／").split())
                    values = [median(metric_value(post[field]) for post in posts) for field in fields]
                    cells = " | ".join(f"{value:,.1f}".removesuffix(".0") for value in values)
                    by_section[DEVELOPMENT_SECTION].append(f"| {name} | {len(posts)} | {cells} |")
        snapshot_days = {observed_date(p.get("collected_at")) for p in observed_pair}
        formats = {p.get("type") for p in observed_pair}
        comparable = bool(len(formats) == len(snapshot_days) == 1 and None not in snapshot_days
                          and all(p.get("type") and observed_date(p.get("published_at"))
                                  and observed_date(p["published_at"]) <= observed_date(p["collected_at"])
                                  for p in observed_pair))
        comparison_fields = [
            field for field in ("views", "likes", "comments", "saves", "shares")
            if sum(metric_value(p.get(field)) is not None for p in observed_pair) >= 2
        ] if comparable else []
        first_work_pair = {}
        public_bilibili = intake.get("route") in {"bilibili_public", "bilibili_public_replay"}
        public_youtube = intake.get("route") == "youtube_public"
        comparison_label = ("同形式近期作品" if (review.get("comparison") or {}).get("same_topic") is False
                            else "同题原作")
        if len(observed_pair) == 2 and "views" in comparison_fields and (
                "saves" in comparison_fields or public_bilibili or public_youtube):
            first_work_pair = {
                "rows": [{"url": p["url"], "title": p["title"], "day": p["published_at"][:10],
                          "views": metric_value(p["views"]), "saves": metric_value(p.get("saves"))}
                         for p in sorted(observed_pair, key=lambda p: p["published_at"])],
                "snapshot": next(iter(snapshot_days)).isoformat(), "metric": metric_names["views"],
                "label": comparison_label,
            }
        if comparison_fields:
            # The comparison table and appendix already show the role rows' exact counts.
            role_rows = {work_row(target_posts[pid], role, metric_names, metric_value, rank_metric=row_metric)
                         for pid, role in roles.items() if pid != (counter or {}).get("post_id")}
            by_section[works] = [row for row in by_section[works] if row not in role_rows]
            label_row = " | ".join(metric_names[field] for field in comparison_fields)
            column_alignments = " | ".join(["---:"] * len(comparison_fields))
            comparison_rows = [f"| {comparison_label} | 发布日期 | {label_row} |", f"| --- | --- | {column_alignments} |"]
            for post in observed_pair:
                counts = [metric_value(post.get(field)) for field in comparison_fields]
                values = " | ".join(f"{count:,}" if count is not None else "—" for count in counts)
                day = (post.get("published_at") or "")[:10] or "—"
                comparison_rows.append(f"| [{link_title(post)}]({post['url']}) | {day} | {values} |")
            if breakout.get("reading_links"):
                breakout["appendix_table"] = "\n".join(comparison_rows)
            else:
                by_section[works].extend(comparison_rows)
        comparison_rates = []
        if not breakout.get("reading_links") and len(observed_pair) >= 2 and comparable:
            for field in ("saves", "comments"):
                rates = [(p, metric_value(p.get(field)), metric_value(p.get("views"))) for p in observed_pair]
                rates = [(post, 1000 * count / views) for post, count, views in rates if count is not None and views]
                if len(rates) < 2:
                    continue
                values = "、".join(f"[{link_title(p)}]({p['url']}) {rate:.1f}" for p, rate in rates)
                comparison_rates.append(f"- 按同批公开累计数折算，每千次{metric_names['views']}对应{metric_names[field]}：{values}。")
        if comment_totals and not archive.get("owned"):
            by_section[DATA_SECTION].append(
                f"{len(comment_totals)} 条作品有公开累计评论数，合计 {sum(comment_totals):,} 条。"
            )
        if related:
            by_section[DATA_SECTION].append(
                f"读到 {sample_posts} 条作品下的 {len(related)} 条评论正文，仅覆盖所取样本。"
            )
        coverage = "、".join(f"{metric_names[field]} {sum(metric_value(p.get(field)) is not None for p in target_posts.values())}/{len(target_posts)}"
                             for field in ("views", "likes", "comments", "saves", "shares"))
        if not archive.get("owned"):
            by_section[DATA_SECTION].append(f"本次核对 {len(target_posts)} 条目标作品。取得公开计数的作品数为{coverage}。")
        by_section[DATA_SECTION][:0] = by_section.pop(FACTS_SECTION, [])
        shorts = intake.get("shorts_shelf") if platform == "YouTube" else None
        if shorts and shorts.get("ids"):
            from youtube_public import short_coverage_text

            by_section[DATA_SECTION].append(f"[官方 Shorts 页]({shorts['url']}){short_coverage_text(shorts)}")
        if scoped_format_pair:
            by_section[DATA_SECTION].extend(breakout["rows"])
            if inside:
                by_section[CASE_HISTORY].append("**研究窗口内已核长视频**")
                for post in sorted(inside, key=lambda post: post["published_at"]):
                    row = work_row(post, None, metric_names, metric_value)
                    by_section[CASE_HISTORY].append(f"- {post['published_at'][:10]} · {row[2:]}")
        by_section = {DISTILL_SECTIONS.get(section, section): rows for section, rows in by_section.items() if rows}

    gaps = [reason for condition, reason in (
        (qualified, "账号历史突破作未确认"),
        (moment_pair, "代表作与普通作的原片秒点对照不足"),
        (bool(repeated), "可回查的跨帖重复评论证据不足"),
        (any(theme["counterexamples"] for theme in repeated), "跨帖问题的不同体验或反例不足"),
        (counter, "同账号作品反例未核"),
        (peer_stage, "同量级同行的同阶段同窗绩效未核实"),
        (comparable_groups, "内容类型的稳定性未能比较"),
        (intake.get("coverage") == "已覆盖实际窗口" or intake.get("season") or review.get("window_evidence"),
         "样本窗口及列表边界待核"),
    ) if not condition]
    status = "部分诊断" if gaps else "证据齐备"
    analysis_groups = defaultdict(list)
    for post in inside or target_posts.values():
        group = review.get("groups", {}).get(post["post_id"])
        if group:
            analysis_groups[group].append(post["url"])
    return {
        "status": status, "label": RANGE_LINE.format(status), "gaps": gaps, "target_works": len(target_posts),
        "distill": distill,
        "input_line": f"**输入** {platform} · {' '.join(intake['niche'].split())} · [账号主页]({intake['account_url']})",
        "task_line": intake.get("task_line"),
        "rank_label": "账号历史突破作" if qualified else "样本对照",
        "breakthrough_floor": floor, "breakthrough_floor_basis": selection.get("floor_basis"),
        "comparison_sample": [{key: p.get(key) for key in ("url", "title", "views", "published_at")} for p in examples],
        "analysis_comparison_links": [p["url"] for p in observed_pair],
        "analysis_groups": dict(analysis_groups),
        "in_window": len(inside), "target_comment_count": len(related), "target_posts_with_comments": sample_posts,
        "breakthrough_verified": qualified, "moment_pair": moment_pair, "peer_stage_verified": peer_stage,
        "peer_follower_ratio": ratio, "peer_same_size": peer_same_size,
        "groups_with_views": {name: len(posts) for name, posts in groups.items()},
        "group_stats": group_stats, "comparable_groups": comparable_groups,
        "auto_frames": auto_frames, "peer_rows": peer_rows,
        "comment_themes": repeated, "required_links": list(dict.fromkeys(required)),
        "target_links": [p["url"] for p in target_posts.values()],
            "same_topic_reading": [p["url"] for p in public_pair] if distill and public_pair and (
                (review.get("comparison") or {}).get("same_topic") is not False) and all(
            p.get("caption_text") or p.get("chapters") or p.get("body") or p.get("description")
            or intake.get("original_readings", {}).get(p["post_id"], {}).get("segments")
            for p in public_pair
        ) else [],
        "measured_target_links": measured_links,
        "platform_post_links": [p["url"] for p in platform_posts],
        "platform_post_owners": {p["url"]: p["account_id"] for p in platform_posts},
        "known_comment_links": [link for pid, cid in all_comments
                                if (link := public_comment_url(platform, posts_by_id[pid]["url"], cid))
                                != posts_by_id[pid]["url"]],
        "moments": [{k: row[k] for k in (*POINT_FIELDS, "kind")} for row in points],
        "verified_moment_rows": list(point_rows.values()),
        "required_rows": dict(by_section),
        **({
            "breakout": breakout,
            "reach_vs_saves": reach_save_counterexample(breakout, target_posts, metric_names["saves"]),
            "first_work_pair": first_work_pair,
            "scoped_format_pair": scoped_format_pair,
            "catalog": catalog_evidence(intake, target_posts),
            "archive": archive,
            "original_readings": {
                target_posts[pid]["url"]: {
                    **reading, "duration_seconds": reading.get("duration_seconds") or
                    metric_value(target_posts[pid].get("duration_seconds")),
                }
                for pid, reading in intake.get("original_readings", {}).items() if pid in target_posts
            },
            "posting_rhythm_rows": posting.get("rhythm_rows", []),
            "post_timeline": timeline,
            "career": career,
            "comment_rows": comment_rows,
            "comparison_rates": comparison_rates,
            "profile_rows": [
                f"[账号主页]({intake['account_url']})的公开快照（{profile['observed_on']}）记录有 {fans:,} "
                f"{'订阅者' if platform == 'YouTube' else '粉丝'}。"
            ] if (fans is not None and profile.get("url")
                  and source_key(profile["url"]) == source_key(intake["account_url"])
                  and re.fullmatch(r"\d{4}-\d{2}-\d{2}", profile.get("observed_on") or "")) else [],
        } if distill else {}),
        "optional_work_rows": optional_works,
        "target_works_with_numeric_views": sum(metric_value(p.get("views")) is not None for p in target_posts.values()),
        "rank_metric": metric_names[rank_metric],
        "ranked_work_rows": ranked_rows,
        "ranked_work_moment_rows": {
            rank: [point_rows[p["url"]] for p in points if p["post_id"] == post["post_id"]]
            for rank, post in zip(ranked_rows, ranked_posts)
        },
        "minimum_topic_ideas": min(5, len(distinct_titles)),
        "target_public_comment_total": {"works_with_count": len(comment_totals),
                                        "count": sum(comment_totals) if comment_totals else None},
    }


POST_HOSTS = {"B站": {"bilibili.com"}, "抖音": {"douyin.com"}, "YouTube": {"youtube.com", "m.youtube.com"},
              "X": {"x.com", "twitter.com"}, "Instagram": {"instagram.com"}}


def work_key(url, source_key):
    host, path = source_key(url)
    if host in {"youtube.com", "m.youtube.com"}:
        return "youtube.com", path.replace("/shorts/", "/watch/", 1)
    if host in {"x.com", "twitter.com"}:
        if match := re.search(r"/status/(\d+)$", path):
            return "x.com", match[1]
    if host == "instagram.com":
        if match := re.fullmatch(r"/(?:(?:[A-Za-z0-9_.]+)/)?(?:p|reel|tv)/([A-Za-z0-9_-]+)", path):
            return host, match[1]
    return host, path


def unsupported_media_claim(prose):
    for clause in re.split(r"[。！？\n，；]", prose):
        if re.search(r"(?:未|没|不能|无法|不宜|不据此|无从).{0,10}(?:核|证|推断|视为|当作|看见|拍到|出现|留存|回访)", clause):
            continue
        if re.search(r"能看见.{0,12}(?:亮|熄灭).{0,8}(?:场面|画面)|镜头(?:拍到|拍下|确实记录了)|"
                     r"(?:抽看|抽取|截取|已核|已取)(?:到|的)?(?:的)?画格(?:里|中|(?:可以|能够)?(?:显示|看见|看出))|"
                     r"画面(?:里|中)(?:实际|确实)?(?:出现了|看得到)|"
                     r"(?:现场|实拍)画面(?:能|可以|足以)(?:证明|证实|确认)|"
                     r"(?:全片|全程).{0,20}(?:镜头|露出)|"
                     r"(?:全片|全程).{0,20}反复出现|镜头始终(?:贴|对准|跟着)|"
                     r"(?:正片|长集).{0,8}反复出现", clause):
            return "原作画面判断须引用已核画格与对应秒点。逐字稿中的回述只支持作者原话。"
        if re.search(r"(?:留存率|完播率|回访率)(?:更高|提高|提升|上升|更好)|"
                     r"(?:提高|带来|提升|推高|改善)(?:了)?(?:留存率|完播率|回访率)|"
                     r"全集里最能留住人|把观众拉回来", clause):
            return "完播、留存和回访变化须有该作品的实际行为数据。"
    return None

def niche_issues(section, basis, intake, public_links, source_key):
    """Check that each comparison has a public creator page and their original work."""
    peers, heading, conclusion = section.partition(f"### {NICHE_CONCLUSION}\n")
    issues = []
    if not heading or not conclusion.strip() or re.search(r"(?m)^### ", conclusion):
        issues.append("赛道延伸末尾缺少「看完这些，再回头判断这位博主」")
    link_pattern = r"\]\((https?://[^\s)]+)\)"
    target_posts = {source_key(url) for url in basis["target_links"]}
    if not target_posts.intersection(source_key(url) for url in re.findall(link_pattern, conclusion)
                                     if url.startswith("https://")):
        issues.append("赛道回看缺少目标作者的原作依据")
    official_work = {
        "B站": r"/video/BV[0-9A-Za-z]{10}",
        "抖音": r"/(?:video|note)/\d{17,20}",
        "YouTube": r"/(?:watch|shorts|live)/[0-9A-Za-z_-]{11}",
        "X": r"/[0-9A-Za-z_]+/status/\d+",
        "Instagram": r"/(?:p|reel)/[0-9A-Za-z_-]+",
    }
    target = identify(intake["account_url"], source_key)
    seen = set()
    for line in peers.splitlines():
        if not line.startswith("- "):
            continue
        links = re.findall(link_pattern, line)
        if len(links) < 2:
            issues.append("每条同行对照都需要主页和代表原作链接")
            continue
        try:
            platform, profile = identify(links[0], source_key)
        except ValueError:
            issues.append("同行对照的第一条链接须是作者主页")
            continue
        if (platform, profile) == target or (platform, profile) in seen:
            issues.append("赛道延伸混入了目标账号或重复同行")
        seen.add((platform, profile))
        verified_work = False
        for url in links[1:]:
            host, path = source_key(url)
            if (host in POST_HOSTS[platform] and re.fullmatch(official_work[platform], path)
                    and (host, path) not in target_posts):
                verified_work = True
            elif not (verified_work and platform == "抖音" and host == "douyin.com"
                      and re.fullmatch(r"/shipin/\d+", path)):
                issues.append("同行作品须是同平台的公开原作，且属于其他账号")
        if not verified_work:
            issues.append("每条同行对照都需要可直达的代表原作")
    if not seen and NICHE_GAP not in peers:
        issues.append("赛道延伸缺少原作对照或具体的取证范围")
    if seen and NICHE_GAP in peers:
        issues.append("赛道延伸的对照与取证说明矛盾")
    if any(not url.startswith("https://") or source_key(url) not in public_links | target_posts
           for url in re.findall(link_pattern, section)):
        issues.append("赛道延伸使用了未出现在公开检索或已核材料里的链接")
    return list(dict.fromkeys(issues))


def draft_rules():
    return (
        "标题下面依次原样写 input_line 和 task_line，再用「**你会拿到** 」说一句实际交付。"
        "把 required_rows 的证据原文放进同名小节。范围和评论样本数可以与解释放在同一段。"
        f"在「{WORKS_SECTION}」按 ranked_work_rows 的已有顺序逐行照录，列表外的必用对照单列，重合行只写一次。"
        "每一条排行的数据行下面紧接两空格加「**可以学** 」和不同的具体做法。"
        "该作有 ranked_work_moment_rows 时，接着缩进两空格放至少一条完整原片行。"
        "其余作品以标题、文案或评论出发，写成用户可以试拍的做法。只在数据小节一次性交代片内观察的范围。"
        "已引用的原片行别在后面重复。"
        "缺可排序数值时从 optional_work_rows 补本题作品与可见指标。"
        "作品播放、观看或浏览数字沿用已核行。其他叙述用定性概括，一条链接给一次即可。"
        "任何原片秒点和观察必须一起逐字照录 verified_moment_rows 中完整的那一行，不要把带秒点的链接嵌入句子。"
        "同行原作有用时告诉用户具体能借哪一点，并交代当前规模和历史表现的可比范围。"
        "作品未达到门槛时只说样本内相对表现。转发只作传播背景。"
        "有同题表格时放在排行前，逐张嵌入提供的 Markdown 图片行，按附件顺序观察图中真的出现了什么。"
        "把两条作品放在同一处比较。告诉读者看得到的呈现差异、这些差异如何影响下一条试拍，以及累计值的比较边界。"
        "评论原话用本次给出的短摘录，各自放回所属原帖；判断跨帖共性时解释两条意见具体哪里一致。"
        "样本数据小节用 target_public_comment_total 交代样本中有公开累计评论数的作品数及合计。"
        "备选题目给独立的带编号候选清单，有充分材料时做足十五条，至少达到 minimum_topic_ideas。"
        "用户要一个下一期建议时，在题单之后选一个写完整脚本。"
        "正文用自然短段，给需要的作品和证据，不搬证据账本、诊断等级或取数操作。"
        "第二段先说明最值得借的做法及原因，再独立交成品。默认给一条能照拍的短片，用户明确要求对照实验时再展开。"
    )


def shooting_sheet_draft(answer):
    heading = f"### {ACTION_SECTION}\n"
    body = answer.partition(heading)[2].strip()
    fields = dict(re.findall(r"^\*\*([^*\n]+)\*\* ([^\n]+)", body, re.M))
    duration = re.fullmatch(r"(\d+) 秒", fields.get("时长", "").strip())
    ranges = [(int(start), int(end)) for start, end in re.findall(
        r"^\| (\d+)[–-](\d+) 秒 \| [^|\n]+ \| [^|\n]+ \|\s*$", body, re.M
    )]
    if not set(SHEET_FIELDS) <= fields.keys() or not duration or not ranges:
        return "", ["独立拍摄单缺少标题、时长、现场准备、镜头表或 A/B 步骤"]
    starts, ends = zip(*ranges)
    if (starts != (0, *ends[:-1]) or ends[-1] != int(duration[1])
            or any(end <= start for start, end in ranges)):
        return "", ["拍摄单镜头时间有遗漏、重叠或与总时长不符"]
    return f"# {fields['标题'].strip()}｜拍摄单\n\n{body}\n", []


def draft_issues(answer, basis, source_key):
    issues = []
    links = re.findall(r"\]\((https?://[^\s)]+)\)", answer)
    originals = {source_key(link) for link in links}
    if any((url not in links if "t=" in url or "#reply" in url or "lc=" in url else source_key(url) not in originals)
           for url in basis["required_links"]):
        issues.append("报告未引用已核对照原作、评论原帖或实际秒点")
    target_keys = {source_key(link) for link in basis["target_links"]}
    if len(originals & target_keys) < min(2, basis["target_works"]):
        issues.append("报告需要链接到至少两条已取得的目标作品")
    post_keys = {source_key(link) for link in basis["platform_post_links"]}
    timed_links = {url for url in links if source_key(url) in post_keys
                   and {"t", "start"} & parse_qs(urlsplit(url).query).keys()}
    if timed_links - {row["url"] for row in basis["moments"]}:
        issues.append("报告使用了未登记核读的作品秒点")
    if "required_rows" in basis:
        distill = basis.get("distill", False)
        intro = re.split(r"^## ", answer, maxsplit=1, flags=re.M)[0]
        if distill and not re.fullmatch(r"# [^\n]+\n*", intro.strip()):
            issues.append("账号标题后需直接进入第一项")
        if not distill and basis["input_line"] not in {line.rstrip() for line in intro.splitlines()}:
            issues.append("报告开头未写明本次平台、赛道和账号主页")
        if not distill and basis.get("task_line") and basis["task_line"] not in {line.rstrip() for line in intro.splitlines()}:
            issues.append("报告开头未写明本次研究任务")
        if distill and re.search(
            r"(?m)^\s*(?:#{1,6}\s+|[-*]\s+)?(?:\*\*)?(?:实际输入|输入|本次任务|默认任务|你会拿到)"
            r"(?=\*\*|[:：\s]|$)", answer
        ):
            issues.append("成稿回显了内部报单或任务字段")
        if distill and any(RANGE_LINE.format(status) in answer for status in ("部分诊断", "证据齐备")):
            issues.append("成稿包含内部诊断等级")
        if distill and re.search(
            r"(?m)^\s*(?:#{1,6}\s+|[-*]\s+)?(?:\*\*)?(?:下一条先拍什么|下一期(?:选题|拍什么|建议)|"
            r"备选题目|可以直接用的稿子|拍摄单|拍摄脚本|试拍脚本|观众在问什么)(?=\*\*|[:：\s]|$)", answer
        ):
            issues.append("成稿包含额外的拍摄交付或单设评论小节")
        if re.search(r"(?m)^\s*(?:-\s*)?\*\*证据缺口(?:[：:])?\*\*", answer):
            issues.append("报告逐条标证据缺口，影响正文阅读")
        heading = "##" if distill else "#{2,3}"
        sections = dict(re.findall(rf"^{heading} ([^\n]+)\n(.*?)(?=^{heading} |\Z)", answer, flags=re.M | re.S))
        idea_count = len(re.findall(r"^\d{1,2}\. \S", sections.get(IDEAS_SECTION, ""), re.M))
        if not distill and not basis["minimum_topic_ideas"] <= idea_count <= 15:
            issues.append("选题灵感缺少基于已有素材的编号候选清单")
        works = DISTILL_SECTIONS[WORKS_SECTION] if distill else WORKS_SECTION
        data_section = sections.get(works, "")
        data_lines = [line.rstrip() for line in data_section.splitlines()]
        ranked_rows = basis["ranked_work_rows"]
        if [line for line in data_lines if line in ranked_rows] != ranked_rows:
            issues.append("作品对照缺少按公开数值排序的样本前十行，或顺序有误")
        for block in re.split(r"(?m)(?=^- )", "\n".join(data_lines)):
            lines = block.splitlines()
            if not lines or lines[0] not in ranked_rows:
                continue
            notes = {line.strip() for line in lines[1:] if line.startswith("  ")}
            known_points = set(basis["ranked_work_moment_rows"][lines[0]])
            if not distill and not any(re.match(r"\*\*可以学\*\* \S", line) for line in notes):
                issues.append("有排行作品缺少自己的可借鉴做法")
            if known_points and not notes & known_points:
                issues.append("有排行作品的已核片内证据没有放在该条下面")
        shown_rows = set(data_lines) & set(
            basis["required_rows"].get(works, []) + basis["optional_work_rows"] + ranked_rows
        )
        measured = {source_key(url) for url in basis["measured_target_links"]}
        shown = {source_key(url) for url in re.findall(r"\]\((https?://[^\s)]+)\)", "\n".join(shown_rows))}
        if len(measured & shown) < min(2, len(measured)):
            issues.append("作品清单缺少有公开指标的已核数据行")
        approved = {line for rows in basis["required_rows"].values() for line in rows}
        approved.update(shown_rows, basis["verified_moment_rows"])
        cited = re.findall(r"\]\((https?://[^\s)]+)\)", data_section)
        if len({source_key(url) for url in cited} & target_keys) < min(2, basis["target_works"]):
            issues.append(f"「{works}」缺少已核目标原作链接")
        for section, rows in basis["required_rows"].items():
            lines = sections.get(section, "").splitlines()
            missing = {row for row in rows if not any(
                line.strip() == row or (
                    (section in {FACTS_SECTION, DISTILL_SECTIONS[DATA_SECTION]}
                     or (section == FEEDBACK_SECTION and row.startswith("从这个账号的 ")))
                    and row in line
                )
                for line in lines
            )}
            if any(row.startswith("- [原片 ") for row in missing):
                issues.append("片内秒点与已核观察文字不一致或缺失")
            if section == FEEDBACK_SECTION and missing:
                issues.append("评论样本、跨帖问题或反例未进入正文")
            if missing:
                issues.append(f"「{section}」缺少或修改了已核证据行")
        peer_section = sections.get(NICHE_SECTION, "").partition(f"### {NICHE_CONCLUSION}\n")[0]
        peer_rows = {line for line in peer_section.splitlines() if line.startswith("- ")}
        sample_rows = set(sections.get(DISTILL_SECTIONS[DATA_SECTION], "").splitlines())
        for line in answer.splitlines():
            if line.strip() in approved:
                continue
            if any(f"]({url})" in line for url in timed_links):
                issues.append("片内秒点与已核观察文字不一致或缺失")
            if distill and line in peer_rows:
                # Independently sourced peer metrics are checked in the niche section.
                continue
            prose = re.sub(r"\]\(https?://[^)]+\)", "]", line)
            prose = CHINESE_DATE.sub("当日", prose)
            if distill and not basis["target_works_with_numeric_views"] and line in sample_rows:
                # A verified count of works with missing data is not a view total.
                prose = re.sub(
                    rf"(?:播放|浏览|观看)(?:量|数)?\s*{basis['target_works']}\s*条\s*均为\s*(?:「—」|“—”|—)",
                    "样本未取得该指标", prose,
                )
            if VIEW_MENTION.search(prose):
                issues.append("正文有脱离原作证据行的播放数字")
        if basis.get("auto_frames"):
            images = set(re.findall(r"(?m)^!\[[^\n]*", data_section))
            if images != {frame["embed"] for frame in basis["auto_frames"]}:
                issues.append("同题作品节的原片画格与本次实际取帧不一致")
    for cover in basis.get("covers", []):
        path = cover["report_path"]
        if f"]({path})" not in answer and f"](<{path}>)" not in answer:
            issues.append("报告缺少已核原作封面链接")
    comments = {url for url in links if source_key(url) in post_keys and (urlsplit(url).fragment.startswith("reply")
                or "lc" in parse_qs(urlsplit(url).query, keep_blank_values=True))}
    if comments - set(basis["known_comment_links"]):
        issues.append("报告使用了无法归到原帖的评论链接")
    if (not basis["breakthrough_verified"] and re.search(
        r"(?m)^#{1,6} .*?(爆款|突破作)|\*\*(?:账号历史突破作|赛道爆款|爆款作品)\*\*"
        r"|(?:是|称作|选作)这?(?:个|位)?(?:账号的)?(?:历史突破作|赛道爆款|爆款作品)", answer
    )):
        issues.append("报告把未达到准入条件的作品当成突破作")
    return list(dict.fromkeys(issues))


REPORT_LINK = re.compile(r"(?P<image>!?)\[(?P<label>[^\]\n]*)\]\((?:<(?P<angle>[^<>\n]+)>|(?P<bare>[^\s)]+))\)")
DIRECT_WORK = {
    "B站": r"/video/(?:BV[0-9A-Za-z]{10}|av\d+)",
    "抖音": r"/(?:video|note)/\d{17,20}",
    "YouTube": r"/(?:watch|shorts|live)/[0-9A-Za-z_-]{11}",
    "X": r"/[0-9A-Za-z_]+/status/\d+",
    "Instagram": r"/(?:p|reel)/[0-9A-Za-z_-]+",
}
REPORT_METRIC = re.compile(
    r"(?:\d[\d,.]*\s*[万亿千百kKwW]?\s*(?:次|个|条)?\s*"
    r"(?:点赞|赞(?![同许助美扬成])|评论|回复|收藏|书签|分享|转发|投币|弹幕|粉丝|关注者|订阅者|订阅数)"
    r"|(?:点赞|获赞|评论|回复|收藏|书签|分享|转发|投币|弹幕|粉丝|关注者|订阅者|订阅数)"
    r"(?:量|数)?\s*(?:约|为|达|共|超过|累计|[:：])?\s*\d"
    r"|(?:留存率|完播率|转化率|成交量|GMV|报价|客单价|收入|受众占比)"
    r"[^。！？；，、\n]{0,8}\d|(?:¥|￥)\s*\d)",
    re.I,
)


def link_destination(match):
    return match["angle"] or match["bare"]


def account_resource_display(line):
    content = line.removeprefix("- 已核账号资源 ")
    category, separator, observation = content.partition("｜")
    if separator and category in CASE_RESOURCES:
        return f"- **{category}来源**　{observation}"
    return f"- {content}"


def external_rows(materials, intake, basis, source_key):
    """Allow explicit verified peers, or a verified resource paired with the target homepage."""
    rows = set(basis["peer_rows"])
    target = identify(intake["account_url"], source_key)
    target_links = {source_key(url) for url in basis["target_links"]}
    post_owners = {source_key(url): owner for url, owner in basis["platform_post_owners"].items()}
    profile_owners = {identify(row["url"], source_key): str(row["account_id"]) for row in intake["profiles"]
                      if row.get("url") and row.get("account_id")}
    for material in materials:
        for line in material.splitlines():
            if not line.startswith("- "):
                continue
            links = [link_destination(m) for m in REPORT_LINK.finditer(line)]
            if len(links) != 2 or not all(url.startswith("https://") for url in links):
                continue
            try:
                platform, profile = identify(links[0], source_key)
                host, path = source_key(links[1])
            except ValueError:
                continue
            if (platform, profile) == target:
                if line.startswith("- 已核账号资源 ") and not path.startswith("/shipin/"):
                    rows.add(line)
                    rows.add(account_resource_display(line))
                continue
            if (host in POST_HOSTS[platform] and re.fullmatch(DIRECT_WORK[platform], path)
                    and (host, path) not in target_links
                    and ((host, path) not in post_owners
                         or profile_owners.get((platform, profile)) == post_owners[host, path])
                    and (platform != "X" or path.split("/")[1].casefold() == profile[1].strip("/"))):
                rows.add(line)
    return sorted(rows)


def supporting_sources(materials, intake, basis, source_key):
    """Associate references with a reviewed original, or with the appendix's collection scope."""
    sources = defaultdict(set)
    dates = defaultdict(set)
    target_links = {source_key(url) for url in basis["target_links"]}
    profile_key = source_key(intake["account_url"])
    for material in materials:
        for line in material.splitlines():
            label, _, _ = line.partition("｜")
            if label not in {"- 已核原作资料", "- 已核采集来源"}:
                continue
            links = [link_destination(match) for match in REPORT_LINK.finditer(line) if not match["image"]]
            if len(links) != 2 or not all(url.startswith("https://") for url in links):
                continue
            original, reference = links
            ref = urlsplit(reference)
            if not ref.hostname or ref.netloc != ref.hostname:
                continue
            key = source_key(original)
            if label == "- 已核原作资料" and key in target_links:
                sources[reference].add(original)
                note = REPORT_LINK.sub("", line)
                dates[reference].update(day for day in re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", note)
                                        if observed_date(day))
            elif label == "- 已核采集来源" and key == profile_key:
                sources[reference].add(CASE_SCOPE)
    return ({url: sorted(anchors) for url, anchors in sorted(sources.items())},
            {url: sorted(days) for url, days in sorted(dates.items()) if days})


def breakdown_rows(review, basis, source_key):
    """Bind external commentary to an already reviewed moment of the target's work."""
    target_links = {source_key(url) for url in basis["target_links"]}
    target_moments = {row["url"] for row in basis["moments"] if source_key(row["url"]) in target_links}
    rows = []
    for item in review.get("breakdowns", []):
        url, credit, observation, original = (
            item.get(field, "") for field in ("url", "credit", "observation", "original_moment")
        )
        if not all(isinstance(value, str) and value.strip() for value in (url, credit, observation, original)):
            raise ValueError("外部拆解需要原视频、署名、核读摘要和目标作品的已核秒点。")
        parsed = urlsplit(url)
        host, path = source_key(url)
        if (parsed.scheme != "https" or parsed.netloc != parsed.hostname or parsed.fragment
                or re.search(r"[\s<>()[\]]", url)
                or (host, path) in target_links or original not in target_moments
                or not any(host in POST_HOSTS[platform] and re.fullmatch(pattern, path)
                           for platform, pattern in DIRECT_WORK.items())
                or any(re.search(r"[\r\n\[\]<>]|https?://", field) for field in (credit, observation))):
            raise ValueError("外部拆解须直达外部原视频，并对应目标账号的已核原片秒点。")
        rows.append(f"{observation} [{credit}]({url}) · [对应原片]({original})")
    return list(dict.fromkeys(rows))


def breakout_section(answer):
    match = re.search(rf"(?ms)^## (?:{BREAKOUT_HEADING}|{CASE_BREAKOUT})[ \t]*\n(.*?)(?=^## |\Z)", answer)
    return match[1].strip() if match else ""


def breakout_display(breakout, full_case, *, has_inline_comparison=False):
    comparison = breakout.get("comparison_table")
    appendix = breakout.get("appendix_table")
    outcome = breakout.get("outcome_row")
    if full_case and outcome:
        table_in_body = comparison and not has_inline_comparison
        notes = [row for row in breakout["rows"] if not table_in_body or row != comparison]
        if appendix:
            notes.append(appendix)
        return f"{outcome}\n\n{comparison}" if table_in_body else outcome, "\n\n".join(notes)
    display = "\n\n".join([*([outcome] if outcome else []), *breakout["rows"]])
    if full_case and not display:
        display = "按本次已核样本和可比口径，未确认账号爆点。"
    return display, appendix


def exact_comparison_table(rows):
    return "\n".join(row for row in rows if row.startswith("|"))


def fill_breakout(answer, breakout, comparison_rows=()):
    section = breakout_section(answer)
    full_case = bool(re.search(rf"(?m)^## {CASE_BREAKOUT}[ \t]*$", answer))
    comparison_table = exact_comparison_table(comparison_rows)
    filled, appendix = breakout_display(breakout, full_case, has_inline_comparison=bool(
        comparison_table and comparison_table in section))
    if appendix:
        answer = insert_case_evidence(answer, CASE_SCOPE, appendix)
    remaining = section.replace(comparison_table, "", 1) if comparison_table else section
    if re.search(r"(?m)^\s*\|", remaining):
        raise ValueError("爆点的数据表由程序填入，原稿只写原文和同类作品的对读")
    verified_pair_only = full_case and not breakout.get("winner") and comparison_table and comparison_table in section
    if (breakout.get("reading_links") or verified_pair_only) and section and BREAKOUT_SLOT not in answer:
        return insert_case_evidence(answer, f"(?:{BREAKOUT_HEADING}|{CASE_BREAKOUT})", filled)
    marker, _, prose = section.partition("\n\n")
    allowed = marker in (BREAKOUT_SLOT, f"<!-- {BREAKOUT_SLOT} -->") and (full_case or not prose)
    if answer.count(BREAKOUT_SLOT) != 1 or not allowed:
        raise ValueError("爆点须独立成节，节内只保留已核爆点占位符")
    return answer.replace(marker, filled, 1)


def timeline_format_rows(timeline):
    if not timeline.get("lead"):
        return []
    before, after = timeline["before_formats"], timeline["after_formats"]
    rows = ["| 发帖形式 | 这篇发出前 | 这篇发出后 |", "| --- | ---: | ---: |"]
    rows.extend(f"| {label} | {before.get(form, 0)} | {after.get(form, 0)} |"
                for form, label in FORMS.items() if form in before or form in after)
    return rows


def insert_case_evidence(answer, heading, evidence):
    return re.sub(rf"(?m)^## ({heading})[ \t]*\n+",
                  lambda m: f"## {m[1]}\n\n{evidence}\n\n", answer, count=1)


HISTORY_DATA_SLOT = "[[已核转折数据]]"
ARCHIVE_SCOPE_SLOT = "[[已核范围]]"
DEFAULT_CASE_NICHE = "根据账号公开内容与本次问题判断"
ARCHIVE_DRAFT_RULES = """本次有历年公开投稿目录，按以上九节写一篇可独立阅读的文章。以下是本次的交稿格式，优先于资料中的其他格式说明。
- 写完标题、介绍和「先看这篇」链接就进摘要。不要输出封面、图片地址或图注，程序会配图。
- 「发生了什么」写出年份具体变了什么。写到关键表现时下一段只放 `[[已核转折数据]]`。讲早期粉丝何时爬升、普通作品的中位数往哪边变即可。具体粉丝量、播放量、比例、样本量和起止日期由程序放进表格。正文不自己列统计、榜单或粉丝快照，也不需要在正文贴投稿目录或粉丝统计站的链接。
- 「为什么能爆」标题后第一段只输出 `[[已核爆点]]`。下一段开始写作品，数据表由程序补上。沿能够回看的原片、文字或音轨讲开头承诺、关键尝试和可确认的结果。原片或文字覆盖不同时，分别写到各自能核的位置。正文交代这组为何适合比较，账号历史播放高点和最近高播放作品另由目录呈现。
- 「附录」下面只输出 `[[已核范围]]`，禁止写自己的范围说明。除点名的三处之外不要写方括号占位符。分别用原作链接、已核的栏目链接或账号资源行支撑前八节。评论的出处链接可以用作品标题，避免把模糊的标签「原作评论区」拿来替代正式引文格式。
"""


def fill_archive_case(answer, basis, *, attach_frozen=False):
    """Attach generated scope and on-topic comparison without making the writer copy them."""
    required = basis["required_rows"]
    recent = required.get(CASE_HISTORY, ()) if basis.get("scoped_format_pair") else ()
    if recent:
        for row in recent:
            answer = re.sub(rf"(?m)^{re.escape(row)}\n?", "", answer)
        answer = insert_case_evidence(answer, CASE_HISTORY, "\n\n".join((recent[0], "\n".join(recent[1:]))))
    if not (basis.get("archive") or attach_frozen):
        return answer
    scope = "\n".join(required.get(DISTILL_SECTIONS[DATA_SECTION], ()))
    if scope and answer.count(ARCHIVE_SCOPE_SLOT) == 1:
        originals = [reading["kind"] for reading in basis.get("original_readings", {}).values()
                     if reading.get("segments")]
        if "公开正片音轨转写" in originals:
            scope += "\n\n片中经过和成绩据公开正片音轨转写，分钟为回看位置，圈速等结果沿用片中口径。"
        if attach_frozen and basis.get("scoped_format_pair"):
            # A focused public report owns its scope appendix in code, including for older returned drafts.
            answer = re.sub(rf"(?ms)(^## {CASE_SCOPE}[ \t]*\n)(?:(?!^## ).)*\Z",
                            lambda match: match[1] + "\n" + scope, answer, count=1)
        answer = re.sub(rf"(?m)(^## {CASE_SCOPE}\n\n){re.escape(ARCHIVE_SCOPE_SLOT)}(?=\s*\Z)",
                        lambda match: match[1] + scope, answer, count=1)
    comparison = exact_comparison_table(required.get(DISTILL_SECTIONS[WORKS_SECTION], ()))
    if comparison and not re.search(r"(?m)^\s*\|", breakout_section(answer)):
        answer = re.sub(rf"(?ms)^## {CASE_BREAKOUT}\n.+?(?=^## |\Z)",
                        lambda match: match[0].rstrip() + "\n\n" + comparison + "\n\n", answer, count=1)
    return answer


def fill_timeline(answer, timeline, career=None, rhythm=()):
    career = career or {}
    history_rows = "\n".join(career.get("history_rows", []))
    if history_rows:
        table_pattern = re.compile(r"(?m)(?:^\|[^\n]+\|\n){2,}^\|[^\n]+\|(?:\n|$)")

        def table_data(block):
            return tuple(
                tuple(REPORT_LINK.sub(link_destination, cell.strip()) for cell in row.strip("|").split("|"))
                for row in block.splitlines()[2:]
            )

        canonical_tables = {table_data(match[0]) for match in table_pattern.finditer(history_rows)}
        if canonical_tables:
            answer = re.sub(
                rf"(?ms)(^## {CASE_HISTORY}\n)(.*?)(?=^## |\Z)",
                lambda section: section[1] + table_pattern.sub(
                    lambda table: "" if table_data(table[0]) in canonical_tables else table[0], section[2],
                ),
                answer, count=1,
            )
    details = "\n\n".join(part for part in (
        timeline.get("lead"), timeline.get("followup"), "\n".join(timeline_format_rows(timeline)),
        "\n\n".join(row for row in rhythm if row not in answer.splitlines()),
        career.get("opening"),
    ) if part)
    history = rf"(?ms)(^## {CASE_HISTORY}\n)(.*?)(?=^## |\Z)"
    if re.search(history, answer):
        def place_data(section):
            body = section[2].strip()
            blocks = re.split(r"\n[ \t]*\n", body)
            markers = (HISTORY_DATA_SLOT, f"<!-- {HISTORY_DATA_SLOT} -->")
            slot = next((i for i, block in enumerate(blocks) if block.strip() in markers), None)
            if slot is not None and slot > 0:
                blocks[slot] = details
            elif details:
                # Older drafts omitted the slot. Keep the story ahead of the data.
                first_prose = next((i for i, block in enumerate(blocks)
                                    if block and not block.startswith(("#", "|", "![", "- ", HISTORY_DATA_SLOT))), 0)
                blocks.insert(first_prose + 1, details)
            return section[1] + "\n" + "\n\n".join(block for block in (*blocks, history_rows)
                                                     if block and block.strip() not in markers) + "\n\n"

        answer = re.sub(history, place_data, answer, count=1)
    elif details or history_rows:
        evidence = "\n\n".join(part for part in (details, history_rows) if part)
        answer = re.sub(r"(?m)^## [^\n]+\n+", lambda m: f"{m[0].rstrip()}\n\n{evidence}\n\n", answer, count=1)
    distribution = timeline.get("distribution_rows", [])
    if distribution:
        where = CASE_PITFALLS if re.search(rf"(?m)^## {CASE_PITFALLS}\s*$", answer) else SCOPE_HEADING
        answer = insert_case_evidence(answer, where, "\n\n".join(distribution))
    scope = [*timeline.get("scope", []), *career.get("scope_rows", [])]
    if scope:
        answer = insert_case_evidence(answer, f"(?:{SCOPE_HEADING}|{CASE_SCOPE})", "\n\n".join(scope))
    return answer


def ordinary_views(breakout):
    if breakout.get("metric") != "views":
        return {}
    focal = breakout["cohort"][0]
    pivot = observed_date(focal["published_at"])
    observed = observed_date(breakout["snapshot_day"])
    others = [((observed_date(row["published_at"]) - pivot).days, row["value"])
              for row in breakout["cohort"][1:] if row["id"] != focal["id"]]
    for days in (30, 90, 180):
        if (observed - pivot).days < days:
            break
        before = [value for offset, value in others if -days <= offset < 0]
        after = [value for offset, value in others if 0 < offset <= days]
        if min(len(before), len(after)) >= 5:
            return {"days": days, "counts": [len(before), len(after)],
                    "medians": [median(before), median(after)]}
    return {}


def pre_release_followers(follower_history, published_at):
    pivot = observed_date(published_at)
    groups = defaultdict(list)
    for point in (follower_history or {}).get("followers", []):
        # Require a dated capture from a single source type, with no points on release day.
        day = observed_date(point["date"])
        if len(point["date"]) == 10 and day and pivot and day < pivot and point["kind"] == "公开统计":
            groups[urlsplit(point["url"]).hostname].append(point)
    pairs = [(points[0], points[-1]) for points in groups.values()
             if len(points) >= 2 and points[0]["count"] < points[-1]["count"]]
    return max(pairs, key=lambda pair: pair[1]["date"], default=())


def catalog_evidence(intake, target_posts):
    followup = {}
    channels = []
    requested = intake.get("followup_collection", {})
    for group in intake.get("collections", []):
        members = group["members"]
        examples = list(dict.fromkeys((0, len(members) - 1)))
        channels.append({
            "name": group["name"], "url": group["url"], "description": group.get("description", "")[:200],
            "earliest_seen": members[0]["day"], "latest_seen": members[-1]["day"],
            "examples": [members[i]["title"] for i in examples if members[i]["title"]],
            "reviewed_works": [target_posts[item["id"]]["url"] for item in members if item["id"] in target_posts
                               and target_posts[item["id"]]["published_at"][:10] == item["day"]][:3],
        })
        if all(group[key] == requested.get(key) for key in ("kind", "id")):
            works = [target_posts[m["id"]]["url"] for m in members if m["id"] in target_posts
                     and target_posts[m["id"]]["published_at"][:10] == m["day"]]
            if works:
                followup = {"name": group["name"], "url": group["url"], "works": works,
                            "catalog_items": len(members)}
    return {"channels": channels[:24], "followup": followup,
            "year_works": [target_posts[pid]["url"] for pid in intake.get("year_reference_ids", [])
                           if pid in target_posts]}


def archive_report_rows(archive, detail_count):
    def work(row):
        return f"[{link_title(row)}]({row['url']})"

    def number(value):
        return f"{value:,.1f}".removesuffix(".0")

    shelf = f"[B站公开投稿目录]({archive['source']})"
    coverage = "目录已核到末页。" if archive["complete"] else "目录覆盖有限。"
    years = ["**历年投稿与当年播放最高的作品**", "",
             f"截至 {archive['snapshot']}，{shelf}共核到 {archive['listed']:,} 条，"
             f"其中 {archive['owned']:,} 条的首位署名为该账号。{coverage}", "",
             "| 年份 | 首位署名为该账号 | 当年播放最高（发布日期） | 累计播放 |",
             "| --- | ---: | --- | ---: |"]
    for row in archive["years"]:
        top = row["highest"]
        year = (f"{row['year']}（截至 {archive['snapshot'][5:]}）" if row["year"] == archive["snapshot"][:4]
                else row["year"])
        years.append(f"| {year} | {row['posts']:,} | "
                     + (f"{work(top)}（{top['published_at'][:10]}） | {number(top['views'])} |" if top else "— | — |"))
    rankings = archive["top"]
    if rankings:
        years.extend(["", "**公开目录里播放最高的作品**", "",
                      "| 排名 | 作品 | 发布日期 | 累计播放 |", "| ---: | --- | --- | ---: |",
                      *(f"| {i} | {work(row)} | {row['published_at'][:10]} | {number(row['views'])} |"
                        for i, row in enumerate(rankings, 1))])
        if archive["complete"] and archive["top_share"] is not None and len(rankings) >= 2:
            years.extend(["", f"有公开播放数的 {archive['measured']:,} 条投稿，单条播放中位数是 "
                          f"{number(archive['median'])}。前 {len(rankings)} 条占这些作品累计播放的 "
                          f"{archive['top_share']:.1%}。"])
    comparisons = archive["comparisons"]
    if comparisons:
        years.extend(["", "**热门作品发布前后，普通作品表现有没有变？**", "",
                      "| 作品 | 两侧各几天 | 前 → 后投稿数 | 时长相近样本数 | 单条累计播放中位数 |",
                      "| --- | ---: | ---: | ---: | ---: |"])
        for row in comparisons:
            changes = [" → ".join(map(number, row[key])) for key in ("publication_counts", "counts", "medians")]
            years.append(f"| {work(row['pivot'])} | {row['days']} | {' | '.join(changes)} |")
        years.extend(["", "取满足样本数的最短对称窗口，跳过发布当天，只比较时长在该作一半到两倍之间的投稿。"
                      "数字是同一天取到的累计播放。要判断发布后播放或粉丝涨了多少，需要当时的历史快照。"])
    gaps = archive.get("insufficient_comparisons", [])
    if gaps:
        nearby = sorted(gaps, key=lambda row: row["pivot"]["published_at"], reverse=True)[:2]
        summary = "。".join(f"{work(row['pivot'])}前后各 {row['days']} 天，有播放数且时长相近的投稿分别是 "
                            f"{row['measured_counts'][0]} 条和 {row['measured_counts'][1]} 条" for row in nearby)
        years.extend(["", f"{summary}。每侧都达到 5 条才列中位数。"])
    scope = [f"截至 {archive['snapshot']}，{shelf}列出 {archive['listed']:,} 条，"
             f"其中 {archive['owned']:,} 条的首位署名是这个账号，{archive['other_owner']:,} 条的首位署名是其他账号。"
             f"上面的历年表采前者，细读另核 {detail_count} 条稿件页。"
             + ("目录翻到了末页，条数与主页投稿数相符。" if archive["complete"] else "目录覆盖有限，榜单和年度计数只代表已见投稿。"),
             "已删、隐藏及列表未公开的稿件无法回查。逐条播放取同日公开累计数。"]
    return years, scope


def case_reading(basis, posts, comments=(), channels=()):
    """Point the writer to readable sources for distinct parts of the report."""
    by_url = {post["url"]: post for post in posts}
    breakout = basis["breakout"]
    career = basis.get("career", {})
    focal = (breakout.get("winner") or {}).get("url")
    paired = list(dict.fromkeys([*basis["analysis_comparison_links"], *breakout.get("reading_links", [])]))
    if not focal:
        focal = next(iter(paired or basis["measured_target_links"]), None)
    target = set(basis["target_links"])

    comments_by_post = defaultdict(list)
    for comment in comments:
        if len(comment.get("text", "").strip()) >= 7:
            comments_by_post[comment["post_evidence_id"]].append(comment)

    def source(url, *, with_comments=False):
        post = by_url[url]
        item = {field: post[field] for field in ("url", "title", "published_at", "text_coverage", "description",
                                                "chapters", "caption_source", "caption_text") if post.get(field)}
        if post.get("body"):
            item["body_excerpt"] = post["body"][:1200]
        moments = [row for row in basis["verified_moment_rows"] if f"]({url}" in row]
        if moments:
            item["observed_moments"] = moments
        if with_comments and (sample := comments_by_post.get(post.get("evidence_id"))):
            # The original excerpts are preserved so the writer can quote them verbatim.
            item["public_comment_sample"] = [
                {"text": row["text"], "id": row["comment_id"],
                 "url": public_comment_url(post.get("platform"), url, row["comment_id"])}
                for row in sample[:3]]
        return item

    earliest = sorted((post for post in posts if post["url"] in target and post.get("published_at")),
                      key=lambda post: post["published_at"])
    focus = [url for url in dict.fromkeys([focal, *paired[:5]]) if url and url in by_url]
    neighbors = [post for post in earliest if post["url"] not in focus]
    readable = [post for post in neighbors if any(post.get(field) for field in
                ("description", "body", "caption_text", "chapters"))] or neighbors
    pivot = by_url.get(focal, {}).get("published_at") or ""
    early = [p for p in readable if p["published_at"] < pivot]
    later = [p for p in readable if pivot and p["published_at"] > pivot]
    cohort = breakout.get("cohort", [])[1:]
    ordinary = min(cohort, key=lambda row: abs(row["value"] - breakout["median"]), default=None)
    examples = ([ordinary["url"]] if ordinary and ordinary["url"] in by_url else [])
    examples.extend(post["url"] for post in readable if comments_by_post.get(post.get("evidence_id")))
    counter = basis.get("reach_vs_saves", {})
    counter_work = source(counter["url"], with_comments=True) if counter.get("url") in by_url else None
    ordinary_works = [source(url, with_comments=True) for url in list(dict.fromkeys(examples))[:4]]
    groups = {name: [source(url) for url in urls[:2] if url in by_url]
              for name, urls in list(basis.get("analysis_groups", {}).items())[:4]}
    catalog = basis.get("catalog") or {}
    followup = catalog.get("followup") or {}
    archive = basis.get("archive", {})
    originals = basis.get("original_readings", {})
    compare_originals = [source(url, with_comments=True) for url in focus]
    for item in compare_originals:
        reading = originals.get(item["url"], {})
        if reading.get("segments"):
            item["original_playback_text"] = {
                "kind": reading["kind"], "note": reading.get("basis"),
                "duration_seconds": reading.get("duration_seconds"),
                "by_minute": minute_text(reading["segments"]),
            }
    return {
        "growth": {"oldest_work_on_record": source(earliest[0]["url"]) if earliest else None,
                   "works_before_pivot": [source(post["url"]) for post in early[:2]],
                   "pivot": source(focal) if focal in by_url else None,
                   "works_after_pivot": [source(post["url"]) for post in later[:2]],
                   "works_from_other_years": [source(url) for url in catalog.get("year_works", [])],
                   "separate_series": ({**followup, "works": [source(url) for url in followup["works"]]}
                                       if followup else None),
                   "follower_snapshots": career.get("follower_points", []),
                   "annual_output": career.get("annual_posts", []),
                   "public_post_archive": archive or None,
                   "comparison": ordinary_views(breakout)},
        "compare_originals": compare_originals,
        "pitfalls": {"reach_vs_saves": ({"reference": counter["focal_url"], "lower_views_higher_save_rate": counter["url"],
                                         "higher_total_saves": counter["higher_total_saves"]}
                                       if counter else None), "counterexample_original": counter_work,
                     "ordinary_works_and_viewer_questions": ordinary_works},
        "trial_reference": {"counterexample": counter.get("url"), "normal_work": ordinary and ordinary["url"],
                            "strong_work": focal,
                            "alternatives": {name: [post["url"] for post in works] for name, works in groups.items()}},
        "platform_routes": {"channels": list(channels), "owned_collections": catalog.get("channels", []),
                            "observed_formats": groups,
                            "verified_channel_sources": [row for row in basis.get("external_rows", [])
                                                         if row.startswith("- 已核账号资源 其他渠道｜")]},
    }


def case_summary(breakout, timeline, follower_history=None, *, platform=None, archive=None, first_work_pair=None):
    has_view_cohort = breakout.get("metric") == "views" and breakout.get("cohort")
    if first_work_pair and (platform == "B站" or not has_view_cohort):
        works = "，".join(f"[{row['title']}]({row['url']}) **{row['views']:,}**"
                          for row in first_work_pair["rows"])
        return f"{first_work_pair.get('label', '同题原作')}在 {first_work_pair['snapshot']} 的累计{first_work_pair['metric']}为 {works}。"
    if not has_view_cohort:
        return ""
    focal = breakout["cohort"][0]
    metric, kind = breakout["metric_label"], breakout["format_label"]
    link = f"[这篇]({focal['url']})"
    peak = f"{link}累计{metric} **{format_views(focal['value'])}**。"
    early = pre_release_followers(follower_history, focal["published_at"])
    if early and platform == "YouTube":
        def capture(row):
            amount = f"{row.get('qualifier', '')}{row['count']:,}"
            if row.get("qualifier") == "以上":
                amount = f"{row['count']:,}以上"
            return f"[{row['date']}]({row['url']})的 **{amount}**"
        peak = f"代表作发出前，公开快照里的订阅数从{capture(early[0])}升到{capture(early[1])}。 {peak}"
    if timeline.get("lead"):
        before, after = timeline["stats"]["main_posts"]["medians"]
        return (f"{peak} 它发布前后各 {timeline['pairs'] * 7} 天，"
                f"其他主帖的累计浏览中位数 **{format_views(before)} → {format_views(after)}**。")
    comparison = ordinary_views(breakout)
    if not comparison:
        comparisons = (archive or {}).get("comparisons", [])
        if comparisons:
            first = min(comparisons, key=lambda row: row["pivot"]["published_at"])
            pivot = first["pivot"]
            before, after = map(format_views, first["medians"])
            return (f"以[{link_title(pivot)}]({pivot['url']})发布为界，前后各 {first['days']} 天，"
                    f"时长相近投稿的累计{metric}中位数从 **{before}** 到 **{after}**。"
                    "取同一天的累计数，比较细节见下文。")
        pivot = observed_date(focal["published_at"])
        changes = (follower_history or {}).get("follower_changes", [])
        around_post = [change for change in changes
                       if (pivot - date.fromisoformat(change["window"][0][:10])).days in range(8)
                       and (date.fromisoformat(change["window"][1][:10]) - pivot).days in range(8)]
        if around_post:
            change = max(around_post, key=lambda row: row["window"][1])
            start, end = (value[:10] for value in change["window"])
            growth = (f"[同期粉丝记录]({change['url']})显示，{start} 至 {end} "
                      f"净变动 **{change['net']:+,}**。 ")
        else:
            growth = ""
        return f"{peak} {growth}已收录的同类作品太少，未算普通作品的前后{metric}中位数。"
    before, after = comparison["medians"]
    left, right = comparison["counts"]
    return (f"{peak} 它发布前后各 {comparison['days']} 天，排除发布当天，"
            f"样本中其他{kind}的累计{metric}中位数 **{format_views(before)} → {format_views(after)}**"
            f"（{left} 条 → {right} 条）。")


def case_channels(basis, intake, source_key):
    channels = [{"label": intake["platform"], "url": intake["account_url"]}]
    for row in basis.get("external_rows", []):
        if not row.startswith("- 已核账号资源 其他渠道｜"):
            continue
        _, match = list(REPORT_LINK.finditer(row))
        url = link_destination(match)
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != parsed.netloc:
            continue
        label = next((name for name, (hosts, _) in PLATFORMS.items() if parsed.hostname in hosts), None)
        if label:
            try:
                identify(url, source_key)
            except ValueError:
                continue
        if not label and parsed.hostname in {"xiaohongshu.com", "www.xiaohongshu.com"}:
            label = "小红书" if re.fullmatch(r"/user/profile/[a-zA-Z0-9]+/?", parsed.path) else None
        if not label and match["label"] in {"作者官网", "团队官网"}:
            label = "官网"
        if not label and match["label"] == "作者通讯" and parsed.path in {"", "/"}:
            label = "通讯"
        if not label and parsed.hostname in {"linkedin.com", "www.linkedin.com"}:
            label = "LinkedIn" if re.fullmatch(r"/in/[a-zA-Z0-9_-]+/?", parsed.path) else None
        if label and all(channel["label"].split(" · ")[0] != label for channel in channels):
            display_label = f"{label} · 翻译" if "翻译" in match["label"] else label
            channels.append({"label": display_label, "url": url})
    return channels


def case_overview(basis, intake, source_key):
    breakout = basis["breakout"]
    timeline = basis["post_timeline"]
    distribution = timeline.get("distribution", {})
    career = basis.get("career", {})
    archive = basis.get("archive", {})
    profile = next((row for row in intake["profiles"] if str(row["account_id"]) == intake["target"]), {})
    overview = {
        "platform": intake["platform"], "account_url": intake["account_url"],
        "name": profile.get("name"), "channels": case_channels(basis, intake, source_key),
        "distribution": distribution, "summary_line": case_summary(
            breakout, timeline, intake.get("follower_history"), platform=intake["platform"], archive=basis.get("archive"),
            first_work_pair=basis.get("first_work_pair"),
        ),
        "follower_points": career.get("follower_points", []),
        "first_work_pair": basis.get("first_work_pair"),
        "related_works": [{"url": cover["post_url"], "title": cover["title"]} for cover in basis.get("covers", [])],
        "archive_years": archive.get("years", []),
        "archive_source": archive.get("source"),
        "archive_complete": archive.get("complete"),
        "archive_snapshot": archive.get("snapshot"),
    }
    if intake["platform"] == "B站":
        readings = basis.get("original_readings", {})
        original_minutes = {
            url: sorted({int(segment["start"]) // 60 for segment in readings[url].get("segments", [])})
            for url in basis.get("same_topic_reading", []) if url in readings
        }
        if original_minutes:
            overview["original_minutes"] = original_minutes
    archive_top = archive.get("top", [])
    if archive_top:
        overview["archive_highlight"] = archive_top[0]
        featured = {row["url"] for row in (overview["first_work_pair"] or {}).get("rows", [])}
        featured.add((breakout.get("winner") or {}).get("url"))
        featured.add(archive_top[0]["url"])
        cutoff = observed_date(archive["snapshot"]) - timedelta(days=90)
        recent = next((row for row in archive.get("top_recent", archive_top)
                       if row["url"] not in featured and observed_date(row["published_at"]) >= cutoff), None)
        if recent:
            overview["archive_recent_highlight"] = recent
            overview["archive_recent_start"] = archive.get("recent_start")
    if str(profile.get("followers") or "").isdigit() and observed_date(profile.get("observed_on")):
        overview["followers"] = int(profile["followers"])
        overview["followers_day"] = profile["observed_on"]
    if not breakout.get("cohort"):
        return overview
    focal = breakout["cohort"][0]
    overview.update({
        "representative": {
            "id": focal["id"],
            "url": focal["url"],
            "metric_label": breakout["metric_label"],
            "value": focal["value"],
            "saves": focal["saves"],
            "published_at": focal["published_at"],
        },
        "annual_posts": career.get("annual_posts", []),
        "annual_source": career.get("source_url"),
        "snapshot": breakout["snapshot_day"],
    })
    if timeline.get("lead"):
        overview.update(days_each_side=timeline["pairs"] * 7, main_posts=timeline["stats"]["main_posts"],
                        snapshot=intake["post_timeline"]["observed_on"])
    else:
        chronological = sorted(breakout["cohort"], key=lambda row: row["published_at"])
        if len(chronological) > 7:
            others = [row for row in chronological if row["id"] != focal["id"]]
            selected = [others[round(i * (len(others) - 1) / 5)] for i in range(6)]
            chronological = sorted([*selected, focal], key=lambda row: row["published_at"])
        overview.update(work_metric=breakout["metric_label"], work_format=breakout.get("format_label"),
                        work_median=breakout["median"], work_count=breakout["n"],
                        work_series=chronological)
        if "sample_view_share" in breakout:
            overview["sample_view_share"] = breakout["sample_view_share"]
    overview["ordinary_views"] = ordinary_views(breakout) if not timeline.get("lead") else {}
    return overview


def fill_account_resources(answer, external, profiles=(), *, attach_verified=False):
    resources = {row: account_resource_display(row) for row in external if row.startswith("- 已核账号资源 ")}
    resources.update({f"- 已核账号资源：{row}": f"- {row}" for row in profiles})
    if attach_verified:
        # The data owns these named source rows. Ignore model copies and place the verified rows below.
        answer = re.sub(r"(?m)^[ \t]*- 已核账号资源 [^\n]*\n?", "", answer)
    answer = "\n".join(resources.get(line, line) for line in answer.split("\n"))
    if attach_verified:
        parts = re.split(r"(?m)(^## [^\n]+\n)", answer)
        for index in range(1, len(parts), 2):
            heading = parts[index][3:].strip()
            categories = [category for category, section in CASE_RESOURCES.items() if section == heading]
            rows = [row for row in external if any(row.startswith(f"- **{category}来源**")
                                                    for category in categories)]
            missing = [row for row in rows if row not in parts[index + 1].splitlines()]
            if missing:
                parts[index + 1] = parts[index + 1].rstrip() + "\n\n" + "\n".join(missing) + "\n\n"
        answer = "".join(parts)
    return answer


def fill_original_source_links(answer, basis, source_key):
    """Pair a verified supplementary source with its unique original in the work analysis."""
    supporting = basis.get("supporting_sources", {})
    if not supporting:
        return answer
    originals = {source_key(url) for url in basis["target_links"]}
    parts = re.split(r"(?m)(^## [^\n]+\n)", answer)
    for index in range(1, len(parts), 2):
        if parts[index].strip() != f"## {CASE_BREAKOUT}":
            continue
        lines = parts[index + 1].split("\n")
        for position, line in enumerate(lines):
            if line.lstrip().startswith(("#", "|", "!", "`")):
                continue
            links = [(match, link_destination(match)) for match in REPORT_LINK.finditer(line) if not match["image"]]
            sources = [(match, url) for match, url in links if url in supporting]
            if not sources:
                continue
            try:
                cited = originals.intersection(source_key(url) for _, url in links)
            except ValueError:
                continue
            pairs = []
            for match, url in sources:
                anchors = supporting[url]
                if len(anchors) == 1 and anchors[0] != CASE_SCOPE and source_key(anchors[0]) in originals:
                    pairs.append((match, anchors[0], source_key(anchors[0])))
            paired = {key for _, _, key in pairs}
            missing = [(match, url) for match, url, key in pairs if key not in cited]
            if len(pairs) != len(sources) or not cited <= paired or len(missing) != 1:
                continue
            source, original = missing[0]
            end = source.end()
            lines[position] = line[:end] + f"（[对应原作]({original})）" + line[end:]
        parts[index + 1] = "\n".join(lines)
    return "".join(parts)


def fill_case_assets(answer, basis, image_directories=()):
    """Place verified images and comparisons beside the relevant sections."""
    assets = (*basis["auto_frames"], *basis.get("reviewed_frames", []), *basis.get("covers", []))
    attached_paths = {image["source"] for image in assets if image.get("source")}
    attached_paths.update(str(directory.resolve() / (image.get("report_path") or image.get("file") or image["path"]))
                          for directory in image_directories for image in assets)
    if attached_paths:
        # The model can see absolute attachment paths. Reinsert only recognized attachments with their verified caption.
        lines = []
        for line in answer.split("\n"):
            image = REPORT_LINK.fullmatch(line)
            if not (image and image["image"] and link_destination(image) in attached_paths):
                lines.append(line)
        answer = "\n".join(lines)
    sections = re.split(r"(?m)(^## [^\n]+\n)", answer)
    headings = {header[3:].strip(): i for i, header in enumerate(sections) if i % 2}
    breakout = headings.get(CASE_BREAKOUT)
    if breakout is not None:
        known_captions = {image["caption"] for image in assets}
        for image in assets:
            embed, caption = image["embed"], image["caption"]
            if any(embed in part.splitlines() for part in sections):
                continue
            if basis.get("archive") and any(f"]({image['post_url']})" in line and "先看" in line
                                            for line in sections[0].splitlines()):
                sections[0] = sections[0].rstrip() + f"\n\n{caption}\n\n{embed}\n\n"
                continue
            exact_caption = re.compile(r"(?m)^" + re.escape(caption) + r"$")
            caption_index = next((i for i in range(0, len(sections), 2)
                                  if exact_caption.search(sections[i])), None)
            if caption_index is not None:
                sections[caption_index] = exact_caption.sub(lambda m: m[0] + "\n\n" + embed + "\n",
                                                            sections[caption_index], count=1)
                continue
            body_index = breakout + 1
            for heading in (CASE_BREAKOUT, CASE_HISTORY, CASE_PITFALLS):
                i = headings.get(heading)
                if i is None:
                    continue
                paragraphs = re.split(r"\n\n+", sections[i + 1].strip())
                match = next((j for j, part in enumerate(paragraphs)
                              if not part.startswith(("|", "![", "#"))
                              and part not in known_captions
                              and f"]({image['post_url']})" in part), None)
                if match is not None:
                    paragraphs.insert(match + 1, caption + "\n\n" + embed)
                    sections[i + 1] = "\n\n" + "\n\n".join(paragraphs) + "\n\n"
                    break
            else:
                sections[body_index] = sections[body_index].rstrip() + f"\n\n{caption}\n\n{embed}\n\n"
    history = headings.get(CASE_HISTORY)
    table = [row for row in basis["required_rows"].get(DEVELOPMENT_SECTION, []) if row.startswith("|")]
    if history is not None and table:
        block = "\n".join(table)
        if not any(block in sections[i + 1] for heading, i in headings.items() if heading != CASE_SCOPE):
            for i in range(0, len(sections), 2):
                def remove_partial(match):
                    rows = match[0].splitlines()
                    return "" if rows[0] == table[0] and set(rows) <= set(table) else match[0]
                sections[i] = re.sub(r"(?m)(?:^\|[^\n]+\|\n?)+", remove_partial, sections[i])
            sections[history + 1] = sections[history + 1].rstrip() + "\n\n" + block + "\n\n"
    pitfalls = headings.get(CASE_PITFALLS)
    counter = basis.get("reach_vs_saves", {})
    if pitfalls is not None and counter:
        block = "\n".join(counter["rows"])
        body = sections[pitfalls + 1]
        if block not in body:
            paragraphs = re.split(r"\n\n+", body.strip())
            index = next((i + 1 for i, paragraph in enumerate(paragraphs)
                          if not paragraph.startswith(("|", "![", "#")) and f"]({counter['url']})" in paragraph),
                         len(paragraphs))
            paragraphs.insert(index, block)
            sections[pitfalls + 1] = "\n\n" + "\n\n".join(paragraphs) + "\n\n"
    return "".join(sections)


def user_report_issues(answer, basis, intake, record, source_key, *, question=None, diagnostics=None):
    issues = []
    lines = [line.strip() for line in answer.splitlines()]
    sections = re.split(r"^## ([^\n]+)\n", answer, flags=re.M)
    headings, bodies = sections[1::2], sections[2::2]
    case_sections = list(CASE_SECTIONS)
    breakout_heading, scope_heading = CASE_BREAKOUT, CASE_SCOPE
    opening = sections[0].strip().partition("\n")[2].strip().split("\n\n", 1)[0]
    if not answer.strip().startswith("# ") or len(re.findall(r"(?m)^#\s+\S", answer)) != 1:
        issues.append("单份报告需要一个主标题，不能拆成答复与附稿")
    if not headings or len(set(headings)) != len(headings) or any(not body.strip() for body in bodies):
        issues.append("报告需要包含有正文的分节，标题不能重复")
    if (headings.count(breakout_heading) != 1 or headings.count(scope_heading) != 1
            or headings[0] in {breakout_heading, scope_heading}
            or headings[-1] != scope_heading):
        issues.append("正文须先展开账号案例，并保留独立爆点与文末数据范围")
    breakout = basis["breakout"]
    published_breakout = breakout_section(answer)
    comparison_rows = basis["required_rows"].get(DISTILL_SECTIONS[WORKS_SECTION], [])
    comparison_table = exact_comparison_table(comparison_rows)
    breakout_rows, breakout_appendix = breakout_display(breakout, bool(case_sections), has_inline_comparison=bool(
        comparison_table and comparison_table in published_breakout))
    reading = breakout.get("reading_links", [])
    if published_breakout != breakout_rows and not published_breakout.startswith(breakout_rows + "\n\n"):
        issues.append("爆点与程序从当前样本算出的结果不符")
    if (not opening or opening.startswith(("用户想知道", "本报告将", "本次任务", "本次提交", "#", "|", "- ", "!["))
            or (question and opening.strip("。！？ \n") == question.strip("。！？ \n"))):
        issues.append("开头缺少账号介绍与可用原作核对的发现")
    timeline = basis.get("post_timeline", {})
    summary_line = case_summary(breakout, timeline, intake.get("follower_history"),
                                platform=intake["platform"], archive=basis.get("archive"),
                                first_work_pair=basis.get("first_work_pair"))
    if summary_line and not dict(zip(headings, bodies)).get(CASE_OVERVIEW, "").lstrip().startswith(summary_line + "\n"):
        issues.append("摘要开头缺少已核代表作及前后比较")
    lead = timeline.get("lead")
    if lead:
        history = dict(zip(headings, bodies)).get(CASE_HISTORY, next(iter(bodies), ""))
        if lines.count(lead) != 1 or lead not in history:
            issues.append("同一篇原作前后的逐帖浏览计算须在正文中出现一次")
    if opening == lead or opening.startswith(("去掉代表作", "剔除代表作")):
        issues.append("案例首段须先介绍账号及内容，浏览比较放在正文")
    if (re.search(r"完整拆解\.md|完整账号拆解及数据口径|<!--|</?[a-zA-Z][a-zA-Z0-9-]*(?:\s+[^>]*|/)?>"
                  r"|\b[PC]-[a-f0-9]{16}\b|\.运行/|file://|未通过原稿|依据/|部分诊断|证据齐备", answer)
            or re.search(r"(?m)^[ \t]*#{2,6}[ \t]+(?:简答|完整拆解|完整账号拆解|完整附录|研究附录)[ \t]*$", answer)
            or re.search(r"(?m)^\s*(?:#{1,6}\s+|[-*]\s+)?(?:\*\*)?"
                         r"(?:实际输入|输入全文|输入|本次任务|默认任务|你会拿到|运行日志|内部校读|"
                         r"采集路径|复评分数|证据缺口)(?=\*\*|[:：\s]|$)", answer)):
        issues.append("成稿混有内部资料、旧附稿或报单字段")
    if "**不同作品下都有人问**" in answer:
        issues.append("评论须说明具体问了什么，不能照搬备稿归类标签")

    targets = {source_key(post["url"]): post for post in record["posts"]}
    titles = defaultdict(set)
    for key, post in targets.items():
        titles[link_title(post)].add(key)
        titles[" ".join((post.get("title") or "原作").split())].add(key)
    profile_key = source_key(intake["account_url"])
    originals = set()
    early_originals = set()
    target_keys = {source_key(url) for url in basis["target_links"]}
    moments = {row["url"] for row in basis["moments"]}
    comments = defaultdict(set)
    reply_links = set()
    post_keys = {post["evidence_id"]: source_key(post["url"]) for post in record["posts"]}
    post_urls = {post["evidence_id"]: post["url"] for post in record["posts"]}
    for comment in record["comments"]:
        key = post_keys[comment["post_evidence_id"]]
        text = " ".join(comment["text"].split())
        comments[key, ""].add(text)
        platform = intake["platform"]
        original = post_urls[comment["post_evidence_id"]]
        link = public_comment_url(platform, original, comment["comment_id"])
        if link != original:
            reply = urlsplit(link).fragment if platform == "B站" else link
            comments[key, reply].add(text)
            reply_links.add((key, reply))

    evidence_rows = {row for section, rows in basis["required_rows"].items() if section != DEVELOPMENT_SECTION
                     for row in rows}
    images = [*basis["auto_frames"], *basis.get("reviewed_frames", []), *basis.get("covers", [])]
    for image in images:
        caption, embed = image["caption"], image["embed"]
        evidence_rows.update((caption, embed))
        if lines.count(embed) != 1 or lines.index(embed) < 2 or lines[lines.index(embed)-2:lines.index(embed)] != [caption, ""]:
            issues.append("原作图像须与所属作品和对应秒点紧邻，且每张只展示一次")
    shown = set(lines)
    if not evidence_rows <= shown:
        issues.append("缺少或修改了已核对照、样本范围、画格或必要的秒点证据行")

    work_rows = set(basis["ranked_work_rows"] + basis["optional_work_rows"])
    section_text = dict(zip(headings, bodies))
    if headings != case_sections:
        issues.append("案例须按顺序交代摘要、变化、写法、误区、应用、经营、渠道、三步和附录")
    if case_sections and re.findall(r"(?m)^([123])\. \S", section_text.get(CASE_STEPS, "")) != ["1", "2", "3"]:
        issues.append("「带走这三步」须独立写出三个顺序动作")
    section_resource_urls = defaultdict(set)
    catalog = basis.get("catalog") or {}
    platform_heading = CASE_RESOURCES["其他渠道"]
    catalog_urls = {group["url"] for group in catalog.get("channels", [])}
    for heading in (platform_heading, CASE_OVERVIEW, CASE_HISTORY, CASE_BREAKOUT, CASE_STEPS):
        section_resource_urls[heading].update(catalog_urls)
    catalog_followup = catalog.get("followup") or {}
    if catalog_followup:
        section_resource_urls[CASE_HISTORY].add(catalog_followup["url"])
    if intake.get("route") in {"bilibili_public", "bilibili_public_replay"} and intake["platform"] == "B站":
        # The collector records the exact public response for this UID, separately from the profile URL.
        snapshot = f"https://api.bilibili.com/x/relation/stat?vmid={intake['target']}"
        if any(profile.get("source_url") == snapshot and source_key(profile["url"]) == profile_key
               and str(profile.get("account_id")) == intake["target"]
               and type(profile.get("followers")) is int and profile["followers"] >= 0
               and not profile.get("error") for profile in intake["profiles"]):
            section_resource_urls[scope_heading].add(snapshot)
    section_resource_urls[breakout_heading].update(
        image["source"] for image in basis.get("covers", [])
        if image.get("source") and image["embed"] in shown
    )
    official_sites = set()
    official_about = set()
    official_newsletters = set()
    channel_about_key = (profile_key[0], re.sub(r"/(?:videos|shorts)$", "", profile_key[1]) + "/about")
    for category, heading in CASE_RESOURCES.items():
        section_lines = set(section_text.get(heading, "").splitlines())
        resources = [row for row in basis["external_rows"] if row.startswith(f"- **{category}来源**")]
        rows = [row for row in resources if row in section_lines]
        if resources and not rows:
            issues.append(f"「{heading}」缺少与目标账号对应的已核来源")
        for row in resources:
            for match in REPORT_LINK.finditer(row):
                url = link_destination(match)
                section_resource_urls[heading].add(url)
                if (intake["platform"] == "YouTube" and heading == CASE_HISTORY
                        and source_key(url) == channel_about_key):
                    section_resource_urls[platform_heading].add(url)
                if category == "其他渠道" and match["label"] in {"作者官网", "官网"}:
                    official_sites.add(url)
                if (category == "其他渠道" and match["label"] in {"作者关于页", "作者官网", "官网"}
                        and urlsplit(url).path.rstrip("/") == "/about"):
                    official_about.add(url)
                if category == "其他渠道" and match["label"] == "作者通讯" and urlsplit(url).path in {"", "/"}:
                    official_newsletters.add(url)
    business_urls = section_resource_urls[CASE_RESOURCES["经营"]]
    business_origins = {urlsplit(url).netloc for url in business_urls
                        if source_key(url) != profile_key and urlsplit(url).path.strip("/")}
    business_urls.update(url for url in official_sites
                         if urlsplit(url).netloc in business_origins and urlsplit(url).path in {"", "/"})
    business_urls.update(official_newsletters)
    narrative_sections = {name: body for name, body in section_text.items()
                          if name not in {breakout_heading, scope_heading}}
    rhythm_rows = set(basis.get("posting_rhythm_rows", []))
    career = basis.get("career", {})
    if case_sections:
        rhythm_urls = {link_destination(match) for row in rhythm_rows for match in REPORT_LINK.finditer(row)}
        for heading in (CASE_OVERVIEW, CASE_HISTORY, CASE_PITFALLS):
            section_resource_urls[heading].update(rhythm_urls)
        history_sources = (career.get("opening") or "", *career.get("history_rows", []))
        section_resource_urls[CASE_HISTORY].update(
            link_destination(match) for row in history_sources for match in REPORT_LINK.finditer(row)
        )
        section_resource_urls[CASE_HISTORY].update(official_about)
    narrative_lines = {line for body in narrative_sections.values() for line in body.splitlines()}
    if not rhythm_rows <= narrative_lines:
        issues.append("正文缺少周序列已经复算的代表作前后发帖节奏")
    scope_lines = set(section_text.get(scope_heading, "").splitlines())
    history_rows = "\n".join(career.get("history_rows", []))
    history_body = section_text.get(CASE_HISTORY, "") if case_sections else answer
    growth_opening = next((line.strip() for line in history_body.splitlines()
                           if line.strip() and not line.startswith("### ")), "")
    if (HISTORY_DATA_SLOT in answer or not growth_opening
            or growth_opening.startswith(("|", "![", "- "))
            or growth_opening in (lead, timeline.get("followup"), career.get("opening"), *rhythm_rows)):
        issues.append("增长部分须先讲账号和作品的变化，再放已核数字与表")
    for block in (career.get("opening"), history_rows):
        if block and (block not in history_body or answer.count(block) != 1):
            issues.append("账号历程须保留一份已核的发帖节奏与粉丝记录")
    distribution_rows = timeline.get("distribution_rows", [])
    distribution_section = section_text.get(CASE_PITFALLS, "") if case_sections else section_text.get(scope_heading, "")
    if distribution_rows and any(row not in distribution_section.splitlines() for row in distribution_rows):
        issues.append("案例缺少由逐帖样本复算的浏览集中度或月度变化")
    if lead and case_sections:
        window_total = r"(?:等长窗口|前后(?:两个)?(?:窗口|时段)).{0,50}(?:浏览(?:量)?(?:的?总[量数]|加起来|之和)|总浏览量)"
        for section in (CASE_OVERVIEW, CASE_HISTORY, CASE_PITFALLS):
            if any(re.search(window_total, line) for line in section_text.get(section, "").splitlines()
                   if line not in distribution_rows):
                issues.append("整月和代表作前后的比较都看单帖累计浏览中位数，请删去将前后窗口解释为浏览总量的句子")
                break
    if not set(career.get("scope_rows", [])) <= scope_lines:
        issues.append("附录缺少多年发帖和粉丝里程碑的来源")
    followup = timeline.get("followup")
    if followup and (followup not in narrative_lines or lines.count(followup) != 1):
        issues.append("账号叙事缺少非长文帖的已核浏览对照")
    format_rows = timeline_format_rows(timeline)
    format_sections = [section_text.get(CASE_HISTORY, "")] if case_sections else narrative_sections.values()
    if format_rows and not any("\n".join(format_rows) in body for body in format_sections):
        issues.append("账号历程缺少与逐帖浏览采用同一窗口的发帖形式表")
    if not set(timeline.get("scope", [])) <= scope_lines:
        issues.append("文末缺少逐帖浏览比较的窗口与覆盖口径")
    if not set(basis["required_rows"].get(DISTILL_SECTIONS[DATA_SECTION], [])) <= scope_lines:
        issues.append("文末数据范围缺少已核窗口或字段覆盖")
    if breakout_appendix and (breakout_appendix not in section_text.get(scope_heading, "") or answer.count(breakout_appendix) != 1):
        issues.append("附录须保留完整的已核作品统计和范围")
    for heading in (DISTILL_SECTIONS[WORKS_SECTION], DEVELOPMENT_SECTION):
        table = [row for row in basis["required_rows"].get(heading, []) if row.startswith("|")]
        if table:
            joined = "\n".join(table)
            sections = list(narrative_sections.values())
            if heading == DISTILL_SECTIONS[WORKS_SECTION]:
                sections.append(published_breakout)
            if not any(joined in body for body in sections):
                issues.append("已核对照表须完整放在相应的正文解释旁")
    external = set(basis["external_rows"])
    breakdowns = set(basis.get("breakdown_rows", []))
    if breakdowns and not shown & breakdowns:
        issues.append("有已核外部拆解时，须在相关发现处保留至少一条署名及对应原片")
    profiles = set(basis.get("profile_rows", []))
    profiles.update(row.replace(" 订阅者。", " 粉丝。") for row in tuple(profiles))
    profiles.update(f"- {row}" for row in tuple(profiles))
    counter = basis.get("reach_vs_saves", {})
    approved = (evidence_rows | work_rows | external | breakdowns | set(breakout_rows.splitlines()) | rhythm_rows
                | set((breakout_appendix or "").splitlines())
                | set(basis["required_rows"].get(DEVELOPMENT_SECTION, [])) | set(basis.get("comparison_rates", []))
                | profiles | set(counter.get("rows", []))
                | set(basis["verified_moment_rows"]) | set(basis["comment_rows"]))
    approved.update(row for row in (lead, followup, *format_rows, *timeline.get("scope", [])) if row)
    if summary_line:
        approved.add(summary_line)
    approved.update([*career.get("history_rows", []), *career.get("scope_rows", []), *distribution_rows])
    if career.get("opening"):
        approved.add(career["opening"])
    image_rows = {item["embed"] for item in images}

    narrative = defaultdict(set)
    first_original = None
    source_excerpt = False
    winner = breakout.get("winner")
    focal_key = source_key(winner["url"]) if winner else None
    section = ""
    supporting = basis.get("supporting_sources", {})
    supporting_dates = basis.get("supporting_source_dates", {})
    requested_window = intake.get("requested_window")
    requested_timezone = intake.get("requested_timezone", "Asia/Shanghai")
    comparison_members = {source_key(url) for url in basis["analysis_comparison_links"]}
    comparison_excluded = set()
    if basis.get("scoped_format_pair"):
        catalog_rows = basis["required_rows"].get(CASE_HISTORY, [])
        if "**研究窗口内已核长视频**" in catalog_rows:
            start = catalog_rows.index("**研究窗口内已核长视频**") + 1
            catalog_links = {source_key(link_destination(match)) for row in catalog_rows[start:]
                             for match in REPORT_LINK.finditer(row)}
            comparison_excluded = (catalog_links & targets.keys()) - comparison_members
    for line_number, line in enumerate(lines, 1):
        if line.startswith("## "):
            section = line[3:]
        reference_section = section
        if section == CASE_OVERVIEW:
            if line.startswith("- **怎么赚钱**"):
                reference_section = CASE_RESOURCES["经营"]
            elif line.startswith("- **怎么长起来的**"):
                reference_section = CASE_HISTORY
        links = list(REPORT_LINK.finditer(line))
        cited = {}
        cited_positions = []
        pending_sources = set()
        prose = REPORT_LINK.sub(lambda m: m["label"], line)
        unlinked = REPORT_LINK.sub("", line)
        if (intake["platform"] == "B站" and re.search(r"同一(?:个人|位观众|位网友|位用户)", prose)
                and re.search(r"评论|留言|下面", prose) and "「" in prose):
            issues.append("评论样本未采集可供比对的用户身份，不能把多条留言归到同一观众")
        if (reference_section == CASE_RESOURCES["经营"]
                and re.search(r"品牌合作的|主要收入来自|获得了.{0,16}(?:合作费|赞助费|广告费)", prose)
                and not any(link_destination(match) in business_urls for match in links)):
            issues.append("品牌合作或收入判断须贴着已核经营来源，车型露出和观众猜测只作为内容观察")
        if re.search(r"https?://|\]\[|\]\(", unlinked):
            issues.append("原作与补充来源须使用可核的行内 Markdown 链接")
        quote = re.fullmatch(r"-?\s*「(.+?)」\[(原评论|原作评论区)\].*", line)
        for match in links:
            url = link_destination(match)
            if match["image"]:
                if line not in image_rows:
                    issues.append("正文包含未核对的图像")
                continue
            if not url.startswith("https://"):
                issues.append("正文含非公开原作链接、相对链接或其他附件")
                continue
            try:
                parsed = urlsplit(url)
                has_site_override = any(value is not None for value in (parsed.username, parsed.password, parsed.port))
                key = source_key(url)
            except ValueError:
                issues.append("正文链接格式无效")
                continue
            if has_site_override:
                issues.append("正文链接包含未经核对的站点信息")
                continue
            if key in targets:
                cited[key] = targets[key]
                cited_positions.append((match.start(), targets[key]))
                originals.add(key)
                if not section and key in target_keys and not line.startswith("#"):
                    early_originals.add(key)
                    if first_original is None:
                        first_original = key
                if match["label"] in titles and key not in titles[match["label"]]:
                    issues.append("作品标题与原作链接错绑")
                if {"t", "start", "p", "time_continue"} & parse_qs(parsed.query).keys():
                    if url not in moments or line not in basis["verified_moment_rows"] and line not in breakdowns:
                        issues.append("作品秒点或其观察与已核证据不符")
                        if diagnostics is not None:
                            diagnostics.append({
                                "line": line_number, "section": section, "moment_url": url,
                                "original_url": targets[key]["url"],
                                "verified_moment_rows": [row for row in basis["verified_moment_rows"]
                                                         if f"]({url})" in row],
                            })
                reply = url if "lc" in parse_qs(parsed.query, keep_blank_values=True) else parsed.fragment
                if reply and (key, reply) not in reply_links:
                    issues.append("报告使用了无法归到原帖的评论链接或时间点")
                if match["label"] in {"原评论", "原作评论区"}:
                    excerpts = comments[key, reply]
                    excerpt = quote[1].rstrip("…").strip() if quote else ""
                    if not excerpt or not any(excerpt in text for text in excerpts):
                        issues.append("评论原话与所引原帖不一致")
            elif (line not in approved and key != profile_key and url not in section_resource_urls[section]
                  and url not in section_resource_urls[reference_section]):
                pending_sources.add(url)
        rejected_sources = [url for url in sorted(pending_sources)
                            if not any(section == anchor if anchor == CASE_SCOPE else source_key(anchor) in cited
                                       for anchor in supporting.get(url, []))]
        if rejected_sources:
            issues.append("正文引用了未经确认归属或与本题无关的作品及外部来源")
            if diagnostics is not None:
                diagnostic = {"line": line_number, "section": section, "sources": rejected_sources}
                required_anchors = {url: supporting[url] for url in rejected_sources if url in supporting}
                if required_anchors:
                    diagnostic["required_source_anchors"] = required_anchors
                diagnostics.append(diagnostic)
        if line in approved:
            continue
        if requested_window and cited_positions and not quote:
            # Mask links so title punctuation does not split the assertion or shift its offsets.
            assertions = REPORT_LINK.sub(lambda match: " " * len(match[0]), line)
            for sentence in re.finditer(r"[^。！？；]+", assertions):
                if not re.match(r"\s*(?:[-*]\s+)?(?:\*\*)?(?:在)?(?:同一|本次(?:研究)?|该|这个|这一)?"
                                r"(?:时间窗(?:口)?|研究窗(?:口)?|窗口|日期窗)(?:里|内)"
                                r"(?:还|也)?(?:有|包含|包括|列出|收录|查到|核到)", sentence[0]):
                    continue
                outside = []
                for position, post in cited_positions:
                    if sentence.start() <= position < sentence.end():
                        published = window_date(post.get("published_at"), requested_timezone)
                        if published and not requested_window[0] <= published <= requested_window[1]:
                            outside.append({"url": post["url"], "published_date": published})
                if outside:
                    issues.append(f"「{section}」把窗外作品写进了本次研究窗口。")
                    if diagnostics is not None:
                        diagnostics.append({"line": line_number, "section": section,
                                            "requested_window": requested_window, "timezone": requested_timezone,
                                            "outside_window_works": outside})
        if len(cited) >= 2 and re.search(r"累计(?:播放|观看|浏览|互动|收藏|点赞)", prose):
            inference = re.sub(r"(?:不能|不足以|无法|不宜|不应|不可|并不)[^。；！？]{0,12}"
                               r"(?:证明|说明|表明|判断|意味着)", "", prose)
            if re.search(r"(?:证明|说明|表明|意味着)[^。；！？]{0,40}"
                         r"(?:开场|内容|选题|呈现|留存|观众)[^。；！？]{0,22}"
                         r"(?:更有效|效果更好|更受欢迎|更喜欢|更愿意|更高)", inference):
                date_pairs = {(observed_date(post.get("published_at")), observed_date(post.get("collected_at")))
                              for post in cited.values()}
                if len(date_pairs) != 1 or any(None in pair for pair in date_pairs):
                    issues.append("不能用不同上线时长的累计公开指标证明开场、内容效果或观众偏好。")
                    if diagnostics is not None:
                        diagnostics.append({"line": line_number, "section": section,
                                            "works": [post["url"] for post in cited.values()]})
        if cited.keys() & comparison_excluded and cited.keys() & comparison_members:
            for clause in re.split(r"[。！？；，]", prose):
                if re.search(r"不|未|没有|别", clause):
                    continue
                if re.search(r"(?:纳入|列入|计入|放入)(?:本次|这组)?(?:同形式|同类)(?:的)?(?:比较|对照)"
                             r"|(?:都|均)(?:是|属于)(?:本次)?(?:的)?(?:同形式|同类)(?:对照|样本|作品)", clause):
                    issues.append(f"「{section}」把目录中的非对照作品纳入了已核同形式比较。")
                    if diagnostics is not None:
                        diagnostics.append({"line": line_number, "section": section,
                                            "excluded_works": [p["url"] for key, p in cited.items()
                                                               if key in comparison_excluded]})
                    break
        if not quote and not line.startswith("#"):
            if issue := unsupported_media_claim(prose):
                issues.append(issue)
                if diagnostics is not None:
                    diagnostics.append({"line": line_number, "section": section, "media_claim": prose,
                                        "works": [p["url"] for p in cited.values()]})
        if intake["platform"] == "B站":
            channel_roles = r"主阵地|主渠道|分发口|次要渠道|首发平台"
            channel_claim = re.sub(
                rf"不做[「“](?:{channel_roles})[^」”]*[」”]的判断|"
                rf"不判断(?:{channel_roles})(?:[和或]分发(?:关系|顺序))?(?=[，。；、！？]|$)", "", prose)
            if (reference_section in {CASE_OVERVIEW, platform_heading, CASE_RESOURCES["经营"]}
                    and re.search(channel_roles, channel_claim)
                    and (reference_section == platform_heading
                         or re.search(r"微博|微信公众号|微信|其他平台|其它平台|跨平台", channel_claim))
                    and not any(link_destination(match) in section_resource_urls[platform_heading] - catalog_urls
                                for match in links)):
                issues.append("跨平台主次和分发关系须有已核渠道来源，原作简介的首发自述须归给作者")
            if re.search(r"(?:收藏|投币|点赞).{0,32}(?:说明|证明|表明|意味着|——)"
                         r".{0,16}(?:观众|读者|用户)(?:愿意|想要|想|为了)", prose):
                issues.append("不能仅用互动计数推断观众动机，请分开陈述计数与可核留言")
        if not quote and not line.startswith("#") and re.search(r"\w", unlinked):
            narrative[section].update(cited)
            if section == breakout_heading and focal_key in cited:
                body = (cited[focal_key].get("body") or "").casefold()
                text = " ".join(body.split())
                short_headings = {row.strip() for row in body.splitlines() if re.fullmatch(r"[\u3400-\u9fff]{4}", row.strip())}
                source_excerpt |= any(
                    fragment.strip() in short_headings
                    or (5 <= len(fragment) <= 80 and len(fragment.split()) <= 12
                        and " ".join(fragment.casefold().split()) in text)
                    for fragment in re.findall(r"「([^」]+)」", prose)
                )
        if not basis["target_works_with_numeric_views"]:
            prose = re.sub(
                rf"(?:播放|浏览|观看)(?:量|数)?\s*{basis['target_works']}\s*条\s*均为\s*(?:「—」|“—”|—)",
                "样本未取得该指标", prose,
            )
        if metric := VIEW_MENTION.search(prose) or REPORT_METRIC.search(prose):
            issues.append("正文含没有对应已核证据行的公开或经营指标")
            if diagnostics is not None:
                diagnostics.append({"line": line_number, "section": section, "metric": metric[0]})
        dates = set(re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", prose))
        dates.update(f"{y}-{int(m):02}-{int(d):02}" for y, m, d in
                     re.findall(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", prose))
        if dates and len(cited) == 1:
            post = next(iter(cited.values()))
            if re.search(r"发布|投稿", prose) and not re.search(r"快照|采集|统计", prose):
                date_fields = ("published_at",)
            elif re.search(r"快照|采集|统计", prose) and not re.search(r"发布|投稿", prose):
                date_fields = ("collected_at",)
            else:
                date_fields = ("published_at", "collected_at")
            allowed_dates = {(post.get(field) or "")[:10] for field in date_fields}
            for match in links:
                url = link_destination(match)
                if any(source_key(anchor) in cited for anchor in supporting.get(url, []) if anchor != CASE_SCOPE):
                    allowed_dates.update(supporting_dates.get(url, ()))
            if not dates <= allowed_dates:
                issues.append("作品旁的日期与实际发布或快照日期不符")
                if diagnostics is not None:
                    diagnostics.append({"line": line_number, "section": section, "work": post["url"],
                                        "unverified_dates": sorted(dates - allowed_dates),
                                        "verified_dates": sorted(allowed_dates - {""})})

    if not early_originals:
        issues.append("导语后须给出一条可直接观看的目标作品")
    if len(originals) < min(2, basis["target_works"]):
        issues.append("报告缺少已取得的目标作品原链")
    if work := intake.get("verified_requested_work"):
        if not any(section != CASE_SCOPE and source_key(work) in anchors for section, anchors in narrative.items()):
            issues.append("正文缺少用户指定原作的讨论。请引用已核原链并回答与该作品有关的问题。")
    if focal_key and first_original != focal_key:
        issues.append("导语首条原作须与爆点代表作一致")
    if reading:
        peer_keys = {source_key(url) for url in reading[1:]}
        if (not source_excerpt or focal_key not in narrative[breakout_heading]
                or not narrative[breakout_heading].intersection(peer_keys)):
            issues.append("爆点须就同一代表作引用可在原文核对的短语，并与一条已核全文的同形式作品对读")
        if case_sections and len(narrative[breakout_heading] & peer_keys) < min(4, len(peer_keys)):
            issues.append("原文齐备时，爆点正文须分别解释已核同形式作品的反差（最多四篇）")
    elif breakout.get("cohort"):
        peer_keys = {source_key(row["url"]) for row in breakout["cohort"][1:]}
        if (focal_key not in narrative[breakout_heading]
                or not narrative[breakout_heading].intersection(peer_keys)):
            issues.append("爆点正文须用首看原作和至少一条同形式作品解释差异")
    if len(narrative[CASE_HISTORY]) < min(2, basis["target_works"]):
        issues.append("账号历程至少用两件原作解释阶段变化，自动统计行不能替代作品分析")
    if counter:
        if source_key(counter["url"]) not in narrative[CASE_PITFALLS]:
            issues.append("「踩过的坑」须解释已核反例，并在正文中链接那条原作")
        block = "\n".join(counter["rows"])
        if block not in section_text.get(CASE_PITFALLS, "") or answer.count(block) != 1:
            issues.append("「踩过的坑」须保留同口径的浏览与收藏对照")
        if not narrative[CASE_APPLICATION].intersection(source_key(url) for url in (counter["url"], counter["focal_url"])):
            issues.append("「你怎么照着做」须链接一个能支撑试做的已核原作")
    channel_body = section_text.get(CASE_RESOURCES["其他渠道"], "")
    mentioned_catalogs = {link_destination(match) for line in channel_body.splitlines()
                          if not line.lstrip().startswith(("|", "#")) and re.search(r"\w", REPORT_LINK.sub("", line))
                          for match in REPORT_LINK.finditer(line)}
    if len(mentioned_catalogs & catalog_urls) < min(3, len(catalog_urls)):
        issues.append("平台全景缺少可点开的已核栏目及各自的观看入口")
    if catalog_followup and len(catalog_followup["works"]) >= 3:
        series_works = {source_key(url) for url in catalog_followup["works"]}
        if not series_works <= narrative[CASE_HISTORY]:
            issues.append("账号历程须逐件交代另一个已核系列如何接续")
    year_works = {source_key(url) for url in catalog.get("year_works", [])}
    if len(narrative[CASE_HISTORY] & year_works) < min(2, len(year_works)):
        issues.append("账号历程缺少已核的中间年份原作")
    dated_channel_works = {
        source_key(link_destination(match))
        for line in channel_body.splitlines()
        if re.search(r"\d{4}[-年]\d{1,2}[-月]\d{1,2}", line)
        for match in REPORT_LINK.finditer(line)
    }
    if len(dated_channel_works & narrative[breakout_heading]) >= 2:
        issues.append("平台全景按渠道交代用途，不再按日期重复拆解代表作与对照作品")
    analyzed = set().union(*(work for name, work in narrative.items()
                             if not name or name in narrative_sections or name == breakout_heading))
    if len(analyzed) < min(2, basis["target_works"]):
        issues.append("正文须用原作讲清发现，榜单和证据清单不能替代正文分析")
    baseline = [source_key(url) for url in basis["analysis_comparison_links"]]
    same_topic = {source_key(url) for url in basis.get("same_topic_reading", [])}
    if same_topic and not same_topic <= narrative[breakout_heading]:
        issues.append("已有正文或过程资料的同题原作须在爆点节分别解释")
    for url in basis.get("same_topic_reading", []):
        original = basis.get("original_readings", {}).get(url, {})
        duration = original.get("duration_seconds")
        segments = original.get("segments") or []
        if not duration or not segments or duration < 300 or segments[-1]["end"] < duration * 0.8:
            continue
        minutes = {int(segment["start"]) // 60 for segment in segments}
        cited_minutes = set()
        for paragraph in published_breakout.split("\n\n"):
            anchors = {source_key(link_destination(match)) for match in REPORT_LINK.finditer(paragraph)
                       if not match["image"]}
            work_anchors = anchors & targets.keys()
            if work_anchors == {source_key(url)} and not paragraph.startswith(("|", "!", "- ")):
                prose = REPORT_LINK.sub("", paragraph)
                cited_minutes.update(int(m) for m in re.findall(r"第\s*(\d{1,2})\s*分钟", prose))
        if not any(m in minutes and 60 * m < duration / 3 for m in cited_minutes) or not any(
                m in minutes and 60 * m >= duration / 2 for m in cited_minutes):
            issues.append(f"同题原作已取得前后段时间轴，爆点须分别在该原作段落用「第 N 分钟」标注可核的前段及后半段：{url}")
    comparison_sections = [*narrative_sections, *([breakout_heading] if case_sections else [])]
    if baseline and not any(baseline[0] in narrative[name] and narrative[name].intersection(baseline[1:])
                            for name in comparison_sections):
        issues.append("正文缺少同节的已核作品对照")
    if len(baseline) >= 3 and not any(set(baseline) <= narrative[name] for name in comparison_sections):
        issues.append("系列对照须在同一节逐件解释，不能只在表里列出")
    for url in basis["required_links"]:
        if source_key(url) in targets and source_key(url) not in originals:
            issues.append("报告缺少必用的已核同题对照原作")
    if not basis["breakthrough_verified"] and re.search(
        r"(?m)^#{1,6} .*?(爆款|突破作)|\*\*(?:账号历史突破作|赛道爆款|爆款作品)\*\*"
        r"|(?:是|称作|选作)这?(?:个|位)?(?:账号的)?(?:历史突破作|赛道爆款|爆款作品)", answer
    ):
        issues.append("报告把未达到准入条件的作品当成突破作")
    return list(dict.fromkeys(issues))
