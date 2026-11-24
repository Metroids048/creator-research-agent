"""Evidence for the creator benchmark scenario, built from verified annotations."""

from collections import defaultdict
import json
import re
from statistics import median


MIN_GROUP = 5
PROMPT = (
    "本题是账号对标诊断。开头说首选对标、具体可借做法和当前数据缺口。"
    "用画像和经核作品说明赛道里的不同做法。把粉丝同量级、题材接近和同窗绩效可比性分开核。"
    "只用内容分组资料里的有效覆盖判断稳定性。观察少于五件、发布暴露期不齐或名单未闭合时，"
    "明确写当前不能判断稳定性。逐作比较播放、评论和收藏的领跑者或反例，避免把不同指标合成一个排名。"
    "评论只用已归到原帖的例子，至少交代一个相反体验或不同性质的高频信号，"
    "用评论例子的范围措辞，勿推断全体受众比例、产品故障原因或增长、转化。"
    "在第九节后专设「## 下一期选题实验」。从「### 先做这一步」开始，交一个本赛道的具体选题、拍摄材料和预期成片，"
    "两版明确只改一处，写出相同样稿上的成功判据、通过和未通过各走哪一步。"
    "用实际反例解释为何选该变量，区分预览小样和发布后指标，保留「### 做完怎么判断」作为最后小节。\n\n"
)


def requested(question):
    return bool(re.search(r"对标|同量级", question) and re.search(r"诊断|差距|下一[期条篇]|稳定|找谁", question))


def link(post):
    return f"[{post.get('title', '').splitlines()[0]}]({post['url']})"


