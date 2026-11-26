"""Collect public YouTube works, original descriptions and dated archive snapshots."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from bilibili_public import BEIJING, csv_write
from posting_series import CAREER_FILE, SERIES_FILE, week_counts


YOUTUBE = "https://www.youtube.com"
GRAPH = "https://graphstats.app"
VOICETUBE = "https://www.voicetube.com"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")


def fetch(url, limit=5_000_000):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"})
    with urlopen(request, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("公开响应超过取数上限。")
    return data


def initial(html, key="ytInitialData"):
    marker = re.search(r'\b' + key + r'(?:["\']\])?\s*=\s*(?={)', html)
    return json.JSONDecoder().raw_decode(html[marker.end():])[0] if marker else {}


def values(node, key):
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            yield from values(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from values(value, key)


def shorts_shelf(url, channel_id):
    shelf = {"url": url, "ids": [], "missing_dates": [], "complete": False}
    try:
        html = fetch(url).decode("utf-8", "replace")
        data = initial(html)
        metadata = data.get("metadata", {}).get("channelMetadataRenderer", {})
        if metadata.get("externalId") != channel_id:
            raise ValueError("Shorts 频道与已核目标不一致。")
        contents = data.get("contents")
        ids = dict.fromkeys(
            payload.get("videoId") for renderer in ("shortsLockupViewModel", "reelItemRenderer")
            for item in values(contents, renderer) for payload in values(item, "reelWatchEndpoint")
            if isinstance(payload, dict) and VIDEO_ID.fullmatch(str(payload.get("videoId") or ""))
        )
        if not ids:
            raise ValueError("频道 Shorts 页未呈现可核作品 ID。")
        shelf.update(ids=list(ids), missing_dates=list(ids),
                     continuation_shown=any(values(contents, "continuationItemRenderer")))
    except (OSError, ValueError) as exc:
        shelf.update(error=str(exc), http_status=getattr(exc, "code", None))
    return shelf


class WatchPageUnavailable(ValueError):
    def __init__(self, status):
        self.playability_status = status
        super().__init__(f"原作播放页未提供足够的公开资料（{status}）。")


def shorts_details(video_id, channel_id):
    url = f"{YOUTUBE}/shorts/{video_id}"
    player = initial(fetch(url).decode("utf-8", "replace"), "ytInitialPlayerResponse")
    identity = player.get("videoDetails") or {}
    status = (player.get("playabilityStatus") or {}).get("status") or "not_reported"
    if (identity.get("videoId") not in (None, "", video_id)
            or identity.get("channelId") not in (None, "", channel_id)):
        raise ValueError("Shorts 原作页与目标账号或视频 ID 不符。")
    metadata = (player.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    if identity.get("videoId") != video_id or identity.get("channelId") != channel_id or not metadata.get("publishDate"):
        raise WatchPageUnavailable(status)
    published = datetime.fromisoformat(metadata["publishDate"])
    if published.utcoffset() is None:
        raise ValueError("Shorts 原作发布日期未提供时区。")
    return {"id": video_id, "url": url, "published_at": published.isoformat(), "playability_status": status}


def short_coverage_text(shelf):
    total = len(shelf["ids"])
    missing = len(shelf["missing_dates"])
    summary = f"另核到 {total} 个短片 ID。"
    if "in_window_count" in shelf:
        summary += f"已核发布日期 {total - missing} 个，研究窗口内已核短片 {shelf['in_window_count']} 条。"
    if missing:
        summary += f"{missing} 个发布日期未核，暂未计入研究窗口。"
    summary += "短片单列于长片统计和比较之外。"
    if shelf.get("continuation_shown"):
        summary += "频道目录还有续页。"
    return summary


def watch_details(post, channel_id):
    html = fetch(post["url"]).decode("utf-8", "replace")
    data = initial(html)
    player = initial(html, "ytInitialPlayerResponse")
    player_details = player.get("videoDetails") or {}
    status = (player.get("playabilityStatus") or {}).get("status") or "not_reported"
    owner = next(values(data.get("contents"), "videoOwnerRenderer"), {})
    owners = {owner.get("navigationEndpoint", {}).get("browseEndpoint", {}).get("browseId"),
              player_details.get("channelId")} - {None, ""}
    ids = {data.get("currentVideoEndpoint", {}).get("watchEndpoint", {}).get("videoId"),
           player_details.get("videoId")} - {None, ""}
    if owners - {channel_id} or ids - {post["post_id"]}:
        raise ValueError("原作页与目标账号或视频 ID 不符。")
    if not owners or not ids:
        raise WatchPageUnavailable(status)
    main = next(values(data.get("contents"), "videoSecondaryInfoRenderer"), {})
    description = main.get("attributedDescription", {}).get("content") or player_details.get("shortDescription")
    if not description:
        raise WatchPageUnavailable(status)
    paragraphs = re.split(r"\n\s*\n", description)
    short = "\n\n".join(paragraphs[:6])[:2400]
    chapters = [line.strip() for line in description.splitlines()
                if re.match(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\s+\S", line)]
    return {"description": short, "chapters": "\n".join(chapters[:20]), "playability_status": status,
            "text_coverage": "作者公开视频简介及其中的章节标注，未核全片画面或逐字稿" if chapters else
                             "作者公开视频简介，未核全片画面或逐字稿"}


def verified_jobs(items, operation, *, keep_error=False):
    def run(item):
        try:
            return operation(item), None
        except (OSError, ValueError) as exc:
            return None, exc if keep_error else str(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(run, items))


def topic_comparison(posts):
    if not posts:
        return {}
    top = max(posts, key=lambda row: row["views"])

    def phrases(title):
        words = re.findall(r"[^\W\d_]+", title.casefold())
        return {" ".join(words[i:i + 3]) for i in range(len(words) - 2)}

    terms = phrases(top["title"])
    choices = []
    for row in posts:
        if row is top:
            continue
        shared = terms & phrases(row["title"])
        if shared:
            gap = (date.fromisoformat(row["published_at"][:10]) -
                   date.fromisoformat(top["published_at"][:10])).days
            closely_related = len(shared) >= 2 and abs(gap) <= 45
            choices.append((closely_related, -abs(gap) if closely_related else len(shared),
                            len(shared), -abs(gap), 0 <= gap, row["views"], row["post_id"], sorted(shared)))
    if not choices:
        return {}
    best, *remaining = sorted(choices, reverse=True)
    *_, peer_id, shared = best
    return {"post_ids": [top["post_id"], peer_id], "shared_terms": shared,
            "context_post_ids": [entry[-2] for entry in remaining[:1]],
            "basis": "同频道的原标题有连续共词，结合各自公开简介判断是否为同题续篇。"}


def research_scope(posts, end, question):
    question = question or ""
    match = re.search(r"(?:最近|近|过去)\s*(\d{1,3})\s*天", question)
    days = int(match[1]) if match else None
    if days is None and re.search(r"(?:最近|近|过去)\s*(?:三十\s*天|一个月)", question):
        days = 30
    if not days:
        return date.fromisoformat(posts[0]["published_at"][:10]), posts
    start = end - timedelta(days=days - 1)
    return start, [row for row in posts if start <= date.fromisoformat(row["published_at"][:10]) <= end]


def caption_mirror(post):
    title = " ".join(re.findall(r"[^\W_]+", post["title"].split("?")[0], re.UNICODE))[:120]
    if not title:
        return {}
    video_id = post["post_id"]
    search_url = VOICETUBE + "/search?" + urlencode({"query": title})
    listing = fetch(search_url, 2_000_000).decode("utf-8", "replace").replace(r'\"', '"')
    ids = set(re.findall(r'"id":(\d+),"youtubeId":"' + re.escape(video_id) + r'"', listing))
    if len(ids) != 1:
        return {}
    url = f"{VOICETUBE}/videos/{ids.pop()}"
    page = fetch(url, 3_000_000).decode("utf-8", "replace")
    # Read the public serialized caption data without executing page JavaScript.
    decoder = json.JSONDecoder()
    duration = int(post["duration_seconds"])
    for match in re.finditer(r'self\.__next_f\.push\(\[1,\s*(?=")', page):
        payload, _ = decoder.raw_decode(page[match.end():])
        if f'"youtubeId":"{video_id}"' not in payload:
            continue
        tracks = re.search(r'"captionLines":(?=\[)', payload)
        if not tracks:
            continue
        raw = decoder.raw_decode(payload[tracks.end():])[0]
        lines = [(row["startAt"], row["duration"], row["originalText"]["text"]) for row in raw
                 if isinstance(row.get("startAt"), (float, int)) and isinstance(row.get("duration"), (float, int))
                 and isinstance((row.get("originalText") or {}).get("text"), str)]
        if (not lines or lines[0][0] > 30 or sum(lines[-1][:2]) < duration - 40
                or any(not 0 <= left[0] <= right[0] <= duration + 5 or right[0] - sum(left[:2]) > 90
                       for left, right in zip(lines, lines[1:]))):
            continue
        blocks = []
        for begin in range(0, duration + 5, 45):
            words = " ".join(text for stamp, _, text in lines if begin <= stamp < begin + 45)
            if words:
                blocks.append(f"{begin // 60:02d}:{begin % 60:02d} {words}")
        return {"caption_source": url, "caption_text": "\n".join(blocks),
                "text_coverage": "作者原作简介及同视频 ID 的公开第三方字幕，字幕从开头覆盖到接近结尾，未核全片画面。"}
    return {}


def site_transcripts(root, posts):
    from bs4 import BeautifulSoup

    candidates = {row["post_id"]: row for row in posts}
    if not candidates:
        return {}
    try:
        feed = ElementTree.fromstring(fetch(root + "/blog?format=rss", 2_000_000))
    except (OSError, ValueError, ElementTree.ParseError):
        return {}
    links = {}
    for item in feed.findall("./channel/item")[:8]:
        url = item.findtext("link") or ""
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.netloc == urlsplit(root).netloc and not parts.query
                and not parts.fragment and re.fullmatch(r"/blog/[\w/-]+", parts.path)):
            links[url] = None
    transcripts = {}
    for url, (page, _) in zip(links, verified_jobs(links, fetch)):
        if not page:
            continue
        articles = BeautifulSoup(page, "html.parser").find_all("article")
        if len(articles) != 1:
            continue
        article = articles[0]
        embeds = set(re.findall(r'https://(?:www\.)?youtube(?:-nocookie)?\.com/embed/([\w-]{11})\b',
                               unescape(str(article))))
        paragraphs = [" ".join(p.stripped_strings) for p in article.select("p")]
        marker = next((i for i, p in enumerate(paragraphs) if "transcript of the video embedded above" in p.lower()), None)
        if len(embeds) != 1 or marker is None:
            continue
        video_id = next(iter(embeds))
        body = [p for p in paragraphs[marker + 1:] if len(p) >= 90]
        if video_id not in candidates or len(body) < 4:
            continue
        sample = [body[len(body) * i // 7][:500] for i in range(7)] if len(body) >= 7 else body
        transcripts[video_id] = {"caption_source": url, "caption_text": "\n\n".join(sample),
                                 "text_coverage": "作者官网逐字稿的分段摘录，已核内嵌原作 ID，未核画面和秒点。"}
    return transcripts


def project_sources(details, homepage, channel_root, channel_id, *, transcript_posts=()):
    """Accept an explicit project URL from an owner-verified description, plus its own site root."""
    materials = []
    projects = defaultdict(lambda: defaultdict(list))
    roots = {}
    for row in details:
        for link in re.findall(r"https://[^\s<>()]+", row.get("description", "")):
            url = link.rstrip(".,;!/")
            parts = urlsplit(url)
            if (not parts.hostname or parts.netloc != parts.hostname or parts.query or parts.fragment
                    or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", parts.hostname)
                    or parts.hostname.endswith((".local", ".internal", ".localhost", ".test"))):
                continue
            host = parts.hostname.removeprefix("www.")
            if host in {"youtu.be", "youtube.com", "paypal.me", "patreon.com", "twitter.com", "x.com"}:
                continue
            normalized = "https://" + host + parts.path.rstrip("/")
            if parts.path in {"", "/"}:
                roots.setdefault(host, set()).add(row["post_id"])
            elif re.fullmatch(r"/[\w-]+(?:/[\w-]+)?/?", parts.path):
                projects[host][normalized].append((row, url))
    for host in dict.fromkeys((*projects, *roots)):
        urls = projects[host]
        # The author names the same site on two originals before project paths are admitted.
        source_works = {row["post_id"] for rows in urls.values() for row, _ in rows} | roots.get(host, set())
        if len(source_works) < 2:
            continue
        root = "https://" + host
        result, _ = verified_jobs([root], fetch)[0]
        if not result:
            continue
        data = result.decode("utf-8", "replace")
        official_paths = {urlsplit(link).path.rstrip("/").casefold() for link in (*channel_root, homepage)}
        backlinks = [urlsplit(link) for link in re.findall(r'href="(https://[^"]+)"', data)]
        aliases = list(dict.fromkeys(link.path.rstrip("/") for link in backlinks
                                     if link.netloc in {"www.youtube.com", "youtube.com"} and
                                     re.fullmatch(r"/(?:(?:channel|c|user)/)?@?[\w.-]+/?", link.path)))
        # Older sites can link through a legacy custom channel URL. Resolve that alias on YouTube.
        if not any(alias.casefold() in official_paths for alias in aliases):
            def backlink_owner(alias):
                page = fetch(f"{YOUTUBE}{alias}/about").decode("utf-8", "replace")
                return initial(page).get("metadata", {}).get("channelMetadataRenderer", {}).get("externalId")

            if not any(owner == channel_id for owner, _ in verified_jobs(aliases[:5], backlink_owner)):
                continue
        materials.append(f"- 已核账号资源 其他渠道｜[目标主页]({homepage}) · [作者官网]({root})（官网链接回该频道）。")
        transcripts = site_transcripts(root, transcript_posts) if transcript_posts else {}
        for row in transcript_posts:
            if row["post_id"] in transcripts and not row.get("caption_source"):
                row.update(transcripts[row["post_id"]])
        for url, works in sorted(urls.items()):
            path = urlsplit(url).path
            title = re.search(r'<h[1-4][^>]*>\s*<a href="' + re.escape(path) + r'">([^<>]+)</a>', data)
            commercial = any(re.search(r"\b(?:kit|store|shop|support)s?\b", line, re.I) and
                             any(text.rstrip(".,;!/") == original for text in re.findall(r"https://[^\s<>()]+", line))
                             for row, original in works for line in row["description"].splitlines())
            if not title and not commercial:
                continue
            if not title and not verified_jobs([url], fetch)[0][0]:
                continue
            label = unescape(title[1]).strip() if title else "作者简介中的支持或购买入口"
            if not label or re.search(r"[\[\]<>\r\n]", label):
                continue
            note = "作者原作简介与官网项目索引均指向此页" if title else "作者原作简介注明支持或购买入口"
            for row, original in works:
                materials.append(f"- 已核原作资料｜[原作]({row['url']}) · [{label}]({original})（{note}）。")
            if title:
                for original in sorted({original for _, original in works}):
                    materials.append(f"- 已核账号资源 其他渠道｜[目标主页]({homepage}) · [{label}]({original})（官网项目页）。")
            if commercial:
                for original in sorted({original for _, original in works}):
                    materials.append(f"- 已核账号资源 经营｜[目标主页]({homepage}) · [{label}]({original})（作者简介注明支持或购买入口）。")
    return materials


class ArchivedSubscriberCount(HTMLParser):
    def __init__(self):
        super().__init__()
        self.counts = []
        self.origins = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "span" and "yt-subscription-button-subscriber-count-branded-horizontal" in attrs.get("class", ""):
            self.counts.append(attrs.get("title", ""))
        if tag == "link" and attrs.get("rel") == "canonical":
            self.origins.append(attrs.get("href", ""))
        if tag == "meta" and attrs.get("itemprop") == "channelId":
            self.origins.append(attrs.get("content", ""))


def subscriber_number(label):
    value = unescape(label).casefold().replace("\xa0", " ").replace("\u202f", " ").strip()
    value = re.sub(r"\s+(?:subscribers?|подписчик(?:ов|а)?)$", "", value)
    expanded = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(k|m|тыс\.|млн\.|万|亿)", value)
    if expanded:
        unit = {"k": 1000, "m": 1000000, "тыс.": 1000, "млн.": 1000000, "万": 10000, "亿": 100000000}[expanded[2]]
        return round(float(expanded[1].replace(",", ".")) * unit), "约"
    if re.fullmatch(r"(?:\d+|\d{1,3}(?:[, ]\d{3})+)", value):
        return int(re.sub(r"[^0-9]", "", value)), ""
    return None


def archived_followers(channel_id, day):
    original = f"{YOUTUBE}/channel/{channel_id}"
    locator = "https://archive.org/wayback/available?" + urlencode({"url": original, "timestamp": day.strftime("%Y%m%d")})
    candidate = json.loads(fetch(locator)).get("archived_snapshots", {}).get("closest")
    if not candidate or not re.fullmatch(r"\d{14}", candidate.get("timestamp", "")):
        return {"query": locator, "status": "没有候选快照"}
    timestamp = candidate["timestamp"]
    archive = f"https://web.archive.org/web/{timestamp}id_/{original}"
    html = fetch(archive).decode("utf-8", "replace")
    parser = ArchivedSubscriberCount()
    parser.feed(html)
    data = initial(html)
    metadata = data.get("metadata", {}).get("channelMetadataRenderer", {})
    from_page = metadata.get("externalId") or next((channel_id for item in parser.origins
                                                     if item == channel_id or urlsplit(item).path == f"/channel/{channel_id}"), None)
    if from_page != channel_id:
        return {"query": locator, "url": archive, "status": "未在归档页面核对频道 ID"}
    labels = parser.counts
    for item in values(data.get("header"), "subscriberCountText"):
        if isinstance(item, dict):
            labels.append(item.get("simpleText") or "".join(run.get("text", "") for run in item.get("runs", [])))
        elif isinstance(item, str):
            labels.append(item)
    readings = {number for label in labels if (number := subscriber_number(label))}
    if len(readings) != 1:
        return {"query": locator, "url": archive, "status": "没有可唯一核读的订阅数"}
    number, qualifier = readings.pop()
    return {"query": locator, "url": archive, "status": "已核", "shown": labels,
            "point": {"date": datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
                      .astimezone(BEIJING).date().isoformat(),
                      "count": number, "qualifier": qualifier, "kind": "公开统计", "url": archive}}


def collect(intake, output):
    from creator_workflow import save

    homepage = intake["account_url"]
    path = re.sub(r"/(?:videos|shorts)$", "", urlsplit(homepage).path.rstrip("/"))
    channel_page = f"{YOUTUBE}{path}/about"
    html = fetch(channel_page).decode("utf-8", "replace")
    data = initial(html)
    metadata = data.get("metadata", {}).get("channelMetadataRenderer", {})
    account = metadata.get("externalId", "")
    owner_paths = {urlsplit(url).path.casefold() for url in metadata.get("ownerUrls", [])}
    if not CHANNEL_ID.fullmatch(account) or not (path.casefold() in owner_paths or path == f"/channel/{account}"):
        raise ValueError("无法将 YouTube 主页唯一绑定到频道 ID。")
    graph_url = GRAPH + "/api/channel?" + urlencode({"q": account})
    raw = json.loads(fetch(graph_url))
    channel = raw.get("channel") or {}
    if channel.get("id") != account:
        raise ValueError("GraphStats 作品目录与目标频道不符。")
    fetched = raw.get("fetched") or raw.get("full")
    if type(fetched) is not int or fetched <= 0:
        raise ValueError("公开作品快照缺少取数时间。")
    snapshot = datetime.fromtimestamp(fetched / 1000, BEIJING)
    shorts = shorts_shelf(f"{YOUTUBE}{path}/shorts", account)
    posts = []
    for video_id, title, published, views, duration in raw.get("vids", []):
        if (not VIDEO_ID.fullmatch(video_id) or not isinstance(title, str) or not title.strip()
                or any(type(value) is not int or value < 0 for value in (published, views, duration))):
            raise ValueError("公开视频目录包含无法核验的作品行。")
        uploaded = datetime.fromtimestamp(published / 1000, BEIJING)
        if uploaded > snapshot:
            raise ValueError("作品发布时间晚于数据快照。")
        posts.append({"platform": "YouTube", "account_id": account, "post_id": video_id, "title": title,
                      "type": "video", "url": f"{YOUTUBE}/watch?v={video_id}", "views": views,
                      "published_at": uploaded.isoformat(), "collected_at": snapshot.isoformat(),
                      "duration_seconds": duration, "source_url": graph_url})
    if not posts or len({row["post_id"] for row in posts}) != len(posts):
        raise ValueError("公开视频目录为空或含重复作品。")
    posts.sort(key=lambda row: row["published_at"])
    start, end = date.fromisoformat(posts[0]["published_at"][:10]), snapshot.date()
    output.mkdir(parents=True, exist_ok=True)
    save(output / "GraphStats作品快照.json", raw)
    scope_start, scoped_posts = research_scope(posts, end, intake.get("question"))
    scope_end = end
    local_zone = BEIJING
    if requested := intake.get("requested_window"):
        local_zone = ZoneInfo(intake["requested_timezone"])
        scoped_posts = [row for row in posts if requested[0] <= datetime.fromisoformat(row["published_at"])
                        .astimezone(local_zone).date().isoformat() <= requested[1]]
        if intake["requested_timezone"] == "Asia/Shanghai":
            scope_start, scope_end = map(date.fromisoformat, requested)
    shorts_window = requested or (scope_start.isoformat(), scope_end.isoformat())
    short_ids = shorts["ids"][:30]
    short_results = verified_jobs(short_ids, lambda video_id: shorts_details(video_id, account), keep_error=True)
    short_receipts = [
        detail or {"id": video_id, "url": f"{YOUTUBE}/shorts/{video_id}", "error": str(error),
                   "http_status": getattr(error, "code", None),
                   "playability_status": getattr(error, "playability_status", None)}
        for video_id, (detail, error) in zip(short_ids, short_results)
    ]
    dated_shorts = {row["id"]: datetime.fromisoformat(row["published_at"]).astimezone(local_zone).date().isoformat()
                    for row in short_receipts if "published_at" in row}
    in_window_shorts = [video_id for video_id, day in dated_shorts.items() if shorts_window[0] <= day <= shorts_window[1]]
    shorts.update(details=short_receipts, missing_dates=[video_id for video_id in shorts["ids"] if video_id not in dated_shorts],
                  in_window_ids=in_window_shorts, in_window_count=len(in_window_shorts),
                  window=list(shorts_window), timezone=intake["requested_timezone"] if requested else "Asia/Shanghai")
    pair = topic_comparison(scoped_posts)
    recent_focus = (sorted(scoped_posts, key=lambda row: (row["views"], row["published_at"]), reverse=True)[:4]
                    if scoped_posts is not posts else [])
    peaks = sorted(posts, key=lambda row: row["views"], reverse=True)
    work = urlsplit(intake.get("requested_work") or "")
    work_id = parse_qs(work.query).get("v", [work.path.rsplit("/", 1)[-1]])[0]
    selected = dict.fromkeys([work_id, *pair.get("post_ids", []), *pair.get("context_post_ids", []),
                              *[row["post_id"] for row in recent_focus],
                              *[row["post_id"] for row in peaks[:4]],
                              max(posts[:min(15, len(posts))], key=lambda row: row["views"])["post_id"],
                              *[row["post_id"] for row in posts[-3:]]])
    details = [row for row in posts if row["post_id"] in selected]
    work_results = verified_jobs(details, lambda post: watch_details(post, account), keep_error=True)
    original_coverage = []
    for row, (detail, error) in zip(details, work_results):
        if detail:
            row.update(detail)
        original_coverage.append({
            "url": row["url"], "verified": bool(detail), "error": str(error) if error else None,
            "playability_status": detail["playability_status"] if detail else getattr(error, "playability_status", None),
        })
    if pair and not all(row.get("text_coverage") for row in details if row["post_id"] in pair["post_ids"]):
        pair = {}
    if not pair and len(recent_focus) >= 2:
        pair = {"post_ids": [row["post_id"] for row in recent_focus[:2]],
                "same_topic": False, "basis": "同频道、同研究窗、同为长视频的近期作品对照。"}
    focus_ids = set(pair.get("post_ids", [])) | {row["post_id"] for row in recent_focus}
    cover_posts = [row for row in details if row["post_id"] in focus_ids and row.get("description")]
    captions = verified_jobs(cover_posts, caption_mirror)
    for row, (caption, error) in zip(cover_posts, captions):
        if caption:
            row.update(caption)
        next(item for item in original_coverage if item["url"] == row["url"]).update(
            captions=bool(caption), caption_error=error
        )
    cover_results = verified_jobs(cover_posts, lambda row: fetch(f"https://i.ytimg.com/vi/{row['post_id']}/hqdefault.jpg", 500_000))
    covers = []
    for row, (content, _) in zip(cover_posts, cover_results):
        if not content or not content.startswith(b"\xff\xd8\xff"):
            continue
        relative = f"原作封面/{row['post_id']}.jpg"
        (output / relative).parent.mkdir(exist_ok=True)
        (output / relative).write_bytes(content)
        row["cover"] = f"https://i.ytimg.com/vi/{row['post_id']}/hqdefault.jpg"
        covers.append({"post_id": row["post_id"], "file": relative, "source": row["cover"],
                       "sha256": sha256(content).hexdigest()})
    save(output / "自动复核.json", {"comparison": pair, "covers": covers})
    last_year = min(start.year + 6, end.year - 1)
    sampled = {date(year, 7, 1) for year in (start.year, start.year + 2, start.year + 4, last_year)
               if year <= last_year}
    peak_day = date.fromisoformat(peaks[0]["published_at"][:10])
    sampled.update(peak_day - timedelta(days=days) for days in (365, 90, 30, 7)
                   if peak_day - timedelta(days=days) >= start)
    days = sorted(sampled)
    archive_results = verified_jobs(days, lambda day: archived_followers(account, day))
    probes = [probe or {"date": day.isoformat(), "status": "公开归档取数失败", "error": error}
              for day, (probe, error) in zip(days, archive_results)]
    points = {probe["point"]["date"]: probe["point"] for probe in probes if probe.get("point")}
    if points:
        save(output / CAREER_FILE, {"account_url": homepage, "observed_on": end.isoformat(),
                                    "source_url": points[min(points)]["url"],
                                    "followers": [points[key] for key in sorted(points) if date.fromisoformat(key) <= end]})
    index_complete = raw.get("capped") is False and len(posts) == channel.get("videos")
    if index_complete and (end - start).days >= 7:
        dates = Counter(date.fromisoformat(row["published_at"][:10]) for row in posts)
        annual = Counter({year: 0 for year in range(start.year, end.year + 1)})
        for day, count in dates.items():
            annual[day.year] += count
        save(output / SERIES_FILE, {"account_url": homepage, "source_url": graph_url, "source_name": "GraphStats",
                                    "counted": "YouTube 长视频", "unit": "长视频",
                                    "window": [start.isoformat(), end.isoformat()], "observed_on": end.isoformat(),
                                    "total": len(posts), "weeks": [{"week_start": day.isoformat(), "count": count}
                                               for day, count in week_counts(dates.items(), start, end).items()],
                                    "career": {"source_url": graph_url, "annual_posts": [
                                        {"year": year, "posts": count, "through": end.isoformat() if year == end.year else None}
                                        for year, count in sorted(annual.items())]}})
    about = metadata.get("description", "")
    materials = [f"- 已核采集来源｜[目标主页]({homepage}) · [GraphStats 的统计口径]({GRAPH}/about)。"]
    materials.append(f"- 已核账号资源 历程｜[目标主页]({homepage}) · [作者频道简介]({channel_page})。")
    materials.append(f"- 已核账号资源 历程｜[目标主页]({homepage}) · [GraphStats 频道作品索引]({graph_url})"
                     "（频道 ID 已核，只覆盖索引收录的长视频）。")
    if shorts["ids"]:
        materials.append(f"- 已核频道目录｜[官方 Shorts 页]({shorts['url']}){short_coverage_text(shorts)}")
    for item in values(data, "channelExternalLinkViewModel"):
        title = item.get("title", {}).get("content", "")
        display = item.get("link", {}).get("content", "")
        if not title or re.search(r"[\[\]<>\r\n]", title) or not re.fullmatch(r"[\w.-]+\.[a-z]{2,}(?:/[\w.@-]+)*/?", display):
            continue
        category = "经营" if any(word in title.casefold() for word in ("support", "patreon", "paypal", "shop")) else "其他渠道"
        materials.append(f"- 已核账号资源 {category}｜[目标主页]({homepage}) · [{title}](https://{display})（频道简介所列）。")
    materials.extend(project_sources(details, homepage, metadata.get("ownerUrls", []), account,
                                     transcript_posts=[row for row in recent_focus if not row.get("caption_source")]))
    for row in details:
        if row.get("caption_source"):
            coverage = next(item for item in original_coverage if item["url"] == row["url"])
            coverage.update(captions=True, caption_source=row["caption_source"])
            materials.append(f"- 已核原作资料｜[原作]({row['url']}) · [已核文字来源]({row['caption_source']})"
                             f"（{row['text_coverage']}）。")
    (output / "公开补证.md").write_text("\n".join(dict.fromkeys(materials)) + "\n", encoding="utf-8")
    csv_write(output / "全部已取条目.csv", posts, list(dict.fromkeys(key for row in posts for key in row)))
    save(output / "公开采集回执.json", {
        "input": intake, "homepage": homepage, "collected_at": snapshot.isoformat(),
        "coverage": f"历史索引 {len(posts)} 条同频道长视频，研究窗内 {len(scoped_posts)} 条；"
                    f"{sum(row['verified'] for row in original_coverage)} 篇原作公开简介，{len(points)} 个早期订阅归档时间点",
        "scope": "GraphStats 收录的长视频，不含 Shorts 或已删、未公开作品"
                 + (f"。官方 Shorts 页{short_coverage_text(shorts)}" if shorts["ids"] else ""),
        "window_beijing": [scope_start.isoformat(), scope_end.isoformat()], "window_complete": False,
        "catalog_window_beijing": [start.isoformat(), end.isoformat()],
        "in_window_count": len(scoped_posts),
        "index_complete": index_complete, "verified_ids": [row["post_id"] for row in posts],
        "profiles": [{"account_id": account, "url": homepage, "name": metadata.get("title") or channel["title"],
                      "followers": channel.get("subs"), "observed_on": end.isoformat(),
                      "source_url": graph_url, "bio": about[:350]}],
        "archive_probes": probes, "original_coverage": original_coverage, "shorts_shelf": shorts,
    })
