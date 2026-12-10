# -*- coding: utf-8 -*-
"""评价栏和导出（第三轮任务 4，2026-12-10；存储见 scripts/evaluations.py）。

- GET  /api/projects/<pid>/evaluations                         全部评价 + 评价项定义 + 每镜摘要
- PUT  /api/projects/<pid>/evaluations/video/<sid>/<tid>       body {items, note, usable}：评一个视频版本
- PUT  /api/projects/<pid>/evaluations/storyboard/<sid>        body {items, note}：评当前这张分镜图
- GET  /api/projects/<pid>/evaluations/export?format=csv|json  按集导出（一个项目就是一集）
- GET  /api/series/<name>/evaluations/export?format=csv|json   按系列导出（这部剧所有集，含换模型变体项目）
"""
from __future__ import annotations

import json
import pathlib

from flask import Response, jsonify, request

import evaluations as E
import takes as T


def register(app, ctx: dict) -> None:
    validate_project = ctx["validate_project"]
    load_script = ctx["load_script"]
    output_base = ctx["output_base"]  # 函数：调用时再取（测试会换成临时目录）

    def meta_of(p: pathlib.Path) -> dict:
        try:
            return json.loads((p / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    def current_takes(p: pathlib.Path) -> dict:
        sids = [s["id"] for s in (load_script(p) or {}).get("scenes", [])]
        return {sid: v["current"] for sid, v in T.summary(p, sids).items() if v.get("current")}

    def defs():
        return {"video_items": E.VIDEO_ITEMS, "storyboard_items": E.SB_ITEMS, "grades": E.GRADES, "usable": E.USABLE}

    @app.route("/api/projects/<pid>/evaluations", methods=["GET"])
    def evals_get(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        sb_ver = {s["id"]: E.sb_version(p, s["id"]) for s in (load_script(p) or {}).get("scenes", [])}
        return jsonify({**E.load(p), **defs(), "summary": E.summary(p, current_takes(p)), "storyboard_versions": sb_ver})

    @app.route("/api/projects/<pid>/evaluations/video/<sid>/<tid>", methods=["PUT"])
    def evals_video(pid, sid, tid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        t = next((r for r in T.list_takes(p, sid, full=True)["takes"] if r["id"] == tid), None)
        if not t:
            return jsonify({"error": f"{sid} 没有视频版本 {tid}"}), 404
        snap = {"take": tid, **{k: t.get(k) for k in ("model", "model_label", "model_id", "mode", "mode_label", "resolution",
                                                       "writing", "variant", "prompt", "segments", "tokens",
                                                       "actual_seconds", "created_at", "legacy",
                                                       "frame_image_model", "frame_image_model_label")}}
        return jsonify({"ok": True, "eval": E.set_video(p, sid, tid, request.get_json(force=True, silent=True) or {}, snap)})

    @app.route("/api/projects/<pid>/evaluations/storyboard/<sid>", methods=["PUT"])
    def evals_sb(pid, sid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        ver = E.sb_version(p, sid)
        if not ver:
            return jsonify({"error": f"{sid} 还没有分镜图"}), 404
        body = request.get_json(force=True, silent=True) or {}
        if body.get("version") and body["version"] != ver:
            return jsonify({"error": "分镜图已经重出过了，刷新页面后再评"}), 409
        try:
            info = (json.loads((p / "storyboard" / "manifest.json").read_text(encoding="utf-8")) or {}).get(sid) or {}
        except Exception:
            info = {}
        import run as generator
        from compilers import registry
        ikey, iid = generator.recorded_image_model(info)  # 这张分镜图是哪个出图模型出的（第四轮任务 1；旧记录 = agnes-image）
        snap = {"version": ver, "prompt": info.get("prompt"), "model": ikey,
                "model_label": registry.image_label(ikey) + "（分镜）", "model_id": iid,
                "at": info.get("at") or info.get("generated_at")}
        # 片段：现在编译出的提示词和出图时一样，才把现在的片段当作当时的片段存下
        try:
            import continuity as C
            import run as generator
            script = load_script(p) or {}
            scene = next(s for s in script.get("scenes", []) if s["id"] == sid)
            meta = meta_of(p)
            si = generator.STYLE_PRESETS.get(generator.project_style(p, meta), generator.STYLE_PRESETS["三渲二国风"])
            req = C.storyboard_request(p, scene, si, script, segments=True)
            if req["prompt"] == info.get("prompt"):
                snap["segments"] = req["segments"]
            snap["refs"] = req["roles"]
        except Exception:  # noqa: BLE001  拿不到片段也照样记评价
            pass
        return jsonify({"ok": True, "eval": E.set_storyboard(p, sid, ver, body, snap)})

    def export(rows: list[dict], fmt: str, name: str):
        if fmt == "csv":
            resp = Response(E.to_csv(rows), mimetype="text/csv; charset=utf-8")
        else:
            resp = Response(json.dumps({"exported_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
                                        "video_items": dict(E.VIDEO_ITEMS), "storyboard_items": dict(E.SB_ITEMS),
                                        "n": len(rows), "evaluations": rows}, ensure_ascii=False, indent=2),
                            mimetype="application/json; charset=utf-8")
        from urllib.parse import quote
        resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}.{'csv' if fmt == 'csv' else 'json'}"
        return resp

    @app.route("/api/projects/<pid>/evaluations/export", methods=["GET"])
    def evals_export(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        return export(E.export_rows(p, pid, meta_of(p)), request.args.get("format", "json"), f"评价_{pid}")

    @app.route("/api/series/<name>/evaluations/export", methods=["GET"])
    def evals_export_series(name):
        rows = []
        for p in sorted(pathlib.Path(output_base()).iterdir()):
            if p.is_dir() and (p / E.FILE).exists() and meta_of(p).get("series") == name:
                rows += E.export_rows(p, p.name, meta_of(p))
        return export(rows, request.args.get("format", "json"), f"评价_{name}")
