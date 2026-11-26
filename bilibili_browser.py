"""Read verified public Bilibili watch pages and sample their visible player."""

import asyncio
from hashlib import sha256
from math import isfinite
from os import environ
import re
from urllib.parse import parse_qs, urlsplit


def chromium_launch_options():
    executable = environ.get("CREATOR_CHROMIUM")
    return {"executable_path": executable} if executable else {"channel": "chrome"}


def media_matches_work(actual_duration, work_duration, *, allow_preview=False):
    if not isinstance(actual_duration, (int, float)) or not isfinite(actual_duration) or actual_duration <= 0:
        return False
    if abs(actual_duration - work_duration) <= 2:
        return True
    return allow_preview and work_duration > 32 and 29 <= actual_duration <= 31


async def read_video_pages(ids, mid, observations, *, output, frame_ids):
    from playwright.async_api import Error, async_playwright

    slots = asyncio.Semaphore(3)
    async with async_playwright() as runner:
        try:
            browser = await runner.chromium.launch(headless=True, **chromium_launch_options())
        except Error as exc:
            observations.update({pid: {"error": f"浏览器启动失败（{type(exc).__name__}）"} for pid in ids})
            return {}

        async def read(pid):
            if not re.fullmatch(r"BV[0-9A-Za-z]{10}", pid):
                return None
            url = f"https://www.bilibili.com/video/{pid}/"
            log = observations[pid] = {"url": url}
            async with slots:
                page = await browser.new_page()
                try:
                    response = await page.goto(url, wait_until="commit", timeout=18000)
                    log["http"] = response.status if response else None
                    read_data = "pid => { const row = window.__INITIAL_STATE__?.videoData; return row?.bvid === pid && row; }"
                    visible_data = await page.wait_for_function(read_data, arg=pid, timeout=10500)
                    row = await visible_data.json_value()
                    location = urlsplit(page.url)
                    if (location.hostname != "www.bilibili.com" or location.path.rstrip("/") != f"/video/{pid}"
                            or row.get("bvid") != pid or str(row["owner"]["mid"]) != mid
                            or not row["owner"]["name"] or not row["title"]
                            or any(type(row[key]) is not int or row[key] <= 0 for key in ("pubdate", "aid", "duration"))
                            or not isinstance(row["desc"], str) or not isinstance(row["stat"], dict)):
                        raise ValueError("播放页作者、稿件或指标未核实")
                    log["verified"] = True
                    if pid in frame_ids:
                        log["frames"] = []
                        try:
                            await read_player(page, pid, row["duration"], output, log["frames"], allow_preview=True)
                        except (Error, OSError, ValueError) as exc:
                            log["playback_error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
                    return row, url
                except (Error, KeyError, TypeError, ValueError, OSError) as exc:
                    log["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:220]}"
                    return None
                finally:
                    await page.close()

        try:
            return {pid: result for pid, result in zip(ids, await asyncio.gather(*(read(pid) for pid in ids)))
                    if result is not None}
        finally:
            await browser.close()


async def read_embedded_players(posts, output, observations):
    """Open the official embeddable player for previously verified posts."""
    from playwright.async_api import Error, async_playwright

    async with async_playwright() as runner:
        try:
            browser = await runner.chromium.launch(headless=True, **chromium_launch_options())
        except Error as exc:
            raise OSError("站外播放器浏览器启动失败") from exc
        try:
            for post in posts:
                pid = post["post_id"]
                if not re.fullmatch(r"BV[0-9A-Za-z]{10}", pid):
                    continue
                cid = post["cid"]
                url = f"https://player.bilibili.com/player.html?bvid={pid}&cid={cid}&muted=1"
                log = {"url": url, "frames": []}
                observations.setdefault(pid, {"url": post["url"], "frames": []})["official_embed"] = log
                page = await browser.new_page()
                try:
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=18000)
                    log["http"] = response.status if response else None
                    location = urlsplit(page.url)
                    query = parse_qs(location.query)
                    if (log["http"] == 200 and location.hostname == "player.bilibili.com"
                            and location.path == "/player.html" and query.get("bvid") == [pid]
                            and query.get("cid") == [str(cid)]):
                        await read_player(page, pid, post["duration_seconds"], output, log["frames"])
                except (Error, OSError, ValueError) as exc:
                    log["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
                finally:
                    await page.close()
        finally:
            await browser.close()


async def read_player(page, pid, duration, output, frames, *, allow_preview=False):
    """Sample the opening within the guest preview shown by the public player."""
    await page.wait_for_function("() => [...document.querySelectorAll('video')].some(v => v.videoWidth && v.readyState >= 2)",
                                 timeout=10000)
    video = page.locator("video").filter(visible=True).first
    media_duration = await video.evaluate("v => Number.isFinite(v.duration) ? v.duration : null", timeout=3500)
    if not media_matches_work(media_duration, duration, allow_preview=allow_preview):
        raise ValueError(f"播放器媒体时长 {media_duration} 秒与已核作品 {duration} 秒不符")
    await video.evaluate("v => { v.muted = true; return v.play(); }", timeout=3500)
    for second in (4, 12, 24):
        if second >= duration:
            break
        await page.wait_for_function('''second => [...document.querySelectorAll('video')].some(v =>
            v.currentTime >= second && v.currentTime < second + 1 && v.videoWidth && v.readyState >= 2 &&
            v.getVideoPlaybackQuality().totalVideoFrames > 1)''', arg=second, timeout=16000)
        observation = await video.evaluate('''v => {
            v.pause();
            return {actual_seconds: v.currentTime, media_duration: v.duration,
                    decoded_frames: v.getVideoPlaybackQuality().totalVideoFrames};
        }''', timeout=3500)
        if not second <= observation["actual_seconds"] < second + 1 or observation["decoded_frames"] < 2:
            break
        if not media_matches_work(observation["media_duration"], duration, allow_preview=allow_preview):
            raise ValueError("播放期间切换到了与已核作品时长不符的媒体")
        relative_path = f"原片画格/{pid}-{second}s.jpg"
        asset = output / relative_path
        asset.parent.mkdir(parents=True, exist_ok=True)
        data = await video.screenshot(path=asset, type="jpeg", timeout=3500)
        frames.append({"post_id": pid, "seconds": second, "frame": relative_path,
                       "sha256": sha256(data).hexdigest(), **observation})
        if second < 24:
            await video.evaluate("v => v.play()", timeout=3500)
