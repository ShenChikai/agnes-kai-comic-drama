# -*- coding: utf-8 -*-
"""实测评价（第三轮任务 4，2026-12-10）：每镜每个视频版本、每张分镜图记评价，存项目里的 evaluations.json，
不写进 script.json 和镜头稿。下一轮优化提示词时，Claude 读导出的 JSON。

evaluations.json：
    {"video": {"S02": {"<版本 id>": 评价}}, "storyboard": {"S02": {"<分镜图版本>": 评价}}}
    评价 = {items: {项: 好|一般|差|不适用}, note, usable（只有视频：能用|勉强|不能用）, at, snapshot}
    snapshot：评价时自动带上的这个版本的模型、模式、分辨率、写法、提示词和片段（之后提示词改了，评价仍对应当时的提示词）。
分镜图没有版本文件，用 storyboard/manifest.json 里这张图的指纹（sig）当版本；重出了就是新版本、要重新评。
"""
from __future__ import annotations

import csv
import io
import json
import pathlib
import threading
import time

VIDEO_ITEMS = [("lipsync", "口型对不对"), ("lines_done", "台词说完没有（吞字）"), ("voice", "音色像不像参考音"),
               ("face", "角色长相和角色卡一致"), ("first_frame", "第一帧和分镜图的偏差"),
               ("action_done", "动作做完没有（有没有空站）"), ("camera", "运镜对不对"), ("no_text", "画面里没有字")]
SB_ITEMS = [("count", "人数对不对"), ("facing", "朝向和 keyframe 一致"), ("props", "道具位置对不对"),
            ("composition", "构图"), ("continuity", "和上一镜衔接")]
GRADES = ("好", "一般", "差", "不适用")
USABLE = ("能用", "勉强", "不能用")
FILE = "evaluations.json"

_lock = threading.Lock()


