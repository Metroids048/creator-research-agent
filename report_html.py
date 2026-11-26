"""HTML rendering shared by active reports and the historical collection."""

import base64
import hashlib
import html
import json
import mimetypes
from os.path import relpath
import re
from urllib.parse import quote, unquote, urlsplit

from bs4 import BeautifulSoup, NavigableString
from markdown_it import MarkdownIt

from creator_workflow import CASE_BREAKOUT, CASE_HISTORY, DIRECT_WORK

H = html.escape
MD = MarkdownIt("commonmark", {"html": True}).enable("table").enable("strikethrough")
TABLE_WORK_LINK = re.compile(r"(?m)^(\|[ \t]*\[)([^\]\n]+)(\]\(https://[^\s)]+\)[ \t]*\|)")
MINUTE_REFERENCE = re.compile(r"第\s*(\d{1,2})\s*分钟")

CSS = """
:root{color-scheme:light;--ink:#172821;--accent:#256348;--paper:#fafaf6;--line:#d9dfd6;--faint:#516458;--serif:Georgia,"Songti SC","Noto Serif CJK SC",serif}
*{box-sizing:border-box}html{scroll-behavior:auto;scroll-padding-top:22px}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.79 "PingFang SC","Microsoft YaHei","Noto Sans",system-ui,sans-serif;overflow-wrap:anywhere}
a{color:var(--accent);text-underline-offset:4px}a:hover{text-decoration-thickness:2px}a:focus-visible,button:focus-visible,summary:focus-visible{outline:3px solid #977a2b;outline-offset:3px}
.shell{max-width:1120px;margin:auto;padding:0 clamp(18px,5vw,58px) 56px}.top{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:20px 0 16px;border-bottom:1px solid var(--line);font-size:.88rem}.top span{color:var(--faint);font-variant-numeric:tabular-nums}.top a{font-weight:700;text-decoration:none}
.intro{padding:44px 0 20px;max-width:830px}.intro h1,.report h1{font:600 clamp(2rem,5.1vw,3.6rem)/1.18 var(--serif);letter-spacing:-.045em;margin:0 0 14px}.intro p{margin:0;color:var(--faint)}.filters{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0 17px}.filters button{font:inherit;font-size:.88rem;background:transparent;border:1px solid var(--line);border-radius:20px;cursor:pointer;padding:4px 14px;color:var(--ink)}.filters button[aria-pressed=true]{background:var(--ink);color:white;border-color:var(--ink)}
.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 30px;margin-bottom:22px}.card{display:block;color:var(--ink);text-decoration:none;border-top:1px solid var(--line);padding:16px 2px 20px}.card:hover .name{text-decoration:underline;text-underline-offset:5px}.meta,.eyebrow{color:var(--accent);font-size:.82rem;font-weight:650}.name{display:block;font:600 1.48rem/1.55 var(--serif)}.cue{display:block;font-size:.95rem;color:var(--faint);line-height:1.55}.sub{font:600 1.45rem/1.45 var(--serif);margin:32px 0 6px}
.report{max-width:830px;margin:0 auto;padding:38px 0 0}.report h1{font-size:clamp(1.95rem,4vw,3rem);margin:8px 0 20px}.report h2{margin:2.35em 0 .62em;padding-top:12px;border-top:1px solid var(--line);font:600 clamp(1.38rem,3vw,1.8rem)/1.42 var(--serif)}.report h3{font-size:1.1rem;margin:1.35em 0 .45em}.report p{margin:.85em 0}.report li{margin:.25em 0}.report blockquote{margin:1em 0;padding:.15em 1em;border-left:3px solid #79a389;color:var(--faint)}.report img{max-width:100%;height:auto;display:block;max-height:510px;object-fit:contain;border-radius:4px}.report p:has(>img){margin:1em 0}.cover{display:block;min-width:110px}.cover img{max-height:210px}.table-scroll{max-width:100%;overflow-x:auto;margin:16px 0}.report table{border-collapse:collapse;font-size:.91rem;line-height:1.58;width:100%}.report th,.report td{vertical-align:top;text-align:left;border:1px solid var(--line);padding:8px 10px;min-width:62px}.report th{background:#eef2e9}.report td:nth-child(1){font-weight:550}
.report figure{margin:16px 0}.report figure img{max-width:100%;max-height:440px}.report figcaption{margin-top:7px;color:var(--faint);font-size:.87rem;line-height:1.55}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}details.contents,details.gallery{padding:10px 14px;border:1px solid var(--line);border-radius:5px;margin:16px 0}summary{font-weight:600;color:var(--accent);cursor:pointer}.contents ol{columns:2;padding-left:1.7em;margin:8px 0}.contents li{break-inside:avoid;font-size:.93rem}.endnav{margin:32px 0 0;border-top:1px solid var(--line);padding-top:14px;font-size:.94rem}
.preview{float:right;margin:4px 0 4px 12px;object-fit:contain;background:#eef1eb;border-radius:4px}.card{display:flow-root}.report img[role=button]{cursor:zoom-in}
.lightbox{width:min(95vw,1120px);max-height:93dvh;border:0;border-radius:8px;background:#f7f8f5;color:var(--ink);padding:12px}.lightbox::backdrop{background:#102019d9}.lightbox img{display:block;max-width:100%;max-height:74dvh;margin:auto;object-fit:contain}.lightbar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:0 0 8px}.lightbar button{border:1px solid #bec8bf;color:var(--ink);background:white;border-radius:5px;padding:5px 12px;font:inherit}
[hidden]{display:none!important}@media(max-width:640px){.cards{grid-template-columns:1fr}.intro{padding-top:28px}.report{padding-top:24px}.contents ol{columns:1}.report th,.report td{min-width:75px}.top{padding:12px 0}.report{font-size:.99rem}.grid{grid-template-columns:1fr}}@media print{.top,.filters,.contents,.endnav{display:none!important}body{background:white}.report{max-width:none}.report h2{break-after:avoid}.report figure,.report tr{break-inside:avoid}.shell{max-width:none;padding:0}.table-scroll{overflow:visible}}
@media(max-width:640px){.report .table-scroll th:first-child{min-width:160px}.report .table-scroll td:nth-child(2){min-width:104px}}
"""
CASE_CSS = """
.case-report{--ink:#182440;--accent:#294e8a;--faint:#485974;--line:#cbd5e2;color:var(--ink);max-width:940px;padding-top:31px}
.case-report h1{max-width:940px;font-weight:700;font-size:clamp(1.85rem,3.4vw,2.65rem);letter-spacing:-.036em;text-wrap:balance}
.case-report h2{border-color:var(--line);padding-top:19px;margin-top:2.6em}
.case-report a{color:var(--accent)}
.case-report>p:first-of-type{font-size:1.04rem;max-width:790px;color:var(--faint)}
.case-identity{display:flex;align-items:center;flex-wrap:wrap;gap:6px 13px;margin:0 0 13px}
.case-identity strong{font-size:1.02rem}
.case-identity ul{display:flex;flex-wrap:wrap;gap:6px;padding:0;margin:0;list-style:none}
.case-identity li{margin:0}
.case-identity a{display:block;border:1px solid var(--line);border-radius:99px;padding:2px 9px;font-size:.8rem;text-decoration:none}
.case-report .case-summary{margin-top:19px;padding-top:9px}
.case-report .case-summary+ p{font-size:1.03rem}
.channel-overview{margin:23px 0 25px;padding:18px 20px;background:#f1f5fb;border:1px solid #c7d4e9;border-radius:12px}
.channel-overview header{display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin-bottom:12px}
.channel-overview header strong{font:700 1.24rem/1.3 var(--serif)}
.channel-overview header a{font-size:.85rem}
.channel-overview p.overview-focal{margin:0 0 12px;font-size:.85rem;line-height:1.45;color:#354b6b}
.channel-overview .overview-columns{display:grid;grid-template-columns:1.05fr 1fr;gap:23px}
.channel-overview dl{margin:0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;grid-area:1/1}
.channel-overview dl>div{min-width:0;padding:8px 10px;background:white;border-radius:5px}
.channel-overview dt{font-size:.83rem;color:#354b6b;line-height:1.32}
.channel-overview dd{margin:0}
.channel-overview dd strong{display:block;font-size:clamp(1.05rem,2.5vw,1.53rem);line-height:1.42;font-variant-numeric:tabular-nums;letter-spacing:-.035em}
.channel-overview dd span{display:block;color:#485974;font-size:.75rem;line-height:1.45}
.channel-overview figure{margin:0;min-width:0;grid-area:1/2}
.channel-overview figcaption{font-size:.88rem;font-weight:650;color:var(--ink);margin:0 0 6px}
.overview-bars{padding:0;list-style:none;margin:0}
.overview-bars li{display:grid;grid-template-columns:7em minmax(32px,1fr) minmax(4.3em,auto);align-items:center;gap:7px;font-size:.8rem;margin:0 0 5px;font-variant-numeric:tabular-nums}
.overview-bars li>span:first-child{white-space:nowrap}
.overview-bars .track{height:10px;background:#dbe4f1;border-radius:2px;overflow:hidden}
.overview-bars .track span{display:block;height:100%;background:#6383b3;border-radius:2px}
.overview-bars .pivot .track span{background:#294e8a}
.overview-bars .number{text-align:right;font-weight:650;white-space:nowrap}
.overview-bars .number small{font-size:.72rem;font-weight:400;color:var(--faint)}
.channel-overview p.overview-note{margin:5px 0 0;color:var(--faint);font-size:.76rem;line-height:1.45}
.channel-overview .overview-pair{display:grid;gap:4px;font-size:.86rem;font-variant-numeric:tabular-nums}
.channel-overview .overview-pair>div{display:grid;grid-template-columns:minmax(0,1fr) minmax(65px,6em) minmax(54px,5em);align-items:baseline;gap:8px;padding:4px 7px}
.channel-overview .overview-pair.views-only>div{grid-template-columns:minmax(0,1fr) minmax(65px,6em)}
.channel-overview .overview-pair>div+div{background:white;border-radius:5px}
.channel-overview .overview-pair span{text-align:right}
.channel-overview .overview-pair a{overflow-wrap:anywhere;line-height:1.5}
.case-report .contents{background:#fff;border-color:var(--line);margin:24px 0}
.case-report .front-contents{padding:3px 0 10px;margin:0 0 16px;border:0;border-bottom:1px solid var(--line);border-radius:0;background:transparent;font-size:.9rem}
.case-report .contents ol{columns:auto;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));column-gap:25px}
.case-report>h2~p,.case-report>h2~ul,.case-report>h2~ol{max-width:740px;line-height:1.86}
.case-report>h2~ul>li,.case-report>h2~ol>li{margin:.5em 0}
.case-evidence{margin:1.1em 0;padding:14px 16px;border:1px solid var(--line);border-radius:10px;max-width:790px}
.case-evidence h3{font:650 1rem/1.4 system-ui,sans-serif;margin:0 0 8px}
.case-evidence p{font-size:.8rem;color:var(--faint);margin:.4em 0}
.case-evidence ul{list-style:none;padding-left:0;margin:.4em 0}
.case-evidence li{font-size:.85rem;margin:.3em 0}
.case-evidence summary,.case-copy summary{cursor:pointer;font-size:.85rem}
.case-chart{display:flex;align-items:stretch;gap:3px;height:106px;margin:12px 0 0;border-bottom:1px solid var(--line)}
.case-chart>*{min-width:0;flex:1;position:relative;align-content:end;padding:0 1px}
.case-chart i{display:block;background:#6a86ae;min-height:2px;border-radius:2px 2px 0 0}
.case-chart .featured i{background:#294e8a}
.case-chart .self-reported i{background:#fff;border:1px solid #6a86ae}
.case-chart a:hover i,.case-chart a:focus-visible i{background:#243b5c}
.case-chart-range{display:flex;justify-content:space-between;gap:10px}
.case-extremes{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.case-extremes strong{white-space:nowrap}
.case-copy{margin-top:12px}
.case-copy textarea{display:block;width:100%;font:inherit;margin:.55em 0}
.case-copy button{font:inherit;cursor:pointer}
.case-report>p:has(>img){margin:0 0 1.4em}
.case-report>p>img{display:block;width:min(100%,740px);max-height:380px;object-fit:contain;object-position:left}
.case-report .original-caption{font-size:.84rem;color:var(--faint);margin-top:1.2em;margin-bottom:.3em}
.case-report .case-summary~ul:first-of-type{line-height:1.6}
@media(max-width:640px){.case-report{padding-top:14px}.case-report h1{margin-bottom:13px}.case-report>p:first-of-type,.case-report>p:nth-of-type(2),.case-report .case-summary+p{font-size:.98rem;line-height:1.55}.channel-overview{margin:13px 0;padding:12px}.channel-overview header{margin-bottom:8px}
.channel-overview .overview-columns{grid-template-columns:1fr;gap:10px}.channel-overview figure,.channel-overview dl{grid-area:auto}.channel-overview dl>div{padding:7px 8px}
.case-report .contents ol{grid-template-columns:repeat(2,minmax(0,1fr));column-gap:23px}}
"""
JS = """
const catalog=document.getElementById('catalog'),articles=[...document.querySelectorAll('article.report')];
const single=articles.length===1&&!catalog;
function route(scroll=true){let h=location.hash.slice(1),target=document.getElementById(h),article=target?.closest('article.report');
if(single){article=articles[0]} else if(catalog){catalog.hidden=!!article}
articles.forEach(a=>a.hidden=a!==article);
if(!scroll)return;
if(target&&article&&target!==article){target.scrollIntoView()}else{window.scrollTo(0,0)}}
const dialog=document.querySelector('.lightbox');let fromImg=null;
function zoom(im){fromImg=im;dialog.querySelector('img').src=im.currentSrc;dialog.querySelector('img').alt=im.alt;dialog.querySelector('.imgcap').textContent=im.alt||'报告图片';dialog.showModal()}
document.querySelectorAll('.report img').forEach(im=>{im.tabIndex=0;im.setAttribute('role','button');im.setAttribute('aria-label','放大图片 '+im.alt);im.addEventListener('click',ev=>{ev.preventDefault();zoom(im)});im.addEventListener('keydown',ev=>{if(['Enter',' '].includes(ev.key)){ev.preventDefault();zoom(im)}})});
dialog.querySelector('button').addEventListener('click',()=>dialog.close());dialog.addEventListener('close',()=>{dialog.querySelector('img').removeAttribute('src');fromImg?.focus({preventScroll:true})});dialog.addEventListener('click',ev=>{if(ev.target===dialog)dialog.close()});
window.addEventListener('hashchange',()=>route());route(!!location.hash);
document.querySelectorAll('.case-copy button').forEach(button=>button.addEventListener('click',async()=>{
  const text=button.parentElement.querySelector('textarea');
  try{await navigator.clipboard.writeText(text.value);button.textContent='已复制'}
  catch{text.select();button.textContent='已选中，按复制键'}
}));
document.querySelectorAll('.filters button').forEach(b=>b.addEventListener('click',()=>{let v=b.dataset.group;
document.querySelectorAll('.filters button').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));
document.querySelectorAll('.card').forEach(c=>c.hidden=v!=='全部'&&v!==c.dataset.platform);
document.querySelectorAll('.catalog-part').forEach(g=>g.hidden=![...g.querySelectorAll('.card')].some(c=>!c.hidden))}));
"""
def parse(text):
    return BeautifulSoup(text, "html.parser")

