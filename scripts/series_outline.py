"""从设定圣经生成《全剧大纲》.md；加 --pdf 时再把圣经、大纲、分集梗概打印成 PDF。

用户 2026-12-04：改了圣经就要重新生成全剧大纲；同日改主意，不再用 PDF，只看 md。

用法：
    .venv/Scripts/python.exe scripts/series_outline.py "output/破禁修仙"                 # 只重新生成 全剧大纲.md
    .venv/Scripts/python.exe scripts/series_outline.py "output/破禁修仙" --pdf           # 另外把所有文档打成 PDF
    .venv/Scripts/python.exe scripts/series_outline.py "output/破禁修仙" --pdf 圣经 卷一  # 只打文件名里带这些字的

- 全剧大纲：从圣经里标题含「全剧总纲」「分卷表」的两节（必需）和剧特有的几节（OUTLINE_SECTIONS，如「破禁之路」「守史铁律」）摘出来，写成《剧名》全剧大纲.md。
  它只是摘录，以圣经为准：要改大纲，改圣经，再跑一遍这个脚本；不要直接改大纲 md（下次会被覆盖）。
- PDF（可选）：圣经、全剧大纲、所有「…分集梗概…」.md → 同名 .pdf，用本机 Chrome 无头打印；markdown 库见 requirements.txt。
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tempfile

import markdown

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]

CSS = """
@page { size: A4; margin: 16mm 14mm; }
body { font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif;
       font-size: 10.5pt; line-height: 1.65; color: #1f2328; }
h1 { font-size: 22pt; border-bottom: 3px solid #8b2e2e; padding-bottom: 6px; color: #5a1e1e; }
h2 { font-size: 15pt; margin-top: 26px; border-left: 5px solid #8b2e2e; padding-left: 8px; color: #5a1e1e;
     page-break-after: avoid; }
h3 { font-size: 12.5pt; margin-top: 18px; color: #333; page-break-after: avoid; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 14px; font-size: 9pt; }
th, td { border: 1px solid #c9c9c9; padding: 4px 6px; vertical-align: top; text-align: left; }
th { background: #f3ece6; }
tr { page-break-inside: avoid; }
blockquote { margin: 8px 0; padding: 6px 12px; background: #f7f5f2; border-left: 4px solid #c8b9a6; color: #444; }
blockquote p { margin: 4px 0; }
code { font-family: Consolas, monospace; background: #f2f2f2; padding: 0 3px; border-radius: 3px; }
hr { border: none; border-top: 1px solid #ddd; margin: 18px 0; }
ul, ol { padding-left: 22px; }
"""

_LIST = re.compile(r"^(\s*)([-*]|\d+\.)\s")


def md_to_html(text: str) -> str:
    # python-markdown 要求列表前有空行、子列表缩进 4 格；剧本文档里常是两格缩进、紧贴上一段
    out = []
    for line in text.splitlines():
        if re.match(r"^( {2,3})([-*]|\d+\.)\s", line):
            line = "    " + line.lstrip()
        if (_LIST.match(line) and out and out[-1].strip() and not _LIST.match(out[-1])
                and not out[-1].startswith("    ") and not line.startswith("    ")):
            out.append("")
        out.append(line)
    text = "\n".join(out)
    body = markdown.markdown(text, extensions=["tables", "sane_lists", "nl2br"])
    title = text.splitlines()[0].lstrip("# ").strip() if text else ""
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{title}</title>'
            f"<style>{CSS}</style></head><body>{body}</body></html>")


# 大纲摘哪几节：按标题里的关键词找（编号随便），(关键词, 大纲里的标题, 是否必需)
OUTLINE_SECTIONS = [
    ("全剧总纲", "全剧总纲", True),
    ("破禁之路", "破禁之路", False),   # 《破禁修仙》2.2a
    ("守史铁律", "守史铁律", False),   # 《山河密档》2.2
    ("分卷表", "分卷表", True),
]
CN_NUM = "一二三四五六七八九十"


def outline_md(bible_text: str, show: str) -> str:
    """全剧大纲：从圣经里摘「全剧总纲」「分卷表」和剧特有的几节（标题按关键词匹配，编号和括号说明改了也找得到）。"""
    def section(keyword: str) -> tuple[str, str] | None:
        m = re.search(rf"^(#{{2,3}}) [^\n]*{keyword}[^\n]*\n", bible_text, re.M)
        if not m:
            return None
        level = len(m.group(1))
        nxt = re.compile(rf"^#{{1,{level}}} ", re.M).search(bible_text, m.end())
        title = m.group(0).strip().lstrip("#").strip()
        return title, bible_text[m.end():nxt.start() if nxt else len(bible_text)].strip("\n")

    parts, found = [], []
    for kw, head, required in OUTLINE_SECTIONS:
        sec = section(kw)
        if sec is None:
            if required:
                raise SystemExit(f"圣经里找不到标题含「{kw}」的一节，全剧大纲没法摘")
            continue
        found.append(sec[0])
        parts.append(f"## {CN_NUM[len(parts)]}、{head}\n\n{sec[1]}\n")
    src = "、".join(f"「{t}」" for t in found)
    return (f"# {show}全剧大纲\n\n> 本文由 scripts/series_outline.py 从设定圣经的 {src} 自动摘出，以圣经为准。"
            f"要改大纲请改圣经再重新生成，直接改这份文件会被下次生成覆盖。\n\n" + "\n".join(parts))


def chrome() -> str:
    for c in CHROME_CANDIDATES:
        if pathlib.Path(c).exists():
            return c
    raise SystemExit("找不到 Chrome / Edge，没法打印 PDF")


def print_pdf(html: str, pdf: pathlib.Path) -> int:
    with tempfile.TemporaryDirectory() as td:
        h = pathlib.Path(td) / "doc.html"
        h.write_text(html, encoding="utf-8")
        subprocess.run([chrome(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf}", h.as_uri()], check=True, capture_output=True)
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf.read_bytes()))


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    d = pathlib.Path(sys.argv[1])
    args = sys.argv[2:]
    want_pdf = "--pdf" in args
    only = [a for a in args if a != "--pdf"]
    bibles = sorted(d.glob("*设定圣经.md"))
    if not bibles:
        raise SystemExit(f"{d} 下没有「…设定圣经.md」")
    bible = bibles[0]
    show = bible.stem.replace("设定圣经", "")  # 「《破禁修仙》」
    btext = bible.read_text(encoding="utf-8")
    outline = outline_md(btext, show)
    outline_path = d / f"{show}全剧大纲.md"
    outline_path.write_text(outline, encoding="utf-8")
    print(f"  ✅ {outline_path.name}（从圣经重新生成）")
    if not want_pdf:
        return
    jobs: list[tuple[str, str, pathlib.Path]] = []  # (名字, markdown, pdf 路径)
    jobs.append((bible.stem, btext, bible.with_suffix(".pdf")))
    jobs.append((f"{show}全剧大纲", outline, d / f"{show}全剧大纲.pdf"))
    for f in sorted(d.glob("*分集梗概*.md")):
        jobs.append((f.stem, f.read_text(encoding="utf-8"), f.with_suffix(".pdf")))
    for name, md, pdf in jobs:
        if only and not any(k in name for k in only):
            continue
        pages = print_pdf(md_to_html(md), pdf.resolve())
        print(f"  ✅ {pdf.name}（{pages} 页）")


if __name__ == "__main__":
    main()
