# -*- coding: utf-8 -*-
"""写镜头稿时带哪些圣经条目：按梗概里声明的名字查表，不用正则去自由文本里猜（2026-12-09，任务阶段 1）。

三层：
- 常驻（每集都带）：圣经开头、制作参数（禁用词）、剧名卖点、世界观第一节（摘要）、叙事规则（专有名词表只留
  已解锁的）、称呼、主要角色速查（名字 + 身份 + 一句性格）、以及圣经里没归类的章节（宁可多带）。
- 本集：声明到的角色完整条目（4.1 段落 / 4.2 表行、音色卡、出场字幕、持握规则）、道具（7.1 形制和标记）、
  场景（固定场景表）、本集梗概引用到的伏笔、法术特效表里已解锁的行，以及标题或正文命中声明名字的设定小节。
- 不进：没声明的角色/道具/场景详情、后面才解锁的专有名词和法术、全剧总纲、4.3 定妆描述、7.1b 出图补充、
  8a 分镜短描述（这三样给出图和程序用）、风格参考、暗线/分卷表（后面的剧情，给了会提前写，规则 22）。
- 主线：常驻层只带精简版（截到本集为止，见 mainline_digest；第二轮任务 1.2，2026-12-09）。

每个条目有一个键（「角色:周拾」「道具:火折子」「设定:修为境界」……），网页上可以手动勾选增删（include/exclude），
镜头稿 lint 发现用了没带进去的条目时自动加进 include（episodes/.context/epNN.json）。
"""
from __future__ import annotations

import json
import pathlib
import re
import time

# 标题关键词 → 类别（先匹配先得）。标题去掉编号后比对
EXCLUDE_WORDS = ("全剧总纲", "定妆描述", "出图补充", "分镜短描述", "风格参考", "暗线", "分卷表")
EXCLUDE_WHY = "后面的剧情、出图和程序用的内容不进写稿提示词（规则 22；外观由转换器补）"
# 标准模板（docs/设定圣经模板.md、现有圣经）里会被排除的章节标题：去掉编号、括号和「：」后面的说明后，
# 以这些开头的算标准标题，照旧安静地排除；关键词命中、但不是标准标题的（比如以后新加的「人物暗线速查」），
# 照样排除，但在组装结果里醒目提醒（第二轮任务 1.3，2026-12-09）
STANDARD_EXCLUDED = ("全剧总纲", "定妆描述", "角色定妆描述", "出图补充", "道具出图补充", "分镜短描述",
                     "风格参考", "暗线", "分卷表")
# 「主线」不再整节排除（第二轮任务 1.2）：里面有主角的长期目标和动机。放常驻层，只带精简版：
# 按条目逐句截到「本集之后」的剧情之前（第N集 / 第N卷 / 卷N 换算成集数，超过本集就截断）；
# 条目里写着「到……才揭」「真相」之类的整条只留加粗小标题；整节一个集数卷数都没写的，取第一段；最后限 MAINLINE_MAX 字
MAINLINE_MAX = 800
MAINLINE_FIRST_N = 300
REVEAL_WORDS = ("才揭", "揭一半", "揭开", "揭穿", "才知道", "真相", "才说破")
FILTERED = (  # (关键词, 类别)
    ("出场字幕", "intro"), ("音色", "voice"), ("持握", "holding"), ("固定场景", "scene"),
    ("伏笔", "foreshadow"), ("主要角色", "chars"), ("功能角色", "chars"), ("配角", "chars"),
    ("关键道具", "items"), ("道具表", "items"),
)
RESIDENT_WORDS = ("制作参数", "剧名", "叙事规则", "称呼", "相处模式", "法术特效")
LORE_PARENTS = ("世界观", "本事", "金手指", "兵器", "法宝")  # 这些大节下的小节按需带（世界观第一节常驻）

# 填充画面时（任务阶段 2）只带这些：常驻里只留制作参数和法术特效；角色、持握、道具、场景、按需设定照常；
# 音色、出场字幕、伏笔、称呼、叙事规则、主要角色速查不带（台词在骨架里已经定了）
FILL_RESIDENT = ("制作参数", "法术特效")
FILL_SKIP_CATS = ("voice", "intro", "foreshadow")

LAYER_NAMES = {"resident": "常驻", "episode": "本集", "lore": "设定", "excluded": "不进"}


def _clean_title(t: str) -> str:
    t = re.sub(r"^[\d.a-zA-Z]+[.、]?\s*", "", t.strip())
    return t.strip()