def doc(title, body, single=False, date_label="", *, css=None):
    brand = '<span>博主拆解 · 研究报告</span>' if single else '<a href="#catalog">博主拆解 · 全部报告</a>'
    date = f'<span>{H(date_label)}</span>' if date_label else ""
    return f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{H(title)}</title><style>{CSS if css is None else css}</style></head><body><main class="shell"><header class="top">{brand}{date}</header>{body}</main><dialog class="lightbox" aria-label="查看原图"><div class="lightbar"><span class="imgcap"></span><button type="button">关闭大图</button></div><img alt=""></dialog><script>{JS}</script></body></html>'


def embed_image(file, data):
    mime = mimetypes.guess_type(file.name)[0]
    if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"}:
        raise ValueError(f"未识别图像 {file}")
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def compact_number(value):
    if abs(value) >= 100_000_000:
        return f"{value / 100_000_000:.2f}".rstrip("0").rstrip(".") + " 亿"
    if abs(value) >= 10_000:
        return f"{value / 10_000:.1f}".rstrip("0").rstrip(".") + " 万"
    return f"{value:,}"


def overview_markup(data):
    stats = data.get("main_posts")
    focal = data.get("representative")
    distribution = data["distribution"]
    comparison = data.get("ordinary_views")
    pair = data.get("first_work_pair")
    pair_markup = ""
    if pair:
        comparison_label = pair.get("label", "同题原作")
        comparison_note = ("用来对照同一题材" if comparison_label == "同题原作" else comparison_label)
        show_saves = all(row.get("saves") is not None for row in pair["rows"])
        pair_class = "overview-pair" if show_saves else "overview-pair views-only"
        saves_heading = "<span>收藏</span>" if show_saves else ""
        rows = "".join(
            f'<div><a href="{H(row["url"])}">{H(row["title"])}</a>'
            f'<span>{row["views"]:,}</span>'
            + (f'<span>{row["saves"]:,}</span>' if show_saves else "") + "</div>"
            for row in pair["rows"]
        )
        pair_markup = (f'<div class="{pair_class}"><div><strong>作品</strong>'
                       f'<span>累计{H(pair["metric"])}</span>{saves_heading}</div>{rows}</div>'
                       f'<p class="overview-note">{H(comparison_note)}，{H(pair["snapshot"])} 同日取数。</p>')
    archive_lines = []
    recent_label = "近 90 天目录高播放作品" if data.get("archive_recent_start") else "榜内近作"
    for key, label in (("archive_highlight", "公开目录已见最高播放"),
                       ("archive_recent_highlight", recent_label)):
        if row := data.get(key):
            archive_lines.append(f'<p class="overview-note">{label} · '
                                 f'<a href="{H(row["url"])}">{H(row["title"])}</a> '
                                 f'· {H(row["published_at"][:10])}发布 · 累计{H(compact_number(row["views"]))}播放</p>')
    archive_markup = "".join(archive_lines)
    if stats:
        before, after = stats["medians"]
        left, right = stats["measured"]
        tiles = [("同期其他主帖的单帖浏览中位数", f"{compact_number(before)} → {compact_number(after)}",
                  f"这篇发出前后各 {data['days_each_side']} 天，{left} 条 → {right} 条")]
    elif focal:
        tiles = [(f"首看原作的{focal['metric_label']}", compact_number(focal["value"]),
                  f"{compact_number(focal['saves'])} 收藏" if focal.get("saves") is not None else ""),
                 (f"其他{data['work_format']}的{data['work_metric']}中位数", compact_number(data["work_median"]),
                  f"同一作者的 {data['work_count'] - 1} 篇")]
    else:
        tiles = []
    if data.get("followers") is not None:
        tiles.insert(0, ("关注规模", compact_number(data["followers"]), data["followers_day"] + " 快照"))
    concentration = distribution.get("concentration", {})
    share = concentration.get("focal_share")
    if share is not None:
        tiles.append(("这篇占样本浏览", f"{share:.1%}", f"有浏览数据的 {concentration['measured']} 条主帖"))
    elif data.get("sample_view_share") is not None:
        tiles.append((f"这篇占样本{data['work_metric']}", f"{data['sample_view_share']:.1%}",
                      f"{data['work_count']} 条同类作品的累计{data['work_metric']}合计"))
    change = distribution.get("month_change")
    if change is not None:
        value = f"{'↓' if change < 0 else '↑'} {abs(change):.1%}" if change else "持平"
        tiles.append(("次月比这篇发布当月", value, "比较其他主帖的单帖浏览中位数"))
    items = "".join(f"<div><dt>{H(label)}</dt><dd><strong>{H(value)}</strong><span>{H(note)}</span></dd></div>"
                    for label, value, note in tiles)
    trend = ""
    monthly = distribution.get("monthly")
    annual = data.get("annual_posts")
    followers = data.get("follower_points")
    if monthly:
        title = "各月单帖累计浏览中位数"
        series = [(row["month"] + (" ◆" if row["event"] else ""), row["median"],
                   str(row["measured"]) + " 条", row["event"]) for row in monthly]
        explanation = f"◆ 为首看原作发布月。按整月比较其他主帖。取数 {data['snapshot']}。"
    elif comparison:
        title = "普通作品的累计播放中位数"
        series = [(side, value, f"{count} 条", False) for side, value, count in
                  zip(("发布前", "发布后"), comparison["medians"], comparison["counts"])]
        explanation = (f"前后各 {comparison['days']} 天，只看同期样本，排除发布当天。"
                       f"取数 {data['snapshot']}，各作品累计时间不同。")
    elif followers and len(followers) >= 3:
        title = "已查到的粉丝记录"
        explanation = "只画有公开记录的日期。粉丝变化对应的作品见正文。"
        points = followers
        if pair and data.get("archive_years") and len(followers) > 4:
            points = [followers[0], followers[1], followers[-2], followers[-1]]
            title = "粉丝记录的四个时间点"
            explanation = "速览取头两次和最近两次记录，完整数据在正文。"
        series = [(row["date"], row["count"], "", False) for row in points]
    elif data.get("work_series"):
        title = f"同类作品累计{data['work_metric']}（按发布日期）"
        multi_year = len({row["published_at"][:4] for row in data["work_series"]}) > 1
        series = [(row["published_at"][:7] if multi_year else row["published_at"][5:],
                   row["value"], "", row["id"] == focal.get("id")) for row in data["work_series"]]
        series = [(label + (" ◆" if featured else ""), value, count, featured)
                  for label, value, count, featured in series]
        explanation = f"◆ 为首看原作。取数 {data['snapshot']}。每篇发布时长不同。"
        if len(series) < data["work_count"]:
            explanation += f"从 {data['work_count']} 条按发布时间选出 {len(series)} 条展示。"
    elif annual:
        title = "多年发帖量"
        series = [(str(row["year"]) + ("*" if row["through"] else ""), row["posts"], "", False) for row in annual]
        cutoff = next((row["through"] for row in reversed(annual) if row["through"]), None)
        explanation = f"* 当年截至 {cutoff}。按公开来源口径。" if cutoff else "按公开来源口径。"
    else:
        series = []
    if series:
        scale = max(value for _, value, _, _ in series) or 1
        bars = "".join(
            f'<li class="{"pivot" if featured else ""}"><span>{H(label)}</span>'
            f'<span class="track" aria-hidden="true"><span style="width:{100 * value / scale:.2f}%"></span></span>'
            f'<span class="number" title="{value:,}">{H(compact_number(value))}'
            f'<small>{" · " + H(count) if count else ""}</small></span></li>'
            for label, value, count, featured in series
        )
        trend = (f'<figure aria-labelledby="overview-trend"><figcaption id="overview-trend">{H(title)}</figcaption>'
                 f'<ul class="overview-bars">{bars}</ul><p class="overview-note">{H(explanation)}</p></figure>')
    focal_line = ""
    if stats:
        metrics = f'{compact_number(focal["value"])} {focal["metric_label"]}'
        if focal["saves"] is not None:
            metrics += f' · {compact_number(focal["saves"])} 收藏'
        focal_line = (f'<p class="overview-focal"><a href="{H(focal["url"])}">首看原作</a>'
                      f' · {H(metrics)}</p>')
    if not (items or trend or pair_markup or archive_markup):
        return ""
    metrics = f'{focal_line}<div class="overview-columns">{trend}<dl>{items}</dl></div>' if items or trend else ""
    if pair and not trend:
        metrics = ""
    return (f'<aside class="channel-overview" aria-labelledby="overview-title"><header>'
            f'<strong id="overview-title">频道速览</strong>'
            f'<a href="{H(data["account_url"])}">{H(data["platform"])} 主页</a></header>'
            f'{pair_markup}{archive_markup}{metrics}</aside>')


