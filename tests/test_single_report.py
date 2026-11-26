"""Offline template and save checks through the project's report CLI."""

import csv
import asyncio
from base64 import b64decode
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from creator_workflow import (
    BREAKOUT_SLOT, CASE_OVERVIEW, DATA_SECTION, DISTILL_SECTIONS, DISTILL_TEMPLATE_NAME, FEEDBACK_SECTION, WORKS_SECTION,
    accept_evidence, breakout_display, breakout_evidence, breakout_section, breakdown_rows,
    case_summary, fill_account_resources, fill_archive_case, fill_breakout, fill_case_assets, fill_timeline, insert_case_evidence,
    identify, ordinary_views, public_review, user_report_issues,
)
from douyin_public import author_pages, compare, featured_row, original_post_id
from agent import METRIC_NAMES, load_posts, metric_value, source_key, window_status
from post_timeline import TIMELINE_FILE, read_timeline, timeline_evidence, view_distribution
from posting_series import SERIES_FILE, capture_blewup, posting_evidence, read_series


ROOT = Path(__file__).resolve().parents[1]
SINGLE = "05-单博主双段报告模板.md"
GENERIC = "04-用户报告模板.md"
FIXTURES = {
    "B站": ("https://space.bilibili.com/90000", "https://www.bilibili.com/video/Fixture", "播放"),
    "抖音": ("https://www.douyin.com/user/fixture", "https://www.douyin.com/video/900", "播放"),
    "YouTube": ("https://www.youtube.com/@fixture", "https://www.youtube.com/watch?v=fixture", "观看"),
    "X": ("https://x.com/fixture", "https://x.com/fixture/status/900", "浏览"),
    "Instagram": ("https://www.instagram.com/fixture", "https://www.instagram.com/reel/fixture", "播放"),
}
SAVE_STAND_IN = """import json, os, pathlib, sys
if sys.argv[1:] == ["--version"]:
    print("offline test double")
else:
    sys.stdin.read()
    with pathlib.Path(os.environ["OFFLINE_CALLS"]).open("a") as log:
        print(json.dumps(sys.argv[1:]), file=log)
    source = os.environ.get("OFFLINE_MUTATE")
    if source:
        with pathlib.Path(source).open("a") as stream:
            stream.write(chr(10))
    result = pathlib.Path(os.environ["OFFLINE_REPORT"]).read_text()
    pathlib.Path(sys.argv[sys.argv.index("-o") + 1]).write_text(result)
    print(json.dumps({"type": "thread.started", "thread_id": "offline-fixture"}))
    urls = json.loads(os.environ.get("OFFLINE_SEARCH_URLS", "[]"))
    if urls:
        print(json.dumps({"type": "item.completed", "item": {"type": "web_search",
                         "results": [{"url": url} for url in urls]}}))
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": result}}))
    print(json.dumps({"type": "turn.completed"}))
"""


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        table = csv.DictWriter(stream, fieldnames=list(rows[0]))
        table.writeheader()
        table.writerows(rows)


