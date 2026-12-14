# -*- coding: utf-8 -*-
"""过期机制升级（任务阶段 7）：分项指纹、区分真改动和模板改动、图片按内容哈希、系列层（圣经 → 各集项目）的依赖。

以前：出图/出片时把最终提示词 + 参考图（文件名/大小/修改时间）算一个总指纹，对不上就「过期了」，说不出原因；
      改一行 build_*_prompt 的措辞，全剧所有镜头一起过期；同一张图重新保存也算变了。
现在：出图/出片时另记分项指纹（parts）：
  分镜：keyframe、表情、机位、地点时间、视觉细节、氛围、画风预设、每张参考图的内容哈希（角色卡 C01、场景卡 L02、道具卡 I03、
        上一镜、构图格子）、提示词模板版本；
  视频：motion、台词、机位、视觉、表情、出场角色的外观和音色、视频画风词、视频模型和模式、分镜图内容哈希、每段参考音的内容哈希、模板版本。
  比对时逐项对照，报出「keyframe 改了」「角色卡 C01 重出了」这样的原因：
  - 内容项变了 → 硬过期（要重出）；
  - 只是上一镜画面变了 → 衔接过期（软）；
  - 内容项都没变、只是提示词模板措辞变了 → 软过期（默认不提示重出，可以批量忽略或批量重出）。
  旧记录没有 parts 的，照旧按总指纹比（不会因为升级让已出的图全部过期）；「记下分项指纹」把现在最新的旧记录补上 parts。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import pathlib
import re

import continuity as C

SB_CONTENT = {"keyframe": "keyframe 改了", "expression": "表情（expression）改了", "camera": "机位改了",
              "place": "地点或时间改了", "visual": "视觉细节改了", "mood": "氛围改了", "style": "画风预设改了"}
VID_CONTENT = {"motion": "motion 改了", "lines": "台词改了", "camera": "机位改了", "visual": "视觉描述改了",
               "expression": "表情改了", "looks": "出场角色的外观或音色描述改了", "style": "视频画风词改了",
               "model": "视频模型或模式换了", "frame": "分镜图变了"}


def h(x) -> str:
    if not isinstance(x, str):
        x = json.dumps(x, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1((x or "").encode("utf-8")).hexdigest()[:12]


_TEMPLATE: dict[str, str] = {}


def template_version(kind: str) -> str:
    """提示词模板版本 = 组装函数源码的哈希（改了措辞就变；只用来区分「模板变了」还是「内容变了」）。"""
    if kind not in _TEMPLATE:
        from compilers import agnes
        fns = [agnes.build_storyboard_prompt] if kind == "storyboard" else [agnes.build_video_prompt, agnes.video_request,
                                                                            agnes.reference_prompt_prefix]
        _TEMPLATE[kind] = h("".join(inspect.getsource(f) for f in fns))
    return _TEMPLATE[kind]


def ref_label(path: str, role: str = "") -> str:
    """参考图 → 原因里显示的名字：角色卡 C01、场景卡 L02、道具卡 I03、上一镜、构图格子。"""
    if role == "上一镜":
        return "上一镜画面"
    if role == "构图":
        return "构图格子"
    stem = pathlib.Path(path).stem
    m = re.match(r"([CILX]\d{2,3})", stem)
    if m:
        kind = {"C": "角色卡", "X": "角色卡", "I": "道具卡", "L": "场景卡"}[m.group(1)[0]]
        return f"{kind} {m.group(1)}"
    return f"参考图 {stem}"


def _hash_file(path: str) -> str:
    try:
        return C.file_hash(path)
    except Exception:
        return "missing"


def sb_parts(scene: dict, style_info: dict, req: dict) -> dict:
    """分镜的分项指纹。req = continuity.storyboard_request 的结果（参考图和角色已排好）。"""
    style_keys = ("prefix", "lighting", "palette", "quality", "negative", "sb_quality", "sb_negative", "sb_ref_hint")
    refs = {}
    for path, role in zip(req["refs"], req.get("roles") or [""] * len(req["refs"])):
        refs[ref_label(path, role)] = _hash_file(path)
    return {"keyframe": h(scene.get("keyframe") or scene.get("action", "")), "expression": h(scene.get("expression", "")),
            "camera": h(scene.get("camera", "")), "place": h([scene.get("location", ""), scene.get("time", "")]),
            "visual": h(scene.get("sb_visual", scene.get("visual", ""))), "mood": h(scene.get("mood", "")),
            "style": h({k: style_info.get(k) for k in style_keys}), "refs": refs,
            "template": template_version("storyboard"),
            # 出图模型和模型 ID（第四轮任务 1）：不算内容项（不在 SB_CONTENT 里），切模型由 run.stale_report 的 image_switched 报
            "image_model": h([req.get("image_model") or "agnes-image", req.get("image_model_id") or ""])}


def video_parts(p: pathlib.Path, scene: dict, script: dict, style_info: dict, req: dict, label: str) -> dict:
    by = {c.get("id"): c for c in script.get("characters", [])}
    on = list(scene.get("characters", [])) + list(scene.get("extras") or []) + \
        [l.get("character") for l in (scene.get("lines") or [])]
    looks = {cid: [by[cid].get("visual", ""), by[cid].get("voice", "")] for cid in dict.fromkeys(on) if cid in by}
    sb = p / "storyboard" / f"{scene['id']}.png"
    voices = {}
    import run as R
    vr = R.project_voice_refs(p)
    for cid in R.scene_speakers(scene):
        if cid in vr and pathlib.Path(vr[cid]).name in (req.get("audios") or []):
            voices[f"参考音 {cid}"] = _hash_file(vr[cid])
    return {"motion": h(scene.get("motion") or scene.get("action", "")),
            "lines": h([[l.get("type"), l.get("character"), l.get("text")] for l in (scene.get("lines") or [])
                        if l.get("character") != "N"]),
            "camera": h(scene.get("camera", "")), "visual": h(scene.get("visual", "")),
            "expression": h(scene.get("expression", "")), "looks": h(looks),
            "style": h({k: style_info.get(k) for k in ("video_quality", "quality", "video_face")}),
            "model": h([req.get("model", "agnes"), req.get("mode", "keyframe"), label.split("，")[0]]),
            "frame": _hash_file(str(sb)) if sb.exists() else "missing", "refs": voices,
            "template": template_version("video")}


def diff(old: dict, new: dict, content_names: dict) -> tuple[list[str], list[str]]:
    """→ (硬原因, 软原因)。"""
    hard, soft = [], []
    for k, name in content_names.items():
        if old.get(k) != new.get(k):
            hard.append(name)
    o_refs, n_refs = old.get("refs") or {}, new.get("refs") or {}
    for lab in sorted(set(o_refs) | set(n_refs)):
        if o_refs.get(lab) == n_refs.get(lab):
            continue
        if lab == "上一镜画面":
            soft.append("衔接过期：上一镜画面变了")
        elif lab not in o_refs:
            hard.append(f"新挂了{lab}")
        elif lab not in n_refs:
            hard.append(f"不再挂{lab}")
        else:
            hard.append(f"{lab}{'重出了' if '卡' in lab else '变了'}")
    if not hard and old.get("template") != new.get("template"):
        soft.append("提示词模板措辞改了（内容没变）")
    return hard, soft


def legacy_reason(old_prompt: str, new_prompt: str, scene: dict, style_info: dict) -> str:
    """旧记录（没有分项指纹）过期时，尽量猜出是哪一项变了。"""
    if not old_prompt:
        return "提示词或参考图变了（旧记录，说不出具体是哪一项）"
    if old_prompt == new_prompt:
        return "参考图文件变了（旧记录按文件名/大小/修改时间比，分不清是重出了还是只是重新保存）"
    core = (scene.get("keyframe") or "").split("画面中每个人的外观——")[0].rstrip("。")
    if core and core not in old_prompt:
        return "keyframe 改了"
    if style_info.get("prefix") and style_info["prefix"] not in old_prompt:
        return "画风预设改了"
    if (scene.get("motion") or "")[:60] and (scene.get("motion") or "")[:60] not in old_prompt and "第0" in old_prompt:
        return "motion 改了"
    return "提示词变了，keyframe/画风没变（可能是外观、道具、场景描述或模板措辞改了；旧记录没有分项指纹）"


# ============================================================
# 系列层：convert 时记下用到的圣经条目和卡片的哈希；系列页据此报「圣经里某角色改了 → 第 3、5、7 集要重新转换」
# ============================================================

DEPS_FILE = "series_deps.json"


def _default_image() -> str:
    from compilers import registry
    return registry.DEFAULT_IMAGE


def episode_deps(e, script: dict) -> dict:
    """一集项目依赖的圣经条目（按角色、道具、场景分节）和镜头稿本身的哈希。和 series.build_script 用到的字段一致。"""
    b = e.bible
    out = {"episode_md": h(e.path.read_text(encoding="utf-8")), "style": e.cfg.get("style", ""),
           "video_model": e.cfg.get("video_model", "agnes"), "image_model": e.cfg.get("image_model") or _default_image(),
           "items": {}, "chars": {}, "scenes": {}}
    for c in script.get("characters", []):
        cid = c["id"]
        if cid in b.chars:
            bc = b.chars[cid]
            out["chars"][bc["name"]] = h([bc["visual"], bc["personality"], bc["voice"], b.short(bc["name"])])
    for iid in sorted({i for s in script.get("scenes", []) for i in s.get("items", [])}):
        it = b.items.get(iid)
        if it:
            out["items"][it["name"]] = h([b.item_text(it, e.mark_ep), b.short(it["name"])])
    for s in script.get("scenes", []):
        sc = b.scene_for(s.get("location", ""))
        if sc:
            out["scenes"][sc[0]] = h([sc[1], b.short(sc[0])])
    return out


def save_episode_deps(p: pathlib.Path, e, script: dict) -> None:
    C.save_json(p / DEPS_FILE, episode_deps(e, script))


def card_drift(series_dir: pathlib.Path, p: pathlib.Path) -> list[str]:
    """系列目录里重出过、项目里还是旧拷贝的卡片（按内容哈希比）。"""
    out = []
    for sub in ("characters", "items", "scenes"):
        man = C.load_json(p / sub / "manifest.json")
        for cid, ent in man.items():
            if cid.startswith("X"):
                continue
            for img in ent.get("images", []):
                src = series_dir / sub / pathlib.Path(img).name
                if src.exists() and pathlib.Path(img).exists() and C.file_hash(src) != C.file_hash(img):
                    out.append(f"{ {'characters': '角色卡', 'items': '道具卡', 'scenes': '场景卡'}[sub]} {cid} 重出了")
                    break
    return out


def series_report(series_dir: pathlib.Path) -> dict:
    """{集号: {"reasons": [...], "known": bool}}：已转换的集里，哪些因为圣经、镜头稿或卡片变了要重新转换。"""
    import series as S
    out = {}
    cfg, bible = S.load_series(series_dir)
    for ep in S._episodes(series_dir, "all"):
        p = S.WORKSPACE_OUTPUT / f"{cfg['project_prefix']}_ep{ep:02d}"
        if not (p / "script.json").exists():
            continue
        old = C.load_json(p / DEPS_FILE)
        reasons = card_drift(series_dir, p)
        if not old:
            out[ep] = {"known": False, "reasons": reasons}
            continue
        try:
            e = S.Episode(series_dir, ep)
            new = episode_deps(e, S.build_script(e))
        except SystemExit as ex:
            out[ep] = {"known": True, "reasons": [f"镜头稿解析不了：{ex}"]}
            continue
        if old.get("episode_md") != new["episode_md"]:
            reasons.append("镜头稿改了")
        if old.get("style") != new["style"]:
            reasons.append("画风换了")
        if old.get("video_model") != new["video_model"]:
            reasons.append("视频模型换了")
        if old.get("image_model", "agnes-image") != new["image_model"]:  # 旧记录没这一项 = agnes-image（第四轮任务 1）
            reasons.append("出图模型换了")
        for sec, name in (("chars", "角色"), ("items", "道具"), ("scenes", "场景")):
            for k in sorted(set(old.get(sec, {})) | set(new[sec])):
                if old.get(sec, {}).get(k) != new[sec].get(k):
                    what = "新用到" if k not in old.get(sec, {}) else ("不再用到" if k not in new[sec] else "改了")
                    reasons.append(f"圣经{name}「{k}」{what}")
        out[ep] = {"known": True, "reasons": reasons}
    return out
