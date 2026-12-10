# -*- coding: utf-8 -*-
"""视频模型切换（第二轮任务 2，2026-12-09）：模型列表从注册表读（scripts/compilers/registry.py），前端不写死。

- GET  /api/video-models                         注册表 + 每个模型的 Key 配没配、单价估算
- GET  /api/projects/<pid>/video-models          项目级模型、每镜模型（跟随项目时为空）、已出视频是哪个模型出的
- PUT  /api/projects/<pid>/video-model           body {model}：写 meta.video_model（立刻生效）；model 为空 = 恢复圣经的设置
- PUT  /api/projects/<pid>/scenes/video-model    body {sids: [...], model}：写 script.json 的 video_model；model 为空 = 跟随项目
- PUT  /api/series/<name>/video-model            body {model}：写回圣经制作参数「视频模型」（改之前备份到 _history/）
- POST /api/projects/<pid>/video-estimate        body {sids?}：要出几条、总秒数、按注册表单价估算的费用（花钱保护，任务 3.4）

切模型不让已出的视频过期（run.stale_report 的 switched），只影响之后出的视频；镜头板上标「模型已切换」。

出图模型（第四轮任务 1，2026-12-11），和视频模型一一对应：
- GET  /api/image-models                         出图注册表 + Key 配没配
- GET  /api/projects/<pid>/image-models          项目级、每镜、已出分镜图是哪个出图模型出的
- PUT  /api/projects/<pid>/image-model           body {model}：写 meta.image_model；空 = 恢复圣经「出图模型」
- PUT  /api/projects/<pid>/scenes/image-model    body {sids, model}：写 script.json 的 image_model；空 = 跟随项目
- PUT  /api/series/<name>/image-model            body {model}：写回圣经制作参数「出图模型」（改前备份到 _history/）
切出图模型不让已出的分镜图过期（run.stale_report 的 image_switched），镜头板标「出图模型已切换」。
网页上选的模型记 video_model_web，重新转换时保留（scripts/series.py convert），写稿规则和 lint 也跟着它走。
"""
from __future__ import annotations

import json
import pathlib
import shutil
import time

from flask import jsonify, request

import compilers  # scripts/ 已在 sys.path 里
import run as generator
import safe_paths
import series as S
from compilers import registry


