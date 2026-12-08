# -*- coding: utf-8 -*-
"""分集梗概（单元剧是点子.md）的解析、声明字段和检查。

每集以「### 第N集：标题」开头；第一个分集之前是本卷概要。2026-12-09 起每集加固定的声明字段，
写镜头稿时程序按这些名字从圣经里查表取条目（scripts/bible_context.py），不再整本圣经塞进提示词：

    **开场状态**：本集开始时人物在哪、关键道具在谁手里、门和机关是什么状态
    **出场角色**：周拾、赵泥鳅、铁头
    **道具**：火折子、陪葬铜镜
    **场景**：活墓甬道
    **专有名词**：紫府

只能写圣经里的名字或别名；圣经里没有的临时人物写「阿坤（临时）」，新场景写「出租屋（新场景）」。
没写这些字段的旧梗概照常能用（组装时退回整本圣经），用 backfill_prompt() 生成一次性补字段的提示词，AI 补完人审。
"""
from __future__ import annotations

import pathlib
import re

DECL_FIELDS = ("开场状态", "出场角色", "道具", "场景", "专有名词")
NAME_FIELDS = DECL_FIELDS[1:]  # 写名字列表的字段
IDEAS_FILE = "点子.md"
TEMP_MARK = re.compile(r"[（(](临时|新场景)[)）]\s*$")
_FIELD_RE = re.compile(r"^\s*(?:[-*]\s*)?\**\s*(" + "|".join(DECL_FIELDS) + r")\s*\**\s*[:：]\s*\**\s*(.*?)\s*$")
_EP_RE = re.compile(r"(?m)^###\s*第\s*(\d+)\s*集\s*[:：]?\s*(.*)$")


def split_names(s: str) -> list[str]:
    s = (s or "").strip().rstrip("。")
    if not s or s in ("无", "-", "—"):
        return []
    return [x.strip() for x in re.split(r"[,，、;；]", s) if x.strip()]


def synopsis_files(d: pathlib.Path) -> list[pathlib.Path]:
    files = sorted(p for p in d.glob("*分集梗概*.md") if ".bak" not in p.name)
    if (d / IDEAS_FILE).exists():  # 单元剧用「点子.md」代替分集梗概，格式相同
        files.append(d / IDEAS_FILE)
    return files


def parse_decl(body: str) -> dict | None:
    """一集正文里的声明字段。一个名字字段都没写时返回 None（旧梗概）。"""
    out: dict = {}
    for ln in body.splitlines():
        m = _FIELD_RE.match(ln)
        if m and m.group(1) not in out:
            out[m.group(1)] = m.group(2).strip()
    if not any(k in out for k in NAME_FIELDS):
        return None
    return {"state": out.get("开场状态", ""), **{k: split_names(out.get(k, "")) for k in NAME_FIELDS}}


def foreshadow_ids(body: str) -> list[str]:
    """本集「伏笔」字段里引用的伏笔编号（「伏笔2」「伏笔38」）。"""
    m = re.search(r"\*\*伏笔\*\*\s*[:：](.*)", body)
    return list(dict.fromkeys(re.findall(r"伏笔\s*(\d+)", m.group(1)))) if m else []


def parse(d: pathlib.Path) -> list[dict]:
    """[{ep, title, text, volume_intro, file, decl, foreshadow}]，按集号排序。
    text 与旧版 series_routes.parse_synopsis 完全一致（到分隔线或下一个大标题为止）。"""
    eps = []
    for f in synopsis_files(d):
        text = f.read_text(encoding="utf-8")
        parts = _EP_RE.split(text)
        intro = parts[0].strip()
        for i in range(1, len(parts) - 2, 3):
            body = re.split(r"(?m)^(?:---\s*$|##\s)", parts[i + 2])[0].strip()
            eps.append({"ep": int(parts[i]), "title": parts[i + 1].strip(), "text": body,
                        "volume_intro": intro, "file": f.name,
                        "decl": parse_decl(body), "foreshadow": foreshadow_ids(body)})
    eps.sort(key=lambda x: x["ep"])
    return eps


def find(d: pathlib.Path, ep: int) -> dict | None:
    return next((e for e in parse(d) if e["ep"] == ep), None)


# ============================================================
# 名字解析（声明的名字 → 圣经条目）
# ============================================================

