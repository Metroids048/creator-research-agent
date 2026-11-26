"""Run the active case report and deliver HTML plus Word in OpenAgent."""

import argparse
import fcntl
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys
from hashlib import sha256
from time import monotonic, sleep
from urllib.request import urlopen

from preview import ARTIFACTS, EXPORTED_REPORT, HEALTH, OUTPUTS, PORT, REPORT, ROUTE, delivery_artifacts, webui


ROOT = Path(__file__).resolve().parents[1]


def healthy():
    try:
        with urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=0.5) as response:
            return response.read(len(HEALTH) + 1) == HEALTH
    except OSError:
        return False


def start_preview(python):
    if healthy():
        return True
    subprocess.Popen([python, str(ROOT / "openagent/preview.py"), str(OUTPUTS)], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    until = monotonic() + 4
    while monotonic() < until:
        if healthy():
            return True
        sleep(0.2)
    return False


def save_state(path, result):
    pending = path.with_suffix(".tmp")
    payload = json.dumps(result, ensure_ascii=False)
    pending.write_text(payload, encoding="utf-8")
    pending.replace(path)
    return payload


def finish(directory, result, exit_code=0):
    payload = save_state(directory / "运行状态.json", result)
    print(payload, flush=True)
    return exit_code


def ready_webui(result):
    page = webui(result["job"])
    block = json.dumps(page, ensure_ascii=False)
    return {**result, "webui": page, "webui_reply": f"```oasn-webui\n{block}\n```"}


def delivery_status(directory, receipt):
    result = {**receipt, "status": "preview_unavailable", "delivery_verified": True,
              "native_delivery": "unverified",
              "markdown": receipt.get("markdown", str(directory / REPORT)),
              "html": str(directory / ARTIFACTS["report.html"][0]),
              "word": str(directory / ARTIFACTS["report.docx"][0]),
              "workspace_folder": str(directory)}
    if healthy():
        return ready_webui({**result, "status": "ready", "preview_scope": "sandbox_listener"})
    return result


def show_status(directory):
    if not directory.is_dir():
        print(json.dumps({"status": "unknown_job", "job": directory.name}))
        return 1
    delivery = directory / "交付回执.json"
    if delivery.is_file():
        try:
            receipt, _ = delivery_artifacts(directory)
        except (OSError, ValueError, KeyError, TypeError):
            print(json.dumps({"status": "delivery_mismatch", "job": directory.name}))
            return 1
        print(json.dumps(delivery_status(directory, receipt), ensure_ascii=False))
        return 0
    terminal = directory / "运行状态.json"
    if terminal.is_file():
        result = json.loads(terminal.read_text(encoding="utf-8"))
        if result["status"] in {"ready", "preview_unavailable"}:
            result = {"status": "delivery_mismatch", "job": directory.name}
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] == "delivery_mismatch")
    report = directory / "报告"
    collected = report / "采集"
    milestones = [label for filename, label in (
        ("公开采集回执.json", "已有公开采集回执"),
        ("评论样本.csv", "已有评论样本文件"),
        ("原片时间轴.json", "已有原片时间轴文件"),
    ) if (collected / filename).is_file()]
    if (report / "报告.md").is_file():
        phase = "export"
    elif (report / "依据/实际发送.md").is_file():
        phase = "writing"
    elif (report / "取数回执.json").is_file() or milestones:
        phase = "evidence_preparation"
    else:
        phase = "collection"
    print(json.dumps({"status": "awaiting_terminal_receipt", "phase": phase, "job": directory.name,
                      "milestones": milestones}, ensure_ascii=False))
    return 0