class SingleReportTest(unittest.TestCase):
    def test_scoped_case_uses_verified_links_and_dated_catalog(self):
        correct = "https://graphstats.app/api/channel?q=UCMOqf8ab-42UUQIdVoKwjlQ"
        typo = correct.replace("UCMO", "UCMo")
        catalog = "- 2026-11-03 · [原作](https://www.youtube.com/watch?v=JsRiC6vGb1E)，约 114.0 万次观看。"
        unrelated = f"文章还引了[该地址]({typo})。"
        manuscript = (
            f"# 报告\n\n## 发生了什么\n\n- 已核账号资源 历程｜[目录]({typo})\n\n"
            f"{catalog}\n\n{unrelated}\n\n## 附录\n\n[[已核范围]]\n"
        )
        sources = [f"- **历程来源** [目录]({correct})"]
        from youtube_public import short_coverage_text

        shorts = ("[官方 Shorts 页](https://www.youtube.com/@PracticalEngineeringChannel/shorts)"
                  + short_coverage_text({"ids": list(range(17)), "missing_dates": [1], "in_window_count": 0}))
        self.assertIn("已核发布日期 16 个，研究窗口内已核短片 0 条。1 个发布日期未核", shorts)
        basis = {"scoped_format_pair": True,
                 "required_rows": {"发生了什么": ["**研究窗口内已核长视频**", catalog],
                                   DISTILL_SECTIONS[DATA_SECTION]: [shorts]}}
        result = fill_archive_case(fill_account_resources(manuscript, sources, attach_verified=True),
                                   basis, attach_frozen=True)
        self.assertEqual(result.count(catalog), 1)
        self.assertIn(sources[0], result)
        self.assertNotIn(f"[目录]({typo})", result)
        self.assertIn(unrelated, result)
        self.assertIn(shorts, result.split("## 附录", 1)[1])

    def setUp(self):
        temporary = TemporaryDirectory(prefix="creator-offline-")
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.model = self.tmp / "codex"
        self.model.write_text(f"#!{sys.executable}\n{SAVE_STAND_IN}", encoding="utf-8")
        self.model.chmod(0o700)

    def fixture(self, platform, with_review=False):
        profile, post_prefix, views_label = FIXTURES[platform]
        folder = self.tmp / platform
        folder.mkdir()
        write_csv(folder / "账号.csv", [
            dict(account_id=90000, profile_url=profile, name="测试账号", platform=platform),
        ])
        urls = [post_prefix + str(index) for index in range(1, 5)]
        values = [None] * 4 if platform in {"抖音", "Instagram"} else [50000, 1000, 2000, None]
        titles = ["给出结果", "讲做法", "补材料", "测试同行"]
        write_csv(folder / "全部已取条目.csv", [
            dict(platform=platform, account_id=90001 if i == 4 else 90000, post_id=i, url=url,
                 type="video", title=title, views=views, likes=7, duration_seconds=16,
                 published_at=f"2026-01-0{i}", collected_at="2026-01-06", within_30_days="true")
            for i, (url, views, title) in enumerate(zip(urls, values, titles), 1)
        ])
        review = None
        if with_review:
            text = "用什么板子？"
            write_csv(folder / "评论样本.csv", [
                dict(post_id=i, comment_id=100 + i, post_url=urls[i - 1], text=text, sample_method="仅测试首屏")
                for i in (1, 2)
            ])
            review = folder / "review.json"
            review.write_text(json.dumps({
                "selection": {"high": "1", "controls": ["2", "3"], "views_floor": 10000, "floor_basis": "测试"},
                "moments": [{"post_id": "1", "seconds": 2, "kind": "画面",
                             "observation": "测试画面显示木板", "url": urls[0] + "?t=2"}],
                "comment_themes": [{"label": "板材", "references": [
                    {"post_id": str(i), "comment_id": str(100 + i)} for i in (1, 2)
                ]}],
            }), encoding="utf-8")
        work_rows = []
        for i, (url, views, title) in enumerate(zip(urls[:3], values[:3], titles[:3]), 1):
            role = ("**账号历史突破作** " if i == 1 else "**普通对照** ") if review else ""
            if views is None:
                counts = "点赞 7"
            else:
                count = f"约 {views / 10_000:.1f} 万" if views >= 10_000 else f"{views:,}"
                counts = f"{count} 次{views_label}"
            work_rows.append(f"- {role}[{title}]({url})，{counts}。")
        if values[0] is not None:
            work_rows = [row for _, row in sorted(zip(values[:3], work_rows), reverse=True)]
        return folder, profile, urls, review, work_rows

    def single_answer(self, platform, profile, urls, review, work_rows, scope="查到三条测试投稿。"):
        contents = ""
        feedback = "这次没查到观众的评论原文，重复追问暂时无法确认。"
        if review:
            contents = "\n这条的播放约是普通对照里最高一条的 25.0 倍。"
            feedback = "\n".join([
                "从这个账号的 2 条投稿里查到 2 条评论正文。仅测试首屏。",
                "**不同作品下都有人问** 板材。",
                *[f"- 「用什么板子？」[原评论]({urls[i - 1]}#reply{100 + i})" for i in (1, 2)],
            ])
        works = []
        for row, idea in zip(work_rows, ("第一镜把成品放上桌。", "切线前拍清铅笔记号。", "并排摆两种材料。")):
            works.extend((row, f"  **可以学** {idea}"))
            if review and urls[0] in row:
                works.append(f"  - [原片 00:02]({urls[0]}?t=2) · 测试画面显示木板")
        return "\n\n".join((
            "# 测试账号 · 木工",
            f"**输入** {platform} · 木工 · [账号主页]({profile})",
            "**本次任务** 请分析这个账号的栏目",
            "**你会拿到** 三条作品的对照和一条木工短片脚本。",
            "## 一、这位博主有哪些做法值得看",
            "### 先说发现\n\n" + scope,
            "### 他主要在帮谁\n\n从成品示范入手教木工。",
            "### 他怎么把难点讲清楚\n\n先看成品，再处理材料。",
            "### 他平时都拍什么\n\n有成品和选材两类题目。",
            "### 这些作品各有什么可学\n\n" + "\n".join(works) + contents,
            "### 观众在问什么\n\n" + feedback,
            "### 这次的数据有多少\n\n目标账号三条投稿。",
            "### 有哪些变化能看出来\n\n样本不足以还原长期变化。",
            "## 二、你可以怎么做",
            "### 下一条先拍什么\n\n先亮出成品，再讲做法。",
            "### 还有哪些拍法值得借\n\n成品特写，接一个做法。",
            "### 备选题目\n\n1. 哪块板适合做杯垫？\n2. 怎样画切线？\n3. 怎么把毛边磨平？",
            "### 可以直接用的稿子\n\n《这块木板怎么变成杯垫？》\n\n第一镜拍杯垫，接着用近景展示切板。",
        )) + "\n"

    def report(self, folder, answer, name, *args, search_urls=(), question="请分析这个账号的栏目",
               mutate=None, assembled=None):
        output = self.tmp / name
        response = self.tmp / f"{name}.md"
        response.write_text(answer, encoding="utf-8")
        command = [sys.executable, str(ROOT / "agent.py"), "report", *([str(folder)] if folder else []),
                   "--output", str(output),
                   *(["--question", question] if question else []), *map(str, args)]
        calls = self.tmp / f"{name}.calls"
        env = {**os.environ, "PATH": str(self.tmp) + os.pathsep + os.environ["PATH"],
               "OFFLINE_REPORT": str(response), "OFFLINE_SEARCH_URLS": json.dumps(search_urls),
               "OFFLINE_CALLS": str(calls), "OFFLINE_MUTATE": str(mutate) if mutate else "",
               "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=20)
        self.assertTrue(calls.is_file(), result.stderr)
        cli_call, = (json.loads(line) for line in calls.read_text().splitlines())
        self.assertEqual(cli_call[0], "exec")
        if "--account" in args:
            self.assertIn('web_search="disabled"', cli_call)
        self.assertFalse((output / "完整拆解.md").exists())
        if (output / "报告.md").is_file():
            result_collision = subprocess.run(command, env=env, capture_output=True, timeout=20)
            self.assertEqual(result_collision.returncode, 2)
            self.assertEqual(len(calls.read_text().splitlines()), 1)
            self.assertFalse((output / "采集").exists())
        packet = output / "依据"
        receipt_path = packet / "回执.json"
        self.assertTrue(receipt_path.is_file(), result.stderr)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        saved = output / "报告.md"
        rejected = packet / "未通过原稿.md"
        self.assertEqual(result.returncode, 2 if receipt["template_issues"] else 0, result.stderr)
        self.assertEqual(saved.is_file(), result.returncode == 0)
        self.assertFalse((packet / "成稿候选.md").exists())
        basis_path = packet / "单博主核验.json"
        if saved.is_file() and basis_path.is_file():
            basis = json.loads(basis_path.read_text())
            breakout = basis.get("breakout", {})
            if breakout and (BREAKOUT_SLOT in answer or breakout.get("reading_links")):
                comparison = basis["required_rows"].get(DISTILL_SECTIONS[WORKS_SECTION], [])
                assembled = fill_account_resources(assembled if assembled is not None else answer,
                                                   basis["external_rows"], basis["profile_rows"])
                if basis.get("scoped_format_pair"):
                    assembled = fill_archive_case(assembled, basis, attach_frozen=True)
                assembled = fill_breakout(assembled, breakout, comparison)
                assembled = fill_timeline(assembled, basis.get("post_timeline", {}), basis.get("career"),
                                          basis.get("posting_rhythm_rows", ()))
                assembled = fill_case_assets(assembled, basis, (output,))
                summary = case_summary(breakout, basis.get("post_timeline", {}))
                if summary:
                    assembled = insert_case_evidence(assembled, CASE_OVERVIEW, summary)
        self.assertEqual((saved if saved.is_file() else rejected).read_text(encoding="utf-8"),
                         answer if assembled is None else assembled)
        self.assertTrue(receipt["matches_native_final"])
        return receipt, (packet / "实际发送.md").read_text(encoding="utf-8")

    def distill_answer(self, urls, work_rows, scope="", rank="播放"):
        platform = next(item for item, (_, prefix, _) in FIXTURES.items() if urls[0].startswith(prefix))
        views = "观看" if platform == "YouTube" else "浏览" if platform == "X" else "播放"
        n = 0 if platform in {"抖音", "Instagram"} else 3
        comments, shares, saves = ("回复", "转发", "书签") if platform == "X" else ("评论", "分享", "收藏")
        coverage = f"本次核对 3 条目标作品。取得公开计数的作品数为{views} {n}/3、点赞 3/3、{comments} 0/3、{saves} 0/3、{shares} 0/3。"
        return "\n\n".join((
            "# 木工号先给观众看成品，再让他认得出哪块板",
            "这个账号讲木工入门，拿做好的东西告诉新手今天能学会什么。",
            f"先看[示范]({urls[0]})。",
            "## 摘要",
            "这组作品用成品示范讲木工入门。",
            f"## 发生了什么\n\n[给出结果]({urls[0]})先摆成品，后来[补材料]({urls[2]})讲怎么选料。",
            "## 为什么能爆\n\n" + BREAKOUT_SLOT,
            f"[给出结果]({urls[0]})把成品放在桌上，读者先看到要做到的样子。"
            f"[补材料]({urls[2]})先摆两种板子，更适合已有工具、卡在选料的人。",
            "## 踩过的坑\n\n初学者有时还认不出对应的配件。",
            "## 你怎么照着做\n\n把成品放在手边。第一镜只交代大小和用处，再解释为什么选这块板。",
            "## 钱和品牌\n\n目前公开材料未确认经营入口。",
            "## 平台全景\n\n目前可以沿主页找新的入门作品。",
            "## 带走这三步\n\n1. 找一块板。\n2. 拍一遍示范。\n3. 看读者问哪里。",
            "## 附录\n\n" + coverage + "\n\n" + scope,
        )) + "\n"

    def test_prefixed_profile_row_uses_exact_frozen_snapshot(self):
        row = ("[账号主页](https://space.bilibili.com/25150941)的公开快照"
               "（2026-11-25）记录有 3,588,272 粉丝。")
        copied = "- 已核账号资源：" + row
        altered = copied.replace("3,588,272", "3,588,273")
        self.assertEqual(fill_account_resources(copied + "\n" + altered, [], [row]),
                         "- " + row + "\n" + altered)

    def test_default_save_rejects_the_collapsed_account_report(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        collapsed = "\n\n".join((
            "# 木工入门",
            "## 看作品\n\n这个 B 站账号讲木工入门。",
            f"## 看选题\n\n[给出结果]({urls[0]})先摆成品。[补材料]({urls[2]})从选板讲起。",
            "## 看反馈\n\n可见反馈有限。",
            "## 怎么试\n\n先拍一张做好的杯垫。",
            "## 数据\n\n本次核对 3 条目标作品，其中 3 条有可排序的播放数。\n\n" + "\n".join(rows),
        )) + "\n"
        receipt, _ = self.report(folder, collapsed, "collapsed", "--account", profile, "--niche", "木工")
        self.assertIn("正文须先展开账号案例，并保留独立爆点与文末数据范围", receipt["template_issues"])

    def test_default_save_requires_standalone_lead_and_fixed_case_headings(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
        }))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, rows, scope)
        args = ("--account", profile, "--niche", "木工")
        without_lead = "# 木工号\n\n" + answer[answer.index("## "):]
        receipt, _ = self.report(folder, without_lead, "without-lead", *args)
        self.assertIn("开头缺少账号介绍与可用原作核对的发现", receipt["template_issues"])
        self.assertIn("导语后须给出一条可直接观看的目标作品", receipt["template_issues"])
        previous_shape = answer.replace("## 钱和品牌\n\n目前公开材料未确认经营入口。\n\n", "")
        receipt, _ = self.report(folder, previous_shape, "without-business", *args)
        self.assertTrue(any("案例须按顺序交代" in issue for issue in receipt["template_issues"]))
        self.assertFalse((self.tmp / "without-business" / "报告.md").exists())
        wrong = answer.replace(f"先看[示范]({urls[0]})", f"先看[示范]({urls[1]})")
        receipt, _ = self.report(folder, wrong, "different-video-lead", *args)
        self.assertIn("导语首条原作须与爆点代表作一致", receipt["template_issues"])

    def test_save_rejects_transcript_as_picture_and_preserves_evidence(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
        }))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, rows, scope)
        examples = {
            "transcript-as-image": "从一个能看见灯亮的场面切入。",
            "unverified-footage": "这一段只有口述和器材清单可核，现场画面能证明器具出现过，但补给是否按说的方式工作，本次没有可核的实测画面。",
            "narrated-time-misattributed-to-frame": "在第 1 分钟，片中人物复盘上集。抽看的画格里，这一段是车库里的讲解镜头，人站在车旁对着零件说话，画面上还压着上一集的成绩字卡。",
        }
        for name, claim in examples.items():
            with self.subTest(name=name):
                faulty = answer.replace("把成品放在桌上，读者先看到要做到的样子。", claim)
                receipt, _ = self.report(folder, faulty, name, "--account", profile, "--niche", "木工")
                out = self.tmp / name
                self.assertIn("原作画面判断须引用已核画格与对应秒点。逐字稿中的回述只支持作者原话。", receipt["template_issues"])
                self.assertFalse((out / "报告.md").exists())
                self.assertEqual((out / "依据" / "未通过原稿.md").read_text(), faulty)
                self.assertEqual(json.loads((out / "取数回执.json").read_text())["account_url"], profile)

    def test_save_keeps_a_personal_update_out_of_the_same_format_comparison(self):
        folder, profile, urls, _, rows = self.fixture("YouTube")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
            "catalog_window_beijing": ["2025-01-01", "2026-01-06"],
        }))
        review = folder / "review.json"
        review.write_text(json.dumps({"comparison": {"same_topic": False, "post_ids": ["1", "3"]}}))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        scope += ("\n比较范围是 2026-01-01 到 2026-01-06（北京时间）发出的作品。"
                  "这里对照的是能查到的作品，主页同期其他作品可能未收录。\n"
                  "同一种形式里，同一天能查到同项数据的作品少于三条，无法比较代表作和其他作品的中位数。")
        answer = self.distill_answer(urls, rows, scope, rank="观看")
        insertion = "## 踩过的坑"
        issue = "「为什么能爆」把目录中的非对照作品纳入了已核同形式比较。"
        for name, description in {
            "mixed-update": f"[个人近况]({urls[1]})与[工程视频]({urls[0]})纳入同形式比较。",
            "excluded-update": f"[个人近况]({urls[1]})不纳入同形式比较，只列在作品目录。",
        }.items():
            with self.subTest(name=name):
                draft = answer.replace(insertion, f"{description}\n\n{insertion}")
                receipt, _ = self.report(folder, draft, name, "--account", profile, "--niche", "木工",
                                         "--review", review)
                issues = receipt["template_issues"]
                if name == "mixed-update":
                    self.assertIn(issue, issues)
                else:
                    self.assertNotIn(issue, issues)
                    self.assertTrue((self.tmp / name / "报告.md").is_file(), issues)

    def test_save_rejects_using_unequal_viewing_windows_to_rank_openings(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        answer = self.distill_answer(urls, rows)
        source = f"[给出结果]({urls[0]})的累计播放比[补材料]({urls[2]})多"
        issue = "不能用不同上线时长的累计公开指标证明开场、内容效果或观众偏好。"
        for name, sentence in {
            "unequal-window-claimed-performance": f"{source}，证明它的开场更有效。",
            "unequal-window-explained": f"{source}，不能据此证明开场更有效。",
        }.items():
            with self.subTest(name=name):
                draft = answer.replace("## 踩过的坑", f"{sentence}\n\n## 踩过的坑")
                receipt, _ = self.report(folder, draft, name, "--account", profile, "--niche", "木工")
                if name == "unequal-window-claimed-performance":
                    self.assertIn(issue, receipt["template_issues"])
                else:
                    self.assertEqual(receipt["template_issues"], [])

    def test_save_rejects_a_verified_work_misclassified_as_inside_the_window(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        catalog = folder / "全部已取条目.csv"
        with catalog.open() as stream:
            posts = list(csv.DictReader(stream))
        older = urls[0][:-1] + "5"
        title = "早期示范？"
        posts.append(dict(posts[0], post_id=5, title=title, url=older,
                          published_at="2025-12-31", within_30_days="false"))
        write_csv(catalog, posts)
        scope = "本次指定 2026-01-01 至 2026-01-06（Asia/Shanghai）。已核窗内 3 条。该窗口尚未核齐。"
        answer = self.distill_answer(urls, rows, scope).replace("本次核对 3 条", "本次核对 4 条")
        answer = answer.replace("3/3", "4/4").replace("0/3", "0/4")
        issue = "「发生了什么」把窗外作品写进了本次研究窗口。"
        for name, claim in {
            "outside-work-counted-inside": (
                f"同一窗口里还有一条普通作品 [{title}]({older})（2025-12-31），用来讲木工。"),
            "inside-work-and-dated-history": (
                f"同一窗口里还有一条普通作品 [讲做法]({urls[1]})（2026-01-02）；"
                f"窗口外的历史参照是 [{title}]({older})（2025-12-31）。"),
        }.items():
            with self.subTest(name=name):
                draft = answer.replace("## 为什么能爆", f"{claim}\n\n## 为什么能爆")
                receipt, _ = self.report(folder, draft, name, "--account", profile, "--niche", "木工",
                                         "--window-start", "2026-01-01", "--window-end", "2026-01-06")
                if name == "outside-work-counted-inside":
                    self.assertIn(issue, receipt["template_issues"])
                    self.assertIn({"url": older, "published_date": "2025-12-31"},
                                  receipt["template_diagnostics"][0]["outside_window_works"])
                else:
                    self.assertEqual(receipt["template_issues"], [])

    def test_save_explains_which_original_must_accompany_a_transcript(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
        }))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, rows, scope)
        original, wrong = urls[:2]
        transcript = "https://example.org/transcripts/fixture"
        material = self.tmp / "核读.md"
        material.write_text(f"- 已核原作资料｜[原作]({original}) · [逐字稿]({transcript})\n")
        args = ("--account", profile, "--niche", "木工", "--material", material)
        citation = f"切割顺序见[逐字稿]({transcript})。"
        insert = "## 踩过的坑"
        bad = answer.replace(insert, f"[另一部作品]({wrong})。{citation}\n\n{insert}")
        rejected, prompt = self.report(folder, bad, "wrong-transcript-pair", *args)
        self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", rejected["template_issues"])
        finding = next(row for row in rejected["template_diagnostics"] if transcript in row.get("sources", []))
        self.assertEqual(finding["required_source_anchors"], {transcript: [original]})
        self.assertIn(f"[对应原作]({original}) · [已核资料]({transcript})", prompt)
        good = answer.replace(insert, f"[对应原作]({original})。{citation}\n\n{insert}")
        accepted, _ = self.report(folder, good, "correct-transcript-pair", *args)
        self.assertEqual(accepted["template_issues"], [])

        unpaired = answer.replace(insert, f"{citation}\n\n{insert}")
        assembled = unpaired.replace(citation, citation[:-1] + f"（[对应原作]({original})）。")
        recovered, _ = self.report(folder, unpaired, "recover-unambiguous-transcript", *args, assembled=assembled)
        self.assertEqual(recovered["template_issues"], [])
        published = (self.tmp / "recover-unambiguous-transcript" / "报告.md").read_text()
        self.assertIn(f"[逐字稿]({transcript})（[对应原作]({original})）", published)

        other_transcript = "https://example.org/transcripts/other-fixture"
        with material.open("a") as handle:
            handle.write(f"- 已核原作资料｜[原作]({wrong}) · [逐字稿]({other_transcript})\n")
        other = f"对读[另一部原作]({wrong})的[逐字稿]({other_transcript})。"
        comparison = unpaired.replace(citation, citation + other)
        assembled = assembled.replace("）。\n\n" + insert, "）。" + other + "\n\n" + insert)
        recovered, _ = self.report(folder, comparison, "recover-transcript-with-other-paired-work",
                                   *args, assembled=assembled)
        self.assertEqual(recovered["template_issues"], [])

    def test_youtube_platform_section_can_cite_the_verified_channel_about_page(self):
        folder, profile, urls, _, rows = self.fixture("YouTube")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
        }))
        about = profile + "/about"
        source = f"- 已核账号资源 历程｜[账号主页]({profile}) · [作者频道简介]({about})。"
        material = self.tmp / "核读.md"
        material.write_text(source + "\n", encoding="utf-8")
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, rows, scope).replace(
            "## 为什么能爆", source + "\n\n## 为什么能爆"
        ).replace("目前可以沿主页找新的入门作品。", f"[作者频道简介]({about})列出了其他渠道。")
        args = ("--account", profile, "--niche", "木工", "--material", material)
        accepted, _ = self.report(folder, answer, "verified-channel-about", *args)
        self.assertEqual(accepted["template_issues"], [])

        wrong = "https://www.youtube.com/@another/about"
        draft = answer.replace(f"[作者频道简介]({about})列", f"[作者频道简介]({wrong})列")
        rejected, _ = self.report(folder, draft, "unverified-channel-about", *args)
        finding = next(row for row in rejected["template_diagnostics"] if wrong in row.get("sources", []))
        self.assertEqual(finding["section"], "平台全景")

    def test_default_save_inserts_frozen_breakout_and_checks_its_placement(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
        }))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, rows, scope)
        args = ("--account", profile, "--niche", "木工")
        receipt, prompt = self.report(folder, answer, "breakout-slot", *args)
        self.assertEqual(receipt["template_issues"], [])
        self.assertEqual(receipt["native_report_sha256"], sha256(answer.encode()).hexdigest())
        packet = self.tmp / "breakout-slot" / "依据"
        self.assertEqual((packet / "原生成稿.md").read_text(), answer)
        breakout = json.loads((packet / "单博主核验.json").read_text())["breakout"]
        self.assertEqual((breakout["n"], breakout["baseline_n"], breakout["median"], breakout["value"],
                          breakout["multiple"]), (3, 2, 1500, 50000, 33.33))
        self.assertEqual(breakout["winner"]["url"], urls[0])
        published = (packet.parent / "报告.md").read_text(encoding="utf-8")
        self.assertIn(f"## 摘要\n\n[这篇]({urls[0]})累计播放 **50,000**。 已收录的同类作品太少", published)
        section = breakout_section(published)
        self.assertTrue(section.startswith(breakout_display(breakout, True)[0] + "\n\n"))
        self.assertIn(f"[补材料]({urls[2]})先摆两种板子", section)
        self.assertEqual(receipt["breakout_sha256"], sha256(section.encode()).hexdigest())
        self.assertNotIn('"ranked_work_rows":', prompt)
        self.assertNotIn('"breakout":', prompt)
        misplaced = answer.replace(BREAKOUT_SLOT, "").replace("## 你怎么照着做",
                                                              BREAKOUT_SLOT + "\n\n## 你怎么照着做")
        for name, draft in (("misplaced", misplaced), ("forged", answer.replace(BREAKOUT_SLOT, "自算 99 倍"))):
            rejected, _ = self.report(folder, draft, name, *args)
            self.assertIn("爆点须独立成节，节内只保留已核爆点占位符", rejected["template_issues"])

    def test_revision_preserves_source_request_and_parent_report_through_the_report_cli(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        (folder / "公开采集回执.json").write_text(json.dumps({"window_beijing": ["2026-01-01", "2026-01-06"]}))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        draft = self.distill_answer(urls, rows, scope)
        args = ("--account", profile, "--niche", "木工")
        original, _ = self.report(folder, draft, "revision-parent", *args)
        self.assertEqual(original["template_issues"], [])
        parent = self.tmp / "revision-parent"
        original_md = (parent / "报告.md").read_bytes()
        edited = draft.replace("拍一遍示范。", "拍一遍清晰的示范。")
        request = "第二步改成拍一遍清晰的示范。"
        options = (*args, "--revise-report", str(parent), "--revision", request)
        result, prompt = self.report(None, edited, "revision-child", *options)
        self.assertEqual(result["template_issues"], [])
        self.assertEqual(result["source_files_sha256"], original["source_files_sha256"])
        self.assertEqual(result["question_sha256"], original["question_sha256"])
        self.assertEqual(result["requested_revision"]["report_sha256"], original["report_sha256"])
        self.assertIn(request, prompt)
        self.assertIn(draft, prompt)
        self.assertEqual((parent / "报告.md").read_bytes(), original_md)

        with (folder / "全部已取条目.csv").open("a") as changed_source:
            changed_source.write("\n")
        rejected = subprocess.run([sys.executable, str(ROOT / "agent.py"), "report", *options,
                                   "--question", "请分析这个账号的栏目", "--output", str(self.tmp / "revision-stale")],
                                  text=True, capture_output=True, timeout=20)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("冻结来源已变化", rejected.stderr)
        self.assertFalse((self.tmp / "revision-stale/依据/实际发送.md").exists())

    def test_comparable_counterexample_must_inform_pitfall_and_trial_through_the_report_cli(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        path = folder / "全部已取条目.csv"
        with path.open() as f:
            posts = list(csv.DictReader(f))
        for post, saves in zip(posts, (100, 30, 200, ""), strict=True):
            post["saves"] = saves
        write_csv(path, posts)
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
        }))
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, rows, scope).replace("收藏 0/3", "收藏 3/3")
        args = ("--account", profile, "--niche", "木工")
        receipt, _ = self.report(folder, answer, "no-counter-in-prose", *args)
        self.assertIn("「踩过的坑」须解释已核反例，并在正文中链接那条原作", receipt["template_issues"])
        self.assertIn("「你怎么照着做」须链接一个能支撑试做的已核原作", receipt["template_issues"])
        answer = answer.replace("初学者有时还认不出对应的配件。",
                                f"[补材料]({urls[2]})虽然触达更少，却更常被收藏，值得查读者回来找什么。")
        answer = answer.replace("把成品放在手边。", f"借[补材料]({urls[2]})的选料问题做小试，把成品放在手边。")
        receipt, prompt = self.report(folder, answer, "counter-in-prose", *args)
        self.assertFalse(receipt["template_issues"])
        self.assertIn('"reach_vs_saves":', prompt)
        self.assertIn('"trial_reference":', prompt)
        self.assertIn('"platform_routes":', prompt)
        saved = (self.tmp / "counter-in-prose/报告.md").read_text()
        pitfalls = saved.split("## 踩过的坑")[1].split("## 你怎么照着做")[0]
        self.assertIn(f"[补材料]({urls[2]})", pitfalls)
        self.assertIn("100.00", pitfalls)
        self.assertIn("2.00", pitfalls)
        self.assertEqual(pitfalls.count("同快照"), 1)

    def test_symmetric_ordinary_views_exclude_the_release_day_and_unelapsed_windows(self):
        pivot = date(2024, 7, 1)
        offsets = [-181, -90, -60, -30, -15, -1, 0, 1, 15, 30, 60, 90, 181]
        cohort = [{"id": "pivot", "published_at": str(pivot), "value": 50000}]
        for offset in offsets:
            cohort.append({"id": str(offset), "published_at": str(pivot + timedelta(days=offset)),
                           "value": 1000 if offset == 0 else offset + 100})
        breakout = {"metric": "views", "snapshot_day": str(pivot + timedelta(days=100)), "cohort": cohort}
        self.assertEqual(ordinary_views(breakout), {"days": 90, "counts": [5, 5], "medians": [70, 130]})
        breakout["snapshot_day"] = str(pivot + timedelta(days=89))
        self.assertEqual(ordinary_views(breakout), {})

    def test_breakout_inserts_sample_limit_when_the_verified_pair_is_already_in_the_body(self):
        rows = ["| 同题原作 | 播放 |", "| --- | ---: |", "| 首集 | 40 |", "| 续集 | 60 |"]
        section = "\n".join(("## 为什么能爆", "", "首集提出一个问题，续集把它带到现场。", "", *rows))
        scope = "同一形式少于三条，无法比较其他作品的中位数。"
        result = fill_breakout(section, {"rows": [scope]}, rows)
        self.assertTrue(result.startswith("## 为什么能爆\n\n" + scope + "\n\n首集"))
        self.assertEqual(result.count("\n".join(rows)), 1)
        commented = section.replace("## 为什么能爆\n\n", f"## 为什么能爆\n\n<!-- {BREAKOUT_SLOT} -->\n\n")
        self.assertEqual(fill_breakout(commented, {"rows": [scope]}, rows), result)
        with self.assertRaises(ValueError):
            fill_breakout(section.replace("60", "90"), {"rows": [scope]}, rows)

    def test_breakout_excludes_other_dates_formats_and_unknown_counts(self):
        folder, profile, _, _, _ = self.fixture("B站")
        posts = [p for p in load_posts(folder).values() if p["account_id"] == "90000"]
        days = ["2026-01-01", "2026-01-06"]
        intake = {"account_url": profile, "platform": "B站", "target": "90000", "profiles": [],
                  "window": days}
        anchor = posts[0]
        posts.extend([
            {**anchor, "post_id": "outside", "published_at": "2025-12-31", "views": "89000"},
            {**anchor, "post_id": "replay", "title": "【直播回放】公开课", "views": "89000"},
            {**anchor, "post_id": "different-day", "collected_at": "2026-01-07", "views": "89000"},
            {**anchor, "post_id": "conflict", "window_conflict": True, "views": "89000"},
            {**anchor, "post_id": "unknown", "views": "", "likes": ""},
        ])
        evidence = breakout_evidence(posts, intake, metric_value, window_status, METRIC_NAMES)
        self.assertEqual([post["id"] for post in evidence["cohort"]], ["1", "3", "2"])
        self.assertEqual((evidence["n"], evidence["median"], evidence["multiple"]), (3, 1500, 33.33))
        self.assertAlmostEqual(evidence["sample_view_share"], 50000 / 53000)
        for post in posts[1:3]:
            post["views"] = "0"
        self.assertIsNone(breakout_evidence(posts, intake, metric_value, window_status, METRIC_NAMES)["multiple"])

    def test_distribution_uses_complete_months_without_focal_and_counts_concentration(self):
        observations = [
            ("2024-01-03", 90), ("2024-01-06", 100), ("2024-01-07", 8000),
            ("2024-01-11", 110), ("2024-01-13", None), ("2024-01-20", 150),
            ("2024-02-01", 40), ("2024-02-02", 50), ("2024-02-21", 60),
            ("2024-03-01", 1), ("2024-03-04", 2), ("2024-03-06", 3),
        ]
        timed = [
            (datetime.fromisoformat(day + "T12:00:00+00:00"),
             {"views": views, "id": day, "url": f"https://x.com/fixture/status/{i}", "form": "post"})
            for i, (day, views) in enumerate(observations)
        ]
        result = view_distribution(timed, timed[2][0], "2024-01-07", date(2024, 1, 1),
                                   date(2024, 3, 10), timezone.utc, "")
        distribution = result["distribution"]
        self.assertEqual(distribution["monthly"], [
            {"month": "2024-01", "median": 105, "measured": 4, "total": 5, "event": True},
            {"month": "2024-02", "median": 50, "measured": 3, "total": 3, "event": False},
        ])
        self.assertAlmostEqual(distribution["month_change"], 50 / 105 - 1)
        self.assertAlmostEqual(distribution["concentration"]["focal_share"], 8000 / 8606)
        self.assertIn("浏览最高的 5 条占", result["distribution_rows"][0])
        self.assertNotIn("浏览最高的 20 条", result["distribution_rows"][0])
        self.assertEqual(distribution["weekly_peaks"][0]["views"], 8000)
        self.assertEqual(distribution["weekly_peaks"][1]["measured"], 1)
        self.assertIsNone(distribution["weekly_peaks"][3]["views"])
        self.assertEqual(distribution["extremes"]["low"][0]["views"], 1)

    def test_report_combines_continuous_weeks_and_a_single_text_representative(self):
        folder, profile, urls, _, rows = self.fixture("X")
        ledger = folder / "全部已取条目.csv"
        with ledger.open() as stream:
            works = list(csv.DictReader(stream))[:3]
        for i, post in enumerate(works):
            post.update(type="X长文", published_at=f"2026-01-{12 + i}", collected_at="2026-01-20",
                        text_coverage="full_article_text", body="First, mark your first cut.\n项目管理\n做完再检查。",
                        saves=("400", "", "30")[i])
        write_csv(ledger, works)
        (folder / "公开采集回执.json").write_text(json.dumps({"window_beijing": ["2026-01-01", "2026-01-20"]}))
        counts = [1, 2, 0, 3, 7, 2, 0, 0, 2]
        series = {
            "account_url": profile, "source_url": "https://example.org/timeline", "source_name": "公开统计",
            "counted": "原创主帖", "observed_on": "2026-02-16", "window": ["2025-12-15", "2026-02-15"],
            "total": sum(counts), "weeks": [{"week_start": day, "count": count} for day, count in zip(
                ["2025-12-15", "2025-12-22", "2025-12-29", "2026-01-05", "2026-01-12", "2026-01-19",
                 "2026-01-26", "2026-02-02", "2026-02-09"], counts)],
        }
        (folder / SERIES_FILE).write_text(json.dumps(series))
        rhythm = ("以代表作发布的那周为界，往前 4 个整周发了 6 条，往后同样长的时间发了 4 条。"
                  "每周发帖数的中位数从 1.5 条变为 1 条。发布当周发了 7 条，另算。"
                  " [周统计来源](https://example.org/timeline)")
        scope = ("2026-01-01 至 2026-01-20（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
                 "\n\n[公开统计](https://example.org/timeline) 按周统计发帖。2025-12-15 至 2026-02-15 共 "
                 "9 周、17 条原创主帖。这些数字来自周统计，逐帖浏览另外取数。")
        reading = (f"[给出结果]({urls[0]})让读者先「mark your first cut」，先动笔做记号。"
                   f"[补材料]({urls[2]})先讲选材，保存后更方便在买木料时查找。")
        answer = self.distill_answer(urls, rows, scope).replace("书签 0/3", "书签 2/3").replace(
            "## 踩过的坑", f"{rhythm}\n\n## 代表作品怎么讲"
        ).replace(BREAKOUT_SLOT, reading)
        args = ("--platform", "X", "--account", profile, "--niche", "木工")
        lead_in, scope_part = answer.split("## 摘要", 1)[0], answer.split("## 附录", 1)[1]
        case = lead_in + "\n\n".join((
            "## 摘要\n\n这个号帮初学者把看图变成选料、下锯的动作。[周统计](https://example.org/timeline)",
            f"## 发生了什么\n\n[给出结果]({urls[0]})先摆成品，"
            f"后来[补材料]({urls[2]})先处理让人卡住的选材。\n\n{rhythm}",
            f"## 为什么能爆\n\n{reading}\n\n[另一条长文]({urls[1]})跟着操作顺序给出落刀记号。",
            f"## 踩过的坑\n\n如果观众卡在选材，[材料帖]({urls[2]})的第一段比成品照更能解答那个问题。",
            f"## 你怎么照着做\n\n借[材料帖]({urls[2]})的选材问题，拍一版先摆成品，一版先摆板子，看评论问题落在哪一步。"
            "给初学者写一份报价，留 25 分钟练习下料。",
            "## 钱和品牌\n\n目前未确认收入来源。",
            "## 平台全景\n\n跟随主页看新作品。",
            "## 带走这三步\n\n1. 先画落刀线。\n2. 拍一遍选材。\n3. 读一周观众的问题再决定拍什么。",
            "## 附录" + scope_part,
        ))
        receipt, _ = self.report(folder, case.replace("\n\n" + rhythm, ""), "paired-original", *args)
        self.assertEqual(receipt["template_issues"], [])
        published = (self.tmp / "paired-original" / "报告.md").read_text()
        history = published.split("## 发生了什么", 1)[1].split("## 为什么能爆", 1)[0]
        self.assertEqual(history.count(rhythm), 1)
        self.assertIn(SERIES_FILE, receipt["source_files_sha256"])
        self.assertEqual(receipt["case_overview"]["work_count"], 3)
        self.assertEqual([row["published_at"][:10] for row in receipt["case_overview"]["work_series"]],
                         ["2026-01-12", "2026-01-13", "2026-01-14"])
        self.assertNotIn("main_posts", receipt["case_overview"])
        packet = self.tmp / "paired-original" / "依据"
        breakout = json.loads((packet / "单博主核验.json").read_text())["breakout"]
        self.assertEqual(breakout["reading_links"], [urls[0], urls[2], urls[1]])
        self.assertIn("| 50,000 | 7 | 400 | 8.00 |", "\n".join(breakout["rows"]))
        self.assertIn("| 1,000 | 7 | — | — |", "\n".join(breakout["rows"]))
        self.assertEqual(breakout["representative_rank"]["名次（1 为最高，相同数值并列）"], {"浏览": 1})
        reviewed = self.tmp / "full-text-comparison.json"
        reviewed.write_text(json.dumps({"comparison": {"post_ids": [works[0]["post_id"], works[2]["post_id"]]}}))
        receipt, prompt = self.report(folder, case.replace("「mark your first cut」", "「项目管理」"),
                                      "full-text-compared", *args, "--review", reviewed)
        self.assertEqual(receipt["template_issues"], [])
        self.assertIn('"representative_rank"', prompt)
        self.assertNotIn("| 同题原作 |", prompt)
        body, appendix = (self.tmp / "full-text-compared/报告.md").read_text().split("## 附录")
        self.assertIn("| 同形式原作 |", body)
        self.assertNotIn("| 同题原作 |", body)
        self.assertNotIn("最接近这个中位数的是", body)
        self.assertIn("最接近这个中位数的是", appendix)
        self.assertEqual(appendix.count("| 同题原作 |"), 1)
        self.assertEqual(breakout["bookmark_comparison"], [{
            "peer": urls[2], "total": "代表作收藏更多", "per_thousand_views": "代表作每千次浏览收藏更低",
        }])

        for work in works:
            work["post_id"] = work["url"].rsplit("/", 1)[1]
        write_csv(ledger, works)
        focal = works[0]["post_id"]
        timeline_rows = [
            ("710", "2025-12-17", "post", 100), ("711", "2025-12-29", "note", 200),
            ("712", "2026-01-05", "post", 300), ("713", "2026-01-11", "article", 12_000),
            (focal, "2026-01-12", "article", 90_000_000),
            ("714", "2026-01-12", "post", 800), ("715", "2026-01-19", "post", 900),
            ("716", "2026-01-27", "post", None), ("717", "2026-01-29", "note", 1000),
        ]
        timeline = {
            "account_url": profile, "account_id": "90000", "archive_url": "https://example.org/posts.json",
            "detail_url": "https://example.org/detail", "window": ["2025-12-15", "2026-02-15"],
            "observed_on": "2026-02-16", "timezone": "UTC",
            "posts": [{"id": pid, "published_at": day + "T" + ("13" if pid == "714" else "12") + ":00:00+00:00",
                       "url": f"{profile}/status/{pid}", "form": kind, "views": views}
                      for pid, day, kind, views in timeline_rows],
        }
        timeline_path = folder / TIMELINE_FILE
        timeline_path.write_text(json.dumps(timeline))
        series["career"] = {
            "source_url": "https://example.org/timeline",
            "annual_posts": [{"year": 2024, "posts": 49, "through": None},
                             {"year": 2025, "posts": 25, "through": None}],
            "followers": [{"date": "2024-02", "count": 143, "kind": "自述",
                           "url": "https://example.org/creator-history"}],
            "archive": {"url": "https://example.org/archive", "window": ["2024-01-01", "2026-01-15"],
                        "records": 63, "with_views": 5},
        }
        (folder / SERIES_FILE).write_text(json.dumps(series))
        rejected, _ = self.report(folder, answer, "thin-case-with-correct-data", *args)
        self.assertTrue(any("案例须按顺序交代" in issue for issue in rejected["template_issues"]))
        self.assertIn("原文齐备时，爆点正文须分别解释已核同形式作品的反差（最多四篇）", rejected["template_issues"])
        material = self.tmp / "account-resources.md"
        material.write_text(
            f"- 已核账号资源 经营｜[木工号]({profile}) · [手工课程目录](https://example.org/classes)　官网列出了选材课。\n"
            f"- 已核账号资源 其他渠道｜[木工号]({profile}) · [作者官网](https://example.org/)　官网列出了木工课程。\n"
            f"- 已核账号资源 历程｜[木工号]({profile}) · [早期访谈](https://example.org/interview)　曾从选材讲起。\n"
            "- 已核账号资源 其他渠道｜[其他账号](https://x.com/other)"
            " · [另一账号主页](https://example.org/other)　这条归属于别的账号。\n"
        )
        resource = f"- **经营来源**　[木工号]({profile}) · [手工课程目录](https://example.org/classes)　官网列出了选材课。"
        case_without_material = case
        course_summary = "- **怎么赚钱**　可以看[课程目录](https://example.org/classes)。"
        history_summary = "- **怎么长起来的**　曾从选材讲起。[早期访谈](https://example.org/interview)"
        case = case.replace("目前未确认收入来源。", "选板刚好也有后续付费课可看。"
                            f"[课程目录](https://example.org/classes) · [作者官网](https://example.org/)\n\n{resource}")
        case = case.replace("## 发生了什么", f"{course_summary}\n{history_summary}\n\n## 发生了什么")
        _, official_site, interview, _ = material.read_text().splitlines()
        case = case.replace("## 为什么能爆", f"{interview}\n\n## 为什么能爆")
        case = case.replace("跟随主页看新作品。", f"跟随主页看新作品。\n\n{official_site}")
        args_with_material = (*args, "--material", str(material))
        rejected, _ = self.report(folder, case.replace(resource, "课程目录待补。"),
                                  "case-with-unbound-business", *args_with_material)
        self.assertIn("「钱和品牌」缺少与目标账号对应的已核来源", rejected["template_issues"])
        for index, link in enumerate(("https://example.org/classes?other=1", "https://example.org/other")):
            wrong_link = case.replace("[课程目录](https://example.org/classes)", f"[课程目录]({link})")
            rejected, _ = self.report(folder, wrong_link, f"case-with-mismatched-business-link-{index}", *args_with_material)
            self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", rejected["template_issues"])
        shifted_link = case.replace("付费课可看。[课程目录](https://example.org/classes)", "付费课可看。").replace(
            "拍一版先摆成品", "[课程目录](https://example.org/classes)。拍一版先摆成品")
        rejected, _ = self.report(folder, shifted_link, "case-with-misplaced-business-link", *args_with_material)
        self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", rejected["template_issues"])
        wrong_summary = case.replace("- **怎么赚钱**", "- **主要做什么**")
        rejected, _ = self.report(folder, wrong_summary, "case-with-misplaced-summary-link", *args_with_material)
        self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", rejected["template_issues"])
        resource_draft = case.replace(resource, material.read_text().splitlines()[0])
        receipt, prompt = self.report(folder, resource_draft, "paired-timeline", *args_with_material)
        self.assertEqual(receipt["template_issues"], [])
        mixed_stats = resource_draft.replace("## 踩过的坑\n\n", "## 踩过的坑\n\n"
            "两个整月看的是累计浏览的中位数，前后等长窗口看整个窗口的浏览加起来有多少。\n\n")
        rejected, _ = self.report(folder, mixed_stats, "case-with-summed-window", *args_with_material)
        self.assertIn("整月和代表作前后的比较都看单帖累计浏览中位数，请删去将前后窗口解释为浏览总量的句子",
                      rejected["template_issues"])
        wrong_source = resource_draft.replace("[周统计](https://example.org/timeline)",
                                              "[周统计](https://example.org/other)")
        rejected, _ = self.report(folder, wrong_source, "case-with-unverified-rhythm-source", *args_with_material)
        self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", rejected["template_issues"])
        wrong_price = resource_draft.replace("报价，留 25 分钟练习下料。", "报价为 250 元。")
        rejected, _ = self.report(folder, wrong_price, "case-with-unverified-price", *args_with_material)
        self.assertIn("正文含没有对应已核证据行的公开或经营指标", rejected["template_issues"])
        self.assertIn(TIMELINE_FILE, receipt["source_files_sha256"])
        self.assertIn("timeline_history", prompt)
        self.assertIn("format_counts", prompt)
        self.assertNotIn("timeline_lead_finding", prompt)
        self.assertNotIn("next_month_views", prompt)
        output = self.tmp / "paired-timeline"
        statistics = json.loads((output / "依据/单博主核验.json").read_text())["post_timeline"]
        self.assertEqual(statistics["stats"]["main_posts"],
                         {"totals": [4, 4], "measured": [4, 3], "medians": [250, 900]})
        self.assertEqual(statistics["stats"]["non_articles"]["medians"], [200, 900])
        published = (output / "报告.md").read_text()
        self.assertEqual(published.split("\n\n")[1], case.split("\n\n")[1])
        self.assertIn("只算同期的其他主帖", statistics["lead"])
        self.assertNotIn("去掉代表作", published)
        for internal_phrase in ("已核账号资源", "周桶", "同批该形式", "做基线"):
            self.assertNotIn(internal_phrase, published)
        self.assertNotIn(statistics["lead"], prompt)
        self.assertIn(resource, published)
        history = published.split("## 发生了什么", 1)[1].split("## 为什么能爆", 1)[0]
        self.assertIn(statistics["lead"], history)
        self.assertIn("| 长文 | 1 | 0 |", history)
        self.assertIn("| 2024 | 49 |", history)
        self.assertIn("| 2024-02 | 143 | [自述](https://example.org/creator-history) |", history)
        self.assertIn("其中 5 条的浏览量大于零", published.split("## 附录", 1)[1])
        self.assertEqual(receipt["case_overview"]["representative"]["saves"], 400)
        self.assertIn(statistics["followup"], history)
        self.assertIn("条数不同", statistics["scope"][-1])
        title, body = case.split("\n\n", 1)
        with_lead = "\n\n".join((title, "去掉代表作，其他主帖的累计浏览中位数上升。", body))
        rejected, _ = self.report(folder, with_lead, "paired-timeline-native-lead", *args_with_material)
        self.assertIn("案例首段须先介绍账号及内容，浏览比较放在正文",
                      rejected["template_issues"])
        self.assertFalse((self.tmp / "paired-timeline-native-lead/报告.md").exists())
        for row in timeline["posts"][5:]:
            row["views"] = None
        incomplete = timeline_evidence(timeline, {"id": focal}, series)
        self.assertNotIn("lead", incomplete)
        timeline["posts"][0]["url"] = "https://x.com/another/status/710"
        timeline_path.write_text(json.dumps(timeline))
        with self.assertRaisesRegex(ValueError, "归属"):
            read_timeline(timeline_path, profile, "90000", lambda url: identify(url, source_key))
        timeline_path.unlink()

        wrong = case_without_material.replace(rhythm + "\n\n", "").replace("mark your first cut", "draw a blue line").replace(
            f"先看[示范]({urls[0]})。", f"先看[示范]({urls[1]})。")
        rejected, _ = self.report(folder, wrong, "split-original", *args)
        self.assertIn("导语首条原作须与爆点代表作一致", rejected["template_issues"])
        self.assertIn("爆点须就同一代表作引用可在原文核对的短语，并与一条已核全文的同形式作品对读",
                      rejected["template_issues"])
        forged_table = case_without_material.replace("## 为什么能爆\n\n", "## 为什么能爆\n\n| 作品 | 收藏 |\n| --- | --- |\n| 样本 | 999 |\n\n")
        rejected, _ = self.report(folder, forged_table, "model-owned-bookmark-table", *args)
        self.assertIn("爆点的数据表由程序填入，原稿只写原文和同类作品的对读", rejected["template_issues"])

        start, end = date(2026, 1, 9), date(2026, 1, 17)
        bars = "".join(f"<title>{start + timedelta(days=i)} ({count})</title>"
                       for i, count in enumerate([4, 0, 2, 4, 2, 0, 3, 0, 1]))
        daily_chart = f'<svg aria-label="创作者 9 天里每天发的主帖条数，最多一天 4 条。">{bars}</svg>'
        follower_chart = ('<svg aria-label="创作者 各平台粉丝随时间的变化">'
                          '<title>X 2026-01-12: 100 (自述)</title>'
                          '<title>X 2026-01-17: 1.2 万 (实测)</title>'
                          '<title>抖音 2026-01-17: 1.9 万 (实测)</title></svg>')
        source = "https://blewup.co/zh/cases/fixture/"
        html = f'<a href="{profile}">主页</a>' + (daily_chart + follower_chart) * 2
        daily_series = capture_blewup(html, source, profile, start, end, end)
        self.assertEqual(daily_series["total"], 16)
        with self.assertRaisesRegex(ValueError, "移动逐日"):
            capture_blewup(html.replace("2026-01-10 (0)", "2026-01-10 (1)", 1), source, profile, start, end, end)
        daily_path = folder / SERIES_FILE
        daily_path.write_text(json.dumps(daily_series))
        daily_scope = posting_evidence(daily_series, date(2026, 1, 12))["scope"]
        daily_draft = case_without_material.replace(rhythm + "\n\n", "").replace(
            "[周统计](https://example.org/timeline)", ""
        ).replace(scope.split("\n\n")[1], daily_scope).replace(
            "## 发生了什么\n\n", f"## 发生了什么\n\n[逐日图]({source})能看到发帖次数。\n\n"
        )
        receipt, prompt = self.report(folder, daily_draft, "daily-cadence-and-follower-points", *args)
        self.assertEqual(receipt["template_issues"], [])
        self.assertIn('"daily_cadence_added_on_save": true', prompt)
        published = (self.tmp / "daily-cadence-and-follower-points/报告.md").read_text()
        history = published.split("## 发生了什么", 1)[1].split("## 为什么能爆", 1)[0]
        self.assertIn("往前 3 天发了 6 条主帖，有 2 天发帖", history)
        self.assertIn("往后 3 天发了 5 条，有 2 天发帖", history)
        self.assertLess(history.index("先摆成品"), history.index("**粉丝快照**"))
        self.assertIn(f"| 2026-01-12 | 100 | [第三方转引自述]({source}) |", history)
        self.assertIn(f"| 2026-01-17 | 约 12,000 | [第三方统计]({source}) |", history)
        self.assertNotIn("19,000", history)
        for name, shifted in (
            ("unverified-daily-citation", daily_draft.replace(f"[逐日图]({source})", "[逐日图](https://example.org/other)")),
            ("misplaced-daily-citation", daily_draft.replace(f"[逐日图]({source})能看到发帖次数。\n\n", "").replace(
                "拍一版先摆成品", f"[逐日图]({source})。拍一版先摆成品")),
        ):
            rejected, _ = self.report(folder, shifted, name, *args)
            self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", rejected["template_issues"])
        daily_series["days"][1]["count"] = 5
        daily_path.write_text(json.dumps(daily_series))
        with self.assertRaisesRegex(ValueError, "周计数"):
            read_series(daily_path, profile, lambda url: identify(url, source_key))

        series["weeks"].pop(2)
        (folder / SERIES_FILE).write_text(json.dumps(series))
        with self.assertRaisesRegex(ValueError, "每周连续"):
            read_series(folder / SERIES_FILE, profile, lambda url: identify(url, source_key))

    def test_five_platforms_use_same_template_with_expected_fields(self):
        for platform in FIXTURES:
            with self.subTest(platform=platform):
                folder, profile, urls, _, work_rows = self.fixture(platform)
                answer = self.distill_answer(urls, work_rows)
                receipt, prompt = self.report(folder, answer, f"{platform}-result", "--platform", platform,
                                              "--account", profile, "--niche", "木工")
                self.assertEqual(receipt["template_issues"], [])
                self.assertEqual(receipt["report_template"], DISTILL_TEMPLATE_NAME)
                self.assertEqual(receipt["report_template_sha256"],
                                 sha256((ROOT / "prompts" / DISTILL_TEMPLATE_NAME).read_bytes()).hexdigest())
                self.assertEqual(receipt["native_report_sha256"], sha256(answer.encode()).hexdigest())
                prompt07 = (ROOT / "prompts/07-五平台单博主采集.md").read_bytes()
                self.assertEqual(receipt["intake"]["collection_prompt_sha256"], sha256(prompt07).hexdigest())
                self.assertEqual(receipt["source_files_sha256"]["全部已取条目.csv"],
                                 sha256((folder / "全部已取条目.csv").read_bytes()).hexdigest())
                self.assertIn("<本次博主案例与爆点写法>", prompt)
                self.assertNotIn("<十一项研究底稿>", prompt)
                self.assertNotIn("## 重点作品与公开表现\n", prompt)
                self.assertIn(BREAKOUT_SLOT, prompt)
                if platform == "B站":
                    missing = answer.split("## 附录",1)[0] + "## 附录\n\n有样本。"
                    receipt, _ = self.report(folder, missing, "missing-metrics", "--account", profile, "--niche", "木工")
                    self.assertIn("文末数据范围缺少已核窗口或字段覆盖", receipt["template_issues"])

    def test_account_analysis_compares_works_and_covers_known_categories_without_external_sources(self):
        folder, profile, urls, _, work_rows = self.fixture("B站")
        review = folder / "review.json"
        review.write_text(json.dumps({
            "comparison": {"post_ids": ["1", "3"]},
            "groups": {"1": "做杯垫", "3": "做杯垫", "2": "工具用法"},
        }), encoding="utf-8")
        options = ("--account", profile, "--niche", "木工", "--review", review)
        account_note = f"[讲做法]({urls[1]})也会单独演示工具怎么拿。"
        next_heading = "## 你怎么照着做"
        comparison_table = (
            "| 同题原作 | 发布日期 | 播放 | 点赞 |\n| --- | --- | ---: | ---: |\n"
            f"| [给出结果]({urls[0]}) | 2026-01-01 | 50,000 | 7 |\n"
            f"| [补材料]({urls[2]}) | 2026-01-03 | 2,000 | 7 |"
        )
        answer = self.distill_answer(urls, work_rows).replace(
            next_heading, f"{account_note}\n\n{comparison_table}\n\n{next_heading}"
        )
        receipt, _ = self.report(folder, answer, "account-analysis", *options)
        self.assertEqual(receipt["template_issues"], [])

        inline_table = answer.replace(comparison_table, "").replace(
            "## 踩过的坑", comparison_table + "\n\n## 踩过的坑", 1
        )
        receipt, _ = self.report(folder, inline_table, "comparison-next-to-original", *options)
        self.assertEqual(receipt["template_issues"], [])
        forged_table = inline_table.replace(" | 50,000 | 7 |", " | 90,000 | 7 |", 1)
        receipt, _ = self.report(folder, forged_table, "forged-comparison", *options)
        self.assertIn("爆点的数据表由程序填入，原稿只写原文和同类作品的对读", receipt["template_issues"])

        variants = (
            ("appendix-only-table", answer.replace(comparison_table, "") + f"\n{comparison_table}\n",
             "已核对照表须完整放在相应的正文解释旁"),
            ("split-comparison", answer.replace(f"后来[补材料]({urls[2]})讲怎么选料", "后来补了选料")
             .replace(f"[补材料]({urls[2]})先摆", f"\n\n## 怎样选板\n\n[补材料]({urls[2]})先摆", 1),
             "正文缺少同节的已核作品对照"),
        )
        for name, draft, issue in variants:
            with self.subTest(name=name):
                receipt, _ = self.report(folder, draft, name, *options)
                self.assertIn(issue, receipt["template_issues"])

    def test_account_cites_checked_work_reference_with_its_own_original(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        material = folder / "material.md"
        lesson = "https://example.com/wood/cup"
        archive = "https://example.com/wood/archive"
        material.write_text(
            f"- 已核原作资料｜[杯垫]({urls[0]}) · [施工图]({lesson})　施工图于 2025-12-30 发布。\n"
            f"- 已核采集来源｜[主页]({profile}) · [采集索引]({archive})\n",
            encoding="utf-8",
        )
        default = self.distill_answer(urls, rows)
        answer = default.replace("先摆成品，", f"先摆成品，配有 2025-12-30 发布的[施工图]({lesson})。\n\n").rstrip() + (
            f"\n\n数据来自[采集索引]({archive})。\n"
        )
        options = ("--account", profile, "--niche", "木工", "--material", material)
        receipt, _ = self.report(folder, answer, "supporting-source", *options)
        self.assertEqual(receipt["template_issues"], [])
        for name, draft in (
            ("wrong-reference-date", answer.replace("2025-12-30", "2025-12-29")),
            ("missing-reference-link", answer.replace(f"[施工图]({lesson})", "施工图")),
        ):
            with self.subTest(name=name):
                receipt, _ = self.report(folder, draft, name, *options)
                self.assertIn("作品旁的日期与实际发布或快照日期不符", receipt["template_issues"])
        wrong = default.replace("初学者有时还认不出对应的配件。",
                                f"[选料]({urls[2]})可以看[施工图]({lesson})和[采集索引]({archive})。")
        receipt, _ = self.report(folder, wrong, "misplaced-supporting-source", *options)
        self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", receipt["template_issues"])

    def test_verified_public_series_can_support_the_story_in_several_sections(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        series = f"{profile}/lists/41?type=season"
        intake = {"target": "90000", "platform": "B站", "profiles": [], "source_dir": str(folder),
                  "account_url": profile, "niche": "木工", "collected_at": "2026-01-06"}
        record = {"posts": list(load_posts(folder).values()), "comments": []}
        basis = accept_evidence(record, intake, {}, metric_value, window_status, source_key,
                                METRIC_NAMES, distill=True)
        basis["external_rows"] = []
        basis["catalog"]["channels"] = [{"url": series, "name": "杯垫系列"}]
        answer = self.distill_answer(urls, rows)
        claim = f"[杯垫系列]({series})按制作顺序排列。"
        failure = "正文引用了未经确认归属或与本题无关的作品及外部来源"
        missing_role = "平台全景缺少可点开的已核栏目及各自的观看入口"
        platform = answer.replace("## 平台全景\n\n", f"## 平台全景\n\n{claim}\n\n")
        self.assertNotIn(missing_role, user_report_issues(platform, basis, intake, record, source_key))
        bare_link = platform.replace(claim, f"[杯垫系列]({series})")
        self.assertIn(missing_role, user_report_issues(bare_link, basis, intake, record, source_key))
        for heading in ("摘要", "发生了什么", "为什么能爆", "平台全景", "带走这三步"):
            with self.subTest(heading=heading):
                draft = answer.replace(f"## {heading}\n\n", f"## {heading}\n\n{claim}\n\n")
                self.assertNotEqual(answer, draft)
                self.assertNotIn(failure, user_report_issues(draft, basis, intake, record, source_key))
                for unknown in (series.replace("/41?", "/42?"), series.replace("=season", "=series")):
                    self.assertIn(failure, user_report_issues(draft.replace(series, unknown), basis, intake,
                                                             record, source_key))

    def test_author_about_link_can_explain_growth_in_the_summary(self):
        folder, profile, urls, _, rows = self.fixture("YouTube")
        about = "https://www.example.org/about"
        material = folder / "material.md"
        source = f"[目标主页]({profile}) · [作者官网]({about})。"
        material.write_text(f"- 已核账号资源 其他渠道｜{source}\n")
        base = self.distill_answer(urls, rows).replace("## 带走这三步", f"- **其他渠道来源**　{source}\n\n## 带走这三步")
        claim = f"- **怎么长起来的**　作者在[关于页]({about})介绍了早期经历。"
        args = ("--account", profile, "--niche", "木工", "--material", material)
        receipt, _ = self.report(folder, base.replace("## 发生了什么", claim + "\n\n## 发生了什么"),
                                 "growth-about", *args)
        self.assertEqual(receipt["template_issues"], [])
        off_topic = base.replace("## 平台全景", claim + "\n\n## 平台全景")
        receipt, _ = self.report(folder, off_topic, "about-outside-history", *args)
        self.assertIn("正文引用了未经确认归属或与本题无关的作品及外部来源", receipt["template_issues"])

    def test_reviewed_comment_group_supplies_examples_without_enforcing_the_label(self):
        folder, profile, urls, _, work_rows = self.fixture("B站")
        write_csv(folder / "评论样本.csv", [
            dict(post_id=1, comment_id=101, post_url=urls[0], text="家里没电锯能做吗？", sample_method="测试首屏"),
            dict(post_id=2, comment_id=102, post_url=urls[1], text="我用手锯试过。", sample_method="测试首屏"),
        ])
        review = folder / "review.json"
        review.write_text(json.dumps({"comment_themes": [{"label": "家用工具", "references": [
            {"post_id": "1", "comment_id": "101"}, {"post_id": "2", "comment_id": "102"},
        ]}]}), encoding="utf-8")
        scope = "读到 2 条作品下的 2 条评论正文，仅覆盖所取样本。"
        quote = f"- 「家里没电锯能做吗？」[原评论]({urls[0]}#reply101)"
        answer = self.distill_answer(urls, work_rows, scope=scope).replace(
            "## 你怎么照着做", f"{quote}\n\n## 你怎么照着做"
        )
        options = ("--account", profile, "--niche", "木工", "--review", review)
        receipt, prompt = self.report(folder, answer, "specific-comment", *options)
        self.assertEqual(receipt["template_issues"], [])
        basis = json.loads((self.tmp / "specific-comment/依据/单博主核验.json").read_text())
        self.assertIn(quote, basis["comment_rows"])
        self.assertIn("家用工具", prompt)
        self.assertNotIn("不同作品下都有人问", prompt)
        receipt, _ = self.report(folder, answer.replace(quote, "**不同作品下都有人问** 家用工具。"),
                                 "copied-comment-label", *options)
        self.assertIn("评论须说明具体问了什么，不能照搬备稿归类标签", receipt["template_issues"])

    def test_external_breakdown_is_bound_to_the_reviewed_original_in_saved_report(self):
        folder, profile, urls, _, work_rows = self.fixture("YouTube")
        moment = urls[0] + "&t=2"
        external = "https://www.youtube.com/watch?v=example0123&t=299"
        observation = "外部拆解者说，先展示作品能交代目标。同一秒点可以看到成品先出场。"
        row = f"{observation} [拆解者 04:59]({external}) · [对应原片]({moment})"
        review = {
            "moments": [{"post_id": "1", "seconds": 2, "kind": "公开转写",
                         "observation": "口播先说今天的成品。", "url": moment}],
            "breakdowns": [{"url": external, "credit": "拆解者 04:59",
                            "observation": observation, "original_moment": moment}],
        }
        path = folder / "review.json"
        path.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
        options = ("--account", profile, "--niche", "木工", "--review", path)
        answer = self.distill_answer(urls, work_rows, rank="观看").replace(
            "## 你怎么照着做", f"{row}\n\n- [原片 00:02]({moment}) · 口播先说今天的成品。\n\n## 你怎么照着做"
        )
        receipt, prompt = self.report(folder, answer, "external-linked", *options)
        self.assertEqual(receipt["template_issues"], [])
        self.assertIn(row, prompt)
        for name, changed in (("omitted", answer.replace(f"{row}\n\n", "")),
                              ("wrong-time", answer.replace("t=299", "t=298"))):
            with self.subTest(name=name):
                receipt, _ = self.report(folder, changed, name, *options)
                self.assertTrue(any("须在相关发现处保留" in issue for issue in receipt["template_issues"]))
        basis = json.loads((self.tmp / "external-linked/依据/单博主核验.json").read_text(encoding="utf-8"))
        review["breakdowns"][0]["original_moment"] = urls[3] + "&t=2"
        with self.assertRaisesRegex(ValueError, "已核原片秒点"):
            breakdown_rows(review, basis, source_key)

    def test_verified_peer_can_be_used_where_it_changes_the_comparison(self):
        folder, profile, urls, _, work_rows = self.fixture("B站")
        peer_profile = "https://space.bilibili.com/90123"
        peer_work = "https://www.bilibili.com/video/BV1w4411D7ZL/"
        peer_row = f"- 这条先示范成品，累计约 2 万播放。[主页]({peer_profile}) · [原作]({peer_work})。"
        material = folder / "核实同行.md"
        material.write_text(peer_row + "\n")
        answer = self.distill_answer(urls, work_rows) + f"\n{peer_row}\n"
        args = ("--account", profile, "--niche", "木工", "--material", material)
        receipt, _ = self.report(folder, answer, "niche", *args)
        self.assertEqual(receipt["template_issues"], [])
        self.assertEqual(receipt["public_search"], {"actions": 0, "result_urls": []})
        for name, draft in (
            ("unseen", answer.replace(peer_work, "https://www.bilibili.com/video/BV1Mcuz6EEHG/")),
            ("insecure", answer.replace(peer_work, peer_work.replace("https://", "http://"))),
            ("wrong-author", answer.replace(peer_profile, profile)),
            ("work-only", answer.replace(f"[主页]({peer_profile}) · ", "")),
            ("unselected-work", answer + f"\n[看这个项目]({urls[3]})。\n"),
        ):
            with self.subTest(name=name):
                rejected, _ = self.report(folder, draft, name, *args)
                self.assertRegex(" ".join(rejected["template_issues"]), "未经确认归属|非公开原作链接")

    def test_verified_peer_moment_can_be_selected_without_forcing_it_into_the_report(self):
        folder, profile, urls, _, work_rows = self.fixture("B站")
        write_csv(folder / "账号.csv", [
            dict(account_id=90000, profile_url=profile, name="测试账号", platform="B站"),
            dict(account_id=90001, profile_url="https://space.bilibili.com/90001", name="测试同行", platform="B站"),
        ])
        moment = urls[3] + "?t=2"
        review = folder / "review.json"
        review.write_text(json.dumps({"peer_work": "4", "moments": [
            {"post_id": "4", "seconds": 2, "kind": "画面", "observation": "成品放在桌上", "url": moment},
        ]}), encoding="utf-8")
        base = self.distill_answer(urls, work_rows)
        receipt, _ = self.report(folder, base, "peer-moment-omitted", "--account", profile, "--niche", "木工",
                                 "--review", review)
        self.assertEqual(receipt["template_issues"], [])
        row = f"- [原片 00:02]({moment}) · 成品放在桌上"
        receipt, _ = self.report(folder, base.replace("## 你怎么照着做", f"{row}\n\n## 你怎么照着做"),
                                 "peer-moment-used", "--account", profile, "--niche", "木工", "--review", review)
        self.assertEqual(receipt["template_issues"], [])

    def test_douyin_search_landing_does_not_become_an_approved_peer(self):
        folder, profile, urls, _, work_rows = self.fixture("抖音")
        peer_profile = "https://www.douyin.com/user/example"
        landing = "https://www.douyin.com/shipin/7302064234857302068"
        row = f"- [主页]({peer_profile}) · [原作]({landing})。"
        material = folder / "待核.md"
        material.write_text(row + "\n")
        answer = self.distill_answer(urls, work_rows, rank="点赞") + f"\n{row}\n"
        receipt, _ = self.report(folder, answer, "landing", "--account", profile, "--niche", "木工",
                                 "--material", material, search_urls=(landing,))
        reasons = " ".join(receipt["template_issues"])
        self.assertIn("未经确认归属", reasons)
        self.assertIn("未授权的在线检索", reasons)

    def test_sample_count_is_not_a_play_total_when_the_metric_is_missing(self):
        folder, profile, urls, _, work_rows = self.fixture("抖音")
        answer = self.distill_answer(urls, work_rows, rank="点赞") + "\n播放量 3 条均为「—」，可比较公开互动。\n"
        args = ("--account", profile, "--niche", "剪辑")
        receipt, _ = self.report(folder, answer, "missing-views", *args)
        self.assertEqual(receipt["template_issues"], [])
        for name, invalid in (
            ("wrong-sample-count", answer.replace("播放量 3 条", "播放量 4 条")),
            ("unsupported-plays", answer.replace("可比较公开互动", "播放量共 20 万")),
            ("missing-plays-filled-with-zero", answer.replace("可比较公开互动", "播放量共 0 次")),
            ("unsupported-conversion", answer + "\n转化率为 12%。\n"),
        ):
            rejected, _ = self.report(folder, invalid, name, *args)
            self.assertIn("正文含没有对应已核证据行的公开或经营指标", rejected["template_issues"])

    def test_douyin_ranking_displays_the_title_and_keeps_tag_only_captions(self):
        folder, profile, urls, _, rows = self.fixture("抖音")
        path = folder / "全部已取条目.csv"
        with path.open() as handle:
            posts = list(csv.DictReader(handle))
        posts[0]["title"] = "给出结果 #零基础学剪辑 #剪辑教程 #剪辑技巧 #剪映电脑版"
        posts[1]["title"] = "#旅行 #剪映"
        rows[1] = rows[1].replace("讲做法", "#旅行 #剪映")
        write_csv(path, posts)
        receipt, _ = self.report(folder, self.distill_answer(urls, rows, rank="点赞"),
                                 "caption", "--account", profile, "--niche", "剪辑")
        self.assertEqual(receipt["template_issues"], [])
        evidence = json.loads((self.tmp / "caption/依据/报告证据.json").read_text())
        self.assertIn(posts[0]["title"], [post["title"] for post in evidence["posts"]])

    def test_question_echo_is_rejected_before_saving(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        answer = self.distill_answer(urls, rows).replace("这个账号讲木工入门，拿做好的东西告诉新手今天能学会什么。", "请分析这个账号的栏目")
        receipt, _ = self.report(folder, answer, "echo", "--account", profile, "--niche", "木工")
        self.assertIn("开头缺少账号介绍与可用原作核对的发现", receipt["template_issues"])

    def test_bilibili_rejects_unsupported_audience_and_cross_channel_inferences(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        answer = self.distill_answer(urls, rows)
        bad = answer.replace("目前公开材料未确认经营入口。", (
            f"[给出结果]({urls[0]})的简介写着「所有视频首发在微博或微信公众号」，"
            "说明它把 B 站当主阵地、把其它平台当分发口。"
        )).replace("初学者有时还认不出对应的配件。", (
            "这也是为什么长集的收藏与投币会更集中——观众愿意留一条以后照着做的参考。"
        ))
        rejected, _ = self.report(folder, bad, "inferred", "--account", profile, "--niche", "木工")
        self.assertIn("跨平台主次和分发关系须有已核渠道来源，原作简介的首发自述须归给作者",
                      rejected["template_issues"])
        self.assertIn("不能仅用互动计数推断观众动机，请分开陈述计数与可核留言",
                      rejected["template_issues"])
        bounded = answer.replace("初学者有时还认不出对应的配件。",
                                 "可用收藏做对照，观众为何收藏仍待确认。").replace(
            "目前公开材料未确认经营入口。",
            f"[给出结果]({urls[0]})的旧简介里作者说会在微博和公众号首发，这是当时的自述。"
            "跨平台的实际发布时间没有核到，因此不判断主阵地和分发关系。",
        )
        wrong_role = answer.replace("目前可以沿主页找新的入门作品。", f"主渠道是[B站主页]({profile})。")
        rejected, _ = self.report(folder, wrong_role, "main-channel", "--account", profile, "--niche", "木工")
        self.assertIn("跨平台主次和分发关系须有已核渠道来源，原作简介的首发自述须归给作者",
                      rejected["template_issues"])
        accepted, _ = self.report(folder, bounded,
                                  "bounded", "--account", profile, "--niche", "木工")
        self.assertEqual(accepted["template_issues"], [])
        no_order = bounded.replace("因此不判断主阵地和分发关系。", "所以这里不判断主阵地或分发顺序。")
        accepted, _ = self.report(folder, no_order, "bounded-order", "--account", profile, "--niche", "木工")
        self.assertEqual(accepted["template_issues"], [])
        mixed = no_order.replace("分发顺序。", "分发顺序。B 站实际还是账号的主渠道。")
        rejected, _ = self.report(folder, mixed, "bounded-and-asserted", "--account", profile, "--niche", "木工")
        self.assertIn("跨平台主次和分发关系须有已核渠道来源，原作简介的首发自述须归给作者",
                      rejected["template_issues"])

    def test_distill_rank_keeps_video_and_note_separate(self):
        folder, profile, urls, _, rows = self.fixture("抖音")
        path = folder / "全部已取条目.csv"
        with path.open() as handle:
            posts = list(csv.DictReader(handle))
        posts[2].update(type="note", likes=999)
        write_csv(path, posts)
        answer = self.distill_answer(urls, rows[:2], scope="样本含2 条视频、1 条图文。", rank="点赞")
        receipt, _ = self.report(folder, answer, "mixed", "--account", profile, "--niche", "木工")
        self.assertEqual(receipt["template_issues"], [])
        basis = json.loads((self.tmp / "mixed/依据/单博主核验.json").read_text())
        self.assertEqual(basis["ranked_work_rows"], rows[:2])

    def test_live_does_not_accept_a_frozen_source_or_manual_review(self):
        folder, profile, _, review, _ = self.fixture("B站", with_review=True)
        for i, args in enumerate(([folder], ["--review", review], ["--discovery", review])):
            target = self.tmp / f"live-{i}"
            result = subprocess.run([sys.executable, str(ROOT / "agent.py"), "report", "--account", profile,
                                     "--niche", "木工", "--live", "--output", str(target), *map(str, args)],
                                    text=True, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--live", result.stderr)
            self.assertFalse((target / "报告.md").exists())

    def test_douyin_incomplete_list_cannot_close_the_window(self):
        entry = {"aweme_id": "123", "author": {"sec_uid": "creator"}, "create_time": 1700000000}
        for body in ({}, {"status_code": 0, "has_more": 1, "aweme_list": []},
                     {"status_code": 0, "has_more": 1, "aweme_list": [entry], "max_cursor": 0}):
            receipt = {"window_beijing": ["2026-10-21", "2026-11-19"], "window_complete": False, "pages": []}
            asyncio.run(author_pages(None, [("0", 200, body)], "creator", receipt))
            self.assertFalse(receipt["window_complete"])
            self.assertTrue(receipt["pages"][0]["stop"])

    def test_douyin_discovery_reads_public_work_paths_independently_of_tracking_query(self):
        pid = "7463832406861139209"
        for link in (f"https://www.douyin.com/video/{pid}?source=ref", f"https://douyin.com/note/{pid}",
                     f"https://jingxuan.douyin.com/m/video/{pid}"):
            self.assertEqual(original_post_id(link), pid)
        for link in (f"https://www.douyin.com.example/video/{pid}", f"https://www.douyin.com/user/{pid}",
                     f"https://www.douyin.com/shipin/{pid}", f"https://example.org/?video={pid}"):
            self.assertIsNone(original_post_id(link))

    def test_featured_work_requires_exact_creator_work_and_date(self):
        pid = "7709097862017902971"
        data = {"author_id": 104081752179, "gid": pid, "title": "补胎", "published": "1794915120"}
        now = datetime.fromisoformat("2026-11-19T21:00:00+08:00")
        row = featured_row(data, pid, "104081752179", now)
        self.assertEqual(row["within_30_days"], "true")
        self.assertEqual(source_key(row["url"]), source_key(f"https://www.douyin.com/video/{pid}"))
        self.assertIsNone(row["likes"])
        for change in ({"author_id": 100}, {"gid": str(int(pid) + 1)}, {"published": None}):
            self.assertIsNone(featured_row({**data, **change}, pid, "104081752179", now))

    def test_douyin_review_uses_verified_frames_and_comments(self):
        source = self.tmp / "采集"
        frame = source / "原片画格" / "11-1s.jpg"
        frame.parent.mkdir(parents=True)
        frame.write_bytes(b"fixture for frame hash")
        posts = {
            pid: {"post_id": pid, "url": f"https://www.douyin.com/video/{pid}", "type": "video",
                  "topics": "", "title": f"#孔雀鱼繁殖 {caption}", "published_at": "2026-11-01",
                  "duration_seconds": "12", "likes": likes, "saves": 0}
            for pid, caption, likes in (("11", "找刚出生的小鱼", 3), ("12", "看小鱼躲在水草里", 6))
        }
        comparison = compare(list(posts.values()))
        self.assertEqual(comparison["post_ids"], ["12", "11"])
        intake = {"source_dir": str(source), "collected_at": "2026-11-19", "scope": "公开样本"}
        review = {"comparison": comparison, "frames": [{"post_id": "11", "seconds": 1,
                  "frame": "原片画格/11-1s.jpg", "sha256": sha256(frame.read_bytes()).hexdigest()}]}
        comments = {("11", "1"): {"text": "这些小鱼都躲在什么地方？"},
                    ("12", "2"): {"text": "你一般在几点看见小鱼？"}}
        sections = {name: [] for name in (DATA_SECTION, FEEDBACK_SECTION, WORKS_SECTION)}
        metric = lambda value: value if type(value) is int else None
        frames = public_review(intake, review, posts, comments, metric, sections)
        self.assertIn(frames[0]["embed"], sections[WORKS_SECTION])
        self.assertIn("| 6 | — | 0 | — |", sections[WORKS_SECTION][3])
        self.assertIn("你一般在几点看见小鱼？」[原作评论区](https://www.douyin.com/video/12)",
                      sections[FEEDBACK_SECTION][0])
        self.assertIn("2026-11-19 累计快照", "\n".join(sections[DATA_SECTION]))
        single_post_comments = {key: value for key, value in comments.items() if key[0] == "11"}
        distill_sections = {name: [] for name in sections}
        public_review(intake, review, posts, single_post_comments, metric, distill_sections, distill=True)
        self.assertIn("这些小鱼都躲在什么地方？", distill_sections[FEEDBACK_SECTION][0])
        self.assertIn(frames[0]["embed"], distill_sections[WORKS_SECTION])
        frame.write_bytes(b"changed frame")
        with self.assertRaisesRegex(ValueError, "与回执不一致"):
            public_review(intake, review, posts, comments, metric, sections)

    def test_saved_evidence_stays_in_its_own_section(self):
        folder, profile, urls, review, work_rows = self.fixture("B站", with_review=True)
        good = self.single_answer("B站", profile, urls, review, work_rows)
        good = good.replace(f"[账号主页]({profile})\n\n", f"[账号主页]({profile})  \n")
        work_heading = "### 这些作品各有什么可学\n\n"
        good = good.replace(work_heading, work_heading + "以下播放量为 2026 年 11 月 19 日的累计值。\n\n")
        for row in work_rows:
            good = good.replace(row + "\n", row + "  \n")
        good = good.replace("仅测试首屏。\n", "仅测试首屏。这里仅分析可读到的反馈。\n")
        good += """
**标题** 杯垫
**时长** 45 秒
**准备** 手机、支架、木板。
**机位与站位** 桌边。
**素材清单** 木板。

| 0–45 秒 | 木板 | 杯垫 |

**怎么分组** 随机。
**怎么判分** 看懂。
**怎么决定** 比较。
"""
        args = ("--account", profile, "--niche", "木工", "--review", review, "--shooting-sheet")
        self.assertEqual(self.report(folder, good, "good", *args)[0]["template_issues"], [])
        variants = {
            "old-layout": ("# 测试\n\n## 这个博主做什么\n有样本\n\n## 哪条跑出来了，差在哪\n有对照\n"
                           "\n## 同量级看谁，观众怎么说\n有评论\n\n## 下一期只试一件事\n有实验\n",
                           "两个固定部分"),
            "swapped": (good.replace("## 一、这位博主有哪些做法值得看", "## 二、你可以怎么做", 1), "两个固定部分"),
            "no-action": (good.split("### 可以直接用的稿子")[0], "小节与固定模板不符"),
            "missing-module": (good.replace("### 还有哪些拍法值得借\n\n成品特写，接一个做法。\n\n", ""),
                               "小节与固定模板不符"),
            "single-idea": (good.replace("\n2. 怎样画切线？\n3. 怎么把毛边磨平？", ""),
                            "缺少基于已有素材的编号候选清单"),
            "wrong-rank": (good.replace(work_rows[0], "占位").replace(work_rows[1], work_rows[0]).replace("占位", work_rows[1]),
                           "样本前十行"),
            "bare-ranking": (good.replace("  **可以学** 第一镜把成品放上桌。\n", ""), "缺少自己的可借鉴做法"),
            "old-gap-label": (good.replace("  **可以学** 并排摆两种材料。", "  **可以学** 并排摆两种材料。\n"
                                           "  **证据缺口** 已核标题，缺原片画面。"), "逐条标证据缺口"),
            "missing-task": (good.replace("**本次任务** 请分析这个账号的栏目", ""), "未写明本次研究任务"),
            "misplaced-moment": (good.replace("  - [原片", "- [原片"), "已核片内证据没有放在该条下面"),
            "missing-input": (good.replace(profile, "https://space.bilibili.com/90001"), "未写明本次平台、赛道和账号主页"),
            "missing-deliverable": (good.replace("**你会拿到**", "这是一份报告"), "开头需明确输入和实际交付物"),
            "wrong-numeric": (good.replace("约 5.0 万 次播放", "约 50.0 万 次播放"), "脱离原作证据行"),
            "wrong-moment": (good.replace("测试画面显示木板", "测试画面显示玻璃"), "片内秒点与已核观察文字"),
            "dropped-comment": (good.replace(f"- 「用什么板子？」[原评论]({urls[1]}#reply102)",
                                             "已核评论。"), "跨帖问题或反例未进入正文"),
        }
        for name, (draft, reason) in variants.items():
            with self.subTest(name=name):
                issues = self.report(folder, draft, name, *args)[0]["template_issues"]
                self.assertIn(reason, " ".join(issues))

    def test_public_comparison_uses_the_selected_pair_for_both_timestamps_and_report(self):
        folder, profile, urls, _, _ = self.fixture("B站")
        record = {"posts": list(load_posts(folder).values()), "comments": []}
        intake = {"target": "90000", "platform": "B站", "profiles": [], "source_dir": str(folder),
                  "account_url": profile, "niche": "木工", "collected_at": "2026-01-06", "scope": "三条测试投稿"}
        moments = [{"post_id": str(i), "seconds": second, "url": f"{urls[i-1]}?t={second}",
                    "kind": "作者字幕", "observation": "交代尺寸"} for i in (2, 3) for second in (1, 8)]
        for points, both_observed in [(moments, True), (moments[:-1], False)]:
            with self.subTest(both_observed=both_observed):
                review = {"comparison": {"post_ids": ["2", "3"]}, "moments": points}
                basis = accept_evidence(record, intake, review, metric_value, window_status, source_key,
                                        METRIC_NAMES, distill=True)
                self.assertEqual([post["url"] for post in basis["comparison_sample"]], urls[1:3])
                self.assertEqual(basis["moment_pair"], both_observed)
        basis = accept_evidence(record, intake, {"comparison": {"post_ids": ["1", "2", "3"]}},
                                metric_value, window_status, source_key, METRIC_NAMES, distill=True)
        self.assertEqual([post["url"] for post in basis["comparison_sample"]], urls[:3])
        self.assertEqual(basis["analysis_comparison_links"], urls[:3])
        self.assertEqual(sum(row.startswith("| [") for row in basis["required_rows"]["代表作品怎么讲"]), 3)

        for field, value in [("collected_at", "2026-01-20"), ("type", "note")]:
            with self.subTest(field=field):
                mixed = [{**post, field: value} if post["post_id"] == "3" else post for post in record["posts"]]
                basis = accept_evidence({**record, "posts": mixed}, intake,
                                        {"comparison": {"post_ids": ["1", "2", "3"]}},
                                        metric_value, window_status, source_key, METRIC_NAMES, distill=True)
                self.assertEqual(basis["analysis_comparison_links"], urls[:3])
                self.assertFalse(any(row.startswith("| 同题原作")
                                     for row in basis["required_rows"].get("代表作品怎么讲", [])))

    def test_original_time_requires_the_matching_work_in_each_paragraph(self):
        folder, profile, urls, _, rows = self.fixture("B站")
        record = {"posts": list(load_posts(folder).values()), "comments": []}
        readings = {str(index): {"kind": "公开音轨转写", "duration_seconds": 600, "segments": [
            {"start": 62, "end": 68, "text": "先交代用料"},
            {"start": 483, "end": 585, "text": "最后展示成品"},
        ]} for index in (1, 3)}
        intake = {"target": "90000", "platform": "B站", "profiles": [], "source_dir": str(folder),
                  "account_url": profile, "niche": "木工", "collected_at": "2026-01-06", "scope": "三条测试投稿",
                  "original_readings": readings}
        basis = accept_evidence(record, intake, {"comparison": {"post_ids": ["1", "3"]}},
                                metric_value, window_status, source_key, METRIC_NAMES, distill=True)
        basis["external_rows"] = []
        self.assertEqual(basis["same_topic_reading"], [urls[0], urls[2]])
        paragraphs = [
            f"[给出结果]({urls[0]})在第 1 分钟交代用料，第 8 分钟展示做完的样子。",
            f"[补材料]({urls[2]})在第 1 分钟谈选料，第 8 分钟摆出做好后的两种成品。",
        ]
        answer = self.distill_answer(urls, rows).replace(BREAKOUT_SLOT, BREAKOUT_SLOT + "\n\n" + "\n\n".join(paragraphs))
        for draft, expected in [
            (answer, []),
            (answer.replace(paragraphs[1], paragraphs[1].replace(urls[2], urls[0])), [urls[2]]),
            (answer.replace(paragraphs[1], paragraphs[1].replace("第 8", "第 4")), [urls[2]]),
        ]:
            with self.subTest(expected=expected):
                issues = user_report_issues(draft, basis, intake, record, source_key)
                self.assertEqual([issue.split("：", 1)[1] for issue in issues
                                  if issue.startswith("同题原作已取得前后段时间轴")], expected)

    def test_public_snapshot_without_collection_reports_candidate_scope(self):
        folder, profile, urls, review, work_rows = self.fixture("B站")
        (folder / "公开采集回执.json").write_text(json.dumps({
            "window_beijing": ["2026-01-01", "2026-01-06"],
            "season": {"id": None, "title": None, "visible": 0, "in_window": []},
        }), encoding="utf-8")
        scope = "2026-01-01 至 2026-01-06（北京时间）的公开检索样本里有 3 条目标投稿。主页全部投稿未核。"
        answer = self.distill_answer(urls, work_rows, scope)
        receipt, prompt = self.report(folder, answer, "no-collection", "--account", profile, "--niche", "木工")
        intake = json.loads((self.tmp / "no-collection" / "取数回执.json").read_text())
        self.assertEqual(intake["collection_mode"], "import")
        self.assertEqual(intake["collection_counts"], {
            "verified_originals": 3, "repost_rows": 0, "originals_with_numeric_views": 3,
            "originals_without_verified_date": 0, "originals_in_window": 3, "linked_comment_samples": 0,
            "homepage_count": None, "window_complete": False,
        })
        self.assertEqual(receipt["template_issues"], [])
        self.assertIn(scope, prompt)
        self.assertNotIn("「None」公开合集", prompt)

    def test_youtube_comment_link_reaches_writer_and_rejects_wrong_post(self):
        folder, profile, urls, _, rows = self.fixture("YouTube")
        comment_id = "UgwX7krC3MPy5V_oRhh4AaABAg"
        write_csv(folder / "评论样本.csv", [
            dict(post_id=1, comment_id=comment_id, post_url=urls[0], text="家里没电锯能做吗？", sample_method="测试首屏"),
        ])
        anchor = f"{urls[0]}&lc={comment_id}"
        quote = f"- 「家里没电锯能做吗？」[原评论]({anchor})"
        scope = "读到 1 条作品下的 1 条评论正文，仅覆盖所取样本。"
        good = self.distill_answer(urls, rows, scope=scope, rank="点赞") + f"\n{quote}\n"
        args = ("--account", profile, "--niche", "木工")
        receipt, prompt = self.report(folder, good, "youtube-comment", *args)
        self.assertEqual(receipt["template_issues"], [])
        self.assertIn(anchor, prompt)
        for name, url in (("wrong-post", anchor.replace(urls[0], urls[1])),
                          ("wrong-id", anchor + "wrong"), ("duplicate-id", anchor + "&lc=wrong")):
            with self.subTest(name=name):
                rejected, _ = self.report(folder, good.replace(anchor, url), name, *args)
                self.assertIn("无法归到原帖的评论链接", " ".join(rejected["template_issues"]))

    def test_single_report_different_intents_and_wrong_quote_or_work_before_save(self):
        folder, profile, urls, _, rows = self.fixture("抖音")
        write_csv(folder / "评论样本.csv", [
            dict(post_id=1, comment_id=101, post_url=urls[0], text="家里没电锯能做吗？", sample_method="测试首屏"),
            dict(post_id=1, comment_id=102, post_url=urls[3], text="其他账号的评论。", sample_method="混合导入"),
        ])
        args = ("--account", profile, "--niche", "木工")
        quote = f"- 「家里没电锯能做吗？」[原作评论区]({urls[0]})"
        scope = "读到 1 条作品下的 1 条评论正文，仅覆盖所取样本。"
        good = self.distill_answer(urls, rows, scope=scope, rank="点赞") + f"\n{quote}\n"
        default, prompt = self.report(folder, good, "default", *args, question=None)
        self.assertEqual(default["intake"]["question_mode"], "default")
        self.assertIn("家里没电锯能做吗？", prompt)
        self.assertNotIn("其他账号的评论", prompt)
        self.assertNotIn(urls[3], prompt)
        receipt, _ = self.report(folder, good, "compatible", *args, "--reader-first")
        self.assertEqual(receipt["source_files_sha256"], default["source_files_sha256"])
        self.assertEqual(receipt["report_sha256"], default["report_sha256"])

        for label, question, opening in (
            ("learn", "我做木工教学，能学他哪种开头？", "最值得学的是把可以摸到的成品放在第一镜。"),
            ("film", "我有一块旧木板，怎么跟着试拍？", "先拍杯垫特写，再切到手把同一块木板放平。"),
            ("brand", "我们是平价工具品牌，值得合作吗？", "可以先接触，前提是能让初学者用手头工具做完。"),
        ):
            answer = good.replace("这组作品用成品示范讲木工入门。", opening)
            receipt, prompt = self.report(folder, answer, label, *args, question=question)
            self.assertEqual(receipt["template_issues"], [])
            self.assertEqual(receipt["intake"]["question_mode"], "explicit")
            self.assertIn(question, prompt)
            self.assertEqual(receipt["native_report_sha256"], sha256(answer.encode()).hexdigest())

        variants = {
            "old-split": ("# 简答\n\n先把成品拍清楚。\n\n<!-- 完整拆解 -->\n\n" + good, "不能拆成"),
            "embedded-appendix": (good + "\n## 完整附录\n\n这里再放一份账号拆解。\n", "旧附稿"),
            "internal": (good + "\n**默认任务** 试写稿。\n", "内部资料"),
            "wrong-work": (good.replace(f"[给出结果]({urls[0]})", f"[给出结果]({urls[1]})", 1), "原作链接错绑"),
            "wrong-date": (good + f"\n[给出结果]({urls[0]})发布于2026-01-02。\n", "日期与实际发布"),
            "invalid-link": (good + "\n[无效原作](https://[broken.example/video/1)发布于2026-01-02。\n", "链接格式无效"),
            "wrong-quote": (good.replace(quote, quote.replace(urls[0], urls[1])), "评论原话与所引原帖"),
            "wrong-timing": (good + f"\n[开头 00:02]({urls[0]}?t=2)直接交代成品。\n", "作品秒点"),
        }
        for label, (draft, reason) in variants.items():
            with self.subTest(label=label):
                rejected, _ = self.report(folder, draft, label, *args)
                self.assertIn(reason, " ".join(rejected["template_issues"]))
                if label == "wrong-timing":
                    finding, = (row for row in rejected.get("template_diagnostics", []) if "moment_url" in row)
                    self.assertEqual(finding["section"], "附录")
                    self.assertEqual(finding["moment_url"], f"{urls[0]}?t=2")
                    self.assertEqual(finding["original_url"], urls[0])
                    self.assertFalse(finding["verified_moment_rows"])

        source = folder / "评论样本.csv"
        before = source.read_bytes()
        changed, _ = self.report(folder, good, "changed-source", *args, mutate=source)
        self.assertIn("成稿期间冻结来源发生变化", changed["template_issues"])
        source.write_bytes(before)
        rerun, _ = self.report(folder, good, "new-directory-retry", *args, question=None)
        self.assertEqual(rerun["report_sha256"], default["report_sha256"])
        self.assertEqual(rerun["source_files_sha256"], default["source_files_sha256"])

    def test_saving_keeps_frame_next_to_its_own_work_and_export_keeps_the_same_bytes(self):
        folder, profile, urls, _, rows = self.fixture("抖音")
        write_csv(folder / "评论样本.csv", [
            dict(post_id=1, comment_id=10, post_url=urls[0], text="家里没电锯能做吗？"),
        ])
        public = {"input": {"account_url": profile}, "window_beijing": ["2026-01-01", "2026-01-06"],
                  "coverage": "已覆盖实际窗口", "window_complete": True, "scope": "测试作品窗",
                  "collected_at": "2026-01-06"}
        (folder / "公开采集回执.json").write_text(json.dumps(public))
        image_bytes = b64decode("R0lGODlhAQABAIAAAAUEBAAAACwAAAAAAQABAAACAkQBADs=")
        digest = sha256(image_bytes).hexdigest()
        assets = folder / "原片画格"
        assets.mkdir()
        frames = []
        for post_id in ("1", "3"):
            path = f"原片画格/{post_id}-1s.gif"
            (folder / path).write_bytes(image_bytes)
            frames.append({"post_id": post_id, "seconds": 1, "frame": path, "sha256": digest})
        (folder / "自动复核.json").write_text(json.dumps({
            "comparison": {"post_ids": ["1", "3"]}, "frames": frames,
        }))
        embeds = [f"![原片画格 00:01](<{item['frame']}>)" for item in frames]
        body = self.distill_answer(urls, rows, rank="点赞")
        (folder / "读者核读.md").write_text("测试复核，原图来自同一个本地夹具。")
        args = ("--account", profile, "--niche", "木工", "--material", folder / "读者核读.md")
        capture, _ = self.report(folder, body, "needs-original-evidence", *args)
        self.assertIn("缺少或修改了", " ".join(capture["template_issues"]))
        packet = self.tmp / "needs-original-evidence" / "依据" / "单博主核验.json"
        basis = json.loads(packet.read_text())
        required = basis["required_rows"]["代表作品怎么讲"]
        data_rows = basis["required_rows"]["样本与作品清单"]
        gallery = [(f"[{title}]({url})的原片 00:01。", embed) for title, url, embed in
                   zip(("给出结果", "补材料"), (urls[0], urls[2]), embeds)]
        for caption, embed in gallery:
            self.assertIn(embed, required)
        approved = (
            body.replace("## 你怎么照着做",
                         "\n".join(row for row in required if row not in body and row not in embeds)
                         + "\n\n" + "\n\n".join("\n\n".join(pair) for pair in gallery)
                         + "\n\n## 你怎么照着做")
            + "\n" + "\n".join(row for row in data_rows if row not in body) + "\n"
        )
        swapped = approved.replace(embeds[0], "SWAP").replace(embeds[1], embeds[0]).replace("SWAP", embeds[1])
        bad, _ = self.report(folder, swapped, "swapped-frames", *args)
        self.assertIn("图像须与所属作品和对应秒点紧邻", " ".join(bad["template_issues"]))
        good, _ = self.report(folder, approved, "framed-report", *args)
        self.assertEqual(good["template_issues"], [])
        self.assertEqual(good["image_files_sha256"], {item["frame"]: digest for item in frames})
        explicit_review = folder / "已核复核.json"
        explicit_review.write_text(json.dumps({"frames": frames}))
        explicit_scope = "读到 1 条作品下的 1 条评论正文，仅覆盖所取样本。"
        omitted = self.distill_answer(urls, rows, rank="点赞", scope=explicit_scope)
        output = self.tmp / "explicit-review-missing-frames"
        attached = output.resolve() / frames[0]["frame"]
        omitted = omitted.replace("## 踩过的坑", f"![模型写出的图](<{attached}>)\n\n## 踩过的坑")
        omitted += "\n2026-01-01 至 2026-01-06（北京时间），已核窗内 3 条。测试作品窗。\n"
        repaired, _ = self.report(folder, omitted, output.name, *args, "--review", explicit_review)
        self.assertEqual(repaired["template_issues"], [])
        saved = (output / "报告.md").read_text()
        for caption, embed in gallery:
            self.assertEqual(saved.count(embed), 1)
            self.assertIn(f"{caption}\n\n{embed}", saved)
        if not (find_spec("bs4") and find_spec("markdown_it")):
            return

        from bs4 import BeautifulSoup

        directory = self.tmp / "framed-report"
        markdown = directory / "报告.md"
        html = self.tmp / "framed-report.html"
        command = [sys.executable, str(ROOT / "agent.py"), "export", str(markdown), "--output", str(html)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        page_bytes = html.read_bytes()
        page = BeautifulSoup(page_bytes.decode(), "html.parser")
        article, = page.select("article")
        self.assertEqual(article.h1.find_next_sibling().get_text(), "这个账号讲木工入门，拿做好的东西告诉新手今天能学会什么。")
        for heading, link in zip(article.select("h2"), article.select(".contents li a"), strict=True):
            self.assertEqual(link["href"], "#" + heading["id"])
        for image, original in zip(article.select("img"), (urls[0], urls[2]), strict=True):
            self.assertEqual(b64decode(image["src"].split(",", 1)[1]), image_bytes)
            self.assertEqual(image.parent.find_previous_sibling("p").a["href"], original)
        repeat = subprocess.run(command, capture_output=True, timeout=20)
        self.assertEqual(repeat.returncode, 2)
        self.assertEqual(html.read_bytes(), page_bytes)
        command[-1] = str(self.tmp / "altered.html")
        for path in (markdown, directory / frames[0]["frame"]):
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            result = subprocess.run(command, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("成稿回执不一致", result.stderr)
            self.assertFalse(Path(command[-1]).exists())
            path.write_bytes(original)

    @unittest.skipUnless(find_spec("bs4") and find_spec("markdown_it"), "需要 HTML 渲染依赖")
    def test_comparison_table_keeps_links_when_a_work_title_contains_a_pipe(self):
        from report_html import render_markdown_article

        first = "https://www.youtube.com/watch?v=aircAruvnKk"
        second = "https://www.youtube.com/watch?v=tIeHLnjs5U8"
        source = (
            "# 系列对照\n\n| 同题原作 | 发布日期 | 观看 |\n| --- | --- | ---: |\n"
            f"| [But what is a neural network? | D…]({first}) | 2017-10-05 | 25,276,640 |\n"
            f"| [Backpropagation calculus \\| Deep L…]({second}) | 2017-11-03 | 4,022,333 |\n"
        )
        article = render_markdown_article(self.tmp / "报告.md", "report", approved_images={}, markdown=source)
        cells = [row.find_all("td") for row in article.select("tbody tr")]
        self.assertEqual([[cell.get_text() for cell in row] for row in cells], [
            ["But what is a neural network? | D…", "2017-10-05", "25,276,640"],
            ["Backpropagation calculus | Deep L…", "2017-11-03", "4,022,333"],
        ])
        self.assertEqual([row[0].a["href"] for row in cells], [first, second])

    @unittest.skipUnless(find_spec("bs4") and find_spec("markdown_it"), "需要 HTML 渲染依赖")
    def test_case_comparison_and_navigation_precede_first_original(self):
        from report_html import render_markdown_article

        home = "https://space.bilibili.com/42"
        urls = [f"https://www.bilibili.com/video/{ident}/" for ident in ("BVfirst", "BVsecond")]
        source = f"# 一段连载\n\n这个账号做汽车视频。\n\n[先看第二集]({urls[1]})\n\n## 摘要\n\n简述。\n\n## 发生了什么\n\n先做试驾。\n\n## 为什么能爆\n\n两集分别试了什么。"
        overview = {"channels": [{"label": "B站", "url": home}], "account_url": home,
                    "archive_highlight": {"title": "历年高点", "url": f"{home}/highest", "published_at": "2025-01-01",
                                          "views": 1800000},
                    "platform": "B站", "distribution": {}, "first_work_pair": {
                        "metric": "播放", "snapshot": "2026-11-17",
                        "rows": [{"title": f"第{i}集", "url": url, "views": 1000 * i, "saves": 10 * i}
                                 for i, url in enumerate(urls, 1)]}}
        article = render_markdown_article(self.tmp / "报告.md", "report", approved_images={},
                                          overview=overview, markdown=source)
        order = list(article.h1.next_siblings)
        children = [node for node in order if node.name]
        self.assertEqual([node.name for node in children[:5]], ["p", "aside", "details", "p", "h2"])
        self.assertEqual([a["href"] for a in children[1].select(".overview-pair a")], urls)
        self.assertIn("2,000", children[1].get_text())
        self.assertIn("20", children[1].get_text())
        self.assertIn("用来对照同一题材", children[1].get_text())
        self.assertEqual(children[1].find("a", string="历年高点")["href"], f"{home}/highest")
        self.assertNotIn("open", children[2].attrs)
        self.assertEqual(children[3].a["href"], urls[1])

    def test_generic_and_annotated_compatibility(self):
        folder, profile, urls, review, work_rows = self.fixture("B站")
        names = ("研究结论", "账号资料", "样本与覆盖", "主要内容与栏目", "内容形式与表达", "已见更新节奏",
                 "重点作品与公开表现", "受众反馈与边界", "作品明细与来源")
        generic = "# 测试\n" + "\n".join(f"\n## {name}\n[甲]({urls[0]}) [乙]({urls[1]})\n" for name in names)
        receipt, prompt = self.report(folder, generic, "generic")
        self.assertEqual(receipt["template_issues"], [])
        self.assertEqual(receipt["report_template"], GENERIC)
        self.assertNotIn("## 一、这位博主有哪些做法值得看", prompt)
        (folder / "单博主标注.json").write_text(json.dumps({
            "platform": "B站", "target": "90000", "peer": "90001", "high": "1", "controls": ["2", "3"],
            "peer_work": "4", "views_floor": 10000, "niche": "木工",
        }), encoding="utf-8")
        annotated = self.single_answer("B站", profile, urls, review, work_rows)
        annotated += f"账号历史突破作和[同行]({urls[3]})。\n"
        receipt, prompt = self.report(folder, annotated, "annotated")
        self.assertEqual(receipt["template_issues"], [])
        self.assertEqual(receipt["report_template"], SINGLE)
        self.assertIn("<单博主对照与作品准入>", prompt)

    def test_requested_shooting_sheet_is_saved_from_same_native_report(self):
        folder, profile, urls, review, work_rows = self.fixture("B站")
        answer = self.single_answer("B站", profile, urls, review, work_rows)
        answer = answer.split("### 可以直接用的稿子")[0] + """### 可以直接用的稿子

**标题** 杯垫怎么做
**时长** 45 秒
**准备** 手机、支架、木板。
**机位与站位** 手机架在桌边。
**素材清单** 一条成品近景，一条打磨过程。

| 时间 | 镜头和动作 | 口播和字幕 |
| --- | --- | --- |
| 0–5 秒 | 给两块板特写 | 两版静音，只换开头字 |
| 5–45 秒 | 用砂纸打磨杯垫 | 播放打磨过程 |

**怎么分组** 随机每组 10 人。
**怎么判分** 说出选板任务才计分。
**怎么决定** 比较两组答对人数。
"""
        options = ("--account", profile, "--niche", "木工", "--shooting-sheet")
        receipt, _ = self.report(folder, answer, "sheet", *options)
        sheet = self.tmp / "sheet" / "拍摄单.md"
        self.assertEqual(receipt["shooting_sheet_sha256"], sha256(sheet.read_bytes()).hexdigest())
        self.assertEqual(sheet.read_text().split("\n\n", 1)[1], answer.split("### 可以直接用的稿子\n\n")[1])
        receipt, _ = self.report(folder, answer.replace("5–45 秒", "6–45 秒"), "missing-second", *options)
        self.assertIn("拍摄单镜头时间有遗漏、重叠或与总时长不符", receipt["template_issues"])
        self.assertFalse((self.tmp / "missing-second" / "拍摄单.md").exists())


if __name__ == "__main__":
    unittest.main()
