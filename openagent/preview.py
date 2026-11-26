"""Serve only completed report pairs on OpenAgent's declared WebUI port."""

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote, unquote, urlsplit


PORT = 8091
HEALTH = b"creator-report-webui\n"
LANDING = (
    '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    '<title>博主分析报告</title><main><h1>博主分析报告</h1>'
    '<p>请从 WebChat 的原任务消息打开网页预览或下载 Word。</p></main></html>'
).encode("utf-8")
OUTPUTS = Path("/oasn/out/creator-research")
REPORT = Path("报告/报告.md")
EXPORTED_REPORT = Path("报告版本.md")
ARTIFACTS = {
    "report.html": ("博主分析报告.html", "text/html; charset=utf-8"),
    "report.docx": ("博主分析报告.docx",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
}
WORD_FILENAME = ARTIFACTS["report.docx"][0]
ROUTE = re.compile(rf"/results/(report-[A-Za-z0-9_-]{{32}})/(report\.docx|{re.escape(WORD_FILENAME)})?")


def webui(job):
    return {"type": "webui", "title": "博主分析报告 · 网页预览与 Word 下载",
            "url": f"http://127.0.0.1:{PORT}/results/{job}/", "defaultOpen": False}


def delivery_artifacts(directory):
    receipt_file = directory / "交付回执.json"
    if directory.is_symlink() or receipt_file.is_symlink():
        raise ValueError("Expected project-owned delivery")
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    if receipt["job"] != directory.name or receipt["status"] != "ready":
        raise ValueError("Delivery not ready")
    report = directory / REPORT
    if report.parent.is_symlink():
        raise ValueError("Expected project-owned report")
    if not report.exists() and not report.is_symlink():
        report = directory / EXPORTED_REPORT
    if report.is_symlink() or sha256(report.read_bytes()).hexdigest() != receipt["report_sha256"]:
        raise ValueError("Report version differs from delivery receipt")
    content = {}
    for artifact, (name, _) in ARTIFACTS.items():
        file = directory / name
        if file.is_symlink():
            raise ValueError("Expected project-owned artifact")
        content[artifact] = file.read_bytes()
        if sha256(content[artifact]).hexdigest() != receipt["artifacts"][artifact]:
            raise ValueError("File version differs from delivery receipt")
    return receipt, content


def handler(root):
    class ReportHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_HEAD(self):
            self.respond(send_body=False)

        def do_GET(self):
            self.respond(send_body=True)

        def respond(self, *, send_body):
            path = urlsplit(self.path).path
            if path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(LANDING)))
                self.end_headers()
                if send_body:
                    self.wfile.write(LANDING)
                return
            if path == "/healthz":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(HEALTH)))
                self.end_headers()
                if send_body:
                    self.wfile.write(HEALTH)
                return
            match = ROUTE.fullmatch(unquote(path))
            if not match:
                self.send_error(404)
                return
            job = match[1]
            artifact = "report.docx" if match[2] else "report.html"
            directory = root / job
            name, mime = ARTIFACTS[artifact]
            try:
                _, artifacts = delivery_artifacts(directory)
                content = artifacts[artifact]
            except (OSError, ValueError, KeyError, TypeError):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(content)))
            if artifact == "report.docx":
                self.send_header("Content-Disposition",
                                 f"attachment; filename=report.docx; filename*=UTF-8''{quote(name)}")
            self.end_headers()
            if send_body:
                self.wfile.write(content)

    return ReportHandler


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) == 2 else OUTPUTS
    ThreadingHTTPServer(("0.0.0.0", PORT), handler(root)).serve_forever()
