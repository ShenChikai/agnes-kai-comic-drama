# -*- coding: utf-8 -*-
"""写稿对比（第三轮任务 5，2026-12-10）：验证「裁剪圣经 + 分层写」是否真比「整本圣经 + 一步写」好。只摆客观数字，不下结论。

    episodes/_raw/ep05/<时间>_<方式>.md   AI 原始输出原样（粘贴回来的、一键生成每次回复的），保存前先存一份
    episodes/_raw/ep05/index.json         每份原始输出的记录：方式、存到哪份稿（target）、属于哪次一键生成（run）、
                                          当时提示词的字数和各层占比（任务 1 的片段统计）
    episodes/_raw/ep05/runs.json          一键生成的回喂记录：每一步每一轮剩多少错误和关键问题
    episodes/_raw/ep05/prompts.json       最近一次「复制提示词」的统计（按方式）：粘贴回来时挂到那份原始输出上
    episodes/_raw/ep05/notes.json         对比报告的人工备注（主观好坏），按「稿 A | 稿 B」存
    episodes/ep05.v-<名字>.md             同一集的另一份写法稿（沿用第二轮变体的文件名规则），不覆盖正式稿

稿件的写法：「正式稿」= ep05.md；「v:<名字>」= ep05.v-<名字>.md；「raw:<文件名>」= 某份原始输出。
"""
from __future__ import annotations

import difflib
import json
import pathlib
import re
import shutil
import tempfile
import threading
import time

import series as S

RAW = "_raw"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
FIELDS = ("keyframe", "motion", "visual", "camera", "expression", "link")
_lock = threading.Lock()


def raw_dir(d: pathlib.Path, ep: int) -> pathlib.Path:
    return pathlib.Path(d) / "episodes" / RAW / f"ep{ep:02d}"


def _read(f: pathlib.Path, default):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(f: pathlib.Path, data) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


def _safe(s: str) -> str:
    return re.sub(r"[^\w一-鿿-]+", "_", s)[:40]


# ============================================================
# 原始输出
# ============================================================

def note_prompt(d: pathlib.Path, ep: int, method: str, prompt: dict) -> None:
    """「复制提示词」时记下这份提示词的统计（字数、各层占比、模式），粘贴回来时挂到原始输出上。"""
    with _lock:
        f = raw_dir(d, ep) / "prompts.json"
        data = _read(f, {})
        data[method] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "chars": prompt.get("chars"),
                        "mode": prompt.get("mode"), "piece_stats": prompt.get("piece_stats"),
                        "group": (prompt.get("group") or {}).get("n")}
        _write(f, data)


def last_prompt(d: pathlib.Path, ep: int, method: str) -> dict | None:
    return _read(raw_dir(d, ep) / "prompts.json", {}).get(method)


def save_raw(d: pathlib.Path, ep: int, text: str, method: str, target: str = "正式稿",
             kind: str = "", run: str | None = None, prompt="auto") -> dict:
    """AI 原始输出原样存一份（不做任何清理）。method：粘贴·一步写 / 粘贴·分层写·骨架 / 一键分层写·填充 / 粘贴·变体重写……；
    kind：初稿 / 补圣经后重写 / 回喂第 1 轮 / 第 2 组……；prompt：当时提示词的统计；"auto" = 取最近一次「复制提示词」
    记下的同一方式的统计（粘贴回来的稿用），None = 不记（回喂轮次是接着对话改的，没有新提示词）。"""
    if not (text or "").strip():
        return {}
    with _lock:
        rd = raw_dir(d, ep)
        rd.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        name = f"{ts}_{_safe(method)}{('_' + _safe(kind)) if kind else ''}.md"
        i = 1
        while (rd / name).exists():
            i += 1
            name = f"{ts}_{_safe(method)}{('_' + _safe(kind)) if kind else ''}_{i}.md"
        (rd / name).write_text(text, encoding="utf-8")
        if prompt == "auto":
            prompt = last_prompt(d, ep, method[3:] if method.startswith("粘贴·") else method)
        rec = {"file": name, "method": method, "kind": kind, "target": target, "run": run,
               "at": time.strftime("%Y-%m-%d %H:%M:%S"), "chars": len(text),
               "prompt": {k: prompt.get(k) for k in ("chars", "mode", "piece_stats", "group", "at")} if prompt else None}
        idx = _read(rd / "index.json", [])
        idx.append(rec)
        _write(rd / "index.json", idx)
        return rec


