# -*- coding: utf-8 -*-
"""写稿对比接口（第三轮任务 5，2026-12-10；逻辑在 scripts/drafts.py）。只读写系列目录的 episodes/ 和 episodes/_raw/。

- GET  /api/series/<name>/episodes/<ep>/drafts                   能比的稿（正式稿、写法稿 / 变体、AI 原始输出）和一键生成记录
- GET  /api/series/<name>/episodes/<ep>/drafts/text?key=…         某份稿的原文
- PUT  /api/series/<name>/episodes/<ep>/drafts/v/<vname>         body {text}：粘贴一份写法稿（ep05.v-<名字>.md），先存原始输出
- POST /api/series/<name>/episodes/<ep>/drafts/copy               body {src, name}：把正式稿或某份原始输出另存为写法稿
- GET  /api/series/<name>/episodes/<ep>/drafts/compare?a=&b=&format=json|md|download
- PUT  /api/series/<name>/episodes/<ep>/drafts/note               body {a, b, note}：对比的人工备注
"""
from __future__ import annotations

import json
from urllib.parse import quote

from flask import Response, jsonify, request

import drafts as DR


def register(app, ctx: dict) -> None:
    series_dir = ctx["series_dir"]

    def args(name):
        d = series_dir(name)
        return d

    @app.route("/api/series/<name>/episodes/<int:ep>/drafts", methods=["GET"])
    def drafts_list(name, ep):
        d = args(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        return jsonify({"drafts": DR.drafts(d, ep), "raws": DR.raws(d, ep)[::-1], "runs": DR.runs(d, ep)[::-1]})

    @app.route("/api/series/<name>/episodes/<int:ep>/drafts/text", methods=["GET"])
    def drafts_text(name, ep):
        d = args(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        try:
            return jsonify({"text": DR.draft_text(d, ep, request.args.get("key", ""))})
        except (ValueError, FileNotFoundError) as ex:
            return jsonify({"error": str(ex)}), 404

    @app.route("/api/series/<name>/episodes/<int:ep>/drafts/v/<vname>", methods=["PUT"])
    def drafts_put(name, ep, vname):
        d = args(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        text = (request.get_json(force=True, silent=True) or {}).get("text") or ""
        if "### S" not in text:
            return jsonify({"error": "没认出镜头稿（要有「### S01」这样的镜头）"}), 400
        try:
            return jsonify({"ok": True, "lint": DR.save_draft(d, ep, vname, text)})
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400

    @app.route("/api/series/<name>/episodes/<int:ep>/drafts/copy", methods=["POST"])
    def drafts_copy(name, ep):
        d = args(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        b = request.get_json(force=True, silent=True) or {}
        try:
            return jsonify({"ok": True, "lint": DR.copy_to_draft(d, ep, b.get("src") or "正式稿", b.get("name") or "")})
        except (ValueError, FileNotFoundError) as ex:
            return jsonify({"error": str(ex)}), 400

    @app.route("/api/series/<name>/episodes/<int:ep>/drafts/compare", methods=["GET"])
    def drafts_compare(name, ep):
        d = args(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        a, b = request.args.get("a", ""), request.args.get("b", "")
        try:
            r = DR.compare(d, ep, a, b)
        except (ValueError, FileNotFoundError) as ex:
            return jsonify({"error": str(ex)}), 400
        fmt = request.args.get("format", "json")
        if fmt == "md":
            resp = Response(DR.to_markdown(r, ep), mimetype="text/markdown; charset=utf-8")
            resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(f'写稿对比_{name}_第{ep}集.md')}"
            return resp
        if fmt == "download":
            resp = Response(json.dumps(r, ensure_ascii=False, indent=2), mimetype="application/json; charset=utf-8")
            resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(f'写稿对比_{name}_第{ep}集.json')}"
            return resp
        return jsonify(r)

    @app.route("/api/series/<name>/episodes/<int:ep>/drafts/note", methods=["PUT"])
    def drafts_note(name, ep):
        d = args(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        b = request.get_json(force=True, silent=True) or {}
        DR.save_note(d, ep, b.get("a", ""), b.get("b", ""), b.get("note", ""))
        return jsonify({"ok": True})
