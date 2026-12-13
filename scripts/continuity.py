# -*- coding: utf-8 -*-
"""分镜的构图预览（宫格）和画面推演（任务阶段 4，学 LibTV；机位树思路借 ViMax，见 docs/外部参考解构.md B9/B10）。

4a 宫格构图预览：一次出图画成 2×2 或 3×3 宫格，每格是同一瞬间的不同机位/景别/构图方案；按分隔线切开
   （检测不到就均分），小图存 storyboard/_grid/<镜号>/，网页上点选一格。选中的格子作为构图参考图挂到正式分镜上。
4b 画面推演：link 是「动作 / 反应 / 视线」、和上一镜同一地点的镜头，挂上一镜的分镜图（或上一镜视频的最后一帧）当参考，
   保持场景、光线、服装、站位连续。项目 meta.continuity：off（默认）/ storyboard / video。

参考图名额（按这一镜的出图模型，Agnes 最多 4 张，registry.IMAGE_MODELS 的 max_refs）按这个优先级取，排在后面的放不下就丢（规则 9c）：
   角色三视图（按 keyframe 里第一次提到的顺序）> 上一镜画面 > 构图格子 > 场景卡 > 道具卡
   挂了上一镜画面时不再挂场景卡：上一镜已经画了这个场景，两张都挂只会多占一个名额。

依赖和过期（不连锁爆炸）：
   - 只有真的挂了上一镜画面的镜头才依赖上一镜；建立/转场镜不挂，链条在场景边界断开。
   - 指纹里用上一镜图片的内容哈希：上一镜重出了才变，上一镜只是「过期没重出」不影响下一镜，不做递归传播。
   - 这类变化标「衔接过期」（软过期），和自己的 keyframe 改了的硬过期分开显示；每镜可以「锁定」接受当前画面。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import time

import run as generator

CONT_LINKS = ("动作", "反应", "视线")
CONT_MODES = ("off", "storyboard", "video")
GRID_LAYOUT_MIN_CORR = 0.5  # 正式图和选中格子的构图相关系数低于它就提醒（同 sb_refine.same_layout；草稿和正式图差别本来就大，阈值待验证）
_HASH_CACHE: dict[tuple, str] = {}


# ============================================================
# 小工具
# ============================================================

def file_hash(path) -> str:
    """图片内容哈希（按 路径+大小+修改时间 缓存，不必每次重算）。同样的图重新保存，哈希不变。"""
    p = pathlib.Path(path)
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime_ns)
    h = _HASH_CACHE.get(key)
    if not h:
        h = hashlib.sha1(p.read_bytes()).hexdigest()[:16]
        _HASH_CACHE[key] = h
    return h


def load_json(p: pathlib.Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


def save_json(p: pathlib.Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def meta_of(p: pathlib.Path) -> dict:
    return load_json(p / "meta.json")


def link_type(scene: dict) -> str:
    return (scene.get("link") or "").split("|")[0].strip()


def place_of(scene: dict) -> str:
    loc = re.sub(r"[（(][^）)]*[）)]", "", scene.get("location", ""))
    return re.split(r"[，,、]", loc)[0].strip()


def continuity_mode(p: pathlib.Path) -> str:
    m = meta_of(p).get("continuity") or "off"
    return m if m in CONT_MODES else "off"


def load_script(p: pathlib.Path) -> dict:
    return load_json(p / "script.json")


# ============================================================
# 4b 上一镜画面
# ============================================================

def last_frame(p: pathlib.Path, sid: str) -> pathlib.Path | None:
    """上一镜视频的最后一帧（ffmpeg 截，按视频修改时间缓存）。"""
    v = p / "videos" / f"{sid}.mp4"
    if not v.exists():
        return None
    out = p / "storyboard" / "_prev" / f"{sid}_last_{int(v.stat().st_mtime)}.png"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.15", "-i", str(v), "-frames:v", "1", str(out)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode or not out.exists():
            return None
    return out


def prev_frame(p: pathlib.Path, scene: dict, script: dict | None = None) -> dict | None:
    """这一镜要挂的上一镜画面：{sid, path, hash, source}。不挂返回 None。"""
    mode = continuity_mode(p)
    if mode == "off" or link_type(scene) not in CONT_LINKS:
        return None
    scenes = (script or load_script(p)).get("scenes", [])
    ids = [s["id"] for s in scenes]
    if scene["id"] not in ids or ids.index(scene["id"]) == 0:
        return None
    prev = scenes[ids.index(scene["id"]) - 1]
    if place_of(prev) != place_of(scene):  # 换了地点：链条断开
        return None
    path, source = None, "storyboard"
    if mode == "video":
        path, source = last_frame(p, prev["id"]), "video"
    if not path:
        sb = p / "storyboard" / f"{prev['id']}.png"
        path, source = (sb, "storyboard") if sb.exists() else (None, None)
    if not path:
        return None
    return {"sid": prev["id"], "path": str(path), "hash": file_hash(path), "source": source}


# ============================================================
# 4a 宫格
# ============================================================

def grid_dir(p: pathlib.Path, sid: str) -> pathlib.Path:
    return p / "storyboard" / "_grid" / sid


def grid_state(p: pathlib.Path, sid: str) -> dict:
    return load_json(grid_dir(p, sid) / "grid.json", {"grids": [], "chosen": None})


def grid_choice(p: pathlib.Path, sid: str) -> dict | None:
    """选中的构图格子：{grid, cell, path, hash}。文件没了就当没选。"""
    ch = grid_state(p, sid).get("chosen")
    if not ch or not pathlib.Path(ch.get("path", "")).exists():
        return None
    return {**ch, "hash": file_hash(ch["path"])}


GRID_PLANS = {
    4: "四格分别是：正面略侧的机位、侧面机位、从人物斜后方越过肩膀的机位、高处俯拍；景别可以各不相同",
    9: "九格依次从远到近、从低到高变化：大全景、全景、中景、近景、特写各取几格，机位有正面、侧面、背后、俯拍、仰拍、越肩",
}


def grid_prompt(scene: dict, style_info: dict, has_refs: bool, n_item_refs: int, n: int, ic=None) -> str:
    """宫格构图预览的提示词。ic：这一镜的出图编译器（第四轮任务 1；不给 = 按 agnes-image 写）。"""
    rows = {4: "2×2", 9: "3×3"}[n]
    head = (f"构图预览草稿：整张图画成 {rows} 宫格，一共 {n} 格，格子之间留出明显的纯白色粗分隔线"
            f"（线宽约画面宽度的百分之二，横竖贯通整张图），每一格都是同一个瞬间、同样的人物和动作，只换机位、景别和构图。"
            f"{GRID_PLANS[n]}。每一格都是完整的一幅画，格子里没有编号、没有文字、没有边框以外的装饰。"
            "人物在每一格里的服装、发型、手里的东西都一样。以下是这一瞬间的内容——")
    if ic is not None:
        return head + ic.storyboard_prompt(scene, style_info, has_refs, n_item_refs)
    return head + generator.build_storyboard_prompt(scene, style_info, has_refs, n_item_refs)


def _bands(profile, lo: int, hi: int):
    """一维亮度剖面里，lo–hi 范围内最像分隔线的一段（连续的高亮低方差行）→ (起, 止) 或 None。"""
    best, start = None, None
    for i in range(lo, hi):
        if profile[i]:
            start = i if start is None else start
        elif start is not None:
            if best is None or i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    if start is not None and (best is None or hi - start > best[1] - best[0]):
        best = (start, hi)
    return best


def split_grid(img, n: int) -> tuple[list, str]:
    """宫格图切成 n 格：先找分隔线（整行/整列都接近纯白或纯黑、方差小），找不到就均分。返回 (小图列表, 方法)。"""
    import numpy as np
    k = {4: 2, 9: 3}[n]
    g = np.asarray(img.convert("L"), float)
    H, W = g.shape

    def cuts(axis_len, means, stds):
        sep = [(m > 235 or m < 20) and s < 12 for m, s in zip(means, stds)]
        out = []
        for j in range(1, k):
            c = axis_len * j // k
            win = max(8, axis_len // 12)
            b = _bands(sep, max(0, c - win), min(axis_len, c + win))
            if not b:
                return None
            out.append(b)
        return out

    rows = cuts(H, g.mean(axis=1), g.std(axis=1))
    cols = cuts(W, g.mean(axis=0), g.std(axis=0))
    method = "lines" if rows and cols else "equal"
    if not rows:
        rows = [(H * j // k, H * j // k) for j in range(1, k)]
    if not cols:
        cols = [(W * j // k, W * j // k) for j in range(1, k)]
    ys = [0] + [x for b in rows for x in b] + [H]
    xs = [0] + [x for b in cols for x in b] + [W]
    cells = []
    for r in range(k):
        for c in range(k):
            y0, y1 = ys[2 * r], ys[2 * r + 1]
            x0, x1 = xs[2 * c], xs[2 * c + 1]
            cells.append(img.crop((x0, y0, x1, y1)))
    return cells, method


def save_grid(p: pathlib.Path, sid: str, grid_path: pathlib.Path, n: int, prompt: str, url: str = "",
              image_model: str | None = None) -> dict:
    from PIL import Image
    d = grid_dir(p, sid)
    img = Image.open(grid_path).convert("RGB")
    cells, method = split_grid(img, n)
    stem = grid_path.stem
    files = []
    for i, c in enumerate(cells, 1):
        f = d / f"{stem}_c{i}.png"
        c.save(f)
        files.append(str(f))
    st = grid_state(p, sid)
    entry = {"file": str(grid_path), "n": n, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "split": method,
             "cells": files, "prompt": prompt, "url": url}
    if image_model:  # 第四轮任务 1：宫格是哪个出图模型出的
        entry["image_model"] = image_model
    st.setdefault("grids", []).append(entry)
    save_json(d / "grid.json", st)
    return entry


def choose_cell(p: pathlib.Path, sid: str, grid_file: str | None, cell: int | None) -> dict | None:
    st = grid_state(p, sid)
    if not grid_file:
        st["chosen"] = None
    else:
        g = next((x for x in st.get("grids", []) if x["file"] == grid_file or pathlib.Path(x["file"]).name == grid_file), None)
        if not g or not cell or not 1 <= cell <= len(g["cells"]):
            raise ValueError("没有这个宫格或格子")
        st["chosen"] = {"grid": pathlib.Path(g["file"]).name, "cell": cell, "path": g["cells"][cell - 1],
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "manual"}  # 手动选的：自动打分不覆盖
    save_json(grid_dir(p, sid) / "grid.json", st)
    return st["chosen"]


# ============================================================
# 一镜的分镜请求：参考图、提示词、指纹（批量、单镜、预览、过期检查共用）
# ============================================================

def storyboard_request(p: pathlib.Path, scene: dict, style_info: dict, script: dict | None = None,
                       char_manifest: dict | None = None, segments: bool = False) -> dict:
    """返回 {prompt, refs, sig, sig_base, missing, dropped, n_item_refs, prev, grid, roles}。
    没挂上一镜、没选构图格子时，提示词、参考图、指纹和 2026-12-09 之前完全一样（不会让旧图过期）。
    segments=True 时另带 segments（带来源的片段，第三轮任务 1，给追溯视图），不进指纹。"""
    req = _storyboard_request(p, scene, style_info, script, char_manifest)
    if segments:
        import compilers
        from compilers.segments import checked
        a = req.pop("_seg_args")
        sname = generator.style_key(generator.project_style(p))
        ic = compilers.image_get(req["image_model"])
        req["segments"] = checked(req["prompt"], ic.storyboard_segments(*a, style_name=sname), "分镜提示词")
    else:
        req.pop("_seg_args", None)
    return req


def _storyboard_request(p, scene, style_info, script, char_manifest) -> dict:
    req = _storyboard_request_inner(p, scene, style_info, script, char_manifest)
    req["image_model"], req["image_model_id"] = req["_ic"].key, req["_ic"].model_id()  # 第四轮任务 1：不进指纹
    req.pop("_ic")
    return req


def _storyboard_request_inner(p, scene, style_info, script, char_manifest) -> dict:
    import compilers
    ic = compilers.image_for_scene(p, scene)  # 出图编译器：参考图名额、提示词写法（第四轮任务 1）
    cm = char_manifest if char_manifest is not None else generator.load_char_manifest_from(p)
    refs, missing, n_item, dropped = ic.collect_refs(
        scene, cm, generator.load_item_manifest(p), generator.load_scene_manifest(p))
    prev = prev_frame(p, scene, script)
    grid = grid_choice(p, scene["id"])
    plain_prompt = ic.storyboard_prompt(scene, style_info, bool(refs), n_item)
    sig_plain = generator.output_sig(plain_prompt, refs)  # 不挂上一镜、不挂构图格子时的指纹（= 2026-12-09 之前的算法）
    sm = generator.load_scene_manifest(p)
    scene_img = None
    if scene.get("scene_ref"):
        imgs = [i for i in (sm.get(scene["scene_ref"]) or {}).get("images", []) if pathlib.Path(i).exists()]
        scene_img = imgs[0] if imgs else None
    head = refs[:len(refs) - n_item]
    if not prev and not grid:
        prompt, sig = plain_prompt, sig_plain
        return {"prompt": prompt, "refs": refs, "sig": sig, "sig_base": sig, "sig_plain": sig, "missing": missing, "dropped": dropped,
                "n_item_refs": n_item, "prev": None, "grid": None, "_seg_args": (scene, style_info, bool(refs), n_item), "_ic": ic,
                "roles": ["场景" if r == scene_img else "角色" for r in head] + ["道具"] * n_item}
    # 有上一镜画面或构图格子：按优先级重排（角色 > 上一镜 > 构图格子 > 场景卡 > 道具），合计 ≤ 出图模型的参考图上限
    chars = [r for r in head if r != scene_img]
    items = refs[len(refs) - n_item:] if n_item else []
    ranked = [(r, "角色") for r in chars]
    if prev:
        ranked.append((prev["path"], "上一镜"))
    if grid:
        ranked.append((grid["path"], "构图"))
    if scene_img and not prev:
        ranked.append((scene_img, "场景"))
    ranked += [(r, "道具") for r in items]
    keep = ranked[:ic.max_refs]
    if prev:  # 挂了上一镜就本来不挂场景卡（上一镜已经画了这个场景），不算没挂上
        dropped = [d for d in dropped if d != "场景"]
    dropped = dropped + [role for _, role in ranked[ic.max_refs:]]
    roles = [role for _, role in keep]
    send = [r for r, _ in keep]
    kept_prev = "上一镜" in roles
    kept_grid = "构图" in roles
    sc = scene if "场景" in roles else {**scene, "scene_ref": None}
    prompt = ic.storyboard_prompt(sc, style_info, True, roles.count("道具"),
                                  ref_roles=roles if (kept_prev or kept_grid) else None)

    def sig_refs(prev_hash):
        out = []
        for r, role in keep:
            out.append(f"prev:{prev_hash}" if role == "上一镜" else f"grid:{grid['hash']}" if role == "构图" else r)
        return out
    return {"prompt": prompt, "refs": send, "sig": generator.output_sig(prompt, sig_refs(prev["hash"] if prev else "")),
            "sig_base": generator.output_sig(prompt, sig_refs("-")),  # 不含上一镜内容：只有上一镜重出了时 sig 变、sig_base 不变
            "sig_plain": sig_plain,
            "missing": missing, "dropped": dropped, "n_item_refs": roles.count("道具"),
            "prev": ({k: prev[k] for k in ("sid", "hash", "source")} if kept_prev else None),
            "grid": ({k: grid[k] for k in ("grid", "cell", "hash")} if kept_grid else None), "roles": roles,
            "_seg_args": (sc, style_info, True, roles.count("道具"), roles if (kept_prev or kept_grid) else None), "_ic": ic}


def manifest_extra(req: dict) -> dict:
    """写进 storyboard/manifest.json 的附加字段（上一镜、构图格子、不含上一镜的指纹；第四轮起还有出图模型和模型 ID）。"""
    out = {}
    if req.get("image_model"):
        out["image_model"], out["image_model_id"] = req["image_model"], req.get("image_model_id", "")
    if req.get("prev") or req.get("grid"):
        out["sig_base"] = req["sig_base"]
    if req.get("prev"):
        out["prev"] = req["prev"]
    if req.get("grid"):
        out["grid"] = req["grid"]
    return out


def layout_check(p: pathlib.Path, sid: str, req: dict) -> float | None:
    """正式图和选中格子的构图相似度（sb_refine.same_layout）。参考图常把人物拽成正面站桩（规则 7c）。"""
    if not req.get("grid"):
        return None
    try:
        from PIL import Image
        import sb_refine
        ch = grid_choice(p, sid)
        return round(sb_refine.same_layout(Image.open(p / "storyboard" / f"{sid}.png"), Image.open(ch["path"])), 3)
    except Exception:
        return None


# ============================================================
# 推演：任选一张分镜图 + 「N 秒后/前，换到某机位」→ 新图
# ============================================================

def derive_prompt(style_info: dict, text: str, target: dict | None = None, has_char_refs: bool = False, ic=None) -> str:
    """画面推演的提示词。ic：出图编译器（第四轮任务 1；不给 = 按 agnes-image 写）。"""
    base = ("第一张参考图是同一场戏里的一帧画面。画出「" + text.strip() + "」时的这一帧："
            "场景、光线、人物的服装和发型、人物之间的站位关系都和第一张参考图连续，"
            "机位、景别、人物的动作和朝向按这句话来，不要照搬第一张参考图的构图。")
    if has_char_refs:
        base += "后面的参考图是角色设定图，只用来确定长相、发型和服装。"
    if target:
        sbp = ic.storyboard_prompt if ic is not None else generator.build_storyboard_prompt
        return base + "这一帧要画成下面这个镜头——" + sbp(target, style_info, True, 0)
    return (f"画风：{style_info['prefix']}，{base}{style_info['lighting']}，{style_info['palette']}，"
            f"画面中不要出现任何文字，整张图统一画风：{style_info['prefix']}，"
            f"{style_info.get('sb_quality') or style_info.get('quality', '')}")


def apply_derived(p: pathlib.Path, sid: str, src: pathlib.Path, info: dict) -> dict:
    """把推演出来的图设为某一镜的分镜：旧图备份到 storyboard/_old/，manifest 记成锁定（人接受了这张）。"""
    sb = p / "storyboard"
    dst = sb / f"{sid}.png"
    if dst.exists():
        old = sb / "_old"
        old.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dst, old / f"{time.strftime('%Y%m%d_%H%M%S')}_{sid}.png")
    shutil.copy2(src, dst)
    man = load_json(sb / "manifest.json")
    man[sid] = {"path": str(dst), "url": info.get("url", ""), "prompt": info.get("prompt", ""),
                "sig": info.get("sig", ""), "source": "derive", "locked": True,
                "derived_from": info.get("src", ""), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if info.get("image_model"):  # 第四轮任务 1：推演图是哪个出图模型出的
        man[sid]["image_model"], man[sid]["image_model_id"] = info["image_model"], info.get("image_model_id", "")
    save_json(sb / "manifest.json", man)
    return man[sid]


def set_locked(p: pathlib.Path, sid: str, locked: bool) -> dict:
    sb = p / "storyboard"
    man = load_json(sb / "manifest.json")
    ent = man.get(sid) or {}
    if locked:
        ent["locked"] = True
    else:
        ent.pop("locked", None)
    man[sid] = ent
    save_json(sb / "manifest.json", man)
    return ent


def chain_ids(p: pathlib.Path, sid: str, script: dict) -> list[str]:
    """从这一镜往后顺推到场景结束：后面每一镜只要还挂着前一镜的画面（同一地点、动作/反应/视线接）就算一条链。"""
    scenes = script.get("scenes", [])
    ids = [s["id"] for s in scenes]
    if sid not in ids or continuity_mode(p) == "off":
        return [sid]
    out = [sid]
    for s in scenes[ids.index(sid) + 1:]:
        prev = scenes[ids.index(s["id"]) - 1]
        if link_type(s) in CONT_LINKS and place_of(prev) == place_of(s):
            out.append(s["id"])
        else:
            break
    return out