def _sections(text: str) -> list[dict]:
    """按 #、##、### 标题切开，每节只含自己的正文（不含子节）。"""
    out, cur = [], {"level": 0, "title": "", "lines": []}
    for ln in text.split("\n"):
        m = re.match(r"^(#{1,3})\s+(.+?)\s*$", ln)
        if m:
            out.append(cur)
            cur = {"level": len(m.group(1)), "title": m.group(2), "heading": ln, "lines": []}
        else:
            cur["lines"].append(ln)
    out.append(cur)
    parent = None
    for s in out:
        if s["level"] <= 2:
            parent = s if s["level"] == 2 else None
            s["parent"] = None
        else:
            s["parent"] = parent
    return out


def _standard_head(t: str) -> str:
    """「暗线：周拾的身世（…）」→「暗线」：去掉括号说明和冒号后面的副标题。"""
    return re.split(r"[（(：:]", t, 1)[0].strip()


def is_standard_excluded(title: str) -> bool:
    h = _standard_head(_clean_title(title))
    return any(h.startswith(w) for w in STANDARD_EXCLUDED)


def _classify(sec: dict, first_child: bool) -> str:
    t = _clean_title(sec["title"])
    par = sec.get("parent")
    pt = _clean_title(par["title"]) if par else ""
    if any(w in t for w in EXCLUDE_WORDS) or any(w in pt for w in ("全剧总纲",)):
        return "excluded"
    if "主线" in t:
        return "mainline"
    for w, cat in FILTERED:
        if w in t:
            return cat
    if sec["level"] <= 1:
        return "resident"
    if any(w in t for w in RESIDENT_WORDS):
        return "resident"
    if sec["level"] == 3 and any(w in pt for w in LORE_PARENTS):
        return "resident" if (first_child and "世界观" in pt) else "lore"
    if sec["level"] == 2 and any(w in t for w in ("角色", "道具")):
        return "resident"  # 大节前言（「4. 角色」「7. 道具与持握」下面的说明）
    return "resident"  # 没归类的：宁可多带


def _table_blocks(lines: list[str]):
    """把一节的行切成 (类型, 行列表)：'table' 或 'text'。"""
    blocks, buf, kind = [], [], None
    for ln in lines:
        k = "table" if ln.strip().startswith("|") else "text"
        if k != kind and buf:
            blocks.append((kind, buf))
            buf = []
        kind = k
        buf.append(ln)
    if buf:
        blocks.append((kind, buf))
    return blocks


def _cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().strip("|").split("|")]


def _first_ep(v: str) -> int | None:
    m = re.search(r"第\s*(\d+)\s*集", v or "")
    return int(m.group(1)) if m else None


_CN = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_int(s: str) -> int | None:
    """「四十五」「一百一十二」「12」→ 整数；认不出返回 None。"""
    s = (s or "").strip()
    if s.isdigit():
        return int(s)
    if not s or any(c not in _CN and c not in "十百千" for c in s):
        return None
    total, num = 0, 0
    for c in s:
        if c in _CN:
            num = _CN[c]
        else:
            unit = {"十": 10, "百": 100, "千": 1000}[c]
            total += (num or 1) * unit
            num = 0
    return total + num


def volume_starts(text: str) -> dict[int, int]:
    """分卷表（表头有「卷」和「集数」）→ {卷号: 起始集}。没有分卷表返回空。"""
    out: dict[int, int] = {}
    head = None
    for ln in text.split("\n"):
        if not ln.strip().startswith("|"):
            head = None
            continue
        cells = _cells(ln)
        if head is None:
            head = cells
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        rec = dict(zip(head, cells))
        if "卷" not in rec or "集数" not in rec:
            continue
        m = re.search(r"卷\s*([\d一二三四五六七八九十百千零〇两]+)", rec["卷"])
        e = re.match(r"\s*(\d+)", rec["集数"])
        n = cn_int(m.group(1)) if m else None
        if n and e:
            out.setdefault(n, int(e.group(1)))
    return out


