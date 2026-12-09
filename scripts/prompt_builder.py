# -*- coding: utf-8 -*-
"""镜头稿提示词组装（网页「复制提示词」「一键生成」和命令行共用）。

两种模式：
- lean（默认，2026-12-09 起）：圣经按梗概的声明字段查表裁剪（scripts/bible_context.py）；上一集只给梗概、
  开场状态账本和最后 2–3 镜原文；提示词谱里标了〔查:…〕的机械规则压成一句（交给 lint 回喂）；
  镜头展开格式只带「文件结构」一节。梗概没写声明字段时自动退回整本圣经并提醒。
- full：2026-12-09 之前的组装方式，逐字保留，用来 A/B 对比（body.mode = "full"）。

python scripts/prompt_builder.py output/破禁修仙 5 [--mode full] [--out x.txt]   # 打印各片段字数
"""
from __future__ import annotations

import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import bible_context as BC  # noqa: E402
import series as S  # noqa: E402
from compilers import registry as VR  # noqa: E402  视频模型注册表
from compilers.segments import checked as seg_checked  # noqa: E402
import synopsis as SY  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
DOCS = REPO / "docs"
# 提示词谱里「程序能稳定检查」的规则行尾标〔查:短语〕：full 模式只去掉标记；lean 模式整行拿掉，短语合成一句
CHECK_TAG = re.compile(r"\s*〔查[:：]([^〕]+)〕")
PREV_TAIL_SHOTS = 3


class PromptError(Exception):
    pass


def template_path(d: pathlib.Path, anth: bool) -> pathlib.Path:
    own = d / "提示词谱.md"
    if own.exists():
        return own
    return DOCS / ("提示词谱模板_单元剧.md" if anth else "提示词谱模板.md")


LAYER_TAG = re.compile(r"〔层[:：]([^〕]+)〕")
LAYERS = ("全稿", "骨架", "填充")


def select_layer(t: str, layer: str) -> str:
    """「镜头稿」一节按〔层:…〕取小节：标记行开始一个小节，到下一个标记行为止；开头没标的部分只属于全稿。
    全稿 = 全部（一步出稿）。返回的文本里层标记已删掉。"""
    out, cur = [], None
    for ln in t.split("\n"):
        m = LAYER_TAG.search(ln)
        if m:
            cur = {x.strip() for x in re.split(r"[,，、]", m.group(1))}
        if layer == "全稿" or (cur and layer in cur):
            out.append(LAYER_TAG.sub("", ln))
    return "\n".join(out)


MODEL_TAG = re.compile(r"〔模型[:：]([^〕]+)〕")
VIDEO_MODELS = tuple(VR.MODELS)


def select_model(t: str, model: str) -> str:
    """行尾标了〔模型:agnes〕的行只在这个模型下保留（规则分级，任务阶段 3）。没标的行所有模型都要。
    标记写的是规则族（agnes / seedance），Seedance 2.5 和 Flash 同属 seedance 族（第二轮任务 2）。"""
    model = VR.family(model)
    out = []
    for ln in t.split("\n"):
        m = MODEL_TAG.search(ln)
        if m and model not in {x.strip().lower() for x in re.split(r"[,，、]", m.group(1))}:
            continue
        out.append(MODEL_TAG.sub("", ln))
    return "\n".join(out)


def video_model(cfg: dict, body: dict | None = None, ep: int | None = None) -> str:
    """写稿用哪个模型的规则：请求里指定的 > 网页给这一集项目选的（第二轮任务 2.7）> 圣经「视频模型」> agnes。"""
    m = VR.normalize((body or {}).get("model"))
    if not m and ep is not None:
        m = S.web_model_overrides(cfg, ep)[0]
    return m or VR.normalize(cfg.get("video_model")) or "agnes"


def render_template(t: str, lean: bool, layer: str = "全稿", model: str = "agnes") -> str:
    """处理〔模型:…〕〔层:…〕〔查:…〕标记。full：只删标记（和加标记之前逐字一致）；lean：〔查〕行删掉，短语汇总成一句放在原处第一行的位置。"""
    t = select_layer(select_model(t, model), layer).replace("〔待验证〕", "")  # 〔待验证〕只给人看（第二轮任务 4）
    if not lean:
        return CHECK_TAG.sub("", t)
    out, phrases, slot = [], [], None
    for ln in t.split("\n"):
        tags = CHECK_TAG.findall(ln)
        if tags:
            phrases += tags
            if slot is None:
                slot = len(out)
                out.append("")
            continue
        out.append(ln)
    if slot is not None:
        out[slot] = ("- 下面这些程序会逐条检查，写错会连同具体镜号发回让你改，照做即可，不再展开说明："
                     + "；".join(dict.fromkeys(p.strip() for p in phrases)) + "。")
    return "\n".join(out)