def build(record, path, metric_value):
    dossier = json.loads(path.read_text(encoding="utf-8"))
    posts = {p["post_id"]: p for p in record["posts"]}
    if len(posts) != len(record["posts"]):
        raise ValueError("诊断材料的作品 ID 重复，无法唯一关联标注。")
    lines = [f"# {dossier['niche']} · 账号诊断证据", f"投稿窗口（北京）  {dossier['window']}",
             dossier["scope"], "## 账号画像与候选"]
    target_links = set()
    peer_links = set()
    target_by_platform = {p["platform"]: p for p in dossier["profiles"] if p["role"] == "target"}
    for profile in dossier["profiles"]:
        platform = profile["platform"]
        if not any(p["platform"] == platform and p["account_id"] == profile["account_id"] for p in posts.values()):
            raise ValueError(f"画像未匹配到已取作品：{profile['name']}")
        target = target_by_platform[platform]
        followers = profile.get("followers")
        target_followers = target.get("followers")
        note = profile["observed_on"]
        ratio = (followers / target_followers if followers is not None and target_followers
                 and note == target["observed_on"] else None)
        lines.append(f"- {platform} [{profile['name']}]({profile['url']}) · {profile['role_label']} · "
                     f"{f'{followers:,} 粉丝' if followers is not None else '粉丝未取得'} · {note} · {profile['basis']}")
        if profile["role"] != "target":
            status = ("同量级候选" if 0.5 <= ratio <= 2 else "超出本次量级区间") if ratio is not None else "规模待核"
            lines.append(f"  {status}" + (f"，约为目标的 {ratio:.2f} 倍（本次宽筛 0.5–2 倍）。" if ratio is not None else "。"))
            if profile["role"] == "peer" and (ratio is None or not 0.5 <= ratio <= 2):
                raise ValueError("主对标缺同平台同日的可比粉丝规模。")
    lines.extend(["", "## 同窗题型及逐作表现",
                  "联表以题型描述作品。累计数按平台解释，有播放分母时才算收藏/播放。"
                  "每类至少五件是本次探索性门槛，仍需同龄观测和可核覆盖才能判断稳定性。"])
    groups = defaultdict(list)
    for post_id, group in dossier["groups"].items():
        post = posts[post_id]
        if not post.get("url"):
            raise ValueError(f"诊断标注作品缺原帖：{post_id}")
        if str(post.get("within_30_days")).lower() == "true" and not post.get("window_conflict"):
            groups[post["platform"], post["account_id"], group].append(post)
            target = target_by_platform[post["platform"]]
            if post["account_id"] == target["account_id"]:
                target_links.add(post["url"])
        else:
            lines.append(f"- 窗外内容参照 · {group} · {link(post)} · {post['published_at']}")
        if any(p["role"] == "peer" and p["account_id"] == post["account_id"]
               and p["platform"] == post["platform"] for p in dossier["profiles"]):
            peer_links.add(post["url"])
    for (platform, account_id, group), rows in sorted(groups.items()):
        status = "样本不足，不能判断稳定性" if len(rows) < MIN_GROUP else "样本达最低门槛，仍需核发布龄与覆盖"
        lines.append(f"\n- {platform} · {account_id} · {group} · {len(rows)} 件 · {status}")
        for metric, label in (("views", "播放"), ("likes", "赞"), ("comments", "评论"), ("saves", "收藏")):
            values = [v for p in rows if (v := metric_value(p.get(metric))) is not None]
            extent = f"，中位数 {median(values):,}，范围 {min(values):,}–{max(values):,}" if len(values) >= 2 else ""
            lines.append(f"  - {label}有效数 {len(values)}/{len(rows)}{extent}")
        for p in rows:
            views, saves = metric_value(p.get("views")), metric_value(p.get("saves"))
            fraction = f" · 收藏/播放 {saves / views:.2%}" if views and saves is not None else ""
            lines.append(f"  - {link(p)} · {p['published_at']}{fraction}")
    lines.extend(["", "## 可归到原帖的评论",
                  "下列是人工复核例子及其直接出处。覆盖数说明取到多少条，标签数说明明确核过多少例。"])
    comments = {(c["post_id"], c["comment_id"]): c for c in record["comments"]}
    for platform in sorted(target_by_platform):
        scoped = [c for c in comments.values() if c["platform"] == platform and posts[c["post_id"]]["url"] in target_links]
        lines.append(f"- {platform} · {len(scoped)} 条窗内作品关联样本，"
                     f"{sum(bool((c.get('text') or '').strip()) for c in scoped)} 条非空，"
                     f"涉及 {len({c['post_id'] for c in scoped})} 件。")
    for category, entries in dossier["comment_examples"].items():
        lines.append(f"\n- {category} · 例证 {len(entries)} 条，来自 {len({x[0] for x in entries})} 个原帖。")
        for post_id, comment_id, paraphrase in entries:
            c = comments.get((post_id, comment_id))
            if not c or not (c.get("text") or "").strip():
                raise ValueError(f"评论例证未关联到真实非空正文：{post_id}/{comment_id}")
            anchor = (f" · [评论原链]({posts[post_id]['url']}#reply{comment_id})"
                      if c["platform"] == "B站" and comment_id.isascii() and comment_id.isdecimal() else "")
            lines.append(f"  - {c.get('published_at') or '日期待核'} · {paraphrase} · {link(posts[post_id])}{anchor}")
    return "\n".join(lines) + "\n", target_links, peer_links


def check_report(report, target_links, peer_links, source_key):
    sections = re.split(r"^## (.+)\n", report, flags=re.MULTILINE)
    bodies = dict(zip(sections[1::2], sections[2::2]))
    issues = []
    if not bodies.get("下一期选题实验", "").strip():
        issues.append("账号诊断缺少下一期选题实验")
    findings = "\n".join(bodies.get(name, "") for name in
                         ("研究结论", "主要内容与栏目", "内容形式与表达", "重点作品与公开表现"))
    linked = {source_key(url) for url in re.findall(r"\]\((https?://[^\s)]+)\)", findings)}
    if len(linked & {source_key(url) for url in target_links}) < 2:
        issues.append("诊断主体缺少两件可核窗内目标作品链接")
    if peer_links and not linked & {source_key(url) for url in peer_links}:
        issues.append("诊断主体缺少主对标原作链接")
    return issues


