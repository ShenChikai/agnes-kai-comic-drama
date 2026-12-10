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
import safe_paths  # web/ 已在 sys.path 里（server.py 装的），第二轮任务 1.5
import compilers
from compilers import registry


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

    # ---------------- 镜头板（任务阶段 7）：每镜一行，镜头稿 / 构图预览 / 分镜图 / 视频 的状态和过期原因 ----------------
    PUBLIC_DIR = ctx["PUBLIC_DIR"]

    @app.route("/board.html")
    def board_page():
        from flask import Response
        resp = Response((PUBLIC_DIR / "board.html").read_bytes(), mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def script_drift(p: pathlib.Path) -> tuple[dict, list]:
        """系列项目：按现在的镜头稿和圣经重新 build_script（不写盘），和项目里的 script.json 逐镜比；返回 ({镜号: 变了的字段}, 整集原因)。"""
        meta = C.meta_of(p)
        if not meta.get("series") or not meta.get("episode"):
            return {}, []
        try:
            import series as S
            import deps
            d = S.REPO / "output" / meta["series"]
            src = pathlib.Path(meta.get("source") or "")
            e = S.Episode(d, int(meta["episode"]), path=src if ".v-" in src.name else None)  # 变体项目按变体稿比
            new = S.build_script(e)
        except BaseException as ex:  # 圣经体检不过、镜头稿解析不了时 Episode 会 SystemExit
            return {}, [f"镜头稿或圣经读不了：{ex}"]
        old = {s["id"]: s for s in (load_script(p) or {}).get("scenes", [])}
        keys = {"keyframe": "keyframe", "motion": "motion", "lines": "台词", "camera": "机位", "seconds": "秒数",
                "visual": "视觉", "characters": "出场", "items": "道具", "expression": "表情", "link": "承接"}
        out = {}
        for s in new["scenes"]:
            o = old.get(s["id"])
            # 旧 script.json 没有的字段（比如 2026-12-09 才加的 link）不算改动，免得整集都标待转换
            ch = ["新镜头"] if not o else [v for k, v in keys.items() if (k in o or s.get(k)) and k != "link" and o.get(k) != s.get(k)]
            if o and "link" in o and o.get("link") != s.get("link"):
                ch.append("承接")
            if ch:
                out[s["id"]] = ch
        whole = (deps.series_report(d).get(int(meta["episode"])) or {}).get("reasons", [])
        return out, whole

    @app.route("/api/projects/<pid>/board", methods=["GET"])
    def board(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        script = load_script(p) or {}
        meta, si = style_info_of(p)
        st = generator.stale_report(p, script, si)
        sb_man = C.load_json(p / "storyboard" / "manifest.json")
        drift, whole = script_drift(p)
        running = [j["id"] for j in jobs.values() if j.get("status") in ("pending", "running")
                   and (j.get("project_id") == pid or j.get("current_project") == pid)]

        def busy(sid, kinds):
            return any(f"_{k}_{sid}_" in j or j.endswith(f"_{k}_{sid}") or f"_{k}{sid}_" in j for j in running for k in kinds)

        def batch(kind):
            return any(f"_{kind}_all_" in j for j in running) or any(j.endswith("_batch") for j in running)

        import evaluations as E
        import takes as T
        tk = T.summary(p, [s["id"] for s in script.get("scenes", [])])  # 视频版本数（第三轮任务 2）
        ev = E.summary(p, {k: v["current"] for k, v in tk.items() if v.get("current")})  # 评价摘要（第三轮任务 4）
        rows = []
        for s in script.get("scenes", []):
            sid = s["id"]
            ent = sb_man.get(sid) or {}
            has_sb = (p / "storyboard" / f"{sid}.png").exists()
            has_vid = (p / "videos" / f"{sid}.mp4").exists()

            def state(kind, has, hard, soft, err=""):
                if busy(sid, ["sb", "chain", "grid"] if kind == "sb" else ["vid"]) or (not has and batch("sb" if kind == "sb" else "vid")):
                    return {"state": "生成中"}
                if kind == "sb" and sid in st["locked"]:
                    return {"state": "锁定"}
                if not has:
                    return {"state": "失败", "reason": err} if err else {"state": "无"}
                if kind == "vid" and sid in st.get("switched", {}):  # 切了模型：不算过期，由人决定重不重出（第二轮任务 2.6）
                    return {"state": "模型已切换", "reason": st["switched"][sid]}
                if kind == "sb" and sid in st.get("image_switched", {}):  # 切了出图模型：同上（第四轮任务 1）
                    return {"state": "出图模型已切换", "reason": st["image_switched"][sid]}
                if sid in hard:
                    return {"state": "过期", "reason": hard[sid]}
                if sid in soft:
                    return {"state": "软过期", "reason": soft[sid]}
                return {"state": "最新"}
            g = C.grid_state(p, sid)
            ch = g.get("chosen") or {}
            rows.append({
                "id": sid, "location": s.get("location", ""), "link": s.get("link", ""), "seconds": s.get("seconds"),
                "model": registry.label(compilers.model_of(p, s)),  # 这一镜用哪个视频模型（注册表的显示名）
                "model_key": compilers.model_of(p, s), "model_web": bool(s.get("video_model_web")),
                # 出图模型（第四轮任务 1）：这一镜现在用哪个；已出的分镜图是哪个出的
                "image_model": registry.image_label(compilers.image_model_of(p, s)),
                "image_model_key": compilers.image_model_of(p, s), "image_model_web": bool(s.get("image_model_web")),
                "image_by": registry.image_label(generator.recorded_image_model(ent)[0]) if has_sb else "",
                "script": {"state": "待转换", "reason": "、".join(drift[sid]) + " 改了"} if sid in drift else {"state": "最新"},
                "grid": {"state": "已选" if ch else ("有宫格" if g.get("grids") else "无"),
                         "reason": f"{ch.get('grid', '')} 第 {ch.get('cell')} 格（{'自动' if ch.get('source') == 'auto' else '手动'}）" if ch else ""},
                "storyboard": state("sb", has_sb, st["storyboard"], st["soft"]["storyboard"], ent.get("error", "")),
                "video": state("vid", has_vid, st["video"], st["soft"]["video"]),
                "thumb": f"/api/project-files/{pid}/storyboard/{sid}.png?v={int((p / 'storyboard' / f'{sid}.png').stat().st_mtime)}" if has_sb else "",
                "takes": (tk.get(sid) or {}).get("n", 0), "eval": ev.get(sid, {}),
            })
        return jsonify({"rows": rows, "episode_reasons": whole, "series": meta.get("series"), "episode": meta.get("episode"),
                        "title": meta.get("theme", pid)})

    @app.route("/api/projects/<pid>/stale/adopt", methods=["POST"])
    def stale_adopt(pid):
        """body.accept=false（默认）：给现在没过期的旧记录补分项指纹（不重出）；accept=true：把软过期的按现在的输入接受（批量忽略）。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        _, si = style_info_of(p)
        with project_image_lock(pid):
            done = generator.adopt_parts(p, load_script(p) or {}, si, body.get("sids") or None, bool(body.get("accept")))
        return jsonify(done)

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
            ic = compilers.image_for_scene(p, scene)  # 出图模型跟这一镜走（第四轮任务 1）
            refs, missing, n_item, dropped = ic.collect_refs(
                scene, generator.load_char_manifest_from(p), generator.load_item_manifest(p), generator.load_scene_manifest(p))
            if missing:
                raise RuntimeError(f"出场角色 {missing} 缺少角色卡")
            prompt = C.grid_prompt(scene, si, bool(refs), n_item, n, ic)
            with project_image_lock(pid):
                log(f"🔲 出 {sid} 的 {'2×2' if n == 4 else '3×3'} 构图预览（{ic.label}）…")
                client, rl = get_client_and_rl()
                rl.wait()
                url = ic.generate(client, prompt, ic.size_for(project_aspect(meta)), refs or None)
                out = C.grid_dir(p, sid) / f"grid_{time.strftime('%Y%m%d_%H%M%S')}.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                generator.download_image(url, out)
            ent = C.save_grid(p, sid, out, n, prompt, url, ic.key)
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
        if not safe_paths.valid_sid(src) or (target and not safe_paths.valid_sid(target)):
            return jsonify({"error": "镜号格式不对（只能是 S01 这样）"}), 400
        src_img = p / "storyboard" / f"{src}.png"
        if not src or not src_img.exists() or not text:
            return jsonify({"error": "要选一张已有的分镜图，并写清「几秒后/前、换到什么机位、发生了什么」"}), 400
        script, tscene = scene_of(p, target) if target else (load_script(p) or {}, None)
        job_id = new_job(pid, "derive")

        def work(log):
            meta, si = style_info_of(p)
            # 出图模型：画成某一镜时跟那一镜走，否则用项目的出图模型（第四轮任务 1）
            ic = compilers.image_for_scene(p, tscene) if tscene else compilers.image_get(compilers.project_image_model(p))
            refs = [str(src_img)]
            if tscene:  # 画成某一镜：再挂这一镜的角色卡（保住长相）
                crefs, _, _, _ = ic.collect_refs({**tscene, "items": [], "ref_items": [], "scene_ref": None},
                                                 generator.load_char_manifest_from(p))
                refs += crefs[:ic.max_refs - 1]
            prompt = C.derive_prompt(si, text, tscene, len(refs) > 1, ic)
            with project_image_lock(pid):
                log(f"🔮 推演：从 {src} 出发，{text}（{ic.label}）")
                client, rl = get_client_and_rl()
                rl.wait()
                url = ic.generate(client, prompt, ic.size_for(project_aspect(meta)), refs)
                stem = f"{time.strftime('%Y%m%d_%H%M%S')}_{src}"
                out = derive_dir(p) / f"{stem}.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                generator.download_image(url, out)
            C.save_json(out.with_suffix(".json"), {"src": src, "text": text, "target": target, "prompt": prompt,
                                                   "image_model": ic.key, "image_model_id": ic.model_id(),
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
        name = safe_paths.safe_name(body.get("file"))
        if not name or not safe_paths.valid_sid(body.get("sid")):
            return jsonify({"error": "文件名或镜号格式不对"}), 400
        f = derive_dir(p) / name
        script, scene = scene_of(p, body.get("sid"))
        if not safe_paths.inside(derive_dir(p), f) or not f.exists() or not scene:
            return jsonify({"error": "推演图或镜头不存在"}), 404
        info = C.load_json(f.with_suffix(".json"))
        _, si = style_info_of(p)
        info["sig"] = C.storyboard_request(p, scene, si, script)["sig"]
        with project_image_lock(pid):
            ent = C.apply_derived(p, scene["id"], f, info)
        return jsonify({"ok": True, "entry": ent})