def raws(d: pathlib.Path, ep: int) -> list[dict]:
    return _read(raw_dir(d, ep) / "index.json", [])


class RunLog:
    """一键生成的一次运行：每次回复存原始输出，每轮检查后记剩多少问题。"""

    def __init__(self, d: pathlib.Path, ep: int, method: str, target: str = "正式稿"):
        self.d, self.ep, self.method, self.target = pathlib.Path(d), ep, method, target
        self.id = time.strftime("%Y%m%d-%H%M%S") + f"_{_safe(method)}"
        self.rec = {"id": self.id, "method": method, "target": target, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "rounds": [], "prompts": []}
        self._save()

    def _save(self):
        with _lock:
            f = raw_dir(self.d, self.ep) / "runs.json"
            runs = [r for r in _read(f, []) if r.get("id") != self.id]
            runs.append(self.rec)
            _write(f, runs)

    def raw(self, text: str, step: str, kind: str, prompt: dict | None = None) -> None:
        save_raw(self.d, self.ep, text, f"{self.method}·{step}" if step else self.method, self.target, kind, self.id,
                 prompt or None)
        if prompt:
            self.rec["prompts"].append({"step": step, "kind": kind, "chars": prompt.get("chars"),
                                        "piece_stats": prompt.get("piece_stats")})
            self._save()

    def round(self, step: str, n: int, rep: dict, key: list | None = None) -> None:
        """n=0 是初稿检查；1、2 是回喂后的检查。"""
        self.rec["rounds"].append({"step": step, "round": n, "errors": len(rep.get("errors") or []),
                                   "warnings": len(rep.get("warnings") or []),
                                   "key_issues": len(key) if key is not None else None})
        self._save()

    def done(self, rep: dict | None = None) -> None:
        self.rec["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if rep is not None:
            self.rec["final"] = {"errors": len(rep.get("errors") or []), "warnings": len(rep.get("warnings") or [])}
        self._save()


def runs(d: pathlib.Path, ep: int) -> list[dict]:
    return _read(raw_dir(d, ep) / "runs.json", [])


# ============================================================
# 写法稿（同一集另一种写法，不覆盖正式稿）
# ============================================================

def draft_path(d: pathlib.Path, ep: int, name: str) -> pathlib.Path:
    if not NAME_RE.fullmatch(name or ""):
        raise ValueError("写法稿名字只能用小写字母、数字和「-」，如 full、layered、full-2")
    return pathlib.Path(d) / "episodes" / f"ep{ep:02d}.v-{name}.md"


def save_draft(d: pathlib.Path, ep: int, name: str, text: str, method: str = "写法稿") -> dict:
    """存一份写法稿（ep05.v-<名字>.md）：先存原始输出，旧的同名稿进 _history/；返回检查结果。"""
    dst = draft_path(d, ep, name)
    save_raw(d, ep, text, f"粘贴·{method}", f"v:{name}")
    m = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S)
    body = m.group(1) if m else text
    if dst.exists():
        h = dst.parent / "_history"
        h.mkdir(exist_ok=True)
        shutil.copy2(dst, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{dst.name}")
    dst.write_text(S.canonicalize(body).strip() + "\n", encoding="utf-8")
    return analyze(d, ep, f"v:{name}")["lint"]


def copy_to_draft(d: pathlib.Path, ep: int, src: str, name: str) -> dict:
    """把正式稿或某份原始输出另存为写法稿（原文照抄，不算一次新的 AI 输出）。"""
    text = draft_text(d, ep, src)
    dst = draft_path(d, ep, name)
    if dst.exists():
        h = dst.parent / "_history"
        h.mkdir(exist_ok=True)
        shutil.copy2(dst, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{dst.name}")
    m = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S)
    dst.write_text(S.canonicalize(m.group(1) if m else text).strip() + "\n", encoding="utf-8")
    # 记下写法稿来自哪份原始输出，人工改动量从那份算
    with _lock:
        f = raw_dir(d, ep) / "origins.json"
        o = _read(f, {})
        files = [src[4:]] if src.startswith("raw:") else [r["file"] for r in origin_files(d, ep, src)]
        o[f"v:{name}"] = {"from": src, "raw_files": files, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _write(f, o)
    return analyze(d, ep, f"v:{name}")["lint"]


def drafts(d: pathlib.Path, ep: int) -> list[dict]:
    """能拿来比的稿：正式稿、写法稿和换模型变体稿、原始输出。"""
    out = []
    p = pathlib.Path(d) / "episodes" / f"ep{ep:02d}.md"
    if p.exists():
        out.append({"key": "正式稿", "label": f"正式稿（{p.name}）", "kind": "正式稿"})
    for f in sorted((pathlib.Path(d) / "episodes").glob(f"ep{ep:02d}.v-*.md")):
        n = f.name[len(f"ep{ep:02d}.v-"):-3]
        out.append({"key": f"v:{n}", "label": f"写法稿 / 变体 {n}（{f.name}）", "kind": "写法稿"})
    for r in reversed(raws(d, ep)):
        out.append({"key": f"raw:{r['file']}", "label": f"AI 原始输出 {r['at']} {r['method']}{(' ' + r['kind']) if r.get('kind') else ''}",
                    "kind": "原始输出", "target": r.get("target")})
    return out


def draft_text(d: pathlib.Path, ep: int, key: str) -> str:
    if key == "正式稿":
        p = pathlib.Path(d) / "episodes" / f"ep{ep:02d}.md"
    elif key.startswith("v:"):
        p = draft_path(d, ep, key[2:])
    elif key.startswith("raw:"):
        name = pathlib.PurePath(key[4:]).name
        p = raw_dir(d, ep) / name
    else:
        raise ValueError(f"不认识的稿件：{key}")
    if not p.exists():
        raise FileNotFoundError(f"{key} 不存在")
    return p.read_text(encoding="utf-8")


# ============================================================
# 分析与对比
# ============================================================

def _episode(d: pathlib.Path, ep: int, key: str):
    """解析任意一份稿：正式稿 / 写法稿直接读；原始输出先去掉代码块外的话，写到临时文件再解析。"""
    if key == "正式稿":
        return S.Episode(d, ep)
    if key.startswith("v:"):
        return S.Episode(d, ep, path=draft_path(d, ep, key[2:]))
    text = draft_text(d, ep, key)
    m = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="draft_")) / f"ep{ep:02d}.md"
    tmp.write_text(S.canonicalize(m.group(1) if m else text), encoding="utf-8")
    return S.Episode(d, ep, path=tmp)