RULE_NO = re.compile(r"规则\s*([0-9]+[a-z]?)")
SECTION_HEAD = re.compile(r"^【([^】]+)】")


def template_pieces(text: str) -> list[dict]:
    """提示词谱「镜头稿」一节按行切片段（第三轮任务 1.4）：规则行 source=rule，ref=所在小节（+ 行里提到的规则号）；
    标题、说明、空行 source=template。lean 模式压成一句的〔查〕汇总行 ref=「程序会查的规则（汇总）」。"""
    out: list[dict] = []
    sec = ""
    for ln in text.splitlines(keepends=True):
        s = ln.strip()
        m = SECTION_HEAD.match(s)
        if m:
            sec = m.group(1)
        elif s and not s.startswith("-") and s.endswith(("：", ":")) and len(s) < 60:
            sec = s.rstrip("：:")  # keyframe（视频第一帧，用于出图）： 这类小标题
        if s.startswith("- 下面这些程序会逐条检查"):
            src, ref = "rule", "程序会查的规则（汇总）"
        elif s.startswith("-") or (m and s[m.end():].strip()):
            no = RULE_NO.findall(s)
            src, ref = "rule", (sec or "总则") + (f" · 规则 {'、'.join(dict.fromkeys(no))}" if no else "")
        else:
            src, ref = "template", "提示词谱·镜头稿"
        if out and out[-1]["source"] == src and out[-1]["ref"] == ref:
            out[-1]["text"] += ln
        else:
            out.append({"text": ln, "source": src, "ref": ref})
    return out


SEG_SOURCE = {  # 提示词各段默认的来源（第三轮任务 1.4）
    "镜头展开格式": "template", "输出要求": "template", "改写要求": "template", "分隔线": "template",
    "本集点子": "synopsis", "本卷概要": "synopsis", "本集梗概": "synopsis", "下一集梗概": "synopsis",
    "上一集梗概": "prev", "状态账本": "prev", "上一集最后几镜": "prev", "上一集定稿": "prev",
    "已写好的部分": "draft", "当前镜头稿": "draft",
}


def _head_split(text: str, source: str, ref: str) -> list[dict]:
    """「【……】\n正文」：标题行算模板文字，正文按 source。"""
    if text.startswith("【"):
        k = text.find("\n")
        if k > 0 and text[:k].rstrip().endswith("】"):
            body = text[k + 1:]
            return [{"text": text[:k + 1], "source": "template", "ref": ref}] + (
                [{"text": body, "source": source, "ref": ref}] if body else [])
    return [{"text": text, "source": source, "ref": ref}]


def piece_stats(pieces: list[dict]) -> dict:
    """各来源字数：圣经按层（圣经·常驻 / 本集 / 设定 / 结构），其余按 source 的中文名。"""
    from compilers.segments import LABELS
    out: dict[str, int] = {}
    for p in pieces:
        k = f"圣经·{p.get('layer') or '整本'}" if p["source"] == "bible" else LABELS.get(p["source"], p["source"])
        out[k] = out.get(k, 0) + len(p["text"])
    return out


def draft_section(d: pathlib.Path, cfg: dict, lean: bool, model: str = "agnes") -> str | None:
    t = template_path(d, S.is_anthology(cfg)).read_text(encoding="utf-8")
    hero = (cfg.get("os_only") or ["主角"])[0]
    t = t.replace("【主角】", hero)
    for block in re.split(r"(?m)^(?=# )", t):
        if "镜头稿" in block.split("\n", 1)[0]:  # 梗概/点子 → 镜头稿，一步出稿
            return render_template(block, lean, "全稿", model)
    return None