def case_evidence_chart(title, rows, note, *, logarithmic=False):
    from math import log1p

    measured = [row for row in rows if row.get("value") is not None]
    if len(measured) < 2:
        return ""
    transform = log1p if logarithmic else float
    scale = max(transform(row["value"]) for row in measured) or 1
    bars = []
    entries = []
    for row in rows:
        label, value, url = row["label"], row["value"], row.get("url")
        info = row.get("note", "")
        css = row.get("style", "")
        if value is None:
            bars.append(f'<span title="{H(label + " · " + info)}"></span>')
            entries.append(f"<li>{H(label)} · {H(info)}</li>")
            continue
        display = f'{label} · {value:,}{(" · " + info) if info else ""}'
        bar = f'<i aria-hidden="true" style="height:{100 * transform(value) / scale:.2f}%"></i>'
        bars.append(f'<a class="{H(css)}" href="{H(url)}" aria-label="{H(display)}" title="{H(display)}">{bar}</a>')
        entries.append(f'<li><a href="{H(url)}">{H(display)}</a></li>')
    return (f'<section class="case-evidence"><h3>{H(title)}</h3><p>{H(note)}</p>'
            f'<div class="case-chart">{"".join(bars)}</div><p class="case-chart-range"><span>{H(rows[0]["label"])}</span>'
            f'<span>{H(rows[-1]["label"])}</span></p><details><summary>查看数值和来源</summary>'
            f'<ul>{"".join(entries)}</ul></details></section>')


