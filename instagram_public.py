"""Read Instagram's guest profile, exact media pages and visible comments."""

import asyncio
from datetime import datetime, timedelta
import re
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from bilibili_browser import chromium_launch_options
from bilibili_public import BEIJING, csv_write


BASE = "https://www.instagram.com"
MEDIA_PATH = re.compile(r"/(?:(?P<owner>[A-Za-z0-9_.]+)/)?(?P<kind>p|reel)/(?P<key>[A-Za-z0-9_-]+)/?")
PROFILE_ID = re.compile(r"[0-9]+")
EXACT_NUMBER = re.compile(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+")
PUBLIC_DETAILS = re.compile(
    r'(?P<likes>[\d,.KMB]+) likes?, (?P<comments>[\d,.KMB]+) comments? - '
    r'(?P<owner>[A-Za-z0-9_.]+) on (?P<day>[A-Za-z]+ \d{1,2}, \d{4}):\s*"(?P<caption>.*?)"\.?\s*$',
    re.IGNORECASE | re.DOTALL,
)


def media_links(links, handle):
    found = {}
    for link in links:
        url = urlsplit(link)
        path = MEDIA_PATH.fullmatch(url.path)
        if url.scheme == "https" and url.hostname in {"www.instagram.com", "instagram.com"} and path:
            owner, kind, key = path.groups()
            if owner and owner.casefold() != handle:
                continue
            found.setdefault(key, (kind, f"{BASE}/{url.path.strip('/')}/"))
    return found


def known_date(value, observed):
    if not value:
        return None
    try:
        added = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return added.isoformat() if added.tzinfo and added <= observed else None


def public_details(data, handle, key, observed):
    canonical = media_links([data.get("canonical") or ""], handle).get(key)
    description = PUBLIC_DETAILS.fullmatch(data.get("description") or "")
    if canonical is None or description is None or description["owner"].casefold() != handle:
        return {}
    try:
        day = datetime.strptime(description["day"], "%B %d, %Y").date()
    except ValueError:
        return {}
    published = known_date(data.get("time"), observed)
    if published and published[:10] != day.isoformat():
        published = None
    counts = {key: int(description[key].replace(",", "")) if EXACT_NUMBER.fullmatch(description[key]) else None
              for key in ("likes", "comments")}

    caption = description["caption"]
    return {"verified_author": True, "title": " ".join(caption.split())[:110], "description": caption,
            "published_at": published, "display_date": day.isoformat(), **counts}


def public_comments(rows, key):
    comments = {}
    pattern = re.compile(rf"/(?:(?:[A-Za-z0-9_.]+/)?(?:p|reel)/{re.escape(key)}/)?c/([0-9]+)/?")
    for row in rows:
        link = urlsplit(row["href"])
        match = pattern.fullmatch(link.path)
        body = (row.get("text") or "").strip()
        if link.scheme == "https" and link.netloc in {"www.instagram.com", "instagram.com"} and match and body:
            comments.setdefault(match[1], {"comment_id": match[1], "text": body, "published_at": row.get("time"),
                                          "comment_url": f"{BASE}{link.path}"})
    return list(comments.values())


async def read_guest(homepage, handle, receipt, requested_work=None):
    from playwright.async_api import Error, async_playwright

    async with async_playwright() as runner:
        browser = await runner.chromium.launch(headless=True, **chromium_launch_options())
        try:
            context = await browser.new_context(locale="en-US")
            page = await context.new_page()
            navigation = receipt["profile_navigation"] = []
            requested = media_links([requested_work], handle) if requested_work else {}

            def record_navigation(response):
                if response.request.resource_type == "document" and response.frame == page.main_frame:
                    location = urlsplit(response.url)
                    navigation.append({"host": location.hostname, "path": location.path, "http_status": response.status})

            page.on("response", record_navigation)
            try:
                response = await page.goto(homepage, wait_until="domcontentloaded", timeout=20000)
                final = urlsplit(page.url)
                receipt["profile_page"] = {"requested": homepage, "response": final.path,
                                           "http_status": response.status if response else None}
                if (response is None or response.status != 200 or final.hostname not in {"www.instagram.com", "instagram.com"}
                        or final.path.rstrip("/").casefold() != "/" + handle):
                    raise ValueError("游客主页未返回目标账号。")
                await page.locator("main a[href*='/p/'], main a[href*='/reel/']").first.wait_for(timeout=6000)
                profile = await page.evaluate("""() => {
                    const meta = key => document.querySelector('meta[property="' + key + '"]')?.content;
                    return {title: meta('og:title'), description: meta('og:description'),
                            deepLink: meta('al:ios:url') || meta('al:android:url'),
                            links: [...document.querySelectorAll("main a[href]")].map(a => a.href)};
                }""")
                if not re.search(r"\(@" + re.escape(handle) + r"\)", profile.get("title") or "", re.IGNORECASE):
                    raise ValueError("游客主页框架未确认目标公开署名。")
                links = media_links(profile.pop("links"), handle)
                receipt["visible_shelf"] = {"source": homepage, "verified_links": [url for _, url in links.values()],
                                            "pagination": "只核游客首屏，未闭合"}
            except (Error, ValueError) as exc:
                if not requested:
                    raise
                receipt["profile_stop"] = str(exc).splitlines()[0][:180]
                profile, links = {}, {}
            finally:
                await page.close()
            account = parse_qs(urlsplit(profile.get("deepLink") or "").query).get("id", [None])[0]
            # Guest pages may omit a numeric ID. Use a namespaced, validated canonical handle in that case.
            profile["id"] = account if account and PROFILE_ID.fullmatch(account) else f"instagram:{handle}"
            detail_links = {**requested, **{key: work for key, work in links.items() if key not in requested}}
            slots = asyncio.Semaphore(4)

            async def detail(key, url):
                async with slots:
                    leaf = await context.new_page()
                    attempt = {"url": url}
                    try:
                        response = await leaf.goto(url, wait_until="domcontentloaded", timeout=14000)
                        final = urlsplit(leaf.url)
                        tag = MEDIA_PATH.fullmatch(final.path)
                        attempt.update(http_status=response.status if response else None, final_path=final.path)
                        if (response is None or response.status != 200
                                or final.hostname not in {"www.instagram.com", "instagram.com"}
                                or not tag or tag["key"] != key
                                or (tag["owner"] and tag["owner"].casefold() != handle)):
                            return attempt
                        data = await leaf.evaluate("""() => {
                           const meta = key => document.querySelector('meta[property="' + key + '"]')?.content;
                           return {canonical: meta('og:url'), description: meta('og:description'),
                                   time: document.querySelector('main time[datetime], article time[datetime]')?.dateTime};
                        }""")
                        attempt.update(public_details(data, handle, key, datetime.now(BEIJING)))
                        if attempt.get("verified_author"):
                            rows = await leaf.evaluate("""() => [...document.querySelectorAll('a[href*="/c/"]')].map(link => {
                                const time = link.querySelector('time')?.dateTime;
                                let node = link.parentElement;
                                for (let depth=0; node && depth<8; depth++, node=node.parentElement) {
                                    if (node.querySelectorAll('a[href*="/c/"]').length !== 1) break;
                                    const bodies = [...node.querySelectorAll('span[dir="auto"],div[dir="auto"]')]
                                        .filter(el => !el.closest('a,button') && !el.querySelector('[dir="auto"],a,button')
                                                      && el.getClientRects().length && el.textContent.trim());
                                    if (bodies.length === 1) return {href:link.href,time,text:bodies[0].textContent.trim()};
                                }
                                return {href:link.href,time};
                            })""")
                            attempt["comment_links_visible"] = len(rows)
                            attempt["comment_samples"] = public_comments(rows, key)
                    except Error as exc:
                        attempt["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:140]}"
                    finally:
                        await leaf.close()
                    return attempt

            works = await asyncio.gather(*(detail(key, url) for key, (_, url) in list(detail_links.items())[:12]))
            receipt["detail_requests"] = works
            verified_urls = {work["url"] for work in works if work.get("verified_author")}
            verified_requested = {key: value for key, value in requested.items() if value[1] in verified_urls}
            if not links and not verified_requested and "profile_stop" in receipt:
                raise ValueError("游客主页未返回目标账号，指定原作也未核到相同作者。")
            return profile, {**{key: work for key, work in links.items() if key not in requested}, **verified_requested}
        finally:
            await browser.close()


def collect(intake, output):
    from creator_workflow import save

    homepage = intake["account_url"]
    handle = urlsplit(homepage).path.strip("/").split("/")[0].casefold()
    clean_homepage = f"{BASE}/{handle}/"
    observed = datetime.now(BEIJING)
    local_tz = intake.get("requested_timezone") or "Asia/Shanghai"
    local = ZoneInfo(local_tz)
    today = observed.astimezone(local).date()
    window = intake.get("requested_window") or [(today - timedelta(days=29)).isoformat(), today.isoformat()]
    receipt = {"input": intake, "homepage": homepage, "collected_at": observed.isoformat(),
               "window_beijing": window if local_tz == "Asia/Shanghai" else None, "window_complete": False,
               "upstream": "https://github.com/microsoft/playwright",
               "historical_reference": "https://github.com/instaloader/instaloader"}
    output.mkdir(parents=True, exist_ok=True)
    receipt_path = output / "公开采集回执.json"
    try:
        from playwright.async_api import Error
    except ImportError as exc:
        receipt["stop"] = "Instagram 游客采集需要项目的 Playwright 和 Chromium。"
        save(receipt_path, receipt)
        raise ValueError(receipt["stop"]) from exc
    try:
        profile, links = asyncio.run(read_guest(clean_homepage, handle, receipt, intake.get("requested_work")))
    except (Error, OSError, ValueError) as exc:
        receipt["stop"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:180]}"
        save(receipt_path, receipt)
        raise ValueError(receipt["stop"]) from exc
    details = {row["url"]: row for row in receipt["detail_requests"] if row.get("verified_author")}
    rows = [{"platform": "Instagram", "account_id": profile["id"], "post_id": key, "url": url,
             "type": "reel" if kind == "reel" else "post", "title": details.get(url, {}).get("title") or f"原作 {key}",
             "description": details.get(url, {}).get("description") or "",
             "published_at": details.get(url, {}).get("published_at"),
             "likes": details.get(url, {}).get("likes"), "comments": details.get(url, {}).get("comments"),
             "collected_at": observed.isoformat(), "source_url": url if url in details else clean_homepage}
            for key, (kind, url) in links.items()]
    samples = []
    for row in rows:
        detail = details.get(row["url"], {})
        public = detail.pop("comment_samples", [])
        if detail:
            detail["comment_sample_count"] = len(public)
        samples.extend({"platform": "Instagram", "account_id": profile["id"], "post_id": row["post_id"],
                        "post_url": row["url"], "sample_method": "Instagram 游客原作页可见评论", **sample}
                       for sample in public)
    dates = [datetime.fromisoformat(row["published_at"]).astimezone(local).date().isoformat()
             for row in rows if row["published_at"]]
    inside = sum(window[0] <= day <= window[1] for day in dates)
    original_only = "profile_stop" in receipt
    origin = "指定原作" if original_only else "游客主页首屏及指定原作"
    profile_source = rows[0]["url"] if original_only else clean_homepage
    receipt.update(profiles=[{"account_id": profile["id"], "url": homepage,
                             "name": (profile.get("title") or handle).split(" (@", 1)[0], "source_url": profile_source,
                             "observed_on": observed.date().isoformat()}], verified_ids=list(links),
                   in_window_count=inside, requested_local_window=window,
                   comment_requests=[{"url": row["url"], "visible_links": row["comment_links_visible"],
                                      "usable": row.get("comment_sample_count", 0), "has_more": None}
                                     for row in details.values() if "comment_links_visible" in row],
                   comment_sample_count=len(samples),
                   coverage=f"{origin}可核作品链接 {len(rows)} 条，独立作品页核实作者 {len(details)} 条，"
                            f"已核日期 {len(dates)} 条，其中 {inside} 条落在研究窗口内。可定位评论 {len(samples)} 条。",
                   scope=f"Instagram {origin}。未知日期不进窗，目录与评论分页均未闭合，未验证原片播放。")
    save(receipt_path, receipt)
    if not rows:
        raise ValueError("目标 Instagram 游客主页没有可核作品链接。")
    csv_write(output / "全部已取条目.csv", rows)
    if samples:
        csv_write(output / "评论样本.csv", samples)