def format_doc(lean: bool) -> str:
    fmt = (DOCS / "镜头展开格式.md").read_text(encoding="utf-8")
    if not lean:
        return fmt
    # 写稿 AI 只需要「文件结构」（集头、镜头字段、书写规则）；目录约定、转换器、检查器、单元剧差异、制作参数是给人看的
    m = re.search(r"(?ms)^## 文件结构.*?(?=^## (?!文件结构)|\Z)", fmt)
    return m.group(0).strip() if m else fmt


def ep_path(d: pathlib.Path, ep: int) -> pathlib.Path:
    return d / "episodes" / f"ep{ep:02d}.md"


def shot_blocks(text: str) -> tuple[str, list[str]]:
    parts = re.split(r"(?m)^(?=###\s+S\d+\s*$)", text)
    return parts[0], [p.rstrip() for p in parts[1:]]


def ledger_of(text: str) -> str:
    """镜头稿集头导演阐述里的「状态账本」一行。"""
    m = re.search(r"(?m)^>\s*-?\s*状态账本[:：]\s*(.+)$", text)
    return m.group(1).strip() if m else ""


def full_bible(bible) -> str:
    btxt = re.sub(r"(?ms)^## 10\. 全剧总纲.*?(?=^## |\Z)", "", bible.text)
    return re.sub(r"(?ms)^### 4\.3 定妆描述.*?(?=^#{2,3} |\Z)", "", btxt)