def add_case_evidence(article, history, overview):
    distribution = overview.get("distribution", {})
    peaks = [{"label": row["week_start"], "value": row["views"], "url": row.get("url"),
              "note": (f'{row["measured"]}/{row["posts"]} 条有数'
                       if row["posts"] else "归档未见主帖"),
              "style": "featured" if row.get("featured") else ""}
             for row in distribution.get("weekly_peaks", [])]
    followers = [{"label": row["date"], "value": row["count"], "url": row["url"],
                  "note": " · ".join(filter(None, (row.get("qualifier"), row["kind"]))),
                  "style": "self-reported" if "自述" in row["kind"] else ""}
                 for row in overview.get("follower_points", [])]
    annual = [{"label": str(row["year"]), "value": row["posts"],
               "url": (row.get("highest") or {}).get("url") or overview.get("archive_source"),
               "note": (f"截至 {overview['archive_snapshot'][5:]}"
                        if str(row["year"]) == overview["archive_snapshot"][:4] else "")}
              for row in overview.get("archive_years", [])]
    annual_scope = "现存公开目录" if overview.get("archive_complete") else "目录已见投稿"
    charts = [
        case_evidence_chart("粉丝历史", followers, "按记录顺序展示。空心为自述或转引，实心为公开统计。"),
        case_evidence_chart("每年发了多少条", annual,
                            f"按{annual_scope}计。点柱可打开对应年份的原作或目录。"),
        case_evidence_chart("每周浏览最高的主帖", peaks,
                            "柱高为对数刻度。点柱可打开对应原帖，周数值含收录条数。", logarithmic=True),
    ]
    table = next((p for p in history.find_next_siblings(["p", "h2"])
                  if p.name == "h2" or p.get_text(strip=True) == "历年投稿与当年播放最高的作品"), None)
    anchor = history.find_next_sibling()
    if annual and table and table.name == "p":
        for markup in charts:
            if markup:
                table.insert_before(parse(markup).section)
    elif anchor and anchor.name == "p":
        for markup in reversed(charts):
            if markup:
                anchor.insert_after(parse(markup).section)
    else:
        for markup in reversed(charts):
            if markup:
                history.insert_after(parse(markup).section)
    pitfalls = article.find("h2", string="踩过的坑")
    extremes = distribution.get("extremes")
    if pitfalls and extremes:
        columns = []
        for key, label in (("high", "浏览较高"), ("low", "浏览较低")):
            links = "".join(f'<li><a href="{H(row["url"])}">{H(row["date"])} · {H(row["form"])}</a> '
                            f'<strong>{row["views"]:,}</strong></li>' for row in extremes[key])
            columns.append(f'<div><h3>{label}</h3><ul>{links}</ul></div>')
        pitfalls.insert_after(parse(f'<section class="case-evidence"><div class="case-extremes">{"".join(columns)}</div>'
                                    '<p>按同一次快照的逐帖样本排列。点日期看原作。</p></section>').section)


