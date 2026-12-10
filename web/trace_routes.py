# -*- coding: utf-8 -*-
"""追溯视图（第三轮任务 3，2026-12-10）：整集每镜从镜头稿 → 分镜提示词 → 分镜图 → 视频提示词 → 视频版本 一行看完。只读。

- GET /trace.html                             页面（public/trace.html）
- GET /api/projects/<pid>/trace?compare=<模型>  整集批量预览：复用单镜预览的同一套函数（不出图、不出片、不花钱）；
                                              compare 给了就把视频提示词再按那个模型编译一份，并排对照。

镜头稿字段取镜头稿 md 本身（系列项目；变体项目取变体稿），lint 提醒按「S03：…」挂到镜头和字段上；
不能在这里改 script.json（它由镜头稿转换而来，改了会被下次转换覆盖），页面只给「去镜头稿里改」的链接。
"""
from __future__ import annotations

import json
import pathlib
import re

from flask import Response, jsonify, request

import continuity as C
import evaluations as E
import run as generator
import takes as T
import compilers
from compilers import registry
from compilers.segments import GROUPS, LABELS, stats

# lint 提醒挂到哪个字段：按提醒正文里先出现的字段名
LINT_FIELDS = [("keyframe", ("keyframe", "第一帧", "景别")), ("motion", ("motion", "节拍", "动作")),
               ("camera", ("camera", "运镜", "机位")), ("lines", ("台词", "lines", "OS", "对白", "画外音")),
               ("faces", ("faces", "露脸", "看得清脸")), ("characters", ("characters", "出场", "画面里")),
               ("seconds", ("秒数", "seconds", "每秒")), ("link", ("link", "承接", "衔接")),
               ("expression", ("expression", "表情")), ("visual", ("visual", "光")), ("items", ("道具", "items"))]
SHOT_FIELDS = ["seconds", "link", "camera", "location", "time", "characters", "extras", "faces", "items", "keyframe",
               "expression", "motion", "lines", "visual", "silence", "caption", "model"]


def lint_field(msg: str) -> str:
    best, pos = "镜头", 10 ** 9
    for f, words in LINT_FIELDS:
        for w in words:
            i = msg.find(w)
            if 0 <= i < pos:
                best, pos = f, i
    return best