def build(d: pathlib.Path, ep: int, body: dict | None = None) -> dict:
    """返回 {prompt, chars, mode, segments: [{name, chars}], pieces, piece_stats, context: {entries, decl, warnings} | None, warnings}。
    pieces：带来源的片段 [{text, source, ref, layer?}]，按顺序拼起来和 prompt 逐字一致（第三轮任务 1.4）。
    body：mode（lean/full）、from/to（分段写）、revise（在当前稿上改）、include/exclude（手动增删圣经条目键）。"""
    body = body or {}
    cfg, bible = S.load_series(d)
    anth = S.is_anthology(cfg)
    syn = SY.find(d, ep)
    if not syn:
        raise PromptError(f"{'点子' if anth else '分集梗概'}里没有第 {ep} 集")
    lean = body.get("mode", "lean") != "full"
    warnings: list[str] = []
    decl = syn.get("decl")
    if lean and decl is None and not anth:  # 单元剧圣经本来就短（兜兜大王 1 万字），不催
        warnings.append("这一集梗概没写声明字段（出场角色、道具、场景、专有名词），这次带了整本圣经；"
                        "在剧集页用「补字段提示词」补上以后就能裁剪")
    use_ctx = lean and decl is not None
    model = video_model(cfg, body, ep)
    draft = draft_section(d, cfg, lean, model)
    if draft is None:
        raise PromptError("提示词谱里找不到「镜头稿」提示词（一级标题要含「镜头稿」）")
    segs: list[tuple[str, str]] = []
    pcs: dict[int, list[dict]] = {}  # 段序号 → 片段（没给的按 SEG_SOURCE 整段一个来源）

    def add(name: str, text: str, pieces: list[dict] | None = None):
        if pieces is not None:
            pcs[len(segs)] = pieces
        segs.append((name, text))

    xp = ep_path(d, ep)
    a, b = body.get("from"), body.get("to")
    part_only = bool(a and b)
    dtxt = draft.replace("【N】", str(ep)).strip()
    add("提示词谱·镜头稿", dtxt, template_pieces(dtxt))
    add("镜头展开格式", "【输出格式——程序会直接解析，必须一字不差地遵守】\n" + format_doc(lean))
    if part_only:
        what = f"S{int(a):02d}–S{int(b):02d} 这几镜" + ("，连同集头（导演阐述、episode、title、extras、states）" if int(a) == 1 else "")
    else:
        what = "完整的镜头稿：集头（导演阐述、episode、title、extras、states）和每一镜"
    add("输出要求", f"请根据第{ep}{'号点子' if anth else '集梗概'}，直接写出这一集{what}的完整字段。"
                    "角色和道具一律写圣经里的名字。把镜头稿放在一个 ```markdown 代码块里（方便复制原文，"
                    "不会丢掉 ### 和 - 这些符号），代码块外面不要写任何东西。")
    if body.get("variant"):  # 同一集按另一个视频模型重写（第二轮任务 4.2，scripts/variants.py）
        lab = VR.label(body["variant"])
        add("改写要求", f"【这次的任务：把下面「当前的镜头稿」按 {lab} 的写法重写一份，用来和原稿做对比】\n"
                        "- 剧情、镜头顺序、镜号、出场人物、地点、时间、承接（link）、道具、keyframe 都不变；\n"
                        "- 台词按上面的规则改成每镜一两句短句，意思不丢；放不下的挪成画外音或删掉不影响看懂的；秒数按这一镜要发生的事重定；\n"
                        "- motion 按上面的规则改成按阶段写，每段一两件事、写清结束状态；camera 只留一种运镜；\n"
                        f"- 每镜都写 model: {body['variant']}。")
    add("分隔线", "=" * 20 + " 以下是参考资料 " + "=" * 20)
    if anth:
        add("本集点子", f"【本集点子：第{ep}号：{syn['title']}】\n" + syn["text"])
    else:
        if syn.get("volume_intro"):
            add("本卷概要", "【本卷概要与通用约定】\n" + syn["volume_intro"])
        prev = SY.find(d, ep - 1)
        if prev:
            add("上一集梗概", f"【上一集（第{ep - 1}集：{prev['title']}）梗概】\n" + prev["text"])
            if use_ctx:
                # 上一集只给摘要 + 状态 + 最后几镜原文（任务阶段 1 第 3 条），不再给整集定稿列表
                pxp = ep_path(d, ep - 1)
                ptxt = pxp.read_text(encoding="utf-8") if pxp.exists() else ""
                led = [x for x in (("本集开场状态（梗概声明）", decl.get("state", "")),
                                   ("上一集结尾的状态账本（上一集导演阐述）", ledger_of(ptxt))) if x[1]]
                if led:
                    add("状态账本", "【状态账本：本集开始时人物在哪、道具在谁手里、机关什么状态，衔接以它为准】\n"
                        + "\n".join(f"- {k}：{v}" for k, v in led))
                if ptxt:
                    tail = shot_blocks(S.canonicalize(ptxt))[1][-PREV_TAIL_SHOTS:]
                    if tail:
                        add("上一集最后几镜", f"【上一集最后 {len(tail)} 镜原文（本集第一镜从这里接）】\n" + "\n\n".join(tail))
            else:
                final = []
                if ep_path(d, ep - 1).exists():
                    try:
                        pe = S.Episode(d, ep - 1)
                        for s in pe.shots:
                            who = "、".join(pe.speaker_name(c) for c in s["characters"] + s["extras"]) or "无人"
                            said = "；".join(f"{'OS ' if l['type'] == 'os' else ''}{l['name']}：{l['text']}" for l in s["lines"])
                            final.append(f"{s['id']}｜{s['location']}｜画面里：{who}｜{said or '（无台词）'}")
                    except SystemExit:
                        final = []
                if final:
                    add("上一集定稿", "【上一集定稿（镜头稿里的场景、出场和台词，衔接以它为准）】\n" + "\n".join(final))
        add("本集梗概", f"【本集梗概：第{ep}集：{syn['title']}】\n" + syn["text"])
        nxt = SY.find(d, ep + 1)
        if nxt:  # 规则 22：写的 AI 要知道后面有什么，才能避免提前写出来
            add("下一集梗概", f"【下一集（第{ep + 1}集：{nxt['title']}）梗概——只用来知道哪些信息、现象、反转属于后面，"
                              f"不能提前写进本集，不要写进本集】\n" + nxt["text"])
    if xp.exists() and part_only:
        add("已写好的部分", "【本集已经写好的部分（保持一致，不要重复输出）】\n" + xp.read_text(encoding="utf-8"))
    elif xp.exists() and body.get("revise"):
        add("当前镜头稿", "【当前的镜头稿（在它的基础上修改）】\n" + xp.read_text(encoding="utf-8"))
    ctx_info = None
    if use_ctx:
        resolved = SY.resolve(bible, decl)
        st = BC.load_state(d, ep)
        include = set(st.get("include", [])) | set(body.get("include") or [])
        exclude = set(body.get("exclude") or [])
        ctx = BC.Context(bible, cfg, ep, resolved, syn.get("foreshadow"), include, exclude)
        text = ctx.build()
        bh = ("【设定圣经（按本集梗概声明的出场角色、道具、场景、专有名词裁剪；没出场的主要角色只有速查一行；"
              "后面的剧情和外观描述不在这里，外观由程序按名字自动补，keyframe 里写朝向、姿态和持握，不用写服装长相）】\n")
        add("设定圣经（按本集声明裁剪）", bh + text,
            [{"text": bh, "source": "template", "ref": "设定圣经"}] + ctx.pieces(text))
        warnings += ctx.warnings
        unknown = [f"{k}「{'、'.join(v)}」" for k, v in resolved["unknown"].items()]
        if unknown:
            warnings.append("梗概声明里有圣经查不到的名字：" + "；".join(unknown))
        ctx_info = {"entries": ctx.entry_list(), "decl": resolved, "auto_include": st.get("include", []),
                    "log": st.get("log", [])[-5:]}
    else:
        # 圣经放最后：最长（破禁修仙 6 万字），网页版 AI 粘贴截断时丢的是圣经末尾，不丢本集梗概（2026-12-07）。
        # 全剧总纲不进提示词：本集梗概已经够用，放进去还会让 AI 把后面的剧情提前写进本集（规则 22）。
        # 4.3 定妆描述也不进：外观由转换补（单人挂角色卡，多人按 8a 短描述写进 keyframe，series.py Episode 转换）。
        # 第 4 集对照（2026-12-07）：删了它 AI 没有自己编服装，留着反而把圣经角色写进 extras 编外观。
        add("设定圣经（整本）", "【设定圣经（已省略「全剧总纲」和「4.3 定妆描述」：后面的剧情以各集梗概为准；"
                              "人物外观由程序按名字自动补，keyframe 里写朝向、姿态和持握，不用写服装长相）】\n" + full_bible(bible))
    prompt = "\n\n".join(t for _, t in segs)
    pieces: list[dict] = []
    for i, (n, t) in enumerate(segs):
        if i:
            pieces.append({"text": "\n\n", "source": "template", "ref": "段落分隔"})
        if i in pcs:
            pieces += pcs[i]
        elif n == "设定圣经（整本）":
            pieces += _head_split(t, "bible", "整本圣经")
        else:
            pieces += _head_split(t, SEG_SOURCE.get(n, "template"), n)
    pieces = seg_checked(prompt, pieces, "镜头稿提示词")
    return {"prompt": prompt, "chars": len(prompt), "mode": "lean" if lean else "full",
            "segments": [{"name": n, "chars": len(t)} for n, t in segs],
            "pieces": pieces, "piece_stats": piece_stats(pieces),
            "context": ctx_info, "warnings": warnings}