def add_original_minute_links(soup, article, original_minutes):
    if not original_minutes:
        return
    heading = article.find("h2", string=CASE_BREAKOUT)
    if heading is None:
        return
    for paragraph in heading.next_siblings:
        if getattr(paragraph, "name", None) == "h2":
            break
        if getattr(paragraph, "name", None) != "p":
            continue
        works = set()
        for link in paragraph.select("a[href]"):
            parts = urlsplit(link["href"])
            if parts.scheme == "https" and parts.netloc == "www.bilibili.com" and re.fullmatch(
                DIRECT_WORK["B站"], parts.path.rstrip("/")
            ):
                works.add(f"https://www.bilibili.com{parts.path.rstrip('/')}/")
        if len(works) != 1:
            continue
        url = works.pop()
        minutes = set(original_minutes.get(url, ())) | set(original_minutes.get(url.rstrip("/"), ()))
        for node in list(paragraph.children):
            if not isinstance(node, NavigableString):
                continue
            start = 0
            for match in MINUTE_REFERENCE.finditer(node):
                minute = int(match[1])
                if minute not in minutes:
                    continue
                node.insert_before(node[start:match.start()])
                link = soup.new_tag("a", href=f"{url}?t={minute * 60}")
                link.string = match[0]
                node.insert_before(link)
                start = match.end()
            if start:
                node.replace_with(node[start:])


