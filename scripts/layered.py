# -*- coding: utf-8 -*-
"""分层写镜头稿（任务阶段 2，借鉴 Dramatron 逐层生成、FilmAgent 批评—修改—核验）：

  梗概 → ① 骨架（episodes/epNN.skeleton.md：导演阐述 + 每镜 seconds/link/camera/location/time/characters/faces/silence/lines）
       → ② 骨架检查 + 回喂（最多两轮）
       → ③ 按场景填充（同一 location 的连续镜头一组，补 keyframe/motion/visual/items/mood/expression）
       → ④ 全量检查 + 回喂（有问题的组重填，最多两轮）→ episodes/epNN.md

每一层都能「复制提示词」手动跑，也能一键跑；每层结果存盘，人改完再进下一层。合并时骨架字段一律以骨架为准。
旧的一步出稿（prompt_builder.build）照常可用，epNN.md 格式不变。

命令行（只组装提示词，不调模型）：
    python scripts/layered.py <剧目录> <集> skeleton            # 骨架提示词
    python scripts/layered.py <剧目录> <集> groups              # 填充分组
    python scripts/layered.py <剧目录> <集> fill <组号>          # 第几组的填充提示词
"""
from __future__ import annotations

import pathlib
import re
import shutil
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import bible_context as BC  # noqa: E402
import prompt_builder as PB  # noqa: E402
import series as S  # noqa: E402
import synopsis as SY  # noqa: E402

SKELETON_FIELDS = S.SKELETON_FIELDS
FIELD_ORDER = ("seconds", "link", "camera", "location", "time", "characters", "faces", "items", "mood", "silence",
               "expression", "caption", "intro", "keyframe", "motion", "visual", "lines")
MAX_GROUP = 6  # 一组最多几镜：一个场景十来镜时拆开，模型一次写不了太多
# 一键生成时，这几类警告也发回去让模型改（和错误一起）；其余警告留给人看
KEY_WARNINGS = ("低于 4.0", "少于 18", "没写进 items", "单元剧目标", "不要引用别的集")
SKELETON_KEY_WARNINGS = ("低于 4.0", "回忆分成了", "时空切换", "只待了一镜", "内心戏", "运镜")


# ============================================================
# 文件
# ============================================================

def skeleton_path(d: pathlib.Path, ep: int) -> pathlib.Path:
    return d / "episodes" / f"ep{ep:02d}.skeleton.md"


def full_path(d: pathlib.Path, ep: int) -> pathlib.Path:
    return d / "episodes" / f"ep{ep:02d}.md"