def _refs(text: str, vols: dict[int, int]) -> list[int]:
    """一段文字里提到的集数：第N集、第N–M集（取 N）、第N卷 / 卷N（换算成该卷第一集，换不了就跳过）。"""
    eps = [int(m.group(1)) for m in re.finditer(r"第\s*(\d+)\s*(?:[–\-—~至到]\s*\d+\s*)?集", text)]
    # 括号里的裸数字（「丹纹，32」）含义不定，不算
    num = r"[\d一二三四五六七八九十百千零〇两]+"
    # 第14卷、第24—25卷、第65、71卷（每个数都算）、卷四十五
    for m in re.finditer(rf"第\s*({num}(?:\s*[、—–\-]\s*{num})*)\s*卷|卷\s*([一二三四五六七八九十百千零〇两]+)", text):
        for x in re.findall(num, m.group(1) or m.group(2)):
            n = cn_int(x)
            if n and n in vols:
                eps.append(vols[n])
    return eps


def mainline_digest(lines: list[str], ep: int, vols: dict[int, int]) -> tuple[str, str]:
    """主线一节的精简版 → (文字, 取法说明)。见 MAINLINE_MAX 上面的说明。"""
    body = "\n".join(lines).strip()
    if not body:
        return "", "空"
    if not _refs(body, vols) and not any(w in body for w in REVEAL_WORDS):
        paras = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
        first = paras[0].strip() if paras else ""
        if len(first) > MAINLINE_FIRST_N:
            first = first[:MAINLINE_FIRST_N].rstrip() + "……"
        return first, "这一节没写集数卷数，取第一段" + ("（前 %d 字）" % MAINLINE_FIRST_N if len(paras[0].strip()) > MAINLINE_FIRST_N else "")
    out, cut = [], 0
    # 条目：列表项（- / 1.）或段落
    items, buf = [], []
    for ln in lines:
        if re.match(r"^\s*(?:[-*]|\d+[.、])\s+", ln) or not ln.strip():
            if buf:
                items.append("\n".join(buf))
            buf = [ln] if ln.strip() else []
        else:
            buf.append(ln)
    if buf:
        items.append("\n".join(buf))
    for it in items:
        m = re.match(r"^(\s*(?:[-*]|\d+[.、])?\s*\*\*[^*]+\*\*)", it)
        head = m.group(1) if m else ""
        head_ok = bool(head) and not _refs(head, vols) and not any(w in head for w in REVEAL_WORDS) \
            and not any(x > ep for x in _refs(head, vols))
        refs = _refs(it, vols)
        if any(w in it for w in REVEAL_WORDS) and not (refs and max(refs) <= ep):
            cut += 1  # 写着「才揭」「真相」、又没写明揭晓集数（或还没到）的整条不带
            if head_ok:
                out.append(head + "：……（后面才揭开，略）")
            continue
        sents = re.split(r"(?<=[。；;，,])", it)  # 按分句截：「到互相识破（第14卷），再到……」截到第14卷之前
        keep = []
        for s in sents:
            if any(x > ep for x in _refs(s, vols)):
                break
            keep.append(s)
        txt = "".join(keep).rstrip()
        if len(keep) < len([s for s in sents if s.strip()]):
            cut += 1
            if not txt.strip() or txt.strip() == head.strip():
                txt = (head + "：") if head_ok else ""
            txt = (txt + "……（后面的剧情略）") if txt else ""
        if txt.strip():
            out.append(txt)
    text = "\n".join(out).strip()
    how = f"截到第{ep}集为止" + (f"，{cut} 条截短或只留小标题" if cut else "")
    if len(text) > MAINLINE_MAX:
        text = text[:MAINLINE_MAX].rstrip() + "……"
        how += f"，限 {MAINLINE_MAX} 字"
    return text, how


