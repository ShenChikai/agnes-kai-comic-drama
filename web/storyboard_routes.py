# -*- coding: utf-8 -*-
"""分镜的构图预览（宫格）、画面推演、锁定、顺推重出（任务阶段 4，逻辑在 scripts/continuity.py）。

由 server.py 调用 register(app, ctx) 注册。会花钱的接口（出宫格、推演、顺推）都只在用户点按钮时调用。
"""
from __future__ import annotations

import json
import pathlib
import time
import uuid

from flask import jsonify, request

import continuity as C  # scripts/ 已在 sys.path 里
import grid_pick
import run as generator


def register(app, ctx: dict):
    jobs: dict = ctx["jobs"]
    start_job_thread = ctx["start_job_thread"]
    validate_project = ctx["validate_project"]
    load_script = ctx["load_script"]
    get_client_and_rl = ctx["get_client_and_rl"]
    project_image_lock = ctx["project_image_lock"]
    project_style = ctx["project_style"]
    project_aspect = ctx["project_aspect"]
    storyboard_one = ctx["storyboard_one"]

    def files_url(pid: str, p: pathlib.Path, path: str) -> str:
        try:
            rel = pathlib.Path(path).relative_to(p).as_posix()
        except ValueError:
            return ""
        return f"/api/project-files/{pid}/{rel}?v={int(pathlib.Path(path).stat().st_mtime) if pathlib.Path(path).exists() else 0}"

    def scene_of(p, sid):
        script = load_script(p) or {}
        return script, next((s for s in script.get("scenes", []) if s["id"] == sid), None)

    def style_info_of(p):
        meta = C.meta_of(p)
        return meta, generator.STYLE_PRESETS.get(project_style(p, meta), generator.STYLE_PRESETS["三渲二国风"])

    def new_job(pid: str, kind: str) -> str:
        job_id = f"{pid}_{kind}_{uuid.uuid4().hex[:6]}"
        jobs[job_id] = {"id": job_id, "project_id": pid, "task_type": "storyboard", "status": "pending",
                        "logs": [], "result": None, "created_at": time.time()}
        return job_id

    def run_job(job_id: str, fn):
        def _run():
            jobs[job_id]["status"] = "running"
            try:
                jobs[job_id]["result"] = fn(lambda m: print(m, flush=True))
                jobs[job_id]["status"] = "done"
            except Exception as ex:
                jobs[job_id]["status"] = "failed"
                print(f"❌ {ex}", flush=True)
        start_job_thread(job_id, _run)

    # ---------------- 画面推演开关、锁定 ----------------
    @app.route("/api/projects/<pid>/continuity", methods=["GET", "PUT"])
    def continuity_mode(pid):
        """meta.continuity：off（默认）/ storyboard（挂上一镜分镜图）/ video（上一镜视频出了就挂它的最后一帧）。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        if request.method == "PUT":
            mode = (request.get_json(force=True, silent=True) or {}).get("mode")
            if mode not in C.CONT_MODES:
                return jsonify({"error": f"mode 只能是 {' / '.join(C.CONT_MODES)}"}), 400
            meta = C.meta_of(p)
            meta["continuity"] = mode
            C.save_json(p / "meta.json", meta)
        script = load_script(p) or {}
        return jsonify({"mode": C.continuity_mode(p), "has_link": any(s.get("link") for s in script.get("scenes", []))})

    @app.route("/api/projects/<pid>/storyboard/<sid>/lock", methods=["POST"])
    def sb_lock(pid, sid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        locked = bool((request.get_json(force=True, silent=True) or {}).get("locked", True))
        return jsonify(C.set_locked(p, sid, locked))

    # ---------------- 4a 宫格构图预览 ----------------
    @app.route("/api/projects/<pid>/storyboard/<sid>/grid", methods=["GET"])
    def grid_get(pid, sid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        st = C.grid_state(p, sid)
        grids = [{**g, "url": files_url(pid, p, g["file"]), "cells": [files_url(pid, p, c) for c in g["cells"]],
                  "scores": g.get("scores"),
                  "name": pathlib.Path(g["file"]).name} for g in st.get("grids", []) if pathlib.Path(g["file"]).exists()]
        return jsonify({"grids": grids[::-1], "chosen": st.get("chosen")})

    @app.route("/api/projects/<pid>/storyboard/<sid>/grid", methods=["POST"])
    def grid_make(pid, sid):
        """出一张宫格构图预览（一次出图）。body.n：4（2×2，同一镜比方案）/ 9（3×3，新场景比机位）。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        n = int((request.get_json(force=True, silent=True) or {}).get("n") or 4)
        if n not in (4, 9):
            return jsonify({"error": "n 只能是 4 或 9"}), 400
        script, scene = scene_of(p, sid)
        if not scene:
            return jsonify({"error": "场景不存在"}), 404
        job_id = new_job(pid, f"grid_{sid}")

        def work(log):
            meta, si = style_info_of(p)
            refs, missing, n_item, dropped = generator.collect_storyboard_refs(
                scene, generator.load_char_manifest_from(p), generator.load_item_manifest(p), generator.load_scene_manifest(p))
            if missing:
                raise RuntimeError(f"出场角色 {missing} 缺少角色卡")
            prompt = C.grid_prompt(scene, si, bool(refs), n_item, n)
            with project_image_lock(pid):
                log(f"🔲 出 {sid} 的 {'2×2' if n == 4 else '3×3'} 构图预览…")
                client, rl = get_client_and_rl()
                rl.wait()
                url = client.generate_image(prompt=prompt, size=generator.image_size_for(project_aspect(meta)),
                                            reference_images=refs or None, response_format="url")
                out = C.grid_dir(p, sid) / f"grid_{time.strftime('%Y%m%d_%H%M%S')}.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                generator.download_image(url, out)
            ent = C.save_grid(p, sid, out, n, prompt, url)
            log(f"✅ 已切成 {len(ent['cells'])} 格（{'按分隔线' if ent['split'] == 'lines' else '没找到分隔线，均分'}）")
            if meta.get("grid_autopick", True):  # 阶段 6：视觉模型按规则打分，默认选最高分（一次对话调用）
                log("🧮 视觉模型按规则给每格打分…")
                client, rl = get_client_and_rl()
                grid_pick.score_and_pick(client, rl, p, sid, load_script(p) or {}, out.name, log)
            return {"grid": out.name}

        run_job(job_id, work)
        return jsonify({"job_id": job_id})

    @app.route("/api/projects/<pid>/storyboard/<sid>/grid/score", methods=["POST"])
    def grid_score(pid, sid):
        """给某张宫格（body.grid，默认最新）重新打分（一次视觉模型调用）；没手动选过时自动选最高分。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        grid = (request.get_json(force=True, silent=True) or {}).get("grid")
        job_id = new_job(pid, f"gridscore_{sid}")

        def work(log):
            client, rl = get_client_and_rl()
            return grid_pick.score_and_pick(client, rl, p, sid, load_script(p) or {}, grid, log)

        run_job(job_id, work)
        return jsonify({"job_id": job_id})

    @app.route("/api/projects/<pid>/storyboard/<sid>/grid/choose", methods=["POST"])
    def grid_choose(pid, sid):
        """body：{grid: 宫格文件名, cell: 第几格（从 1 起）}；grid 为空 = 不用构图格子。选中的格子变了，正式分镜算过期。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        try:
            ch = C.choose_cell(p, sid, body.get("grid"), int(body["cell"]) if body.get("cell") else None)
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400
        return jsonify({"chosen": ch})

    # ---------------- 4b 顺推重出、推演 ----------------
    @app.route("/api/projects/<pid>/storyboard/<sid>/chain", methods=["POST"])
    def sb_chain(pid, sid):
        """从这一镜往后顺推重出到场景结束（一镜出完再出下一镜，下一镜挂上一镜的新图）。body.mode：one（只出这一镜）/ scene。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        script, scene = scene_of(p, sid)
        if not scene:
            return jsonify({"error": "场景不存在"}), 404
        mode = (request.get_json(force=True, silent=True) or {}).get("mode", "scene")
        ids = C.chain_ids(p, sid, script) if mode == "scene" else [sid]
        job_id = new_job(pid, f"chain_{sid}")

        def work(log):
            log(f"⏩ 顺推重出：{' → '.join(ids)}")
            for x in ids:
                sc, s = scene_of(p, x)
                storyboard_one(pid, p, sc, s, log)
            log("✅ 顺推完成")
            return {"ids": ids}

        run_job(job_id, work)
        return jsonify({"job_id": job_id, "ids": ids})

    def derive_dir(p):
        return p / "storyboard" / "_derive"

    @app.route("/api/projects/<pid>/storyboard/derive", methods=["GET"])
    def derive_list(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        out = []
        for j in sorted(derive_dir(p).glob("*.json"), reverse=True)[:30]:
            info = C.load_json(j)
            img = j.with_suffix(".png")
            if img.exists():
                out.append({**{k: info.get(k) for k in ("src", "text", "target", "at")}, "file": img.name,
                            "url": files_url(pid, p, str(img))})
        return jsonify({"items": out})

    @app.route("/api/projects/<pid>/storyboard/derive", methods=["POST"])
    def derive_make(pid):
        """推演：body {src: 镜号（拿它的分镜图当参考）, text: 「3 秒后，切到他身后的过肩机位」, target: 可选，要画成哪一镜}。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        src, text, target = body.get("src"), (body.get("text") or "").strip(), body.get("target")
        src_img = p / "storyboard" / f"{src}.png"
        if not src or not src_img.exists() or not text:
            return jsonify({"error": "要选一张已有的分镜图，并写清「几秒后/前、换到什么机位、发生了什么」"}), 400
        script, tscene = scene_of(p, target) if target else (load_script(p) or {}, None)
        job_id = new_job(pid, "derive")

        def work(log):
            meta, si = style_info_of(p)
            refs = [str(src_img)]
            if tscene:  # 画成某一镜：再挂这一镜的角色卡（保住长相）
                crefs, _, _, _ = generator.collect_storyboard_refs({**tscene, "items": [], "ref_items": [], "scene_ref": None},
                                                                   generator.load_char_manifest_from(p))
                refs += crefs[:generator.MAX_STORYBOARD_REFS - 1]
            prompt = C.derive_prompt(si, text, tscene, len(refs) > 1)
            with project_image_lock(pid):
                log(f"🔮 推演：从 {src} 出发，{text}")
                client, rl = get_client_and_rl()
                rl.wait()
                url = client.generate_image(prompt=prompt, size=generator.image_size_for(project_aspect(meta)),
                                            reference_images=refs, response_format="url")
                stem = f"{time.strftime('%Y%m%d_%H%M%S')}_{src}"
                out = derive_dir(p) / f"{stem}.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                generator.download_image(url, out)
            C.save_json(out.with_suffix(".json"), {"src": src, "text": text, "target": target, "prompt": prompt,
                                                   "url": url, "refs": refs, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            log(f"✅ 推演完成：{out.name}，可以「设为某一镜的分镜」")
            return {"file": out.name}

        run_job(job_id, work)
        return jsonify({"job_id": job_id})

    @app.route("/api/projects/<pid>/storyboard/derive/apply", methods=["POST"])
    def derive_apply(pid):
        """把推演出来的图设为某一镜的分镜：旧图备份到 storyboard/_old/，这一镜标成锁定（你接受了这张）。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        f = derive_dir(p) / pathlib.Path(body.get("file") or "").name
        script, scene = scene_of(p, body.get("sid"))
        if not f.exists() or not scene:
            return jsonify({"error": "推演图或镜头不存在"}), 404
        info = C.load_json(f.with_suffix(".json"))
        _, si = style_info_of(p)
        info["sig"] = C.storyboard_request(p, scene, si, script)["sig"]
        with project_image_lock(pid):
            ent = C.apply_derived(p, scene["id"], f, info)
        return jsonify({"ok": True, "entry": ent})