def backup(path: pathlib.Path):
    if path.exists():
        h = path.parent / "_history"
        h.mkdir(exist_ok=True)
        shutil.copy2(path, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{path.name}")


def save(path: pathlib.Path, text: str):
    path.parent.mkdir(exist_ok=True)
    backup(path)
    path.write_text(S.canonicalize(text).strip() + "\n", encoding="utf-8")


def extract_markdown(text: str) -> str:
    """AI 回复里取出 ```markdown 代码块；没有代码块就整段用。"""
    m = re.search(r"```(?:markdown|md)?[ \t]*\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


# ============================================================
# 镜头块按字段拆开 / 拼回（保留原文写法，只换字段）
# ============================================================

def split_shots(text: str) -> tuple[str, list[tuple[str, str]]]:
    """→ (集头原文, [(镜号, 镜头块原文)])。"""
    head, blocks = PB.shot_blocks(S.canonicalize(text))
    out = []
    for b in blocks:
        m = re.match(r"###\s+(S\d+)", b)
        if m:
            out.append((m.group(1), b))
    return head.strip(), out


def block_fields(block: str) -> dict[str, str]:
    """镜头块 → {字段: 原文}（含续行；lines 等列表字段带着下面的「- 」行）。"""
    fields: dict[str, list[str]] = {}
    cur = None
    for ln in block.split("\n")[1:]:
        m = S.KEY_RE.match(ln.strip())
        if m and m.group(1) in S.SHOT_KEYS:
            cur = m.group(1)
            fields[cur] = [ln.strip()]
        elif cur and ln.strip():
            fields[cur].append(ln.rstrip())
        elif cur and cur not in S.LIST_KEYS:
            cur = None
    return {k: "\n".join(v) for k, v in fields.items()}


def render_block(sid: str, fields: dict[str, str]) -> str:
    keys = [k for k in FIELD_ORDER if k in fields] + [k for k in fields if k not in FIELD_ORDER]
    return f"### {sid}\n" + "\n".join(fields[k] for k in keys)


def merge(skeleton_text: str, fill_text: str, current_full: str = "") -> tuple[str, list[str]]:
    """骨架 + 填充结果 → 完整镜头稿。骨架字段一律取骨架；画面字段先取这次填充的，没有就沿用现有完整稿的。
    返回 (完整稿, 这次填充到的镜号)。骨架里没有的镜头（填充多写的）丢掉。"""
    head, sk = split_shots(skeleton_text)
    fills = {sid: block_fields(b) for sid, b in split_shots(fill_text)[1]} if fill_text else {}
    cur = {sid: block_fields(b) for sid, b in split_shots(current_full)[1]} if current_full else {}
    out, filled = [], []
    for sid, b in sk:
        f = block_fields(b)
        src = fills.get(sid)
        if src:
            filled.append(sid)
        else:
            src = cur.get(sid, {})
        merged = {k: v for k, v in f.items() if k in SKELETON_FIELDS}
        for k, v in src.items():
            if k not in SKELETON_FIELDS or (k == "silence" and "silence" not in f):
                merged.setdefault(k, v)
        out.append(render_block(sid, merged))
    return head + "\n\n" + "\n\n".join(out) + "\n", filled


# ============================================================
# 分组
# ============================================================

def groups(e: S.Episode) -> list[dict]:
    """同一地点（place_of，回忆和现在分开）的连续镜头为一组，一组最多 MAX_GROUP 镜。"""
    out: list[dict] = []
    for s in e.shots:
        key = (S.place_of(s), S.is_memory(s))
        if out and out[-1]["key"] == key and len(out[-1]["ids"]) < MAX_GROUP:
            out[-1]["ids"].append(s["id"])
        else:
            out.append({"key": key, "location": s["location"], "ids": [s["id"]]})
    for i, g in enumerate(out, 1):
        g["n"] = i
        del g["key"]
    return out


def group_status(d: pathlib.Path, ep: int) -> dict:
    """网页用：骨架有没有、各组填好了没有、骨架是不是比完整稿新。"""
    sp, fp = skeleton_path(d, ep), full_path(d, ep)
    out = {"skeleton": sp.exists(), "groups": [], "skeleton_newer": False}
    if not sp.exists():
        return out
    try:
        e = S.Episode(d, ep, layer="skeleton")
    except SystemExit as ex:
        out["error"] = str(ex)
        return out
    full = {sid: block_fields(b) for sid, b in split_shots(fp.read_text(encoding="utf-8"))[1]} if fp.exists() else {}
    sk = {sid: block_fields(b) for sid, b in split_shots(sp.read_text(encoding="utf-8"))[1]}
    for g in groups(e):
        done = all(full.get(sid, {}).get("keyframe") and full.get(sid, {}).get("motion") for sid in g["ids"])
        # 骨架改过（和完整稿里的骨架字段对不上）：这一组要重填
        drift = [sid for sid in g["ids"] if sid in full and any(
            _norm(full[sid].get(k, "")) != _norm(sk[sid].get(k, "")) for k in SKELETON_FIELDS)]
        out["groups"].append({**g, "filled": done and not drift, "drift": drift})
    out["skeleton_newer"] = fp.exists() and sp.stat().st_mtime > fp.stat().st_mtime
    return out


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


# ============================================================
# 提示词
# ============================================================

def layer_section(d: pathlib.Path, cfg: dict, name: str, ep: int) -> str:
    t = PB.template_path(d, S.is_anthology(cfg)).read_text(encoding="utf-8")
    hero = (cfg.get("os_only") or ["主角"])[0]
    t = t.replace("【主角】", hero)
    for block in re.split(r"(?m)^(?=# )", t):
        if name in block.split("\n", 1)[0]:
            return PB.LAYER_TAG.sub("", block).replace("【N】", str(ep)).strip()
    raise PB.PromptError(f"提示词谱里找不到「{name}」（一级标题要含「{name}」）")


def rules_for(d: pathlib.Path, cfg: dict, layer: str, lean: bool, ep: int, model: str = "") -> str:
    t = PB.template_path(d, S.is_anthology(cfg)).read_text(encoding="utf-8")
    hero = (cfg.get("os_only") or ["主角"])[0]
    t = t.replace("【主角】", hero)
    for block in re.split(r"(?m)^(?=# )", t):
        if "镜头稿" in block.split("\n", 1)[0]:
            return "【规则】\n" + PB.render_template(block, lean, layer, model or PB.video_model(cfg, None, ep)).replace("【N】", str(ep)).strip()
    return ""


SEP = "=" * 20 + " 以下是参考资料 " + "=" * 20


def _rule_pieces(text: str) -> list[dict]:
    """rules_for 的结果（「【规则】\n」+ 提示词谱某一层）→ 片段。"""
    if text.startswith("【规则】\n"):
        return [{"text": "【规则】\n", "source": "template", "ref": "规则"}] + PB.template_pieces(text[len("【规则】\n"):])
    return PB.template_pieces(text)


def _join_pieces(parts: list[tuple[str, list[dict]]]) -> list[dict]:
    """像 "\n\n".join(文本)：每段的片段之间插段落分隔。"""
    out: list[dict] = []
    for i, (_, pcs) in enumerate(parts):
        if i:
            out.append({"text": "\n\n", "source": "template", "ref": "段落分隔"})
        out += pcs
    return out


def skeleton_prompt(d: pathlib.Path, ep: int, body: dict | None = None) -> dict:
    """骨架提示词：参考资料和一步出稿相同（裁剪圣经、上一集状态、本集/下一集梗概），规则只取骨架层。"""
    body = dict(body or {})
    cfg, _ = S.load_series(d)
    lean = body.get("mode", "lean") != "full"
    base = PB.build(d, ep, {**body, "from": None, "to": None, "revise": False})
    parts = base["prompt"].split("=" * 20 + " 以下是参考资料 " + "=" * 20, 1)
    refs = parts[1] if len(parts) == 2 else ""
    head = [layer_section(d, cfg, "骨架", ep), rules_for(d, cfg, "骨架", lean, ep),
            "【输出格式——程序会直接解析，必须一字不差地遵守】\n" + PB.format_doc(lean)]
    sp = skeleton_path(d, ep)
    if body.get("revise") and sp.exists():
        refs += "\n\n【当前的骨架（在它的基础上修改）】\n" + sp.read_text(encoding="utf-8")
    prompt = "\n\n".join(head) + "\n\n" + "=" * 20 + " 以下是参考资料 " + "=" * 20 + refs
    # 片段（第三轮任务 1.4）：参考资料部分直接沿用一步出稿的片段（分隔线之后那些）
    bp = base.get("pieces") or []
    k = next((i for i, x in enumerate(bp) if x["text"] == SEP), None)
    ref_pcs = bp[k + 1:] if k is not None else [{"text": parts[1] if len(parts) == 2 else "", "source": "template", "ref": "参考资料"}]
    if body.get("revise") and sp.exists():
        ref_pcs = ref_pcs + PB._head_split("\n\n【当前的骨架（在它的基础上修改）】\n" + sp.read_text(encoding="utf-8"), "draft", "当前的骨架")
    fmt = head[2]
    pieces = _join_pieces([(head[0], [{"text": head[0], "source": "template", "ref": "提示词谱·骨架"}]),
                           (head[1], _rule_pieces(head[1])),
                           (fmt, PB._head_split(fmt, "template", "镜头展开格式"))])
    pieces += [{"text": "\n\n", "source": "template", "ref": "段落分隔"}, {"text": SEP, "source": "template", "ref": "分隔线"}] + ref_pcs
    pieces = PB.seg_checked(prompt, [x for x in pieces if x["text"]], "骨架提示词")
    return {"prompt": prompt, "chars": len(prompt), "layer": "skeleton", "context": base["context"],
            "warnings": base["warnings"], "pieces": pieces, "piece_stats": PB.piece_stats(pieces),
            "segments": [{"name": "骨架说明+规则+格式", "chars": len("\n\n".join(head))},
                         {"name": "参考资料（同一步出稿）", "chars": len(refs)}]}


def fill_context(d: pathlib.Path, ep: int, e: S.Episode, ids: list[str], body: dict) -> tuple[str, list, list]:
    cfg, bible = e.cfg, e.bible
    shots = [s for s in e.shots if s["id"] in ids]
    chars = sorted({bible.chars[c]["name"] for s in shots for c in s["characters"] + [l["character"] for l in s["lines"]]
                    if c in bible.chars})
    scenes = sorted({sc[0] for s in shots if (sc := bible.scene_for(s["location"]))})
    syn = SY.find(d, ep) or {}
    decl = syn.get("decl")
    if decl:
        r = SY.resolve(bible, decl)
        items, terms = r["items"], r["terms"]
    else:  # 梗概没声明：道具表整张带（宁可多带，7.1 表不长）
        items, terms = [it["name"] for it in bible.items.values()], []
    resolved = {"chars": chars, "items": items, "scenes": scenes, "terms": terms, "temps": []}
    st = BC.load_state(d, ep)
    ctx = BC.Context(bible, cfg, ep, resolved, [], set(st.get("include", [])) | set(body.get("include") or []),
                     set(body.get("exclude") or []), profile="fill")
    txt = ctx.build()
    return txt, ctx.entry_list(), ctx.pieces(txt)  # 第三个：圣经片段（第三轮任务 1.4）


def fill_prompt(d: pathlib.Path, ep: int, group: int, body: dict | None = None, feedback: str = "") -> dict:
    """第 group 组（从 1 起）的填充提示词。"""
    body = dict(body or {})
    lean = body.get("mode", "lean") != "full"
    sp = skeleton_path(d, ep)
    if not sp.exists():
        raise PB.PromptError("还没有骨架，先写骨架")
    e = S.Episode(d, ep, layer="skeleton")
    gs = groups(e)
    if not 1 <= group <= len(gs):
        raise PB.PromptError(f"只有 {len(gs)} 组，没有第 {group} 组")
    g = gs[group - 1]
    sk_text = sp.read_text(encoding="utf-8")
    head, blocks = split_shots(sk_text)
    by = dict(blocks)
    order = [sid for sid, _ in blocks]
    first, last = order.index(g["ids"][0]), order.index(g["ids"][-1])
    fp = full_path(d, ep)
    full = dict(split_shots(fp.read_text(encoding="utf-8"))[1]) if fp.exists() else {}
    rules = rules_for(d, e.cfg, "填充", lean, ep)
    fmt = "【输出格式——程序会直接解析，必须一字不差地遵守】\n" + PB.format_doc(lean)
    sec = layer_section(d, e.cfg, "填充", ep)
    parts = [(sec, [{"text": sec, "source": "template", "ref": "提示词谱·填充"}]), (rules, _rule_pieces(rules)),
             (fmt, PB._head_split(fmt, "template", "镜头展开格式"))]
    if feedback:
        parts.append((feedback, [{"text": feedback, "source": "template", "ref": "回喂（lint 问题）"}]))
    parts.append((SEP, [{"text": SEP, "source": "template", "ref": "分隔线"}]))

    def add(text: str, source: str, ref: str):
        parts.append((text, PB._head_split(text, source, ref)))
    director = "\n".join(ln for ln in head.split("\n") if ln.startswith(">"))
    if director:
        add("【导演阐述（站位、状态账本照它写）】\n" + director, "draft", "骨架·导演阐述")
    if first > 0:
        prev = order[first - 1]
        if prev in full and block_fields(full[prev]).get("keyframe"):
            add(f"【上一镜（已经写好，这一组第一镜从它的结束状态接）】\n{full[prev]}", "draft", f"上一镜 {prev}（已写好）")
        else:
            add(f"【上一镜（骨架，画面还没写）】\n{by[prev]}", "draft", f"上一镜 {prev}（骨架）")
    add(f"【这一组：{'、'.join(g['ids'])}（{g['location']}）的骨架，给每一镜补画面字段】\n"
        + "\n\n".join(by[sid] for sid in g["ids"]), "draft", "这一组的骨架")
    if last + 1 < len(order):
        add(f"【下一镜（骨架，只用来接上，不要写它）】\n{by[order[last + 1]]}", "draft", f"下一镜 {order[last + 1]}（骨架）")
    bible_text, entries, bible_pcs = fill_context(d, ep, e, g["ids"], body)
    bh = ("【设定圣经（这一组用到的角色、道具、场景、持握规则、法术特效；外观由程序按名字自动补，"
          "keyframe 里写朝向、姿态和持握，不用写服装长相）】\n")
    parts.append((bh + bible_text, [{"text": bh, "source": "template", "ref": "设定圣经"}] + bible_pcs))
    prompt = "\n\n".join(x for x, _ in parts)
    pieces = PB.seg_checked(prompt, [x for x in _join_pieces(parts) if x["text"]], "填充提示词")
    return {"prompt": prompt, "chars": len(prompt), "layer": "fill", "group": g, "groups": gs,
            "context": {"entries": entries}, "warnings": [], "pieces": pieces, "piece_stats": PB.piece_stats(pieces)}


# ============================================================
# 检查与回喂
# ============================================================

def lint_skeleton(d: pathlib.Path, ep: int) -> dict:
    try:
        e = S.Episode(d, ep, layer="skeleton")
    except SystemExit as ex:
        return {"errors": [str(ex)], "warnings": [], "stats": ""}
    S.lint(e)
    return {"errors": e.errors, "warnings": e.warnings, "stats": S.stats(e)}


def lint_full(d: pathlib.Path, ep: int) -> dict:
    try:
        e = S.Episode(d, ep)
    except SystemExit as ex:
        return {"errors": [str(ex)], "warnings": [], "stats": ""}
    S.lint(e)
    return {"errors": e.errors, "warnings": e.warnings, "stats": S.stats(e)}


def shot_targets(d: pathlib.Path, ep: int, layer: str = "full") -> list[str]:
    """按镜头算出具体要写多少字。模型听不懂「每秒 4.5–5.0 字」，给它每镜的目标字数才会补
    （2026-12-02 实测：只给警告时，它把秒数缩短了，台词还是每秒 1.6 字）。motion 目标按 lint 的门槛每秒 18 字。"""
    try:
        e = S.Episode(d, ep, layer=layer)
    except SystemExit:
        return []
    out = []
    for s in e.shots:
        talk = s["seconds"] - s["silence"]
        have = sum(S.clean_len(l["text"]) for l in s["lines"] if l["type"] != "narration")
        need = []
        if s["lines"] and talk > 0 and have / talk < 4.0 and not S.is_cold_open(s):
            need.append(f"台词要 {round(talk * 4.5)}–{round(talk * 5)} 字，现在只有 {have} 字")
        if layer != "skeleton":
            mot = S.clean_len(s["motion"].replace(S.MOTION_TAIL, ""))
            if s["seconds"] and mot / s["seconds"] < 18:
                need.append(f"motion 要不少于 {s['seconds'] * 18} 字（尽量写到 {s['seconds'] * 25}），现在只有 {mot} 字")
        if need:
            win = f"，其中 {s['silence']:g} 秒音效窗口" if s["silence"] else ""
            out.append(f"- {s['id']}（{s['seconds']} 秒{win}）：" + "；".join(need))
    return out


def key_issues(rep: dict, keys=KEY_WARNINGS) -> list[str]:
    return rep["errors"] + [m for m in rep["warnings"] if any(k in m for k in keys)]


def feedback(cur: list[str], prev: list[str] | None, targets: list[str], what: str) -> str:
    """FilmAgent 式的批评—修改—核验：上一轮发过、这一轮还在的单独列出来，模型才知道哪些没改掉。"""
    fb = [f"程序检查了你的{what}，请逐条改好，输出改好的完整{what}"
          "（同样放在一个 ```markdown 代码块里，代码块外面不要写任何东西）。剧情、结尾和镜头顺序不要改。"]
    still = [m for m in cur if prev and m in prev]
    if still:
        fb.append("【上一轮已经指出、这一轮还没改掉的（先改这些）】\n" + "\n".join("- " + m for m in still))
    # 字数类的问题下面按镜头给具体目标，不重复列
    rest = [m for m in cur if m not in still and not (targets and ("低于 4.0" in m or "少于 18" in m))]
    if rest:
        fb.append("【问题，必须改】\n" + "\n".join("- " + m for m in rest))
    if targets:
        fb.append("【每镜要写够的字数（不含标点），不要靠缩短 seconds 来凑】\n" + "\n".join(targets)
                  + "\n台词补法：让画面里的角色多说几句——试探、交易、争吵、吐槽，口语短句，有态度，不播报画面。"
                    "\nmotion 补法：每 2 秒写清谁、对什么、怎么动、引出下一拍什么，加上声音。")
    return "\n\n".join(fb)


def issues_by_group(msgs: list[str], gs: list[dict]) -> dict[int, list[str]]:
    """「S05：…」「S05 第12行：…」→ 所在组。「全集」类的不归组。"""
    out: dict[int, list[str]] = {}
    for m in msgs:
        mm = re.match(r"(S\d+)", m)
        if not mm:
            continue
        for g in gs:
            if mm.group(1) in g["ids"]:
                out.setdefault(g["n"], []).append(m)
    return out


# ============================================================
# 一键跑（模型：series._client().chat）
# ============================================================

def run(client, d: pathlib.Path, ep: int, steps=("skeleton", "fill"), only_groups: list[int] | None = None,
        body: dict | None = None, log=print, rec=None) -> dict:
    """steps 里有 skeleton：写骨架 + 回喂两轮；有 fill：按组填充 + 全量检查回喂两轮。返回最后的检查结果。
    rec：drafts.RunLog（第三轮任务 5），每次回复存原始输出、每轮记剩多少问题；不给就不记。"""
    body = dict(body or {})
    rep = {}

    def keep(text, step, kind, prompt=None):
        if rec is not None:
            try:
                rec.raw(text, step, kind, prompt)
            except Exception:  # noqa: BLE001  记录失败不影响写稿
                pass

    def mark(step, n, r, key=None):
        if rec is not None:
            rec.round(step, n, r, key)
    if "skeleton" in steps:
        sk = skeleton_prompt(d, ep, body)
        prompt = sk["prompt"]
        log(f"🦴 写骨架（提示词 {len(prompt)} 字）…")
        msgs = [{"role": "user", "content": prompt}]
        reply = client.chat(msgs, max_tokens=32000)
        keep(reply, "骨架", "初稿", sk)
        save(skeleton_path(d, ep), extract_markdown(reply))
        rep = lint_skeleton(d, ep)
        mark("骨架", 0, rep, key_issues(rep, SKELETON_KEY_WARNINGS))
        log(f"📋 骨架：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
        added = PB.check_missing(d, ep, "一键生成·骨架", layer="skeleton")
        if added:
            log(f"🧩 骨架用了提示词里没带的圣经条目：{'、'.join(added)}；补进上下文重写一次…")
            sk = skeleton_prompt(d, ep, body)
            msgs = [{"role": "user", "content": sk["prompt"]}]
            reply = client.chat(msgs, max_tokens=32000)
            keep(reply, "骨架", "补圣经后重写", sk)
            save(skeleton_path(d, ep), extract_markdown(reply))
            rep = lint_skeleton(d, ep)
        prev = None
        for rnd in (1, 2):
            cur = key_issues(rep, SKELETON_KEY_WARNINGS)
            if not cur:
                break
            log(f"🔧 骨架第 {rnd} 轮修改：{len(cur)} 条问题发回去…")
            msgs += [{"role": "assistant", "content": reply},
                     {"role": "user", "content": feedback(cur, prev, shot_targets(d, ep, "skeleton"), "骨架")}]
            reply = client.chat(msgs, max_tokens=32000)
            keep(reply, "骨架", f"回喂第 {rnd} 轮")
            save(skeleton_path(d, ep), extract_markdown(reply))
            rep = lint_skeleton(d, ep)
            mark("骨架", rnd, rep, key_issues(rep, SKELETON_KEY_WARNINGS))
            prev = cur
            log(f"📋 改后：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
        if rep["errors"]:
            log("⛔ 骨架还有错误，先停在这一步，人改完再填充")
            return rep
    if "fill" in steps:
        e = S.Episode(d, ep, layer="skeleton")
        gs = groups(e)
        todo = [g["n"] for g in gs if not only_groups or g["n"] in only_groups]

        def fill_one(n: int, fb: str = ""):
            p = fill_prompt(d, ep, n, body, fb)
            log(f"🎨 填充第 {n}/{len(gs)} 组 {'、'.join(p['group']['ids'])}（提示词 {p['chars']} 字）…")
            reply = client.chat([{"role": "user", "content": p["prompt"]}], max_tokens=32000)
            keep(reply, "填充", f"第 {n} 组" + ("（回喂重填）" if fb else ""), p)
            fp = full_path(d, ep)
            text, filled = merge(skeleton_path(d, ep).read_text(encoding="utf-8"), extract_markdown(reply),
                                 fp.read_text(encoding="utf-8") if fp.exists() else "")
            miss = [sid for sid in p["group"]["ids"] if sid not in filled]
            if miss:
                log(f"  ⚠️ 这组没写回来的镜头：{'、'.join(miss)}")
            save(fp, text)

        for n in todo:
            fill_one(n)
        rep = lint_full(d, ep)
        mark("填充", 0, rep, key_issues(rep))
        log(f"📋 全稿：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
        PB.check_missing(d, ep, "一键生成·填充")
        prev_by: dict[int, list[str]] = {}
        for rnd in (1, 2):
            by = issues_by_group(key_issues(rep), gs)
            if not by:
                break
            log(f"🔧 第 {rnd} 轮重填：第 {'、'.join(map(str, by))} 组…")
            targets = shot_targets(d, ep)
            for n, cur in by.items():
                ids = gs[n - 1]["ids"]
                t = [x for x in targets if re.match(r"- (S\d+)", x) and re.match(r"- (S\d+)", x).group(1) in ids]
                fill_one(n, "【上一次程序检查这一组的结果，逐条改好再输出】\n"
                         + feedback(cur, prev_by.get(n), t, "这一组镜头"))
            prev_by = by
            rep = lint_full(d, ep)
            mark("填充", rnd, rep, key_issues(rep))
            log(f"📋 改后：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
    return rep


def main():
    import argparse
    ap = argparse.ArgumentParser(description="分层写镜头稿：打印骨架 / 填充提示词（不调模型）")
    ap.add_argument("series_dir")
    ap.add_argument("episode", type=int)
    ap.add_argument("what", choices=("skeleton", "groups", "fill"))
    ap.add_argument("group", nargs="?", type=int, default=1)
    ap.add_argument("--out")
    args = ap.parse_args()
    d = pathlib.Path(args.series_dir).resolve()
    if args.what == "groups":
        for g in groups(S.Episode(d, args.episode, layer="skeleton")):
            print(f"第 {g['n']} 组：{'、'.join(g['ids'])}  {g['location']}")
        return
    r = skeleton_prompt(d, args.episode) if args.what == "skeleton" else fill_prompt(d, args.episode, args.group)
    print(f"{r['layer']}：{r['chars']} 字")
    if args.out:
        pathlib.Path(args.out).write_text(r["prompt"], encoding="utf-8")


if __name__ == "__main__":
    main()