def path(p: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(p) / FILE


def load(p: pathlib.Path) -> dict:
    try:
        d = json.loads(path(p).read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("video", {})
    d.setdefault("storyboard", {})
    return d


def _save(p: pathlib.Path, d: dict) -> None:
    f = path(p)
    tmp = f.with_name(FILE + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


def _clean(body: dict, items: list) -> dict:
    keys = {k for k, _ in items}
    out = {k: v for k, v in (body.get("items") or {}).items() if k in keys and v in GRADES}
    return out


def sb_version(p: pathlib.Path, sid: str) -> str | None:
    """当前分镜图的版本：manifest 里的指纹前 12 位；没有指纹按文件修改时间。没有图返回 None。"""
    f = pathlib.Path(p) / "storyboard" / f"{sid}.png"
    if not f.exists():
        return None
    try:
        info = (json.loads((pathlib.Path(p) / "storyboard" / "manifest.json").read_text(encoding="utf-8")) or {}).get(sid) or {}
    except Exception:
        info = {}
    return (info.get("sig") or "")[:12] or f"mtime-{int(f.stat().st_mtime)}"


def set_video(p: pathlib.Path, sid: str, tid: str, body: dict, snapshot: dict) -> dict:
    rec = {"items": _clean(body, VIDEO_ITEMS), "note": str(body.get("note") or "")[:2000],
           "usable": body.get("usable") if body.get("usable") in USABLE else "",
           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    with _lock:
        d = load(p)
        old = d["video"].get(sid, {}).get(tid) or {}
        rec["snapshot"] = old.get("snapshot") or snapshot  # 快照记第一次评价时的（就是出片时的提示词，版本记录本来就不变）
        d["video"].setdefault(sid, {})[tid] = rec
        _save(p, d)
    return rec


def set_storyboard(p: pathlib.Path, sid: str, version: str, body: dict, snapshot: dict) -> dict:
    rec = {"items": _clean(body, SB_ITEMS), "note": str(body.get("note") or "")[:2000],
           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    with _lock:
        d = load(p)
        old = d["storyboard"].get(sid, {}).get(version) or {}
        rec["snapshot"] = old.get("snapshot") or snapshot
        d["storyboard"].setdefault(sid, {})[version] = rec
        _save(p, d)
    return rec


def is_bad(rec: dict) -> bool:
    return "差" in (rec.get("items") or {}).values() or rec.get("usable") == "不能用"


def is_done(rec: dict) -> bool:
    return bool(rec.get("items") or rec.get("note") or rec.get("usable"))


def summary(p: pathlib.Path, current_takes: dict | None = None) -> dict:
    """每镜评价摘要：{sid: {video: {n, bad, current: 已评|有差评|None}, storyboard: {...}}}。
    current_takes：{sid: 当前视频版本 id}，给了就另外标「当前版本评了没有」。"""
    d = load(p)
    out: dict = {}
    for kind in ("video", "storyboard"):
        for sid, recs in d[kind].items():
            done = {k: r for k, r in recs.items() if is_done(r)}
            if not done:
                continue
            s = {"n": len(done), "bad": sum(is_bad(r) for r in done.values())}
            cur = (current_takes or {}).get(sid) if kind == "video" else sb_version(p, sid)
            if cur and cur in done:
                s["current"] = "有差评" if is_bad(done[cur]) else "已评"
            out.setdefault(sid, {})[kind] = s
    return out


def export_rows(p: pathlib.Path, project: str, meta: dict | None = None) -> list[dict]:
    """导出用：每条评价一行，带镜号、版本、模型、模式、写法、提示词片段、各评价项、备注。"""
    meta = meta or {}
    d = load(p)
    rows = []
    for kind, items in (("video", VIDEO_ITEMS), ("storyboard", SB_ITEMS)):
        names = dict(items)
        for sid in sorted(d[kind]):
            for ver, r in d[kind][sid].items():
                if not is_done(r):
                    continue
                snap = r.get("snapshot") or {}
                rows.append({"project": project, "series": meta.get("series"), "episode": meta.get("episode"),
                             "kind": "视频" if kind == "video" else "分镜图", "shot": sid, "version": ver,
                             "model": snap.get("model"), "model_label": snap.get("model_label"), "model_id": snap.get("model_id"),
                             # 出图模型（第四轮任务 1）：分镜图评价 = 出这张图的模型；视频评价 = 出首帧分镜图的模型（旧记录没有就空着）
                             "image_model": (snap.get("model_label") or "").replace("（分镜）", "") if kind == "storyboard"
                             else snap.get("frame_image_model_label"),
                             "mode": snap.get("mode"), "resolution": snap.get("resolution"),
                             "writing": snap.get("writing") or "原稿", "variant": snap.get("variant"),
                             "items": {names[k]: v for k, v in (r.get("items") or {}).items()},
                             "usable": r.get("usable", ""), "note": r.get("note", ""), "at": r.get("at"),
                             "prompt": snap.get("prompt"), "segments": snap.get("segments")})
    return rows


def to_csv(rows: list[dict]) -> str:
    """CSV 给人看（Excel 直接打开，带 BOM）：不含提示词片段，只有提示词全文。"""
    cols = ["project", "episode", "kind", "shot", "version", "model_label", "image_model", "mode", "resolution", "writing",
            "variant"]
    item_cols = [n for _, n in VIDEO_ITEMS] + [n for _, n in SB_ITEMS if n not in dict(VIDEO_ITEMS).values()]
    head = {"project": "项目", "episode": "集", "kind": "类型", "shot": "镜号", "version": "版本", "model_label": "模型",
            "image_model": "出图模型",
            "mode": "模式", "resolution": "分辨率", "writing": "写法", "variant": "变体"}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([head[c] for c in cols] + item_cols + ["整体能不能用", "备注", "评价时间", "提示词"])
    for r in rows:
        mode = {"keyframe": "首帧", "reference": "参考"}.get(r.get("mode"), r.get("mode") or "")
        w.writerow([mode if c == "mode" else (r.get(c) if r.get(c) is not None else "") for c in cols]
                   + [r["items"].get(n, "") for n in item_cols] + [r.get("usable", ""), r.get("note", ""), r.get("at", ""),
                                                                   r.get("prompt") or ""])
    return "﻿" + buf.getvalue()