RULE_RE = re.compile(r"规则\s*([0-9]+[a-z]?)")


def _lint_rules(msgs: list[str]) -> dict:
    out: dict[str, int] = {}
    for m in msgs:
        rs = RULE_RE.findall(m) or ["未标规则号"]
        for r in dict.fromkeys(rs):
            out[r] = out.get(r, 0) + 1
    return out


def _norm_msg(m: str) -> str:
    """比两份稿的提醒时去掉镜号和数字（同一类问题算一样）。"""
    return re.sub(r"\d+(\.\d+)?", "#", re.sub(r"^S\d+[^：:]*[：:]\s*", "", m))


def _dist(vals: list[int]) -> dict:
    if not vals:
        return {"n": 0, "total": 0, "avg": 0, "min": 0, "max": 0}
    return {"n": len(vals), "total": sum(vals), "avg": round(sum(vals) / len(vals), 1), "min": min(vals), "max": max(vals)}


def _changed(a: str, b: str) -> int:
    """a → b 改了多少字（difflib 的增删改按较长的一边算）。"""
    if a == b:
        return 0
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")


def _blocks(text: str) -> tuple[str, dict]:
    m = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S)
    text = S.canonicalize(m.group(1) if m else text)
    parts = re.split(r"(?m)^(?=###\s+S\d+\s*$)", text)
    out = {}
    for p in parts[1:]:
        sid = re.match(r"###\s+(S\d+)", p).group(1)
        fields, cur = {}, None
        for ln in p.split("\n")[1:]:
            mm = re.match(r"^([a-z_]+)\s*[:：]\s?(.*)$", ln)
            if mm:
                cur = mm.group(1)
                fields[cur] = mm.group(2)
            elif cur:
                fields[cur] += "\n" + ln
        out[sid] = {k: v.strip() for k, v in fields.items()}
    return parts[0], out


