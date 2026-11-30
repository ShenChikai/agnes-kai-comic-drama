"""打印项目剧本的台词（lines），按镜头分组输出到终端。

用法：python print_lines.py <project_id>     打印该项目的台词
      python print_lines.py -l               列出所有项目（project_id 与项目名称）
例：  python print_lines.py project_1795890535
"""
import datetime
import json
import pathlib
import re
import sys
import unicodedata

OUTPUT_BASE = pathlib.Path.home() / ".qclaw" / "workspace" / "output"  # 与 web/server.py 一致
KIND = {"os": "内心", "dialogue": "对话", "shout": "喊"}
PUNCT = r"[，。！？、…—「」：；,.!?\s]"


def width(s: str) -> int:
    """终端显示宽度：中文等全角字符占 2 列。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def list_projects() -> None:
    """按最近修改时间倒序列出项目（与 web 首页的项目列表一致，名称取 script.json 的 title）。"""
    if not OUTPUT_BASE.exists():
        sys.exit(f"找不到输出目录：{OUTPUT_BASE}")
    dirs = sorted((d for d in OUTPUT_BASE.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    rows = []
    for d in dirs:
        title, n = "（无剧本）", ""
        sp = d / "script.json"
        if sp.exists():
            try:
                s = json.loads(sp.read_text(encoding="utf-8"))
                title, n = s.get("title") or "（无标题）", f"{len(s.get('scenes', []))}镜"
            except (json.JSONDecodeError, OSError):
                title = "（剧本无法读取）"
        mtime = datetime.datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        rows.append((d.name, mtime, n, title))
    w = max((len(r[0]) for r in rows), default=0) + 2
    for pid, mtime, n, title in rows:
        print(f"{pid:<{w}}{mtime}  {n:<5}{title}")


def main() -> None:
    if len(sys.argv) == 2 and sys.argv[1] in ("-l", "--list"):
        return list_projects()
    if len(sys.argv) != 2:
        sys.exit("用法：python print_lines.py <project_id>   或   python print_lines.py -l")
    path = OUTPUT_BASE / sys.argv[1] / "script.json"
    if not path.exists():
        sys.exit(f"找不到剧本：{path}")
    script = json.loads(path.read_text(encoding="utf-8"))
    names = {c.get("id"): c.get("name", c.get("id")) for c in script.get("characters", [])}

    rows = []  # (镜头, 标签, 台词)
    for sc in script.get("scenes", []):
        # v2 剧本用 lines；旧剧本只有 dialogue
        lines = sc.get("lines") or [dict(d, type=d.get("type", "dialogue")) for d in sc.get("dialogue", [])]
        for ln in lines:
            text = (ln.get("text") or "").strip()
            if text:
                label = f"{names.get(ln.get('character'), ln.get('character', '?'))}({KIND.get(ln.get('type'), ln.get('type', '?'))}):"
                rows.append((sc["id"], label, text))

    col = max((width(r[1]) for r in rows), default=0) + 4
    total_chars = total_sec = 0
    for sc in script.get("scenes", []):
        mine = [r for r in rows if r[0] == sc["id"]]
        n = sum(len(re.sub(PUNCT, "", r[2])) for r in mine)
        sec = sc.get("seconds")
        total_chars += n
        total_sec += sec or 0
        rate = f"  [{sec}s · {n}字 · {n / sec:.1f}字/秒]" if sec else f"  [{n}字]"
        print(f"{sc['id']}{rate}")
        for _, label, text in mine:
            print(label + " " * (col - width(label)) + text)
        print()
    if total_sec:
        print(f"合计：{len(rows)} 句，{total_chars} 字，{total_sec} 秒，{total_chars / total_sec:.1f} 字/秒")


if __name__ == "__main__":
    main()