def resolve(bible, decl: dict) -> dict:
    """声明字段 → {"chars": [角色名], "temps": [临时人物], "items": [道具名], "scenes": [场景名], "new_scenes": [],
    "terms": [专有名词或设定节标题], "unknown": {字段: [名字]}}。名字一律换成圣经正名。"""
    out = {"chars": [], "temps": [], "items": [], "scenes": [], "new_scenes": [], "terms": [],
           "unknown": {}}

    def bad(field, n):
        out["unknown"].setdefault(field, []).append(n)

    for n in decl.get("出场角色", []):
        if TEMP_MARK.search(n):
            out["temps"].append(TEMP_MARK.sub("", n).strip())
            continue
        c = bible.char(n)
        out["chars"].append(c["name"]) if c else bad("出场角色", n)
    for n in decl.get("道具", []):
        it = bible.item(n)
        out["items"].append(it["name"]) if it else bad("道具", n)
    for n in decl.get("场景", []):
        if TEMP_MARK.search(n):
            out["new_scenes"].append(TEMP_MARK.sub("", n).strip())
            continue
        sc = scene_by_name(bible, n)
        out["scenes"].append(sc) if sc else bad("场景", n)
    titles = lore_titles(bible)
    for n in decl.get("专有名词", []):
        if n in bible.terms or any(n in t for t in titles):
            out["terms"].append(n)
        else:
            bad("专有名词", n)
    for k in ("chars", "items", "scenes", "terms"):
        out[k] = list(dict.fromkeys(out[k]))
    return out


def scene_by_name(bible, name: str) -> str | None:
    """场景名或别名完全一致（不做包含匹配，location 的包含匹配留给 convert）。"""
    name = (name or "").strip()
    for n in bible.scenes:
        if name == n or name in bible.scene_aliases.get(n, []):
            return n
    return None


def lore_titles(bible) -> list[str]:
    """圣经里所有二、三级标题（去掉编号），专有名词字段可以直接写设定节的名字（「八门诀」「修为境界」）。"""
    out = []
    for m in re.finditer(r"(?m)^#{2,3}\s+(.+)$", bible.text):
        t = re.sub(r"^[\d.a-zA-Z]+\s*", "", m.group(1)).strip()
        t = re.sub(r"[（(].*$", "", t).strip()
        if t:
            out.append(t)
    return out


# ============================================================
# 梗概检查
# ============================================================

def lint_episode(bible, syn: dict, anthology: bool = False) -> dict:
    """单集梗概的声明检查。errors：声明的名字在圣经里查不到；warnings：正文明显提到但没声明（只提醒，不决定裁剪）。"""
    errors, warnings = [], []
    w = f"第{syn['ep']}集"
    decl = syn.get("decl")
    if decl is None:
        warnings.append(f"{w}：没写声明字段（{'、'.join(DECL_FIELDS)}），写镜头稿时会整本圣经都带上；"
                        "用「补字段提示词」让 AI 补一次")
        return {"errors": errors, "warnings": warnings}
    r = resolve(bible, decl)
    hint = {"出场角色": "写圣经角色名或别名；圣经里没有的临时人物写「名字（临时）」",
            "道具": "写圣经道具表里的名字或别名", "场景": "写圣经固定场景表里的名字；新场景写「地点（新场景）」",
            "专有名词": "写圣经专有名词表里的词，或设定章节的名字"}
    for field, names in r["unknown"].items():
        (warnings if field in ("场景", "专有名词") else errors).append(
            f"{w}：{field}「{'、'.join(names)}」在圣经里查不到（{hint[field]}）")
    if not anthology and not decl.get("state"):
        warnings.append(f"{w}：没写开场状态（人物在哪、关键道具在谁手里、门和机关的状态）")
    # 正文提到但没声明：只用来提醒（裁剪以声明为准，漏了由镜头稿 lint 发现后自动补带）
    body = re.sub(r"(?m)^\s*(?:[-*]\s*)?\**(?:" + "|".join(DECL_FIELDS) + r")\**\s*[:：].*$", "", syn["text"])
    body = re.sub(r"\*\*伏笔\*\*.*", "", body)  # 伏笔栏常提到别集的东西
    miss_c = [c["name"] for c in bible.chars.values() if c["name"] not in r["chars"]
              and any(len(a) >= 2 and a in body for a in c["aliases"])]
    miss_i = [it["name"] for it in bible.items.values() if it["name"] not in r["items"]
              and any(len(a) >= 2 and a in body for a in it["aliases"])]
    miss_s = [n for n in bible.scenes if n not in r["scenes"]
              and any(len(a) >= 2 and a in body for a in [n, *bible.scene_aliases.get(n, [])])]
    miss_t = [t for t in bible.terms if t not in r["terms"] and t in body]
    for field, names in (("出场角色", miss_c), ("道具", miss_i), ("场景", miss_s), ("专有名词", miss_t)):
        if names:
            warnings.append(f"{w}：正文提到了{'、'.join(names)}，但「{field}」里没声明（只在画面外提到的可以不管）")
    return {"errors": errors, "warnings": warnings}