def origin_files(d: pathlib.Path, ep: int, key: str) -> list[dict]:
    """这份稿对应的 AI 原始输出记录（按时间排）。原始输出本身返回空。
    - 另存写法稿时记下的来源（origins.json 的 raw_files）优先；
    - 否则看存到这份稿的最后一次 AI 输出（骨架不算）：是填充 → 分层写，取同一次一键生成的所有填充
      （粘贴的填充取最近一次骨架之后的）；否则就是那一份。"""
    if key.startswith("raw:"):
        return []
    rs = raws(d, ep)
    o = _read(raw_dir(d, ep) / "origins.json", {}).get(key)
    if o and o.get("raw_files") is not None:
        return [r for r in rs if r["file"] in set(o["raw_files"])]
    mine = [r for r in rs if r.get("target") == key and "骨架" not in r["method"]]
    if not mine:
        return []
    last = mine[-1]
    if "填充" not in last["method"]:
        return [last]
    if last.get("run"):
        return [r for r in mine if r.get("run") == last["run"] and "填充" in r["method"]]
    sk = [r["at"] for r in rs if r.get("target") == key and "骨架" in r["method"]]
    return [r for r in mine if "填充" in r["method"] and not r.get("run") and (not sk or r["at"] >= sk[-1])]


def origin_raw(d: pathlib.Path, ep: int, key: str) -> dict | None:
    fs = origin_files(d, ep, key)
    return fs[-1] if fs else None


def edits(d: pathlib.Path, ep: int, key: str) -> dict | None:
    """人工改动量：AI 原始输出 → 这份稿，每镜改了多少字、哪些字段改得最多。分层写是一组一组输出的，
    按时间顺序把每组的原始输出叠起来（同一组后来的重填覆盖先前的）再比。"""
    fs = origin_files(d, ep, key)
    if not fs:
        return None
    raw_blocks: dict = {}
    for x in fs:
        f = raw_dir(d, ep) / x["file"]
        if f.exists():
            raw_blocks.update(_blocks(f.read_text(encoding="utf-8"))[1])
    src = {"files": [x["file"] for x in fs], "method": fs[-1]["method"], "at": fs[-1]["at"]}
    final = _blocks(draft_text(d, ep, key))[1]
    per_shot, per_field = {}, {}
    for sid in sorted(set(raw_blocks) | set(final), key=lambda s: int(s[1:])):
        a, b = raw_blocks.get(sid), final.get(sid)
        if a is None or b is None:
            per_shot[sid] = {"total": sum(len(v) for v in (a or b).values()), "status": "定稿新增" if a is None else "定稿删掉"}
            continue
        row = {}
        for f in sorted(set(a) | set(b)):
            n = _changed(a.get(f, ""), b.get(f, ""))
            if n:
                row[f] = n
                per_field[f] = per_field.get(f, 0) + n
        per_shot[sid] = {"total": sum(row.values()), "fields": row}
    total_raw = sum(len(v) for blk in raw_blocks.values() for v in blk.values())
    total = sum(x["total"] for x in per_shot.values())
    return {"source": src, "total_changed": total, "raw_chars": total_raw,
            "ratio": round(total / total_raw, 3) if total_raw else None,
            "per_field": dict(sorted(per_field.items(), key=lambda x: -x[1])), "per_shot": per_shot}