def render_markdown_article(file, key, *, approved_images=None, markdown=None, overview=None):
    parser = MD if approved_images is None else MarkdownIt("commonmark").enable("table").enable("strikethrough")
    source = file.read_text(encoding="utf-8") if markdown is None else markdown
    # A work title can contain a literal pipe. Preserve the label and the table columns.
    source = TABLE_WORK_LINK.sub(
        lambda match: match[1] + re.sub(r"(?<!\\)\|", "&#124;", match[2]) + match[3], source
    )
    soup = parse("<article>" + parser.render(source) + "</article>")
    article = soup.article
    seen_images = set()

    def image_uri(source):
        path = file.parent / source
        if approved_images is not None:
            if source not in approved_images or not path.resolve().is_relative_to(file.parent.resolve()):
                raise ValueError(f"图像未经本次报告核对：{source}")
        elif source.startswith(("http:", "https:")):
            raise ValueError(f"{file.name} 有外部依赖图片 {source}")
        data = path.read_bytes()
        if approved_images is not None and hashlib.sha256(data).hexdigest() != approved_images[source]:
            raise ValueError(f"图像内容与成稿回执不一致：{source}")
        seen_images.add(source)
        return embed_image(path, data)

    for img in article.select("img"):
        img["src"] = image_uri(unquote(img["src"]))
        img["loading"] = "lazy"
    for table in list(article.select("table")):
        if "table-scroll" not in table.parent.get("class", []):
            table.wrap(soup.new_tag("div", attrs={"class": "table-scroll"}))
    for a in list(article.select("a[href]")):
        href = unquote(a["href"])
        if href.startswith(("https://", "http://", "#", "data:")):
            if approved_images is not None and not href.startswith("https://"):
                raise ValueError(f"成稿含未经核对的链接：{href}")
            continue
        src = file.parent / href
        if approved_images is None and src.is_file() and src.suffix.lower() in {".png", ".jpg", ".webp", ".jpeg"}:
            tag = soup.new_tag("img", alt=a.get_text(" ", strip=True), src=image_uri(href), loading="lazy")
            a.replace_with(tag)
        else:
            raise ValueError(f"{file.name} 含未交付的相对链接 {href}")
    if approved_images is not None and set(approved_images) != seen_images:
        raise ValueError("导出正文缺少成稿回执确认的原作图像。")
    if not article.h1:
        raise ValueError(f"{file.name} 缺文章标题")
    headings = article.select("h2")
    labels = {heading.get_text(strip=True) for heading in headings}
    history = article.find("h2", string=CASE_HISTORY) if overview and overview.get("channels") else None
    toc = soup.new_tag("details", attrs={"class": "contents front-contents" if history else "contents"})
    if approved_images is not None and not history and (
        overview or {"先认识这个账号", "这个账号怎么做起来的", "怎么用到自己的内容里"} <= labels
    ):
        toc["open"] = ""
    summary = soup.new_tag("summary")
    summary.string = "十项报告目录" if approved_images is None else "报告目录"
    toc.append(summary)
    ordered = soup.new_tag("ol")
    toc.append(ordered)
    for i, heading in enumerate(headings, 1):
        ident = "breakout" if heading.get_text(strip=True) in {"爆点", CASE_BREAKOUT} else f"{key}-{i}"
        heading["id"] = ident
        item = soup.new_tag("li")
        link = soup.new_tag("a", href="#" + ident)
        link.string = heading.get_text(" ", strip=True)
        item.append(link)
        ordered.append(item)
    first_section = (article.find("h2") if article.find(id="breakout")
                     else article.find("h2", string="近期内容怎么展开"))
    if history and first_section:
        intro = article.h1.find_next_sibling()
        anchor = intro if intro and intro.name == "p" and not intro.find("a") else article.h1
        anchor.insert_after(toc)
        first_section["class"] = "case-summary"
    elif approved_images is not None and first_section:
        first_section.insert_before(toc)
    else:
        following = article.h1.find_next_sibling()
        anchor = following if approved_images is not None and following and following.name == "p" else article.h1
        anchor.insert_after(toc)
    if overview:
        add_original_minute_links(soup, article, overview.get("original_minutes", {}))
        if overview.get("channels"):
            identity = "".join(f'<li><a href="{H(row["url"])}">{H(row["label"])}</a></li>'
                               for row in overview["channels"])
            name = H(overview.get("name") or overview["platform"])
            article.h1.insert_before(parse(f'<div class="case-identity"><strong>{name}</strong>'
                                           f'<ul aria-label="已核账号渠道">{identity}</ul></div>').div)
        if markup := overview_markup(overview):
            toc.insert_before(parse(markup).aside)
        if history:
            add_case_evidence(article, history, overview)
        for img in article.select("p > img"):
            caption = img.parent.find_previous_sibling()
            if caption and caption.name == "p":
                caption["class"] = ["original-caption"]
        focal = overview.get("representative")
        if focal and article.select_one(".channel-overview"):
            briefing = ("请结合这些公开原作，帮我把这份案例的方法用到我的账号上。先问我做给谁看、"
                        "用什么平台，再用我的一个真实选题写一个可试的版本。\n"
                        f'{article.h1.get_text(" ", strip=True)}\n' + overview.get("summary_line", "") + "\n"
                        + focal["url"])
            briefing = re.sub(r"\[([^\]]+)\]\(https://[^)]+\)", r"\1", briefing).replace("**", "")
            control = parse(f'<details class="case-copy"><summary>把这份案例交给我的 Agent</summary>'
                            f'<textarea rows="4" readonly aria-label="可复制的案例内容">{H(briefing)}</textarea>'
                            '<button type="button">复制</button></details>').details
            article.select_one(".channel-overview").append(control)
        related = [row for row in overview.get("related_works", []) if not focal or row["url"] != focal["url"]]
        if related:
            links = "".join(f'<li><a href="{H(row["url"])}">{H(row["title"])}</a></li>' for row in related)
            article.append(parse(f'<section class="case-evidence"><h3>接着看这些原作</h3><ul>{links}</ul></section>').section)
    return article


