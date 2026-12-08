# -*- coding: utf-8 -*-
"""同一集按另一个视频模型另存一份变体镜头稿，做 A/B（第二轮任务 4.2，2026-12-09）。

- 变体稿：episodes/epNN.v-<模型>.md（例 ep05.v-seedance.md），**另存，不覆盖原稿**；集号枚举只认 epNN.md，变体不会混进分集列表。
- 两种来源：
  · copy：原稿原样复制，每镜加 `model: <模型>`（A/B 第 2 组「Agnes 原稿编译后在 Seedance 上」）；
  · rewrite：用目标模型的规则（提示词谱〔模型:seedance〕那几行、规则 2s/12s）以原稿为底改写，网页 AI 写完粘贴回来保存
    （第 3 组「Seedance 规则重写的稿在 Seedance 上」）。
- 转换：变体转成单独的项目 <前缀>_epNN_v-<模型>（项目级视频模型固定为该模型），原集项目不动；
  keyframe、出场、道具、表情都和原项目一样的镜头，直接拷原项目的分镜图（首帧相同，A/B 只差视频写法，也省出图）。
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import time

import series as S
from compilers import registry

VARIANT_RE = re.compile(r"ep(\d+)\.v-([\w-]+)\.md")


# 每个模型两种变体，分开存、分开转换成项目（A/B 的第 2、3 组要同时存在）：
#   copy    → 变体名「<模型>」     ep05.v-seedance.md     项目 pojin_ep05_v-seedance
#   rewrite → 变体名「<模型>-rw」  ep05.v-seedance-rw.md  项目 pojin_ep05_v-seedance-rw
KINDS = ("copy", "rewrite")


def variant_name(model: str, kind: str = "copy") -> str:
    key = registry.normalize(model)
    if not key or key == "agnes":
        raise ValueError("变体只给 Agnes 以外的模型做（原稿就是 Agnes 写法）")
    return key + ("-rw" if kind == "rewrite" else "")


def variant_path(series_dir: pathlib.Path, ep: int, name: str) -> pathlib.Path:
    return series_dir / "episodes" / f"ep{ep:02d}.v-{name}.md"


def _backup(path: pathlib.Path) -> None:
    if path.exists():
        h = path.parent / "_history"
        h.mkdir(exist_ok=True)
        shutil.copy2(path, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{path.name}")


def with_model(text: str, model: str) -> str:
    """每个「### Sxx」镜头块：去掉原有的 model: 行，在 seconds: 行后面加 `model: <模型>`（没有 seconds 就加在标题下）。"""
    out, in_shot, added = [], False, False
    for ln in text.split("\n"):
        if re.match(r"^###\s+S\d+", ln):
            if in_shot and not added:
                out.append(f"model: {model}")
            in_shot, added = True, False
            out.append(ln)
            continue
        if in_shot and re.match(r"^model\s*[:：]", ln):
            continue
        out.append(ln)
        if in_shot and not added and re.match(r"^seconds\s*[:：]", ln):
            out.append(f"model: {model}")
            added = True
    if in_shot and not added:
        out.append(f"model: {model}")
    return "\n".join(out)


def make_copy(series_dir: pathlib.Path, ep: int, model: str, overwrite: bool = False) -> pathlib.Path:
    key = variant_name(model, "copy")
    src = series_dir / "episodes" / f"ep{ep:02d}.md"
    if not src.exists():
        raise ValueError(f"第 {ep} 集还没有镜头稿")
    dst = variant_path(series_dir, ep, key)
    if dst.exists() and not overwrite:
        raise FileExistsError(f"{dst.name} 已经有了（要重新复制就勾「覆盖」，旧的会备份到 _history/）")
    _backup(dst)
    dst.write_text(with_model(src.read_text(encoding="utf-8"), key), encoding="utf-8")
    return dst


def save(series_dir: pathlib.Path, ep: int, model: str, text: str) -> dict:
    """保存（网页 AI 按目标模型规则重写的稿）：旧变体先备份；每镜强制 model 为目标模型；返回检查结果。"""
    name = variant_name(model, "rewrite")
    key = registry.normalize(name)
    m = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S)  # 网页 AI 常把稿子包在代码块里
    if m:
        text = m.group(1)
    dst = variant_path(series_dir, ep, name)
    _backup(dst)
    dst.write_text(with_model(S.canonicalize(text), key), encoding="utf-8")
    return lint(series_dir, ep, name)


def lint(series_dir: pathlib.Path, ep: int, name: str) -> dict:
    """name：变体名（variant_name 的结果）。"""
    p = variant_path(series_dir, ep, name)
    if not p.exists():
        return {"exists": False}
    try:
        e = S.Episode(series_dir, ep, path=p)
        S.lint(e)
    except SystemExit as ex:
        return {"exists": True, "ok": False, "errors": [str(ex)], "warnings": []}
    return {"exists": True, "ok": not e.errors, "errors": list(e.errors), "warnings": list(e.warnings),
            "shots": len(e.shots), "seconds": sum(s["seconds"] for s in e.shots), "text": p.read_text(encoding="utf-8")}