def register(app, ctx: dict) -> None:
    validate_project = ctx["validate_project"]
    load_script = ctx["load_script"]
    project_style = ctx["project_style"]
    voice_url = ctx["voice_url"]
    PUBLIC_DIR = ctx["PUBLIC_DIR"]

    @app.route("/trace.html")
    def trace_page():
        resp = Response((PUBLIC_DIR / "trace.html").read_bytes(), mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def source_shots(p: pathlib.Path, meta: dict) -> tuple[dict, dict, dict]:
        """系列项目：镜头稿 md 里的每镜字段、按镜的 lint 提醒、跳转信息。非系列项目返回空。"""
        if not meta.get("series") or not meta.get("episode"):
            return {}, {}, {}
        try:
            import series as S
            d = S.REPO / "output" / meta["series"]
            src = pathlib.Path(meta.get("source") or "")
            variant = src.name if ".v-" in src.name else None
            e = S.Episode(d, int(meta["episode"]), path=src if variant else None)
            S.lint(e)
        except BaseException as ex:  # noqa: BLE001  圣经体检不过、镜头稿解析不了时 Episode 会 SystemExit
            return {}, {"*": [{"field": "镜头", "level": "error", "msg": f"镜头稿或圣经读不了：{ex}"}]}, {}
        shots = {s["id"]: s for s in e.shots}
        lint: dict[str, list] = {}
        for level, msgs in (("error", e.errors), ("warning", e.warnings)):
            for m in msgs:
                mm = re.match(r"^(S\d+)[：:]\s*(.*)$", m, re.S)
                sid, body = (mm.group(1), mm.group(2)) if mm else ("*", m)
                lint.setdefault(sid, []).append({"field": lint_field(body), "level": level, "msg": body})
        v = re.match(r"ep\d+\.v-([\w-]+)\.md$", src.name) if variant else None
        return shots, lint, {"series": meta["series"], "episode": int(meta["episode"]), "variant": v.group(1) if v else None}

    @app.route("/api/projects/<pid>/trace", methods=["GET"])
    def trace(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        script = load_script(p) or {}
        meta = C.meta_of(p)
        style = project_style(p, meta)
        si = generator.STYLE_PRESETS.get(style, generator.STYLE_PRESETS["三渲二国风"])
        sb_man = C.load_json(p / "storyboard" / "manifest.json")
        cm = generator.load_char_manifest_from(p)
        vr = generator.project_voice_refs(p)
        names = {c["id"]: c.get("name", c["id"]) for c in script.get("characters", [])}
        cmp_model = registry.normalize(request.args.get("compare") or "")
        try:
            st = generator.stale_report(p, script, si)
        except Exception as ex:  # noqa: BLE001  过期检查出错不影响只读预览
            st = {"storyboard": {}, "video": {}, "soft": {"storyboard": {}, "video": {}}, "locked": [], "switched": {},
                  "image_switched": {}, "error": str(ex)}
        shots_src, lint, jump = source_shots(p, meta)
        ev = E.load(p)  # 评价（第三轮任务 4）
        files = f"/api/project-files/{pid}/"

        def url_of(path) -> str | None:
            if not path:
                return None
            s = str(path)
            if s.startswith("http"):
                return s
            try:
                rel = pathlib.Path(s).resolve().relative_to(p.resolve()).as_posix()
            except ValueError:
                rel = s.replace("\\", "/") if not pathlib.Path(s).is_absolute() else None
            if not rel:
                return None
            f = p / rel
            return files + rel + (f"?v={int(f.stat().st_mtime)}" if f.exists() else "")

        rows = []
        for s in script.get("scenes", []):
            sid = s["id"]
            src = shots_src.get(sid)
            if src:
                fields = {k: src.get(k) for k in SHOT_FIELDS if src.get(k) not in (None, "", [])}
                fields["lines"] = [{"type": l["type"], "name": l.get("name") or names.get(l["character"], l["character"]),
                                    "emotion": l.get("emotion", ""), "text": l["text"]} for l in src.get("lines", [])]
                fields["characters"] = [names.get(c, c) for c in src.get("characters", [])]
                fields["faces"] = [names.get(c, c) for c in src.get("faces", [])]
            else:  # 不是系列项目：直接用 script.json 的字段
                fields = {k: s.get(k) for k in SHOT_FIELDS if s.get(k) not in (None, "", [])}
                fields["lines"] = [{"type": l.get("type", "dialogue"), "name": names.get(l.get("character"), l.get("character")),
                                    "emotion": l.get("emotion", ""), "text": l.get("text", "")} for l in generator._scene_lines(s)]
                fields["characters"] = [names.get(c, c) for c in s.get("characters", [])]
            # ---- 分镜 ----
            info = sb_man.get(sid) or {}
            try:
                sreq = C.storyboard_request(p, s, si, script, cm, segments=True)
                sb = {"prompt": sreq["prompt"], "segments": sreq["segments"], "stats": stats(sreq["segments"]),
                      "refs": [{"role": role, "url": url_of(r), "name": pathlib.Path(r).stem} for r, role in zip(sreq["refs"], sreq["roles"])],
                      "missing": sreq["missing"], "dropped": sreq["dropped"]}
            except Exception as ex:  # noqa: BLE001
                sb = {"error": str(ex), "segments": [], "refs": []}
            has_sb = (p / "storyboard" / f"{sid}.png").exists()
            sb["url"] = url_of(p / "storyboard" / f"{sid}.png") if has_sb else None
            sb["used_prompt"] = info.get("prompt")
            sb["locked"] = sid in st["locked"]
            sb["stale"] = st["storyboard"].get(sid)
            sb["soft"] = st["soft"]["storyboard"].get(sid)
            # 出图模型（第四轮任务 1）：这一镜现在用哪个；已有的分镜图是哪个出的；切过就标出来
            ikey = compilers.image_model_of(p, s)
            sb.update({"image_model": ikey, "image_model_label": registry.image_label(ikey),
                       "image_switched": st.get("image_switched", {}).get(sid)})
            if has_sb:
                by, by_id = generator.recorded_image_model(info)
                sb.update({"image_by": by, "image_by_label": registry.image_label(by), "image_by_id": by_id})
            gs = C.grid_state(p, sid)
            if gs.get("grids"):
                ch = gs.get("chosen") or {}
                sb["grids"] = [{"url": url_of(g.get("file")), "name": pathlib.Path(g.get("file", "")).name,
                                "cells": [{"cell": i + 1, "url": url_of(c),
                                           **next(({"total": x.get("total"), "reason": x.get("reason")}
                                                   for x in ((g.get("scores") or {}).get("cells") or []) if x.get("cell") == i + 1), {}),
                                           "chosen": ch.get("grid") == pathlib.Path(g.get("file", "")).name and ch.get("cell") == i + 1}
                                          for i, c in enumerate(g.get("cells") or [])]} for g in gs["grids"]]
            # ---- 视频 ----
            mkey = compilers.model_of(p, s)
            try:
                vreq, label = generator.video_request(p, s, script, si, info, vr, preview=True, style_name=style, segments=True)
                if vreq.get("preview_refs"):
                    vrefs = [{"label": r["label"], "url": url_of(r["path"])} for r in vreq["preview_refs"]]
                else:
                    img = vreq.get("first_frame") or (vreq.get("images") or [None])[0]
                    vrefs = [{"label": "第一帧（分镜图）", "url": url_of(img)}] if img else []
                mode, speakers = generator.resolve_video_mode(s, vr)
                vid = {"prompt": vreq["prompt"], "segments": vreq["segments"], "stats": stats(vreq["segments"]),
                       "label": label, "mode": mode, "refs": vrefs, "warnings": vreq.get("warnings") or [],
                       "audios": [{"name": names.get(c, c), "url": voice_url(pid, p, vr[c])} for c in speakers if c in vr]}
            except Exception as ex:  # noqa: BLE001
                vid = {"error": str(ex), "segments": [], "refs": [], "audios": []}
            vid.update({"model": mkey, "model_label": registry.label(mkey), "setting": s.get("video_mode") or "auto",
                        "stale": st["video"].get(sid), "soft": st["soft"]["video"].get(sid), "switched": st["switched"].get(sid)})
            if cmp_model and cmp_model != mkey:
                try:
                    creq, clabel = generator.video_request(p, {**s, "video_model": cmp_model}, script, si, info, vr,
                                                           preview=True, style_name=style, segments=True)
                    vid["compare"] = {"model": cmp_model, "model_label": registry.label(cmp_model), "label": clabel,
                                      "segments": creq["segments"], "stats": stats(creq["segments"]),
                                      "warnings": creq.get("warnings") or []}
                except Exception as ex:  # noqa: BLE001
                    vid["compare"] = {"model": cmp_model, "error": str(ex)}
            # ---- 视频版本（当前版本出片时的提示词，给新旧对照） ----
            tk = T.list_takes(p, sid) if (T.take_dir(p, sid).exists() or (p / "videos" / f"{sid}.mp4").exists()) else {"current": None, "takes": []}
            takes = []
            for r in tk["takes"]:
                takes.append({k: r.get(k) for k in ("id", "created_at", "model", "model_label", "mode", "resolution",
                                                     "actual_seconds", "tokens", "writing", "legacy", "discarded", "current",
                                                     "prompt", "segments")}
                             | {"url": url_of(r.get("file")) if r.get("exists") else None})
            cur = next((t for t in takes if t["current"]), None)
            if cur is None and (p / "videos" / f"{sid}.mp4").exists():
                sig = C.load_json(p / "videos" / ".sigs" / f"{sid}.json")
                cur = {"prompt": sig.get("prompt"), "segments": None}
            vid["used"] = {"prompt": (cur or {}).get("prompt"), "segments": (cur or {}).get("segments"),
                           "take": (cur or {}).get("id")} if cur else None
            on = [names.get(c, c) for c in list(s.get("characters", []))] + list(s.get("extras") or [])
            rows.append({"id": sid, "location": s.get("location", ""), "seconds": s.get("seconds"), "on_screen": on,
                         "fields": fields, "lint": lint.get(sid, []), "storyboard": sb, "video": vid,
                         "takes": {"current": tk["current"], "list": takes},
                         "eval": {"video": ev["video"].get(sid, {}), "storyboard": ev["storyboard"].get(sid, {}),
                                  "sb_version": E.sb_version(p, sid)}})
        models = [{"key": k, "label": v["label"]} for k, v in registry.MODELS.items()]
        return jsonify({"project": pid, "title": script.get("title") or meta.get("theme") or pid, "style": style,
                        "jump": jump, "episode_lint": lint.get("*", []), "rows": rows, "models": models,
                        "compare": cmp_model, "legend": {"labels": LABELS, "groups": GROUPS},
                        "eval_defs": {"video_items": E.VIDEO_ITEMS, "storyboard_items": E.SB_ITEMS, "grades": E.GRADES,
                                      "usable": E.USABLE},
                        "stale_error": st.get("error")})