def _run_of(d: pathlib.Path, ep: int, key: str) -> dict | None:
    """这份稿对应的一键生成记录（回喂轮数、每轮剩多少问题）。"""
    if key.startswith("raw:"):
        r = next((x for x in raws(d, ep) if x["file"] == key[4:]), None)
    else:
        r = origin_raw(d, ep, key)
    rid = r and r.get("run")
    return next((x for x in runs(d, ep) if x["id"] == rid), None) if rid else None


def _sum_prompts(ps: list[dict]) -> tuple[int, dict]:
    tot, st = 0, {}
    for p in ps:
        tot += p.get("chars") or 0
        for k, v in (p.get("piece_stats") or {}).items():
            st[k] = st.get(k, 0) + v
    return tot, st


def _prompt_of(d: pathlib.Path, ep: int, key: str) -> dict | None:
    """这份稿是用多大的提示词写出来的。一键生成：按记录，初稿（骨架 + 每组第一次填充）和含回喂重写的分开算；
    粘贴的：每份原始输出挂的「当时最近一次复制的提示词」加起来。"""
    run = _run_of(d, ep, key)
    if run and run.get("prompts"):
        first = [p for p in run["prompts"] if "回喂" not in (p.get("kind") or "") and "重写" not in (p.get("kind") or "")]
        ft, fst = _sum_prompts(first)
        at, _ = _sum_prompts(run["prompts"])
        return {"chars": ft, "piece_stats": fst, "n_prompts": len(first), "chars_with_feedback": at,
                "n_with_feedback": len(run["prompts"]), "from": f"一键生成 {run['id']}"}
    fs = [r for r in ([next((x for x in raws(d, ep) if x["file"] == key[4:]), None)] if key.startswith("raw:")
                      else origin_files(d, ep, key)) if r and r.get("prompt")]
    if not fs:
        return None
    seen, ps = set(), []
    for r in fs:
        k = (r["prompt"].get("at"), r["prompt"].get("chars"))
        if k not in seen:
            seen.add(k)
            ps.append(r["prompt"])
    tot, st = _sum_prompts(ps)
    return {"chars": tot, "piece_stats": st, "n_prompts": len(ps), "mode": ps[-1].get("mode"),
            "from": "粘贴：当时最近一次「复制提示词」的统计"}


def analyze(d: pathlib.Path, ep: int, key: str) -> dict:
    """一份稿的客观数字：lint、设定一致性、结构、回喂、人工改动量、提示词。"""
    import synopsis as SY
    try:
        e = _episode(d, ep, key)
        S.lint(e)
    except SystemExit as ex:
        return {"key": key, "error": str(ex), "lint": {"errors": [str(ex)], "warnings": []}}
    lint = {"errors": list(e.errors), "warnings": list(e.warnings), "by_rule": {"errors": _lint_rules(e.errors),
                                                                               "warnings": _lint_rules(e.warnings)}}
    b = e.bible
    name = lambda c: e.speaker_name(c)  # noqa: E731
    on = set()
    items = set()
    for s in e.shots:
        on |= {name(c) for c in s["characters"]} | {name(c) for c in s["extras"]}
        on |= {l.get("name") or name(l["character"]) for l in s["lines"] if l["character"] != "N"}
        items |= {(b.items.get(i) or {}).get("name", i) for i in s["items"]}
    syn = SY.find(d, ep) or {}
    decl = syn.get("decl")
    cons = {"extras": [x["name"] for x in e.extras.values()],  # 圣经里没有、在镜头稿集头临时声明的人物
            "bible_msgs": [m for m in e.errors + e.warnings if "圣经" in m and ("没有" in m or "查不到" in m or "不在" in m)]}
    if decl is not None:
        r = SY.resolve(b, decl)
        want_c, want_i = set(r["chars"]) | set(r["temps"]), set(r["items"])
        cons.update({"declared": True, "chars_declared_missing": sorted(want_c - on), "chars_extra": sorted(on - want_c),
                     "items_declared_missing": sorted(want_i - items), "items_extra": sorted(items - want_i)})
    else:
        cons["declared"] = False
    fields = {f: _dist([len(s.get(f) or "") for s in e.shots]) for f in FIELDS}
    line_chars = [sum(S.clean_len(l["text"]) for l in s["lines"]) for s in e.shots]
    switches = sum(1 for a, c in zip(e.shots, e.shots[1:]) if (a["location"], a["time"]) != (c["location"], c["time"]))
    struct = {"shots": len(e.shots), "seconds": sum(s["seconds"] for s in e.shots), "fields": fields,
              "lines": {"count": sum(len(s["lines"]) for s in e.shots), "chars": sum(line_chars), "per_shot": _dist(line_chars)},
              "switches": switches}
    run = _run_of(d, ep, key)
    return {"key": key, "lint": lint, "consistency": cons, "structure": struct,
            "feedback": {"run": run["id"], "method": run["method"], "rounds": run["rounds"], "final": run.get("final")} if run else None,
            "edits": edits(d, ep, key), "prompt": _prompt_of(d, ep, key)}