def finish_article(article, key):
    article["id"] = key
    article["class"] = "report"
    for link in article.select("a[href]"):
        if link["href"].startswith(("http://", "https://")):
            link["target"] = "_blank"
            link["rel"] = "noopener noreferrer"
    return article


def export_report(file, output, *, word_output=None):
    from creator_workflow import breakout_section

    if file.name != "报告.md" or output.suffix.lower() != ".html":
        raise ValueError("请指定已保存的报告.md 和新的 .html 输出路径。")
    receipt = json.loads((file.parent / "依据" / "回执.json").read_text(encoding="utf-8"))
    markdown = file.read_bytes()
    report_format = receipt.get("report_format")
    if (report_format not in {"single_reader_report", "single_creator_case"} or receipt["template_issues"]
            or not receipt["matches_native_final"]
            or hashlib.sha256(markdown).hexdigest() != receipt["report_sha256"]):
        raise ValueError("正文与本次单篇成稿回执不一致。")
    source = markdown.decode("utf-8")
    if report_format == "single_creator_case":
        breakout = breakout_section(source)
        if not breakout or hashlib.sha256(breakout.encode()).hexdigest() != receipt["breakout_sha256"]:
            raise ValueError("爆点与本次样本计算的成稿回执不一致。")
    overview = receipt.get("case_overview")
    article = finish_article(render_markdown_article(
        file, "report", approved_images=receipt["image_files_sha256"], markdown=source, overview=overview
    ), "report")
    if word_output is not None:
        href = quote(relpath(word_output, start=output.parent))
        download = parse(f'<p class="report-download"><a href="{href}" download>下载 Word 报告</a></p>').p
        article.h1.insert_after(download)
    if overview:
        article["class"] = ["report", "case-report"]
    html_text = doc(article.h1.get_text(" ", strip=True), str(article), single=True, date_label="",
                    css=CSS + CASE_CSS if overview else None)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as handle:
        handle.write(html_text)