class Context:
    """一集的上下文：keep(key) 决定条目带不带；entries 汇总每个键的字数，给网页显示和勾选。"""

    def __init__(self, bible, cfg: dict, ep: int, resolved: dict, foreshadow: list[str],
                 include: set | None = None, exclude: set | None = None, profile: str = "draft"):
        """profile：draft（写镜头稿/骨架，默认）/ fill（填充画面：只要画面用得上的条目，见 FILL_KEEP）。"""
        self.b, self.cfg, self.ep = bible, cfg, ep
        self.profile = profile
        self.anth = cfg.get("kind") == "anthology"
        self.r = resolved
        self.fs = set(foreshadow or [])
        self.include, self.exclude = set(include or ()), set(exclude or ())
        self.entries: dict[str, dict] = {}
        self.kept_units = 0
        self.warnings: list[str] = []  # 组装时的醒目提醒（非标准标题被关键词排除等），给网页和提示词组装结果
        self.line_key: dict[str, str] = {}  # 带进去的每一行属于哪个条目（第三轮任务 1：片段按条目标来源）
        self.chars = set(resolved.get("chars", [])) | set(resolved.get("temps", []))
        self.items = set(resolved.get("items", []))
        self.scenes = set(resolved.get("scenes", []))
        self.terms = set(resolved.get("terms", []))
        # 设定小节靠这些名字命中：声明的专有名词、道具、场景（角色名到处都是，不用来命中）
        self.lore_keys = [n for n in (*self.terms, *self.items, *self.scenes) if len(n) >= 2]
        for it in bible.items.values():
            if it["name"] in self.items:
                self.lore_keys += [a for a in it["aliases"] if len(a) >= 2]

    # ---- 判定 ----
    def _decide(self, key: str, default: bool, layer: str, text: str, where: str) -> bool:
        keep = (default or key in self.include) and key not in self.exclude
        if keep:
            self.kept_units += 1
            self._own(text, key)
        e = self.entries.setdefault(key, {"key": key, "layer": layer, "chars": 0, "kept": keep,
                                          "default": default, "where": []})
        e["chars"] += len(text) + 1
        if where not in e["where"]:
            e["where"].append(where)
        if layer == "episode" and e["layer"] != "episode":
            e["layer"] = "episode"
        return keep

    def _own(self, text: str, key: str) -> None:
        """记下这些行属于 key（同一行先到先得；表格分隔线不记）。"""
        for ln in (text or "").split("\n"):
            s = ln.strip()
            if s and not re.fullmatch(r"[|:\-\s]+", s):
                self.line_key.setdefault(s, key)

    def pieces(self, txt: str) -> list[dict]:
        """build() 的结果按行切成片段 [{text, source: "bible", ref: 条目键, layer}]，拼起来和 txt 逐字一致。
        标题行记「章节标题」，表头行记「表头」，空行和表格分隔线跟着上一行。"""
        out: list[dict] = []
        cur = "章节标题"
        for ln in txt.splitlines(keepends=True):
            s = ln.strip()
            key = self.line_key.get(s)
            if key is None:
                if s.startswith("#"):
                    key = "章节标题"
                elif s.startswith("|") and not re.fullmatch(r"[|:\-\s]+", s):
                    key = "表头"
                else:
                    key = cur
            cur = key
            layer = LAYER_NAMES.get((self.entries.get(key) or {}).get("layer"), "结构")
            if out and out[-1]["ref"] == key:
                out[-1]["text"] += ln
            else:
                out.append({"text": ln, "source": "bible", "ref": key, "layer": layer})
        return out

    def _char_key(self, name: str) -> tuple[str, bool]:
        nm = re.sub(r"[（(].*$", "", name or "").strip()
        c = self.b.char(nm)
        canon = c["name"] if c else nm
        return f"角色:{canon}", canon in self.chars

    # ---- 各类表行 ----
    def _row(self, cat: str, head: list[str], cells: list[str], row: str, where: str) -> bool:
        rec = dict(zip(head, cells + [""] * (len(head) - len(cells))))
        if cat in ("chars", "voice", "intro"):
            key, d = self._char_key(rec.get("角色") or cells[0])
            return self._decide(key, d, "episode", row, where)
        if cat == "holding":
            name = rec.get("角色 / 情形") or cells[0]
            key, d = self._char_key(name)
            if not self.b.char(re.sub(r"[（(].*$", "", name).strip()):
                return self._decide(f"持握:{name}", True, "resident", row, where)
            return self._decide(key, d, "episode", row, where)
        if cat == "items":
            it = self.b.item(rec.get("道具") or cells[0])
            nm = it["name"] if it else (rec.get("道具") or cells[0])
            return self._decide(f"道具:{nm}", nm in self.items, "episode", row, where)
        if cat == "scene":
            raw = re.sub(r"[（(].*$", "", rec.get("场景") or cells[0]).strip()
            return self._decide(f"场景:{raw}", raw in self.scenes, "episode", row, where)
        if cat == "foreshadow":
            no = re.sub(r"\D", "", rec.get("编号") or cells[0])
            return self._decide(f"伏笔:{no}", no in self.fs, "episode", row, where)
        if "首次出现" in head:  # 专有名词表、法术特效表：后面才解锁的不带
            first = _first_ep(rec.get("首次出现", ""))
            unlocked = self.anth or first is None or first <= self.ep
            kind = "法术" if "法术" in head[0] else "名词"
            return self._decide(f"{kind}:{cells[0]}", unlocked, "resident", row, where)
        return True

    def _filter_table(self, cat: str, rows: list[str], where: str) -> list[str]:
        if len(rows) < 2:
            return rows
        head = _cells(rows[0])
        if cat not in ("chars", "voice", "intro", "holding", "items", "scene", "foreshadow") and "首次出现" not in head:
            return rows
        if cat == "voice" and "角色" not in head:
            return rows
        kept = [r for r in rows[2:] if self._row(cat, head, _cells(r), r, where)]
        return rows[:2] + kept if kept else []

    def _paragraphs_by_char(self, lines: list[str], where: str) -> list[str]:
        """4.1 主要角色：**名字（…）** 开头的段落，只留声明到的角色（段落到下一个角色名加粗行为止）。"""
        out, buf, key = [], [], None
        def close():
            if key is None:
                out.extend(buf)
            elif self._decide(key[0], key[1], "episode", "\n".join(buf), where):
                out.extend(buf)
        for ln in lines:
            m = re.match(r"^\*\*([^*（(]+)", ln)
            if m and self.b.char(m.group(1).strip()):
                close()
                buf, key = [ln], self._char_key(m.group(1).strip())
            else:
                buf.append(ln)
        close()
        return out

    # ---- 主入口 ----
    def build(self) -> str:
        secs = _sections(self.b.text)
        self.vols = volume_starts(self.b.text)
        self.nonstandard_excluded: list[str] = []
        parts = []
        first_seen = set()
        for s in secs:
            par = s.get("parent")
            pid = id(par) if par else None
            first_child = s["level"] == 3 and pid not in first_seen
            if s["level"] == 3:
                first_seen.add(pid)
            cat = _classify(s, first_child)
            title = _clean_title(s["title"]) or "开头"
            body = "\n".join(s["lines"])
            if s["level"] in (1, 2) and not re.sub(r"(?m)^-{3,}\s*$", "", body).strip() and cat != "excluded":
                parts.append(s["heading"])  # 只有标题的大节（「## 7. 道具与持握」）：留标题，子节挂在下面
                continue
            if cat == "excluded":
                self._decide(f"设定:{title}", False, "excluded", body, s["title"])
                par = s.get("parent")
                if not is_standard_excluded(s["title"]) and not (par and is_standard_excluded(par["title"])):
                    self.nonstandard_excluded.append(s["title"])
                continue
            if cat == "mainline":
                if self.profile == "fill":
                    continue
                text, how = mainline_digest(s["lines"], self.ep, self.vols)
                if not self._decide(f"主线:{title}", True, "resident", text, s["title"]):
                    continue
                self.entries[f"主线:{title}"]["how"] = how
                if text:
                    self._own(s["heading"] + "\n（精简版：" + how + "）", f"主线:{title}")
                    parts.append(s["heading"] + "\n\n（精简版：" + how + "）\n" + text)
                continue
            if self.profile == "fill" and (cat in FILL_SKIP_CATS or (
                    cat == "resident" and s["level"] >= 1 and not any(w in title for w in FILL_RESIDENT))):
                continue
            if cat == "lore":
                hit = any(k in title for k in self.lore_keys) or any(k in body for k in self.lore_keys)
                if not self._decide(f"设定:{title}", hit, "lore", body, s["title"]):
                    continue
                kept_lines = s["lines"]
            elif cat == "resident" and s["level"] >= 1:
                if not self._decide(f"常驻:{title}", True, "resident", "", s["title"]):
                    continue
                kept_lines = []
                for kind, blk in _table_blocks(s["lines"]):
                    kept_lines += self._filter_table("resident", blk, s["title"]) if kind == "table" else blk
                self.entries[f"常驻:{title}"]["chars"] += len("\n".join(kept_lines).strip())  # 按裁剪后的字数记
                self._own("\n".join(kept_lines), f"常驻:{title}")
            elif cat == "resident":  # 圣经第一个标题之前的内容
                kept_lines = s["lines"]
                self._own("\n".join(kept_lines), "常驻:开头")
            else:
                before = self.kept_units
                kept_lines = []
                for kind, blk in _table_blocks(s["lines"]):
                    if kind == "table":
                        kept_lines += self._filter_table(cat, blk, s["title"])
                    elif cat == "chars":
                        kept_lines += self._paragraphs_by_char(blk, s["title"])
                    else:
                        kept_lines += blk
                if self.kept_units == before:
                    continue  # 这一节一个条目都没留下：只剩说明文字，整节不带
            text = "\n".join(kept_lines).strip()
            if s.get("heading"):
                parts.append(s["heading"] + ("\n\n" + text if text else ""))
            elif text:
                parts.append(text)
        if self.nonstandard_excluded:
            self.warnings.append("这些圣经章节标题里碰巧含「" + "/".join(EXCLUDE_WORDS) + "」之类的词，被当成后面剧情或出图资料排除了，"
                                 "不在写稿提示词里：" + "、".join(self.nonstandard_excluded)
                                 + "。如果是写稿要用的，在条目列表里勾回来，或者改个标题")
        cards = self.main_cards() if self.profile != "fill" else ""
        if cards:
            parts.insert(1 if parts else 0, cards)
        txt = "\n\n".join(p for p in parts if p.strip())
        # 只剩标题、下面什么也没有的大节删掉
        txt = re.sub(r"(?m)^## [^\n]+\n+(?=## |\Z)", "", txt)
        return re.sub(r"\n{3,}", "\n\n", txt).strip()

    def main_cards(self) -> str:
        """常驻的主要角色速查：名字、身份、一句性格。没出场的主要角色只有这一行。"""
        rows = []
        for c in self.b.chars.values():
            if c["tier"] != "main":
                continue
            ident = ""
            intro = self.b.intros.get(c["id"])
            if intro and intro.get("cols"):
                ident = "，".join(intro["cols"][:2])
            pers = re.split(r"[。；;]", c.get("personality") or "")[0][:50]
            rows.append(f"- {c['name']}" + (f"（{ident}）" if ident else "") + (f"：{pers}" if pers else ""))
        if not rows:
            return ""
        text = "## 主要角色速查（没在本集出场的主要角色只给这一行）\n\n" + "\n".join(rows)
        if not self._decide("常驻:主要角色速查", True, "resident", text, "程序生成"):
            return ""
        return text

    def entry_list(self) -> list[dict]:
        order = {"resident": 0, "episode": 1, "lore": 2, "excluded": 3}
        out = sorted(self.entries.values(), key=lambda e: (order[e["layer"]], not e["kept"], e["key"]))
        for e in out:
            e["layer_name"] = LAYER_NAMES[e["layer"]]
        return out