def lint_all(d: pathlib.Path, bible, anthology: bool = False) -> dict:
    eps = parse(d)
    out = {"errors": [], "warnings": [], "missing_decl": []}
    for syn in eps:
        r = lint_episode(bible, syn, anthology)
        out["errors"] += r["errors"]
        out["warnings"] += r["warnings"]
        if syn["decl"] is None:
            out["missing_decl"].append(syn["ep"])
    return out


# ============================================================
# 一次性补字段：给旧梗概用。AI 补完、人审，再合并进梗概文件（不自动猜）
# ============================================================

def name_catalog(bible) -> str:
    """圣经里能写进声明字段的名字清单（只有名字和别名，不带描述，短）。"""
    lines = ["【角色（出场角色只能写这里的名字或别名）】"]
    for c in bible.chars.values():
        al = [a for a in c["aliases"] if a != c["name"]]
        lines.append(f"- {c['name']}" + (f"（别名：{'、'.join(al)}）" if al else ""))
    lines.append("【道具】")
    for it in bible.items.values():
        al = [a for a in it["aliases"] if a != it["name"] and not re.search(r"[（(]", a)]
        lines.append(f"- {it['name']}" + (f"（别名：{'、'.join(al)}）" if al else ""))
    if bible.scenes:
        lines.append("【固定场景】")
        for n in bible.scenes:
            al = [a for a in bible.scene_aliases.get(n, []) if a != n]
            lines.append(f"- {n}" + (f"（别名：{'、'.join(al)}）" if al else ""))
    if bible.terms:
        lines.append("【专有名词（括号里是最早能出现的集）】")
        lines.append("、".join(f"{t}（第{e}集）" for t, e in bible.terms.items()))
    lines.append("【设定章节（专有名词也可以写这些章节名，表示本集要用到这一节的设定）】")
    lines.append("、".join(dict.fromkeys(lore_titles(bible))))
    return "\n".join(lines)


def backfill_prompt(d: pathlib.Path, bible, eps: list[int] | None = None) -> str:
    """给没写声明字段的集生成补字段提示词。eps 为空 = 所有缺字段的集。"""
    todo = [s for s in parse(d) if (eps and s["ep"] in eps) or (not eps and s["decl"] is None)]
    if not todo:
        return ""
    head = (
        "下面是一部连续剧的分集梗概和设定圣经里的名字清单。请给每一集补上五个声明字段，只输出这些字段，不要改写梗概。\n"
        "格式（每集一块，照抄集号和标题）：\n"
        "### 第N集：标题\n"
        "**开场状态**：本集开始时主要人物在哪里、关键道具在谁手里、门和通道等机关是什么状态（一两句）\n"
        "**出场角色**：本集画面里出现的角色，顿号分隔\n"
        "**道具**：本集画面里出现的圣经道具\n"
        "**场景**：本集的场景\n"
        "**专有名词**：本集台词或画面要用到的专有名词、设定章节名\n\n"
        "要求：\n"
        "- 只能写清单里的名字或别名，不要自己造名字；清单里没有的临时人物写「名字（临时）」，清单里没有的地点写「地点（新场景）」。\n"
        "- 只写本集真正出现的：回忆里出现的人也算出场；只在台词里被提到、画面里没有的人不算。\n"
        "- 专有名词只写本集第一次用到或要用到的；按清单括号里的集数，后面才能出现的词不要写。\n"
        "- 某个字段没有就写「无」。\n"
        "- 开场状态要和上一集的结尾接得上。\n"
        "- 把结果放在一个 ```markdown 代码块里。\n"
    )
    body = "\n\n".join(f"### 第{s['ep']}集：{s['title']}\n{s['text']}" for s in todo)
    return f"{head}\n{name_catalog(bible)}\n\n{'=' * 20} 分集梗概 {'=' * 20}\n\n{body}\n"


def parse_backfill(text: str) -> dict[int, dict[str, str]]:
    """AI 回的补字段结果 → {集号: {字段: 原文值}}。"""
    m = re.search(r"```(?:markdown|md)?[ \t]*\n(.*?)```", text, re.S)
    text = m.group(1) if m else text
    out: dict[int, dict[str, str]] = {}
    parts = _EP_RE.split(text)
    for i in range(1, len(parts) - 2, 3):
        fields = {}
        for ln in parts[i + 2].splitlines():
            fm = _FIELD_RE.match(ln)
            if fm:
                fields[fm.group(1)] = fm.group(2).strip()
        if fields:
            out[int(parts[i])] = fields
    return out


