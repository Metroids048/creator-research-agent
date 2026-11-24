# 博主分析报告 Agent

输入一个公开创作者主页和你想弄清楚的问题，生成一篇可追溯到原作的中文报告。适合研究同行选题、频道栏目、代表作和同题作品的表现差异，也可以让报告根据现有素材给出一个可试拍的小样。

报告会结合可核的作品、指标快照和评论写作。比较会注明样本时间、分母和数据覆盖，有来源的封面与秒点会放在对应作品旁。支持导出一份可离线阅读的 HTML，导出时可把已核配图嵌入同一文件。

## 安装

需要 Python 3.10 或更高版本。成稿通过 `PATH` 上已登录的 Codex CLI 调用模型，取数、整理证据和导出有各自的命令。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install beautifulsoup4 markdown-it-py
python agent.py --help
```

抖音公开主页采集需要 Playwright 和 Google Chrome，B 站普通投稿页的浏览器补采也使用它们。YouTube 公开主页采集和本地材料导入无需 Playwright。

```bash
python -m pip install playwright
```

## 从公开主页出报告

把 `<频道名>` 换成公开频道的实际标识。每次成稿使用一个新输出目录。

```bash
python agent.py report \
  --account 'https://www.youtube.com/@<频道名>' \
  --niche '电子制作' \
  --question '这个频道哪些教程最值得看？我做第一条同类视频能从哪一步学起？' \
  --output ./runs/creator-case

python agent.py export ./runs/creator-case/报告.md \
  --output ./runs/creator-case.html
```

在 `report` 命令中加 `--collect-only` 可先查看取数回执，再决定是否成稿。B 站、抖音和 YouTube 支持从公开主页发起采集。X 和 Instagram 可使用本地已核作品、评论或公开正文。平台响应和匿名可见范围会影响数据覆盖，程序会把未取得的证据写入回执。

## 从手头材料出报告

将已核实的作品 CSV 放进同一目录，其中至少一份文件名以 `全部已取条目.csv` 或 `近期已核作品.csv` 结尾。可添加以 `账号.csv` 和 `评论样本.csv` 结尾的文件。作品至少需要平台、账号 ID、作品 ID 和原作链接。建议同时提供标题、发布日期、指标采集日期及可核指标。

```bash
python agent.py report ./inputs \
  --account 'https://space.bilibili.com/<UID>' \
  --question '同系列作品的开头有哪些差异？' \
  --output ./runs/imported-case
```

`--review` 可以附上同题对照、原片观察或评论复核 JSON，`--material` 可以多次指定已核 Markdown。只整理证据时用 `prepare`。CSV 字段、复核结构和补采入口见[工作流](docs/框架与工作流.md)。

## 输出与验证

- `报告.md` 是通过本次保存检查的成稿。
- `依据/` 保存本次数据对照、覆盖说明、模型输入和验收回执。
- `export` 读取已保存的报告及相邻回执，生成可单文件打开的 HTML。

```bash
python -m unittest discover -s tests
```

仓库包含 CLI、采集与证据整理、成稿检查、HTML 导出、提示词和测试。`已核来源/链接索引.json` 初始为空，运行生成的材料留在本地。项目代码采用 [MIT License](LICENSE)。