SINGLE_TEMPLATE_NAME = "05-单博主双段报告模板.md"
def check_single_structure(report, template):
    expected = re.split(r"^## ([^\n]+)(?:\n|$)", template, flags=re.M)
    actual = re.split(r"^## ([^\n]+)(?:\n|$)", report, flags=re.M)
    if actual[1::2] != expected[1::2]:
        return ["单博主成稿需按顺序保留两个固定部分"]
    issues = []
    if re.search(r"^### ", actual[0], re.M):
        issues.append("单博主小节应归入对应部分")
    if not re.search(r"^\*\*输入\*\* \S.+\n\n?(?:\*\*(?:本次任务|默认任务)\*\* \S.+\n\n?)?"
                     r"\*\*你会拿到\*\* \S.+", actual[0], re.M):
        issues.append("单博主开头需明确输入和实际交付物")
    for heading, expected_body, body in zip(actual[1::2], expected[2::2], actual[2::2]):
        required = re.findall(r"^### ([^\n]+)$", expected_body, re.M)
        parts = re.split(r"^### ([^\n]+)(?:\n|$)", body, flags=re.M)
        headings = parts[1::2]
        if headings != required:
            issues.append(f"「{heading}」的小节与固定模板不符")
        if any(not text.strip() for text in parts[2::2]):
            issues.append(f"「{heading}」含空白小节")
    return issues


def qualifies_breakthrough(high, controls, floor, metric_value):
    high_views = metric_value(high.get("views"))
    control_views = [metric_value(post.get("views")) for post in controls]
    return bool(high_views and high_views >= floor and len(controls) >= 2
                and all(value is not None for value in control_views)
                and max(control_views) > 0 and high_views >= 5 * max(control_views))


def single_evidence(record, path, metric_value):
    dossier = json.loads(path.read_text(encoding="utf-8"))

    def account_posts(account):
        return {p["post_id"]: p for p in record["posts"]
                if (p["platform"], p["account_id"]) == (dossier["platform"], account)}

    target_posts = account_posts(dossier["target"])
    peer_posts = account_posts(dossier["peer"])
    high = target_posts[dossier["high"]]
    controls = [target_posts[post_id] for post_id in dossier["controls"]]
    peer = peer_posts[dossier["peer_work"]]
    comparative_posts = [high, *controls, peer]
    if len(controls) < 2 or len({p["post_id"] for p in comparative_posts}) != len(comparative_posts):
        raise ValueError("单博主对照需要至少两条不同的目标普通作品和一条同行原作。")
    if not all(p.get("url") for p in comparative_posts):
        raise ValueError("单博主对照缺作品原链。")

    floor = dossier["views_floor"]
    high_views = metric_value(high.get("views"))
    qualified = qualifies_breakthrough(high, controls, floor, metric_value)
    name = "账号历史突破作" if qualified else "高表现候选待核"
    scope = ("这是案例专用播放门槛，五倍按对照中最高播放计算。它只标识经核作者作品里的历史高点。"
             "没有同期同龄样本或赛道分位，严禁给赛道排名或声称内容稳定。")
    lines = [
        f"题材 · {dossier['niche']}",
        f"复核结果 · {name} · {link(high)} · 公开快照播放 {high_views if high_views is not None else '未取得'}",
        f"名称准入 · 至少 {floor:,} 次播放，并达到两条以上同作者普通对照中最高播放的 5 倍。{scope}",
        *[f"普通对照 · {link(p)} · {p.get('published_at', '')}" for p in controls],
        f"同行原作 · {link(peer)}",
    ]
    target_posts_in_case = {p["evidence_id"] for p in target_posts.values()}
    comments = [c for c in record["comments"] if c["post_evidence_id"] in target_posts_in_case
                and (c.get("text") or "").strip()]
    if not comments:
        lines.append("覆盖 · 视频评论正文未取得，无法判断重复追问。站外反馈只能作为单条意见。")
    return "\n".join(lines), comparative_posts, qualified, bool(comments)


def check_single_report(report, source_key, evidence):
    _, expected_posts, qualified, has_comments = evidence
    issues = []
    links = {source_key(url) for url in re.findall(r"\]\((https?://[^\s)]+)\)", report)}
    if any(source_key(p["url"]) not in links for p in expected_posts):
        issues.append("单博主成稿缺突破作、普通对照或同行原作")
    if qualified and "账号历史突破作" not in report:
        issues.append("单博主成稿缺经复核的作品角色")
    if not qualified and re.search(r"账号历史突破作|赛道爆款|代表性爆款", report):
        issues.append("单博主成稿将未达准入的数据标成爆款")
    if not has_comments and (
        not any(phrase in report for phrase in ("评论未取得", "评论正文未取得", "未取得视频评论", "未取得 YouTube 评论", "没查到观众的评论原文"))
        or not any(phrase in report for phrase in ("重复追问", "反复", "重复问题"))
    ):
        issues.append("单博主成稿未说明视频评论正文及重复追问的缺口")
    return issues