def merge_fields(text: str, fields_by_ep: dict[int, dict[str, str]]) -> tuple[str, list[int]]:
    """把声明字段写进梗概原文：放在每集标题下面（有「**剧情**」就放它前面），已有的同名字段整行替换。
    返回 (新文本, 改了的集号)。"""
    lines = text.split("\n")
    changed = []
    i = 0
    out = []
    while i < len(lines):
        m = _EP_RE.match(lines[i])
        if not m or int(m.group(1)) not in fields_by_ep:
            out.append(lines[i])
            i += 1
            continue
        ep = int(m.group(1))
        fields = fields_by_ep[ep]
        out.append(lines[i])
        i += 1
        # 本集正文范围：到下一个「### 第」或分隔线、大标题为止
        j = i
        while j < len(lines) and not _EP_RE.match(lines[j]) and not re.match(r"^(---\s*$|##\s)", lines[j]):
            j += 1
        body = [ln for ln in lines[i:j] if not (_FIELD_RE.match(ln) and _FIELD_RE.match(ln).group(1) in fields)]
        block = [f"**{k}**：{fields[k]}" for k in DECL_FIELDS if k in fields]
        at = next((k for k, ln in enumerate(body) if re.match(r"^\s*\*\*剧情\*\*", ln)), None)
        if at is None:  # 没有「剧情」字段：跳过开头的空行和引用说明，放在正文最前面
            at = 0
            while at < len(body) and (not body[at].strip() or body[at].lstrip().startswith(">")):
                at += 1
        before = [""] if at > 0 and body[at - 1].strip() else []
        after = [""] if at < len(body) and body[at].strip() else []
        out += body[:at] + before + block + after + body[at:]
        changed.append(ep)
        i = j
    return "\n".join(out), changed


def apply_backfill(d: pathlib.Path, text: str, dry_run: bool = False) -> dict:
    """把 AI 补好的声明字段合并进梗概文件（改之前备份到 _history/）。返回 {changed: {文件名: [集号]}, fields}。"""
    import shutil
    import time
    fields = parse_backfill(text)
    out = {"changed": {}, "fields": {str(k): v for k, v in fields.items()}}
    if not fields:
        return out
    for f in synopsis_files(d):
        old = f.read_text(encoding="utf-8")
        new, changed = merge_fields(old, fields)
        if changed and new != old:
            out["changed"][f.name] = changed
            if not dry_run:
                h = f.parent / "_history"
                h.mkdir(exist_ok=True)
                shutil.copy2(f, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{f.name}")
                f.write_text(new, encoding="utf-8")
    return out


def main():
    import argparse
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
    import series as S
    ap = argparse.ArgumentParser(description="分集梗概的声明字段：检查 / 补字段提示词 / 合并 AI 补好的字段")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("check"); a.add_argument("series_dir")
    a = sub.add_parser("backfill-prompt"); a.add_argument("series_dir"); a.add_argument("episodes", nargs="*", type=int)
    a.add_argument("--out")
    a = sub.add_parser("apply", help="把 AI 回复（含 ```markdown 代码块）里的字段合并进梗概")
    a.add_argument("series_dir"); a.add_argument("reply_file"); a.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    d = pathlib.Path(args.series_dir).resolve()
    cfg, bible = S.load_series(d)
    if args.cmd == "check":
        r = lint_all(d, bible, S.is_anthology(cfg))
        for m in r["errors"]:
            print("  ❌", m)
        for m in r["warnings"]:
            print("  ⚠️", m)
        print(f"缺声明字段的集：{r['missing_decl'] or '无'}")
        sys.exit(1 if r["errors"] else 0)
    if args.cmd == "backfill-prompt":
        p = backfill_prompt(d, bible, args.episodes or None)
        if args.out:
            pathlib.Path(args.out).write_text(p, encoding="utf-8")
            print(f"已写入 {args.out}（{len(p)} 字）")
        else:
            print(p or "所有集都写了声明字段")
        return
    r = apply_backfill(d, pathlib.Path(args.reply_file).read_text(encoding="utf-8"), args.dry_run)
    print(("（试运行，没写文件）" if args.dry_run else "") + f"改动：{r['changed'] or '无'}")


if __name__ == "__main__":
    main()