def register(app, ctx: dict):
    validate_project = ctx["validate_project"]
    load_script = ctx["load_script"]
    has_key = ctx["has_key"]  # has_key(provider) → Key 配没配（server.py：Agnes 看 get_env，Seedance 看 config.json / 环境变量）
    provider_missing = ctx.get("provider_missing")  # provider → 缺什么配置的说明（HappyWan 还要 Workspace ID，第四轮任务 2）
    base = ctx["SKILL_DIR"] / "output"

    def series_dir(name: str) -> pathlib.Path | None:
        """和 series_routes.series_dir 同样的校验：名字合法、在 output/ 下、有设定圣经。"""
        import series_routes
        if not series_routes.NAME_RE.match(name or ""):
            return None
        d = (base / name).resolve()
        if d.parent != base.resolve() or not d.is_dir() or not any(".bak" not in x.name for x in d.glob("*设定圣经*.md")):
            return None
        return d
    project_busy = ctx.get("project_busy")

    def meta_path(p):
        return p / "meta.json"

    def read_json(path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def bible_model(meta: dict) -> str:
        """这一集所属系列的圣经「视频模型」（不是系列项目就是 agnes）。"""
        src = meta.get("source")
        if meta.get("series") and src and pathlib.Path(src).parent.parent.is_dir():
            try:
                cfg, _ = S.load_series(pathlib.Path(src).parent.parent)
                return registry.normalize(cfg.get("video_model")) or registry.DEFAULT
            except (Exception, SystemExit):
                pass
        return registry.DEFAULT

    def model_status(key: str) -> dict:
        """出片前的检查：没接入、没配 Key 的给出明确提示。"""
        spec = registry.MODELS[key]
        prov = registry.PROVIDERS.get(spec["provider"], {})
        if not spec["integrated"]:
            return {"ok": False, "why": f"{spec['label']} 还没接入，只能预览提示词"}
        if prov and not has_key(spec["provider"]):
            why = (provider_missing(spec["provider"]) if provider_missing else "") or f"还没配 {prov['label']} 的 API Key（设置页填写）"
            return {"ok": False, "why": why, "short": "未配 Key" if "API Key" in why else "未配置"}
        return {"ok": True, "why": ""}

    def bible_image_model(meta: dict) -> str:
        """这一集所属系列的圣经「出图模型」（不是系列项目就是 agnes-image）。"""
        src = meta.get("source")
        if meta.get("series") and src and pathlib.Path(src).parent.parent.is_dir():
            try:
                cfg, _ = S.load_series(pathlib.Path(src).parent.parent)
                return registry.image_normalize(cfg.get("image_model")) or registry.DEFAULT_IMAGE
            except (Exception, SystemExit):
                pass
        return registry.DEFAULT_IMAGE

    def image_status(key: str) -> dict:
        spec = registry.IMAGE_MODELS[key]
        prov = registry.PROVIDERS.get(spec["provider"], {})
        if not spec["integrated"]:
            return {"ok": False, "why": f"{spec['label']} 还没接入，只能预览提示词"}
        if prov and not has_key(spec["provider"]):
            return {"ok": False, "why": f"还没配 {prov['label']} 的 API Key（设置页填写）"}
        return {"ok": True, "why": ""}

    ctx_out = {"model_status": model_status, "image_status": image_status}

    @app.route("/api/image-models", methods=["GET"])
    def image_models():
        items = registry.image_public_list(has_key)
        for it in items:
            it["status"] = image_status(it["key"])
        return jsonify({"models": items, "default": registry.DEFAULT_IMAGE})

    @app.route("/api/projects/<pid>/image-models", methods=["GET"])
    def project_image_models(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        meta = read_json(meta_path(p), {})
        script = load_script(p) or {}
        man = read_json(p / "storyboard" / "manifest.json", {})
        shots = []
        for s in script.get("scenes", []):
            has_img = (p / "storyboard" / f"{s['id']}.png").exists()
            shots.append({"id": s["id"], "model": registry.image_normalize(s.get("image_model")) or "",
                          "web": bool(s.get("image_model_web")), "effective": compilers.image_model_of(p, s),
                          "image_by": generator.recorded_image_model(man.get(s["id"]) or {})[0] if has_img else None})
        return jsonify({"project": compilers.project_image_model(p), "project_web": bool(meta.get("image_model_web")),
                        "bible": bible_image_model(meta), "card": compilers.card_image_model(p), "shots": shots})

    @app.route("/api/projects/<pid>/image-model", methods=["PUT"])
    def project_image_model_put(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        raw = (request.get_json(force=True, silent=True) or {}).get("model") or ""
        key = registry.image_normalize(raw)
        if raw and not key:
            return jsonify({"error": f"不认识的出图模型：{raw}"}), 400
        meta = read_json(meta_path(p), {})
        if key:
            meta["image_model"], meta["image_model_web"] = key, True
        else:  # 恢复圣经的设置
            meta["image_model"] = bible_image_model(meta)
            meta.pop("image_model_web", None)
        meta_path(p).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return jsonify({"ok": True, "project": meta["image_model"], "status": image_status(meta["image_model"])})

    @app.route("/api/projects/<pid>/scenes/image-model", methods=["PUT"])
    def scenes_image_model_put(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        sids = body.get("sids") or []
        if not isinstance(sids, list) or not sids or not all(safe_paths.valid_sid(x) for x in sids):
            return jsonify({"error": "镜号列表不对（只能是 S01 这样）"}), 400
        raw = body.get("model") or ""
        key = registry.image_normalize(raw)
        if raw and not key:
            return jsonify({"error": f"不认识的出图模型：{raw}"}), 400
        if project_busy and project_busy(pid):
            return jsonify({"error": "项目正在出片，等这一批出完再改"}), 409
        sp = p / "script.json"
        script = read_json(sp, None)
        if not script:
            return jsonify({"error": "脚本不存在"}), 404
        changed = []
        for s in script.get("scenes", []):
            if s["id"] not in sids:
                continue
            if key:
                s["image_model"], s["image_model_web"] = key, True
            else:  # 跟随项目
                s.pop("image_model", None)
                s.pop("image_model_web", None)
            changed.append(s["id"])
        sp.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
        return jsonify({"ok": True, "changed": changed})

    @app.route("/api/series/<name>/image-model", methods=["PUT"])
    def series_image_model_put(name):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        raw = (request.get_json(force=True, silent=True) or {}).get("model") or ""
        key = registry.image_normalize(raw)
        if not key or key not in registry.IMAGE_WRITABLE:
            return jsonify({"error": f"不认识的出图模型：{raw}"}), 400
        bp = S.find_bible(d)
        text = bp.read_text(encoding="utf-8")
        try:
            new = S.set_param_text(text, "出图模型", key)
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400
        if new != text:
            h = bp.parent / "_history"  # 和改「视频模型」一样：先备份
            h.mkdir(exist_ok=True)
            shutil.copy2(bp, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{bp.name}")
            bp.write_text(new, encoding="utf-8")
        return jsonify({"ok": True, "model": key, "label": registry.image_label(key),
                        "note": "已写回圣经；角色卡、道具卡、场景卡马上按它出，各集项目在重新转换时更新（网页上单独给项目选过的不变）"})

    @app.route("/api/video-models", methods=["GET"])
    def video_models():
        items = registry.public_list(has_key)
        for it in items:
            it["status"] = model_status(it["key"])
        return jsonify({"models": items, "default": registry.DEFAULT, "usd_cny": registry.USD_CNY})

    @app.route("/api/projects/<pid>/video-models", methods=["GET"])
    def project_models(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        meta = read_json(meta_path(p), {})
        script = load_script(p) or {}
        shots = []
        for s in script.get("scenes", []):
            used = generator.recorded_video_model(p, s["id"])
            shots.append({"id": s["id"], "model": registry.normalize(s.get("video_model")) or "",
                          "web": bool(s.get("video_model_web")), "effective": compilers.model_of(p, s),
                          "video_by": used, "seconds": s.get("seconds")})
        return jsonify({"project": compilers.project_model(p), "project_web": bool(meta.get("video_model_web")),
                        "bible": bible_model(meta), "shots": shots, "resolution": meta.get("seedance_resolution") or ""})

    @app.route("/api/projects/<pid>/video-resolution", methods=["PUT"])
    def project_resolution_put(pid):
        """Seedance 出片分辨率（meta.seedance_resolution）：480p / 720p / 1080p，空 = 默认 720p。
        Flash 只有 480p/720p，选了 1080p 的 Flash 镜头按 720p 出。分辨率进请求体，改了算「视频模型或模式换了」。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        res = (request.get_json(force=True, silent=True) or {}).get("resolution") or ""
        if res and res not in registry.RES_PIXELS:
            return jsonify({"error": f"分辨率只能是 {' / '.join(registry.RES_PIXELS)}"}), 400
        meta = read_json(meta_path(p), {})
        if res:
            meta["seedance_resolution"] = res
        else:
            meta.pop("seedance_resolution", None)
        meta_path(p).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return jsonify({"ok": True, "resolution": res})

    @app.route("/api/projects/<pid>/video-model", methods=["PUT"])
    def project_model_put(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        raw = (request.get_json(force=True, silent=True) or {}).get("model") or ""
        key = registry.normalize(raw)
        if raw and not key:
            return jsonify({"error": f"不认识的模型：{raw}"}), 400
        meta = read_json(meta_path(p), {})
        if key:
            meta["video_model"], meta["video_model_web"] = key, True
        else:  # 恢复圣经的设置
            meta["video_model"] = bible_model(meta)
            meta.pop("video_model_web", None)
        meta_path(p).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return jsonify({"ok": True, "project": meta["video_model"], "status": model_status(meta["video_model"])})

    @app.route("/api/projects/<pid>/scenes/video-model", methods=["PUT"])
    def scenes_model_put(pid):
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        sids = body.get("sids") or []
        if not isinstance(sids, list) or not sids or not all(safe_paths.valid_sid(x) for x in sids):
            return jsonify({"error": "镜号列表不对（只能是 S01 这样）"}), 400
        raw = body.get("model") or ""
        key = registry.normalize(raw)
        if raw and not key:
            return jsonify({"error": f"不认识的模型：{raw}"}), 400
        if project_busy and project_busy(pid):
            return jsonify({"error": "项目正在出片，等这一批出完再改"}), 409
        sp = p / "script.json"
        script = read_json(sp, None)
        if not script:
            return jsonify({"error": "脚本不存在"}), 404
        changed = []
        for s in script.get("scenes", []):
            if s["id"] not in sids:
                continue
            if key:
                s["video_model"], s["video_model_web"] = key, True
            else:  # 跟随项目
                s.pop("video_model", None)
                s.pop("video_model_web", None)
            changed.append(s["id"])
        sp.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
        return jsonify({"ok": True, "changed": changed})

    @app.route("/api/series/<name>/video-model", methods=["PUT"])
    def series_model_put(name):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        raw = (request.get_json(force=True, silent=True) or {}).get("model") or ""
        key = registry.normalize(raw)
        if not key or key not in registry.WRITABLE:
            return jsonify({"error": f"不认识的模型：{raw}"}), 400
        bp = S.find_bible(d)
        text = bp.read_text(encoding="utf-8")
        try:
            new = S.set_param_text(text, "视频模型", key)
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400
        if new != text:
            h = bp.parent / "_history"  # 和系列页其他改圣经的地方一样：先备份
            h.mkdir(exist_ok=True)
            shutil.copy2(bp, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{bp.name}")
            bp.write_text(new, encoding="utf-8")
        return jsonify({"ok": True, "model": key, "label": registry.label(key),
                        "note": "已写回圣经；各集项目在重新转换时更新（网页上单独给项目选过的不变）"})

    @app.route("/api/projects/<pid>/video-estimate", methods=["POST"])
    def video_estimate(pid):
        """花钱保护：要出几条、总秒数、估算费用。body {sids: 可选，不给 = 所有还没出视频或已过期的}。"""
        p = validate_project(pid)
        if not p:
            return jsonify({"error": "项目不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        script = load_script(p) or {}
        sids = body.get("sids")
        if sids is not None and (not isinstance(sids, list) or not all(safe_paths.valid_sid(x) for x in sids)):
            return jsonify({"error": "镜号列表不对"}), 400
        return jsonify(estimate_for(p, script, sids))

    def estimate_for(p, script, sids=None) -> dict:
        rows, by_model = [], {}
        for s in script.get("scenes", []):
            if sids is not None and s["id"] not in sids:
                continue
            if sids is None and (p / "videos" / f"{s['id']}.mp4").exists():
                continue  # 批量只出没出过的（和批量出片的跳过规则一致）
            key = compilers.model_of(p, s)
            sec = int(s.get("seconds") or 5)
            lo, hi = registry.seconds_range(key)
            sec = min(hi, max(lo, sec))
            res = read_json(meta_path(p), {}).get("seedance_resolution")
            est = registry.estimate(key, sec, res if res in registry.MODELS[key].get("resolutions", ()) else None)
            rows.append({"id": s["id"], "model": key, "label": registry.label(key), "seconds": sec,
                         "cny": est["cny"] if est else None, "usd": est["usd"] if est else None})
            m = by_model.setdefault(key, {"label": registry.label(key), "n": 0, "seconds": 0, "cny": 0.0, "usd": 0.0,
                                          "priced": bool(est), "status": model_status(key)})
            m["n"] += 1
            m["seconds"] += sec
            if est:
                m["cny"] = round(m["cny"] + est["cny"], 2)
                m["usd"] = round(m["usd"] + est["usd"], 3)
        total = {"n": len(rows), "seconds": sum(r["seconds"] for r in rows),
                 "cny": round(sum(r["cny"] or 0 for r in rows), 2), "usd": round(sum(r["usd"] or 0 for r in rows), 3)}
        return {"rows": rows, "by_model": by_model, "total": total, "paid": any(m["priced"] for m in by_model.values()),
                "note": "按注册表单价估算（token = 宽×高×24×秒÷1024，单价为第三方汇总，待核实），以控制台账单为准"}

    ctx_out["estimate_for"] = estimate_for

    @app.route("/api/series/<name>/video-estimate", methods=["POST"])
    def series_video_estimate(name):
        """系列批量视频前的估价：body {episodes: [集号]}，每集按项目里还没出视频的镜头算（没转换的集算 0）。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        eps = (request.get_json(force=True, silent=True) or {}).get("episodes") or []
        try:
            eps = [int(x) for x in eps]
        except (TypeError, ValueError):
            return jsonify({"error": "集号要是数字"}), 400
        cfg, _ = S.load_series(d)
        total = {"n": 0, "seconds": 0, "cny": 0.0, "usd": 0.0}
        by_model, per_ep = {}, []
        for ep in eps:
            p = S.WORKSPACE_OUTPUT / f"{cfg.get('project_prefix', 'series')}_ep{ep:02d}"
            script = read_json(p / "script.json", None)
            if not script:
                per_ep.append({"ep": ep, "n": 0, "note": "还没转换"})
                continue
            r = estimate_for(p, script)
            per_ep.append({"ep": ep, **r["total"]})
            for k in ("n", "seconds"):
                total[k] += r["total"][k]
            total["cny"] = round(total["cny"] + r["total"]["cny"], 2)
            total["usd"] = round(total["usd"] + r["total"]["usd"], 3)
            for k, m in r["by_model"].items():
                b = by_model.setdefault(k, {**m, "n": 0, "seconds": 0, "cny": 0.0, "usd": 0.0})
                b["n"] += m["n"]; b["seconds"] += m["seconds"]
                b["cny"] = round(b["cny"] + m["cny"], 2); b["usd"] = round(b["usd"] + m["usd"], 3)
        return jsonify({"total": total, "by_model": by_model, "episodes": per_ep,
                        "paid": any(m["priced"] for m in by_model.values()),
                        "note": "按注册表单价估算（待核实），以控制台账单为准"})

    # ---------------- 同一集按另一个模型另存变体稿（第二轮任务 4.2，scripts/variants.py） ----------------
    def _variant_args(name, ep):
        d = series_dir(name)
        if not d:
            return None, None, (jsonify({"error": "剧集不存在"}), 404)
        body = request.get_json(force=True, silent=True) or {}
        key = registry.normalize(body.get("model") or request.args.get("model") or "seedance")
        if not key or key == "agnes":
            return None, None, (jsonify({"error": "变体只给 Agnes 以外的模型做"}), 400)
        return d, key, None

    def _kind():
        k = (request.get_json(force=True, silent=True) or {}).get("kind") or request.args.get("kind") or "copy"
        return k if k in ("copy", "rewrite") else "copy"

    @app.route("/api/series/<name>/episodes/<int:ep>/variant", methods=["GET"])
    def variant_get(name, ep):
        import variants as V
        d, key, err = _variant_args(name, ep)
        if err:
            return err
        cfg, _ = S.load_series(d)
        out = {"model": key, "label": registry.label(key)}
        for kind in V.KINDS:  # 两种变体（复制原稿 / 按规则重写）各自的状态
            name = V.variant_name(key, kind)
            pid = V.variant_project_id(cfg, ep, name)
            out[kind] = {**V.lint(d, ep, name), "file": V.variant_path(d, ep, name).name,
                         "project": pid if (S.WORKSPACE_OUTPUT / pid / "script.json").exists() else None}
        return jsonify(out)

    @app.route("/api/series/<name>/episodes/<int:ep>/variant/copy", methods=["POST"])
    def variant_copy(name, ep):
        import variants as V
        d, key, err = _variant_args(name, ep)
        if err:
            return err
        try:
            p = V.make_copy(d, ep, key, bool((request.get_json(force=True, silent=True) or {}).get("overwrite")))
        except FileExistsError as ex:
            return jsonify({"error": str(ex), "exists": True}), 409
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400
        return jsonify({"ok": True, "file": p.name, **V.lint(d, ep, key)})

    @app.route("/api/series/<name>/episodes/<int:ep>/variant/prompt", methods=["POST"])
    def variant_prompt(name, ep):
        import variants as V
        import prompt_builder as PB
        d, key, err = _variant_args(name, ep)
        if err:
            return err
        try:
            r = V.rewrite_prompt(d, ep, key, request.get_json(force=True, silent=True) or {})
        except PB.PromptError as ex:
            return jsonify({"error": str(ex)}), 400
        return jsonify({"prompt": r["prompt"], "chars": r["chars"], "warnings": r["warnings"]})

    @app.route("/api/series/<name>/episodes/<int:ep>/variant", methods=["PUT"])
    def variant_put(name, ep):
        import variants as V
        d, key, err = _variant_args(name, ep)
        if err:
            return err
        text = (request.get_json(force=True, silent=True) or {}).get("text") or ""
        if "### S" not in text:
            return jsonify({"error": "没认出镜头稿（要有「### S01」这样的镜头）"}), 400
        try:
            import drafts as DR  # AI 原始输出原样留一份（第三轮任务 5）
            DR.save_raw(d, ep, text, "粘贴·变体重写", f"v:{V.variant_name(key, 'rewrite')}")
            return jsonify({"ok": True, **V.save(d, ep, key, text)})
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400

    @app.route("/api/series/<name>/episodes/<int:ep>/variant/convert", methods=["POST"])
    def variant_convert(name, ep):
        import contextlib
        import io
        import variants as V
        d, key, err = _variant_args(name, ep)
        if err:
            return err
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                r = V.convert(d, ep, V.variant_name(key, _kind()))
        except (ValueError, SystemExit) as ex:
            return jsonify({"error": str(ex), "log": buf.getvalue()}), 400
        return jsonify({"ok": True, **r, "log": buf.getvalue()})

    return ctx_out