def rewrite_prompt(series_dir: pathlib.Path, ep: int, model: str, body: dict | None = None) -> dict:
    """按目标模型的规则、以原稿为底改写这一集的提示词（复制给网页 AI；不自动调模型，长文本生成要你点）。"""
    import prompt_builder as PB
    key = registry.normalize(model)
    b = dict(body or {})
    b.update({"model": key, "revise": True, "variant": key})
    return PB.build(series_dir, ep, b)


def variant_project_id(cfg: dict, ep: int, name: str) -> str:
    return f"{cfg.get('project_prefix', 'series')}_ep{ep:02d}_v-{name}"


def convert(series_dir: pathlib.Path, ep: int, name: str) -> dict:
    """变体稿 → 单独的项目（原项目不动）。keyframe 等都没变的镜头拷原项目的分镜图。返回 {project, copied_storyboards}。"""
    key = registry.normalize(name)
    p_md = variant_path(series_dir, ep, name)
    if not p_md.exists():
        raise ValueError(f"还没有 {p_md.name}")
    e = S.Episode(series_dir, ep, path=p_md)
    S.lint(e)
    if e.errors:
        raise ValueError("变体稿有错误，先改完：" + "；".join(e.errors[:5]))
    p = S.convert(e)  # e.variant 已设，project_dir 带后缀
    meta_p = p / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    orig = S.WORKSPACE_OUTPUT / f"{e.cfg['project_prefix']}_ep{ep:02d}"
    meta.update({"video_model": key, "video_model_web": True, "variant_of": orig.name, "variant_model": key,
                 "theme": f"{meta.get('theme', '')}（{registry.label(key)} {'规则重写' if name.endswith('-rw') else '原稿'}变体）"})
    for k in ("aspect", "continuity", "seedance_resolution"):  # 画幅、画面推演、分辨率跟原项目一致
        try:
            ov = json.loads((orig / "meta.json").read_text(encoding="utf-8")).get(k)
        except Exception:
            ov = None
        if ov is not None:
            meta[k] = ov
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    copied = _reuse_storyboards(orig, p)
    _reuse_episode_cards(orig, p)
    return {"project": p.name, "copied_storyboards": copied}


SB_SAME_KEYS = ("keyframe", "characters", "items", "expression", "camera", "location", "time", "extras", "faces")


def _reuse_storyboards(orig: pathlib.Path, p: pathlib.Path) -> list[str]:
    """原项目里画面输入完全一样的镜头：拷分镜图和清单条目（变体项目里已有分镜的不动）。"""
    try:
        o_script = json.loads((orig / "script.json").read_text(encoding="utf-8"))
        o_man = json.loads((orig / "storyboard" / "manifest.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    script = json.loads((p / "script.json").read_text(encoding="utf-8"))
    by = {s["id"]: s for s in o_script.get("scenes", [])}
    mp = p / "storyboard" / "manifest.json"
    man = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    out = []
    for s in script.get("scenes", []):
        o = by.get(s["id"])
        src = orig / "storyboard" / f"{s['id']}.png"
        dst = p / "storyboard" / f"{s['id']}.png"
        if not o or not src.exists() or dst.exists() or s["id"] not in o_man:
            continue
        if any(o.get(k) != s.get(k) for k in SB_SAME_KEYS):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        ent = dict(o_man[s["id"]])
        ent["path"] = str(dst)
        ent["copied_from"] = orig.name
        man[s["id"]] = ent
        out.append(s["id"])
    if out:
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def _reuse_episode_cards(orig: pathlib.Path, p: pathlib.Path) -> None:
    """本集临时人物（X 开头）的卡在原项目里出过：拷过来（系列卡片 convert 已经拷了）。"""
    for f in (orig / "characters").glob("X*"):
        dst = p / "characters" / f.name
        if f.is_file() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
    om = orig / "characters" / "manifest.json"
    pm = p / "characters" / "manifest.json"
    try:
        o = json.loads(om.read_text(encoding="utf-8"))
        n = json.loads(pm.read_text(encoding="utf-8")) if pm.exists() else {}
    except Exception:
        return
    changed = False
    for cid, ent in o.items():
        if cid.startswith("X") and cid not in n:
            n[cid] = {**ent, "images": [str(p / "characters" / pathlib.Path(i).name) for i in ent.get("images", [])]}
            changed = True
    if changed:
        pm.write_text(json.dumps(n, ensure_ascii=False, indent=2), encoding="utf-8")