def deliver(report, directory, python, env):
    html, word = (directory / ARTIFACTS[key][0] for key in ("report.html", "report.docx"))
    failure = {"status": "export_failed", "phase": "export", "job": directory.name, "markdown": str(report)}
    try:
        source = report.read_bytes()
    except OSError:
        return finish(directory, {**failure, "reason": "report_unavailable"}, 1)
    digest = sha256(source).hexdigest()
    export = [python, str(ROOT / "agent.py"), "export", str(report), "--output", str(html),
              "--word-output", str(word)]
    if subprocess.run(export, cwd=ROOT, env=env).returncode:
        return finish(directory, failure, 1)
    try:
        current_digest = sha256(report.read_bytes()).hexdigest()
    except OSError:
        return finish(directory, {**failure, "reason": "report_unavailable"}, 1)
    if current_digest != digest:
        return finish(directory, {**failure, "reason": "report_changed_during_export"}, 1)
    if report != directory / REPORT:
        (directory / EXPORTED_REPORT).write_bytes(source)
    receipt = {"status": "ready", "job": directory.name, "report_sha256": digest,
               "markdown": str(report),
               "artifacts": {dest: sha256((directory / file[0]).read_bytes()).hexdigest()
                             for dest, file in ARTIFACTS.items()}}
    save_state(directory / "交付回执.json", receipt)
    start_preview(python)
    result = delivery_status(directory, receipt)
    return finish(directory, result, int(result["status"] != "ready"))