def check_missing(d: pathlib.Path, ep: int, source: str, layer: str = "full") -> list[str]:
    """镜头稿（或骨架）写完后：用到了这次没带进上下文的圣经条目，就记进 include（下次组装自动带上）。返回新加的键。"""
    syn = SY.find(d, ep)
    if not syn or syn.get("decl") is None:
        return []
    try:
        e = S.Episode(d, ep, layer=layer)
    except SystemExit:
        return []
    cfg, bible = e.cfg, e.bible
    st = BC.load_state(d, ep)
    ctx = BC.Context(bible, cfg, ep, SY.resolve(bible, syn["decl"]), syn.get("foreshadow"), set(st.get("include", [])))
    ctx.build()
    return BC.record_missing(d, ep, BC.missing_keys(e, ctx), source)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="组装镜头稿提示词并打印各片段字数")
    ap.add_argument("series_dir")
    ap.add_argument("episode", type=int)
    ap.add_argument("--mode", default="lean", choices=("lean", "full"))
    ap.add_argument("--out")
    args = ap.parse_args()
    r = build(pathlib.Path(args.series_dir).resolve(), args.episode, {"mode": args.mode})
    print(f"模式 {r['mode']}，共 {r['chars']} 字")
    for s in r["segments"]:
        print(f"{s['chars']:>8}  {s['name']}")
    for w in r["warnings"]:
        print("⚠️", w)
    if r["context"]:
        kept = [e for e in r["context"]["entries"] if e["kept"]]
        print(f"带了 {len(kept)} 个圣经条目：")
        for e in kept:
            print(f"   [{e['layer_name']}] {e['key']}  {e['chars']} 字")
    if args.out:
        pathlib.Path(args.out).write_text(r["prompt"], encoding="utf-8")


if __name__ == "__main__":
    main()
