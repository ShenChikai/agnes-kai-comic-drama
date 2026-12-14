# -*- coding: utf-8 -*-
"""制作页 ✏️ 编辑一镜：直接改系列剧镜头稿里的这一镜（用户 2026-12-14）。

镜头稿 episodes/epNN.md 才是源头，script.json 是转换出来的；以前在制作页改 script.json，下次转换就被盖掉。
- GET  /api/projects/<pid>/scenes/<sid>/source          这一镜在镜头稿里的字段
- POST /api/projects/<pid>/scenes/<sid>/source/preview  body {fields}：按改后的稿子拼分镜提示词（不写盘、不出图）
- PUT  /api/projects/<pid>/scenes/<sid>/source          body {fields}：写回镜头稿（先备份到 _history/），
                                                        script.json 只换这一镜（series.patch_shot）
"""
from __future__ import annotations

import contextlib
import io
import json
import pathlib
import re
import shutil
import tempfile
import threading
import time

from flask import jsonify, request

import series as S


def register(app, ctx: dict) -> None:
    validate_project = ctx["validate_project"]
    load_char_manifest = ctx["load_char_manifest"]
    project_style = ctx["project_style"]
    generator = ctx["generator"]
    lock = threading.Lock()
    SERIES_BASE = ctx.get("SERIES_BASE") or pathlib.Path(__file__).resolve().parent.parent / "output"  # 检查脚本传临时目录

    def source_of(p: pathlib.Path):
        """(镜头稿路径, 剧目录, 集号)；不是系列剧转换来的项目返回 None。"""
        try:
            meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            return None
        src = meta.get("source")
        if not meta.get("series") or not src or not meta.get("episode"):
            return None
        src = pathlib.Path(src).resolve()
        # 剧目录在仓库 output/<剧名>/ 下（项目在别处），镜头稿必须是 output/<meta.series>/episodes/ 里的文件
        d = (SERIES_BASE / meta["series"]).resolve()
        if d.parent != SERIES_BASE.resolve() or src.parent != d / "episodes" or src.suffix != ".md" or not src.exists():
            return None
        return src, src.parent.parent, int(meta["episode"])

    def shot_msgs(msgs: list, sid: str) -> list:
        return [m for m in msgs if re.search(rf"{sid}(?!\d)", m)]

    def try_episode(d, ep, src, text):
        """把改后的全文放到临时目录（文件名不变，变体稿也认得出）解析、检查、转出剧本，不碰真文件。"""
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="shot_src_"))
        try:
            f = tmp / src.name
            f.write_text(text, encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                e = S.Episode(d, ep, path=f)
                S.lint(e)
                script = S.build_script(e) if not e.errors else None
            return e, script
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def load(pid, sid):
        p = validate_project(pid)
        if not p:
            return None, (jsonify({"error": "项目不存在"}), 404)
        got = source_of(p)
        if not got:
            return None, (jsonify({"error": "这个项目不是从剧集镜头稿转换来的，没有镜头稿可改"}), 400)
        return (p, *got), None

    @app.route("/api/projects/<pid>/scenes/<sid>/source", methods=["GET"])
    def shot_source_get(pid, sid):
        got, err = load(pid, sid)
        if err:
            return err
        p, src, d, ep = got
        try:
            fields = S.shot_source(src.read_text(encoding="utf-8"), sid)
        except KeyError as ex:
            return jsonify({"error": str(ex)}), 404
        return jsonify({"fields": list(fields.items()),  # 列表保持稿里的顺序（jsonify 会把字典的键排序）
                        "file": f"{d.name}/{src.parent.name}/{src.name}"})

    def new_text(src, sid):
        body = request.get_json(force=True, silent=True) or {}
        fields = body.get("fields") or {}
        return S.set_shot_source(src.read_text(encoding="utf-8"), sid, {k: str(v) for k, v in fields.items()})

    @app.route("/api/projects/<pid>/scenes/<sid>/source/preview", methods=["POST"])
    def shot_source_preview(pid, sid):
        got, err = load(pid, sid)
        if err:
            return err
        p, src, d, ep = got
        try:
            text = new_text(src, sid)
            e, script = try_episode(d, ep, src, text)
        except (KeyError, ValueError, SystemExit) as ex:
            return jsonify({"error": str(ex)}), 400
        out = {"errors": shot_msgs(e.errors, sid) or e.errors[:5], "warnings": shot_msgs(e.warnings, sid)}
        scene = script and next((s for s in script["scenes"] if s["id"] == sid), None)
        if scene:
            import continuity
            meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
            style_info = generator.STYLE_PRESETS.get(project_style(p, meta), generator.STYLE_PRESETS["三渲二国风"])
            req = continuity.storyboard_request(p, scene, style_info, script, load_char_manifest(p))
            out["prompt"] = req["prompt"]
            out["refs"] = list(req.get("roles") or [])
            if req.get("missing"):
                out["warnings"].insert(0, f"出场角色 {req['missing']} 在这一集还没有角色卡，保存后会整集重新转换拷卡")
        return jsonify(out)

    @app.route("/api/projects/<pid>/scenes/<sid>/source", methods=["PUT"])
    def shot_source_put(pid, sid):
        got, err = load(pid, sid)
        if err:
            return err
        p, src, d, ep = got
        with lock:
            try:
                text = new_text(src, sid)
                e, _ = try_episode(d, ep, src, text)
            except (KeyError, ValueError, SystemExit) as ex:
                return jsonify({"error": str(ex)}), 400
            if e.errors:
                errs = shot_msgs(e.errors, sid) or e.errors[:5]
                return jsonify({"error": "镜头稿检查有错误，没有保存：" + "；".join(errs), "errors": errs}), 400
            h = src.parent / "_history"
            h.mkdir(exist_ok=True)
            shutil.copy2(src, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{src.name}")
            src.write_text(text, encoding="utf-8")
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    e = S.Episode(d, ep, path=src)
                    S.lint(e)
                    res = S.patch_shot(e, sid)
            except SystemExit as ex:
                return jsonify({"error": f"镜头稿已保存，但转换失败：{ex}"}), 500
        res.update({"ok": True, "warnings": shot_msgs(e.warnings, sid), "log": buf.getvalue()})
        return jsonify(res)
