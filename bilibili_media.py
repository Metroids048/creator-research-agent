"""Read timestamped text from a public Bilibili player's captions or original audio."""

from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import urlopen


READINGS_FILE = "原片时间轴.json"


def captions(public_get, row):
    for endpoint in ("/x/player/wbi/v2", "/x/player/v2"):
        try:
            data, source = public_get(endpoint, bvid=row["bvid"], cid=row["cid"])
            for track in (data.get("subtitle") or {}).get("subtitles", []):
                value = track.get("subtitle_url") or ""
                url = "https:" + value if value.startswith("//") else value
                parsed = urlsplit(url)
                if (parsed.scheme != "https" or not (parsed.hostname or "").endswith(".hdslb.com")
                        or not str(track.get("lan", "")).startswith(("zh", "ai-zh"))):
                    continue
                with urlopen(url, timeout=10) as response:
                    raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    continue
                segments = [{"start": t["from"], "end": t["to"], "text": t["content"]}
                            for t in json.loads(raw)["body"]]
                if segments:
                    return {"kind": "B站播放器公开字幕", "source": source, "segments": segments}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def audio_track(public_get, row, destination):
    data, source = public_get("/x/player/playurl", bvid=row["bvid"], cid=row["cid"], fnval=16)
    tracks = (data.get("dash") or {}).get("audio") or []
    if not tracks:
        raise ValueError("公开播放器没有音轨")
    track = min(tracks, key=lambda item: item.get("bandwidth") or 10**9)
    urls = list(dict.fromkeys([track.get("baseUrl"), *(track.get("backupUrl") or [])]))
    urls = [u for u in urls if u and urlsplit(u).scheme == "https"
            and (urlsplit(u).hostname or "").endswith((".bilivideo.com", ".bilivideo.cn"))]
    command = ["curl", "--disable", "--noproxy", "*", "--proxy", "", "--interface", "if!en0",
               "--proto", "=https", "--silent", "--show-error", "--fail", "--globoff", "-A", "Mozilla/5.0",
               "-H", "Referer: https://www.bilibili.com/", "--connect-timeout", "7"]
    for url in urls[:4]:
        probe = subprocess.run([*command, "--max-time", "12", "--max-filesize", "2048", "--range", "0-2047",
                                "-D", "-", "-o", "/dev/null", url], capture_output=True, text=True)
        size = re.search(r"(?im)^content-range: bytes 0-2047/(\d+)\s*$", probe.stdout)
        if probe.returncode or not size or not 2048 < int(size[1]) <= 32_000_000:
            continue
        length = int(size[1])
        download = subprocess.run([*command, "--max-time", "165", "--max-filesize", str(length),
                                   "--range", f"0-{length-1}", "-o", str(destination), url], capture_output=True)
        if download.returncode or not destination.is_file() or destination.stat().st_size != length:
            raise ValueError("音轨直连下载未达到播放器确认的字节数")
        with destination.open("rb") as handle:
            if handle.read(8)[4:] != b"ftyp":
                raise ValueError("音轨内容与播放器格式不符")
        digest = sha256(destination.read_bytes()).hexdigest()
        return {"kind": "公开正片音轨转写", "source": source, "bytes": length, "sha256": digest,
                "cdn": urlsplit(url).hostname, "basis": "平台未返回公开字幕，使用原音轨本地识别；专名和数字需复听"}
    raise ValueError("公开音轨 HTTPS 直连未返回可验证的长度")


def collect_readings(public_get, details, ids, output):
    readings = {}
    with TemporaryDirectory(prefix="bili-original-") as folder:
        pending = []
        for row, _ in details:
            pid = row["bvid"]
            if pid not in ids or len(row.get("pages", [])) != 1 or not 0 < row["duration"] <= 3600:
                continue
            if reading := captions(public_get, row):
                readings[pid] = reading
                continue
            audio = Path(folder) / f"{pid}.m4a"
            if not shutil.which("uv") or sys.platform != "darwin":
                readings[pid] = {"status": "本机暂无公开字幕或可用的直连音轨转写环境"}
                continue
            try:
                reading = audio_track(public_get, row, audio)
                pending.append(audio)
                readings[pid] = reading
            except (OSError, ValueError, KeyError, TypeError) as exc:
                readings[pid] = {"status": str(exc)}
        if pending:
            try:
                worker = ["uv", "run", "--offline", "--no-project", "--with", "faster-whisper==1.2.1",
                          "--with", "ctranslate2==4.9.0", "--python", "3.10", "python", __file__]
                result = subprocess.run([*worker, *map(str, pending)], capture_output=True, text=True, timeout=600)
                for audio in pending:
                    transcript = audio.with_suffix(".json")
                    if transcript.is_file():
                        readings[audio.stem]["segments"] = json.loads(transcript.read_text())
                    else:
                        readings[audio.stem]["status"] = f"本地转写未返回（退出码 {result.returncode}）"
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                for audio in pending:
                    readings[audio.stem]["status"] = type(exc).__name__
    (output / READINGS_FILE).write_text(json.dumps(readings, ensure_ascii=False, indent=2) + "\n")
    return readings


def minute_text(segments):
    blocks = {}
    for segment in segments:
        minutes = int(segment["start"]) // 60
        blocks.setdefault(minutes, []).append(segment["text"].strip())
    return "\n".join(f"{minute:02d}:00 起 {' '.join(lines)}" for minute, lines in blocks.items())


if __name__ == "__main__":
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    engine = BatchedInferencePipeline(WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=8,
                                                  local_files_only=True))
    for argument in sys.argv[1:]:
        audio = Path(argument)
        segments, _ = engine.transcribe(str(audio), language="zh", beam_size=1, batch_size=8,
                                        vad_parameters={"min_silence_duration_ms": 500})
        rows = [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
                for s in segments if s.text.strip() and s.avg_logprob >= -1.1]
        audio.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False))
