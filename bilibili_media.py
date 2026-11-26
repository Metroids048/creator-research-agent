"""Read timestamped text from a public Bilibili player's captions or original audio."""

from hashlib import sha256
from importlib.util import find_spec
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
    command = ["curl", "--disable", "--noproxy", "*", "--proxy", "",
               "--proto", "=https", "--silent", "--show-error", "--fail", "--globoff", "-A", "Mozilla/5.0",
               "-H", "Referer: https://www.bilibili.com/", "--connect-timeout", "7"]
    if sys.platform == "darwin":
        command.extend(("--interface", "if!en0"))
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
            destination.unlink(missing_ok=True)
            continue
        with destination.open("rb") as handle:
            valid_audio = handle.read(8)[4:] == b"ftyp"
        if not valid_audio:
            destination.unlink()
            continue
        digest = sha256(destination.read_bytes()).hexdigest()
        return {"kind": "公开正片音轨转写", "source": source, "bytes": length, "sha256": digest,
                "cdn": urlsplit(url).hostname, "basis": "平台未返回公开字幕，使用原音轨本地识别；专名和数字需复听"}
    raise ValueError("公开音轨 HTTPS 直连未返回可验证的长度")


def transcription_command():
    if find_spec("faster_whisper"):
        return [sys.executable, __file__]
    if sys.platform == "darwin" and shutil.which("uv"):
        return ["uv", "run", "--offline", "--no-project", "--with", "faster-whisper==1.2.1",
                "--with", "ctranslate2==4.9.0", "--python", "3.10", "python", __file__]
    return []


def transcribe_audio(engine, audio):
    options = {"language": "zh", "beam_size": 1, "batch_size": 8,
               "vad_parameters": {"min_silence_duration_ms": 500}}
    try:
        segments, _ = engine.transcribe(str(audio), **options)
    except TypeError as exc:
        if "unexpected keyword argument 'metadata_errors'" not in str(exc) or not shutil.which("ffmpeg"):
            raise
        import numpy as np

        rate = engine.model.feature_extractor.sampling_rate
        # Keep memory bounded when decoding long originals on the sandbox.
        rows = []
        offset = 0
        with subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(audio), "-map", "0:a:0",
             "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"],
            stdout=subprocess.PIPE,
        ) as decoder:
            try:
                while block := decoder.stdout.read(rate * 2 * 240):
                    samples = np.frombuffer(block, dtype="<i2").astype(np.float32) / 32768
                    segments, _ = engine.transcribe(samples, **{**options, "batch_size": 4})
                    rows.extend(transcript_rows(segments, offset / rate))
                    offset += len(samples)
                if decoder.wait():
                    raise subprocess.CalledProcessError(decoder.returncode, "ffmpeg")
            finally:
                if decoder.poll() is None:
                    decoder.kill()
        return rows
    return transcript_rows(segments)


def transcript_rows(segments, offset=0):
    return [{"start": round(offset + s.start, 2), "end": round(offset + s.end, 2), "text": s.text.strip()}
            for s in segments if s.text.strip() and s.avg_logprob >= -1.1]


def collect_readings(public_get, details, ids, output, *, verified_parts=None):
    readings = {pid: {"status": "未取得可绑定的原作详情"} for pid in ids}
    verified_parts = verified_parts or {}
    worker = transcription_command()
    with TemporaryDirectory(prefix="bili-original-") as folder:
        pending = []
        for row, _ in details:
            pid = row["bvid"]
            if pid not in readings:
                continue
            pages = row.get("pages") or []
            part = verified_parts.get(pid, {})
            duration = row.get("duration")
            cid = (pages[0].get("cid") if len(pages) == 1 else
                   part.get("cid") if not pages and part.get("page") == 1 and part.get("duration") == duration
                   else None)
            if type(cid) is not int or cid <= 0 or (row.get("cid") and row["cid"] != cid):
                readings[pid] = {"status": "缺少与原作一致的单分 P 稿件"}
                continue
            if type(duration) is not int or not 0 < duration <= 3600:
                readings[pid] = {"status": "原作时长超出本次自动核读范围", "cid": cid}
                continue
            row = {**row, "cid": cid}
            identity = {"cid": cid, "duration_seconds": duration}
            if reading := captions(public_get, row):
                readings[pid] = {**identity, **reading}
                continue
            audio = Path(folder) / f"{pid}.m4a"
            if not worker or not shutil.which("curl"):
                readings[pid] = {**identity, "status": "没有可用公开字幕或本地转写依赖"}
                continue
            try:
                reading = audio_track(public_get, row, audio)
                pending.append(audio)
                readings[pid] = {**identity, **reading}
            except (OSError, ValueError, KeyError, TypeError) as exc:
                readings[pid] = {**identity, "status": str(exc)}
        if pending:
            try:
                audio_seconds = sum(readings[audio.stem]["duration_seconds"] for audio in pending)
                # Decode audio sequentially in one worker, including multiple long originals.
                result = subprocess.run([*worker, *map(str, pending)], capture_output=True, text=True,
                                        timeout=max(600, 120 + audio_seconds // 2))
                status = f"本地转写未返回（退出码 {result.returncode}）"
                errors = dict(re.findall(r"(?m)^(BV[\w]+) ([A-Za-z]+(?:Error|Expired))$", result.stderr))
            except (OSError, subprocess.TimeoutExpired) as exc:
                status = f"本地转写未完成（{type(exc).__name__}）"
                errors = {}
            for audio in pending:
                transcript = audio.with_suffix(".json")
                try:
                    segments = json.loads(transcript.read_text(encoding="utf-8")) if transcript.is_file() else []
                except (OSError, ValueError):
                    segments = []
                if segments:
                    readings[audio.stem]["segments"] = segments
                else:
                    readings[audio.stem]["status"] = f"{status} · {errors[audio.stem]}" if audio.stem in errors else status
    (output / READINGS_FILE).write_text(json.dumps(readings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
    failed = False
    for argument in sys.argv[1:]:
        audio = Path(argument)
        try:
            rows = transcribe_audio(engine, audio)
        except (TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(audio.stem, type(exc).__name__, file=sys.stderr)
            failed = True
            continue
        temporary = audio.with_suffix(".json.part")
        temporary.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        temporary.replace(audio.with_suffix(".json"))
    sys.exit(int(failed))
