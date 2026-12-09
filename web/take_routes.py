# -*- coding: utf-8 -*-
"""视频版本接口（第三轮任务 2，2026-12-10；存储见 scripts/takes.py）。

- GET  /api/projects/<pid>/takes                     每镜版本数和当前版本 {sid: {n, current}}（第一次会给旧视频补记录，不动文件）
- GET  /api/projects/<pid>/takes/<sid>               这一镜所有版本（含废弃的，带 discarded 标记）和当前版本
- POST /api/projects/<pid>/takes/<sid>/<tid>/adopt   设为当前版本：复制成 videos/<sid>.mp4，指纹记录换成它的
- POST /api/projects/<pid>/takes/<sid>/<tid>/discard body {discarded: true|false}：标废弃 / 取消（文件不删）
"""
from __future__ import annotations

import pathlib

from flask import jsonify, request

import takes as T


def register(app, ctx: dict) -> None:
    from flask import Response
    validate_project = ctx["validate_project"]
    load_script = ctx["load_script"]
    PUBLIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "public"

    @app.route("/takes.js")
    def takes_js():
        """视频版本弹窗（public/takes.js），项目页和追溯视图共用。"""
        resp = Response((PUBLIC_DIR / "takes.js").read_bytes(), mimetype="application/javascript; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp

    def files_url(pid: str, rel: str | None) -> str | None:
        return f"/api/project-files/{pid}/{rel}" if rel else None

    def view(pid: str, r: dict) -> dict:
        r = dict(r)
        r["url"] = files_url(pid, r.get("file")) if r.get("exists", True) else None
        for x in r.get("refs") or []:
            x["url"] = x["path"] if str(x.get("path", "")).startswith("http") else files_url(pid, x.get("path"))
        return r

    @app.route("/api/projects/<pid>/takes", methods=["GET"])
    def takes_summary(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        sids = [s["id"] for s in (load_script(p) or {}).get("scenes", [])]
        return jsonify(T.summary(p, sids))

    @app.route("/api/projects/<pid>/takes/<sid>", methods=["GET"])
    def takes_of(pid, sid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        t = T.list_takes(p, sid)
        return jsonify({"sid": sid, "current": t["current"], "takes": [view(pid, r) for r in t["takes"]],
                        "current_file_exists": T.current_path(p, sid).exists()})

    @app.route("/api/projects/<pid>/takes/<sid>/<tid>/adopt", methods=["POST"])
    def take_adopt(pid, sid, tid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        try:
            r = T.set_current(p, sid, tid)
        except KeyError as ex:
            return jsonify({"error": str(ex)}), 404
        except FileNotFoundError as ex:
            return jsonify({"error": str(ex)}), 409
        return jsonify({"ok": True, "current": r["id"]})

    @app.route("/api/projects/<pid>/takes/<sid>/<tid>/discard", methods=["POST"])
    def take_discard(pid, sid, tid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        flag = (request.get_json(force=True, silent=True) or {}).get("discarded", True)
        try:
            r = T.set_discarded(p, sid, tid, bool(flag))
        except KeyError as ex:
            return jsonify({"error": str(ex)}), 404
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 409
        return jsonify({"ok": True, "discarded": bool(r.get("discarded"))})