def retry_delivery(directory, python, env):
    if not directory.is_dir() or directory.is_symlink():
        return show_status(directory)
    with (directory / "导出.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (directory / "交付回执.json").is_file():
            try:
                delivery_artifacts(directory)
            except (OSError, ValueError, KeyError, TypeError):
                return show_status(directory)
            start_preview(python)
            return show_status(directory)
        terminal = directory / "运行状态.json"
        if terminal.is_file():
            result = json.loads(terminal.read_text(encoding="utf-8"))
            if result["status"] == "export_failed":
                report = Path(result.get("markdown") or directory / "报告/报告.md")
                if report.is_file():
                    return deliver(report, directory, python, env)
        return show_status(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    entry = parser.add_mutually_exclusive_group(required=True)
    entry.add_argument("--account")
    entry.add_argument("--export-report", type=Path)
    entry.add_argument("--status", metavar="JOB")
    entry.add_argument("--retry-delivery", metavar="JOB")
    entry.add_argument("--revise", metavar="JOB")
    parser.add_argument("--revision", help="针对原报告正文的修改要求。")
    parser.add_argument("--niche")
    parser.add_argument("--platform")
    parser.add_argument("--question")
    parser.add_argument("--user-message")
    parser.add_argument("--work-url")
    parser.add_argument("--window-start")
    parser.add_argument("--window-end")
    parser.add_argument("--timezone")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--material", type=Path, action="append", default=[])
    parser.add_argument("--review", type=Path)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--live", action="store_true")
    sources.add_argument("--steve-snapshot", action="store_true")
    sources.add_argument("--resume-collection", type=Path)
    sources.add_argument("--discovery", type=Path)
    sources.add_argument("--resume-draft", type=Path)
    parser.add_argument("--dtk-page", type=Path, action="append", default=[])
    parser.add_argument("--douyin-index", type=Path)
    parser.add_argument("--collect-only", action="store_true")
    args = parser.parse_args()
    project_python = ROOT / ".venv/bin/python"
    python = str(project_python) if project_python.is_file() and os.access(project_python, os.X_OK) else sys.executable
    env = {**os.environ, "CREATOR_OPENAGENT": "1"}
    env.setdefault("CREATOR_CHROMIUM", "/usr/bin/chromium")
    job = args.status if args.status is not None else args.retry_delivery
    if job is not None:
        if not ROUTE.fullmatch(f"/results/{job}/"):
            parser.error("查询和恢复取件需要原次任务号。")
        directory = OUTPUTS / job
        return show_status(directory) if args.status is not None else retry_delivery(directory, python, env)
    parent_report = None
    if bool(args.revise) != bool((args.revision or "").strip()):
        parser.error("改稿需要 --revise 原任务号及 --revision 修改要求。")
    request_fields = ("account", "platform", "niche", "question", "user_message", "work_url",
                      "timezone", "window_start", "window_end")
    if args.revise:
        if (not ROUTE.fullmatch(f"/results/{args.revise}/") or any(getattr(args, key) for key in request_fields)
                or any((args.folder, args.review, args.material, args.live, args.steve_snapshot,
                        args.resume_collection, args.discovery,
                        args.dtk_page, args.douyin_index, args.collect_only))):
            parser.error("改稿只接受已完成的原任务号与修订要求。")
        parent = OUTPUTS / args.revise
        try:
            if parent.is_symlink():
                raise ValueError
            delivery_artifacts(parent)
            previous = json.loads((parent / "请求.json").read_text(encoding="utf-8"))
            if previous.get("job") != args.revise or not previous.get("account"):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            parser.error("原任务缺少可核对的交付物与研究请求。")
        for key in request_fields:
            setattr(args, key, previous.get(key))
        parent_report = parent / "报告"
    if args.collect_only and (args.resume_draft or args.export_report):
        parser.error("--collect-only 不处理草稿")

    if args.steve_snapshot:
        if not args.account or args.account.rstrip("/") not in {"https://www.youtube.com/@stevemould", "https://www.youtube.com/@stevemould/videos"}:
            parser.error("--steve-snapshot 仅适用于 Steve Mould 的 YouTube 主页")
        if args.folder or args.review or args.material:
            parser.error("--steve-snapshot 已指向本项目原冻结目录、核读材料及复核文件")
        snapshot = ROOT / ".运行/2026-11-22-增长与完整案例/输入/steve"
        args.folder = snapshot
        review = ROOT / ".运行/2026-11-22-同赛道对标/补证/steve"
        args.review = review / "复核.json"
        args.material = [
            snapshot / "正式核读.md",
            review / "核读增补.md",
            review / "写稿复核.md",
            review / "来源位置.md",
            ROOT / ".运行/2026-11-22-增长与完整案例/补证/steve.md",
        ]

    OUTPUTS.mkdir(parents=True, exist_ok=True)
    directory = OUTPUTS / f"report-{token_urlsafe(24)}"
    directory.mkdir(mode=0o700)
    request = {"job": directory.name, **{key: getattr(args, key) for key in request_fields},
               "mode": "revision" if parent_report else "live" if args.live else "default"}
    if parent_report:
        request.update(parent_job=args.revise, revision=args.revision)
    save_state(directory / "请求.json", request)
    print(f"任务 {directory.name} 已接收。", flush=True)
    report = directory / "报告"
    if args.export_report:
        return deliver(args.export_report.resolve(), directory, python, env)
    command = [python, str(ROOT / "agent.py"), "report", "--writer", "openclaw",
               "--account", args.account, "--output", str(report)]
    if args.folder:
        command.append(str(args.folder.resolve()))
    for key in ("niche", "platform", "question", "review", "work_url", "window_start", "window_end", "timezone"):
        value = getattr(args, key)
        if value:
            command.extend((f"--{key.replace('_', '-')}", str(value)))
    for path in args.material:
        command.extend(("--material", str(path.resolve())))
    for path in args.dtk_page:
        command.extend(("--dtk-page", str(path.resolve())))
    if args.live:
        command.append("--live")
    if args.collect_only:
        command.append("--collect-only")
    if parent_report:
        command.extend(("--revise-report", str(parent_report), f"--revision={args.revision}"))
    for key in ("resume_collection", "discovery", "resume_draft", "douyin_index"):
        if path := getattr(args, key):
            command.extend((f"--{key.replace('_', '-')}", str(path.resolve())))
    if subprocess.run(command, cwd=ROOT, env=env).returncode:
        gap = report / "数据缺口.md"
        evidence = report / "取数回执.json"
        receipt = report / "依据/回执.json"
        collection = json.loads(evidence.read_text(encoding="utf-8")) if evidence.is_file() else {}
        phase = "collection" if gap.is_file() else "writing" if receipt.is_file() else "report"
        validation = {}
        if phase == "writing":
            writer = json.loads(receipt.read_text(encoding="utf-8"))
            validation = {"template_issues": writer.get("template_issues", [])[:8],
                          "template_diagnostics": writer.get("template_diagnostics", [])[:8]}
        return finish(directory, {"status": "failed", "phase": phase, "job": directory.name,
                                  "run_receipt": str(receipt) if receipt.is_file() else None,
                                  "gap": str(gap) if gap.is_file() else None,
                                  "next_collection": collection.get("next_collection"),
                                  "collection_receipt": str(evidence) if evidence.is_file() else None,
                                  **validation}, 1)
    if args.collect_only:
        receipt = report / "取数回执.json"
        collection = json.loads(receipt.read_text(encoding="utf-8"))
        return finish(directory, {"status": "collected", "job": directory.name,
                                  "collection_receipt": str(receipt), "runtime_python": python,
                                  "route": collection["route"], "window_complete": collection["window_complete"],
                                  "next_collection": collection.get("next_collection")})
    return deliver(report / "报告.md", directory, python, env)


if __name__ == "__main__":
    sys.exit(main())