def compare(d: pathlib.Path, ep: int, a: str, b: str) -> dict:
    """两份稿并排的客观数字；lint 另给「只有 A 有 / 只有 B 有」（按去掉镜号和数字后的提醒归类）。不下结论。"""
    A, B = analyze(d, ep, a), analyze(d, ep, b)

    def kinds(x):
        return {_norm_msg(m) for m in (x["lint"].get("errors") or []) + (x["lint"].get("warnings") or [])}
    ka, kb = kinds(A), kinds(B)
    notes = _read(raw_dir(d, ep) / "notes.json", {})
    return {"a": A, "b": B, "lint_only_a": sorted(ka - kb), "lint_only_b": sorted(kb - ka), "lint_both": sorted(ka & kb),
            "note": notes.get(f"{a}|{b}") or notes.get(f"{b}|{a}") or "", "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def save_note(d: pathlib.Path, ep: int, a: str, b: str, note: str) -> None:
    """对比的人工备注（主观好坏），A|B 和 B|A 算同一对；空字符串 = 删掉。"""
    with _lock:
        f = raw_dir(d, ep) / "notes.json"
        n = _read(f, {})
        n.pop(f"{b}|{a}", None)
        n.pop(f"{a}|{b}", None)
        if note.strip():
            n[f"{a}|{b}"] = {"note": note[:5000], "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _write(f, n)


def to_markdown(r: dict, ep: int) -> str:
    """对比报告导出成 Markdown（给人看，也方便贴进文档）。只有数字，没有「哪个更好」。"""
    A, B = r["a"], r["b"]
    L = [f"# 第 {ep} 集写稿对比：{A['key']} vs {B['key']}", "", f"生成时间：{r['generated_at']}。只摆客观数字，不下结论。", ""]

    def row(name, fa, fb):
        L.append(f"| {name} | {fa} | {fb} |")
    L += ["## lint", "", "| 项 | A | B |", "|---|---|---|"]
    for x in (A, B):
        x.setdefault("lint", {}).setdefault("by_rule", {"errors": {}, "warnings": {}})
    row("错误数", len(A["lint"]["errors"]), len(B["lint"]["errors"]))
    row("警告数", len(A["lint"]["warnings"]), len(B["lint"]["warnings"]))
    rules = sorted(set(A["lint"]["by_rule"]["warnings"]) | set(B["lint"]["by_rule"]["warnings"])
                   | set(A["lint"]["by_rule"]["errors"]) | set(B["lint"]["by_rule"]["errors"]))
    for k in rules:
        fa = A["lint"]["by_rule"]["errors"].get(k, 0) + A["lint"]["by_rule"]["warnings"].get(k, 0)
        fb = B["lint"]["by_rule"]["errors"].get(k, 0) + B["lint"]["by_rule"]["warnings"].get(k, 0)
        row(f"规则 {k}" if k != "未标规则号" else k, fa, fb)
    L += ["", "只有 A 有的提醒：" + ("；".join(r["lint_only_a"]) or "无"), "", "只有 B 有的提醒：" + ("；".join(r["lint_only_b"]) or "无"), ""]
    if "structure" in A and "structure" in B:
        sa, sb = A["structure"], B["structure"]
        L += ["## 结构", "", "| 项 | A | B |", "|---|---|---|"]
        row("镜数", sa["shots"], sb["shots"])
        row("总秒数", sa["seconds"], sb["seconds"])
        row("台词条数 / 字数", f"{sa['lines']['count']} / {sa['lines']['chars']}", f"{sb['lines']['count']} / {sb['lines']['chars']}")
        row("时空切换次数", sa["switches"], sb["switches"])
        for f in FIELDS:
            da, db = sa["fields"][f], sb["fields"][f]
            row(f"{f} 字数（平均 / 最少 / 最多）", f"{da['avg']} / {da['min']} / {da['max']}", f"{db['avg']} / {db['min']} / {db['max']}")
        ca, cb = A["consistency"], B["consistency"]
        L += ["", "## 设定一致性", "", "| 项 | A | B |", "|---|---|---|"]
        row("临时人物（圣经里没有）", "、".join(ca["extras"]) or "无", "、".join(cb["extras"]) or "无")
        if ca.get("declared") or cb.get("declared"):
            row("梗概声明了但没出场", "、".join(ca.get("chars_declared_missing", [])) or "无", "、".join(cb.get("chars_declared_missing", [])) or "无")
            row("出场了但梗概没声明", "、".join(ca.get("chars_extra", [])) or "无", "、".join(cb.get("chars_extra", [])) or "无")
            row("道具：声明了没用", "、".join(ca.get("items_declared_missing", [])) or "无", "、".join(cb.get("items_declared_missing", [])) or "无")
            row("道具：用了没声明", "、".join(ca.get("items_extra", [])) or "无", "、".join(cb.get("items_extra", [])) or "无")
        else:
            L.append("| 梗概声明 | 这一集梗概没写声明字段，比不了 | |")
        row("圣经对不上的提醒", len(ca["bible_msgs"]), len(cb["bible_msgs"]))
    L += ["", "## 回喂", ""]
    for nm, x in (("A", A), ("B", B)):
        fb = x.get("feedback")
        L.append(f"- {nm}：" + ("没有一键生成记录（粘贴的稿）" if not fb else
                                f"{fb['method']}，" + "；".join(f"{r['step'] or ''}第 {r['round']} 轮后 {r['errors']} 错 {r['warnings']} 警"
                                                                + (f"（关键 {r['key_issues']}）" if r.get('key_issues') is not None else "")
                                                                for r in fb["rounds"])))
    L += ["", "## 人工改动量（AI 原始输出 → 这份稿）", ""]
    for nm, x in (("A", A), ("B", B)):
        ed = x.get("edits")
        L.append(f"- {nm}：" + ("找不到对应的 AI 原始输出" if not ed else
                                f"改了 {ed['total_changed']} 字（原始 {ed['raw_chars']} 字，占 {round((ed['ratio'] or 0) * 100, 1)}%）；"
                                "改得最多的字段：" + "、".join(f"{k} {v}" for k, v in list(ed["per_field"].items())[:5])))
    L += ["", "## 发给 AI 的提示词", ""]
    for nm, x in (("A", A), ("B", B)):
        p = x.get("prompt")
        L.append(f"- {nm}：" + ("没有记录" if not p else f"{p.get('chars')} 字，{p.get('n_prompts')} 次（{p.get('from')}）；"
                                 + "、".join(f"{k} {v}" for k, v in (p.get("piece_stats") or {}).items())))
    note = r.get("note")
    if note:
        L += ["", "## 备注（人工）", "", note["note"] if isinstance(note, dict) else str(note)]
    return "\n".join(L) + "\n"