# ============================================================
# 闭环：镜头稿用了没带进去的条目 → 记进 episodes/.context/epNN.json，下次组装自动带上
# ============================================================

def state_path(series_dir: pathlib.Path, ep: int) -> pathlib.Path:
    return series_dir / "episodes" / ".context" / f"ep{ep:02d}.json"


def load_state(series_dir: pathlib.Path, ep: int) -> dict:
    p = state_path(series_dir, ep)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        return {}


def save_state(series_dir: pathlib.Path, ep: int, st: dict) -> None:
    p = state_path(series_dir, ep)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def used_keys(e) -> set[str]:
    """镜头稿实际用到的圣经条目键（series.Episode）：画面里和说话的角色、items、location 命中的固定场景、台词画面里的专有名词。"""
    b = e.bible
    keys = set()
    for s in e.shots:
        for cid in s["characters"] + [l["character"] for l in s["lines"]]:
            if cid in b.chars:
                keys.add(f"角色:{b.chars[cid]['name']}")
        for iid in s["items"]:
            keys.add(f"道具:{b.items[iid]['name']}")
        sc = b.scene_for(s["location"])
        if sc:
            keys.add(f"场景:{sc[0]}")
        blob = s["keyframe"] + s["motion"] + s["visual"] + "".join(l["text"] for l in s["lines"])
        for t in b.terms:
            if t in blob:
                keys.add(f"名词:{t}")
    return keys


def missing_keys(e, ctx: Context) -> list[str]:
    """镜头稿用到、但这次上下文里没带的条目（只看有条目的键，比如圣经里没有音色卡的角色不算）。"""
    return sorted(k for k in used_keys(e) if k in ctx.entries and not ctx.entries[k]["kept"])


def record_missing(series_dir: pathlib.Path, ep: int, keys: list[str], source: str) -> list[str]:
    """把漏带的条目记进 include，并写日志。返回新加的键。"""
    if not keys:
        return []
    st = load_state(series_dir, ep)
    inc = st.setdefault("include", [])
    new = [k for k in keys if k not in inc]
    if new:
        inc += new
        st.setdefault("log", []).append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "source": source,
                                         "added": new})
        save_state(series_dir, ep, st)
    return new
