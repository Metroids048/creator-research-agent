from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import quote, unquote, urlsplit
import unittest

from openagent.preview import ARTIFACTS, EXPORTED_REPORT, REPORT, handler


class OpenAgentPreviewTests(unittest.TestCase):
    def test_export_links_to_the_word_filename_written_by_the_formal_export(self):
        from bs4 import BeautifulSoup

        with TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / "报告.md"
            report.write_text("# 同版报告\n\n## 摘要\n\n正文\n", encoding="utf-8")
            evidence = root / "依据"
            evidence.mkdir()
            receipt = {"report_format": "single_reader_report", "template_issues": [],
                       "matches_native_final": True, "report_sha256": sha256(report.read_bytes()).hexdigest(),
                       "image_files_sha256": {}}
            (evidence / "回执.json").write_text(json.dumps(receipt), encoding="utf-8")
            html = root / "博主分析报告.html"
            word = root / "资料" / "报告 第1版#核对.docx"
            word.parent.mkdir()
            subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "agent.py"),
                            "export", str(report), "--output", str(html), "--word-output", str(word)],
                           capture_output=True, check=True)
            anchor = BeautifulSoup(html.read_text(encoding="utf-8"), "html.parser").select_one("a[download]")
            href = urlsplit(anchor["href"])
            self.assertFalse(href.fragment)
            self.assertEqual((html.parent / unquote(href.path)).resolve(), word.resolve())
            self.assertTrue(word.is_file())

    def test_preview_and_download_require_the_receipted_report_version(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            job = root / ("report-" + "a" * 32)
            report = job / REPORT
            report.parent.mkdir(parents=True)
            report.write_bytes(b"# Accepted report\n")
            artifacts = {}
            for key, (name, _) in ARTIFACTS.items():
                (job / name).write_bytes(key.encode())
                artifacts[key] = sha256(key.encode()).hexdigest()
            receipt = {"status": "ready", "job": job.name, "artifacts": artifacts,
                       "report_sha256": sha256(report.read_bytes()).hexdigest()}
            (job / "交付回执.json").write_text(json.dumps(receipt), encoding="utf-8")

            with ThreadingHTTPServer(("127.0.0.1", 0), handler(root)) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as client:
                        client.request("GET", "/")
                        response = client.getresponse()
                        landing = response.read().decode("utf-8")
                        self.assertEqual(response.status, 200)
                        self.assertIn("WebChat", landing)
                        self.assertNotIn(job.name, landing)
                    self.check_pair(server.server_port, job, 200)
                    report.write_bytes(b"# Changed report\n")
                    self.check_pair(server.server_port, job, 404)
                    report.unlink()
                    self.check_pair(server.server_port, job, 404)
                    (job / EXPORTED_REPORT).write_bytes(b"# Accepted report\n")
                    self.check_pair(server.server_port, job, 200)
                finally:
                    server.shutdown()
                    worker.join()

    def check_pair(self, port, job, expected_status):
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as client:
            for artifact, suffix in (("report.html", ""), ("report.docx", "report.docx"),
                                     ("report.docx", quote(ARTIFACTS["report.docx"][0]))):
                client.request("GET", f"/results/{job.name}/{suffix}")
                response = client.getresponse()
                actual = response.read()
                self.assertEqual(response.status, expected_status)
                if expected_status == 200:
                    self.assertEqual(actual, artifact.encode())
