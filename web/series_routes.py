# -*- coding: utf-8 -*-
"""网页「剧集」页的接口（public/series.html）。系列剧流水线本体在 scripts/series.py。

一部剧 = output/<剧名>/ 目录：设定圣经（必需）、分集梗概、提示词谱（可选）、episodes/、characters/、items/。
每一集按「镜头稿（梗概直接写成镜头展开稿）→ 检查 → 转换成项目」推进（2026-12-06 起连续剧也是一步，
不再有单集剧本）；写稿由用户把网页组装好的提示词复制给任意网页版 AI，再把结果粘贴回来。

由 server.py 调用 register(app, ctx) 注册。
"""
from __future__ import annotations

import contextlib
import io
import json
import pathlib
import re
import shutil
import time
import uuid

from flask import Response, jsonify, request, send_file

import series as S  # scripts/ 已在 sys.path 里
import layered as L
import prompt_builder as PB
import synopsis as SY
import safe_paths  # 第二轮任务 1.5：路径参数校验

NAME_RE = re.compile(r"^[^\\/:*?\"<>|.\s][^\\/:*?\"<>|]{0,39}$")
FILE_KINDS = {"bible": "设定圣经", "synopsis": "分集梗概", "prompts": "提示词谱"}
IDEAS_FILE = "点子.md"  # 单元剧的「分集梗概」：每集一个点子，编号只是 ID
# 一键生成时，这几类警告也发回去让模型改（和错误一起）；其余警告留给人看
KEY_WARNINGS = ("低于 4.0", "少于 18","没写进 items", "单元剧目标", "不要引用别的集")


def register(app, ctx: dict):
    SKILL_DIR: pathlib.Path = ctx["SKILL_DIR"]
    PUBLIC_DIR: pathlib.Path = ctx["PUBLIC_DIR"]
    jobs: dict = ctx["jobs"]
    start_job_thread = ctx["start_job_thread"]
    BASE = SKILL_DIR / "output"
    DOCS = SKILL_DIR / "docs"
    gen_jobs: dict = {}  # (剧名, 集号) → 一键生成镜头稿的 job_id，页面刷新后接着看进度

    # ---------------- 工具 ----------------
    def is_series(d: pathlib.Path) -> bool:
        return d.is_dir() and any(".bak" not in p.name for p in d.glob("*设定圣经*.md"))

    def series_dir(name: str) -> pathlib.Path | None:
        if not NAME_RE.match(name or ""):
            return None
        d = (BASE / name).resolve()
        if d.parent != BASE.resolve() or not is_series(d):
            return None
        return d

    def kind_files(d: pathlib.Path, kind: str) -> list[pathlib.Path]:
        if kind == "prompts":
            p = d / "提示词谱.md"
            return [p] if p.exists() else []
        files = sorted(p for p in d.glob(f"*{FILE_KINDS[kind]}*.md") if ".bak" not in p.name)
        if kind == "synopsis" and (d / IDEAS_FILE).exists():  # 单元剧用「点子.md」代替分集梗概，格式相同
            files.append(d / IDEAS_FILE)
        return files

    def anthology(d: pathlib.Path) -> bool:
        try:
            return S.is_anthology(S.load_series(d)[0])
        except SystemExit:
            return False

    def prompt_template(d: pathlib.Path) -> pathlib.Path:
        return DOCS / ("提示词谱模板_单元剧.md" if anthology(d) else "提示词谱模板.md")

    char_ref = S.char_ref  # 用户自己提供的角色参考图（characters/refs/C01.png）：出卡时以它为准

    def backup(path: pathlib.Path):
        """改文件前先备份到 _history/（不删任何文件）。"""
        if path.exists():
            h = path.parent / "_history"
            h.mkdir(exist_ok=True)
            shutil.copy2(path, h / f"{time.strftime('%Y%m%d_%H%M%S')}_{path.name}")

    def file_url(name: str, path: pathlib.Path, d: pathlib.Path) -> str:
        rel = path.relative_to(d).as_posix()
        return f"/api/series-files/{name}/{rel}?v={int(path.stat().st_mtime)}"

    def parse_synopsis(d: pathlib.Path) -> list[dict]:
        """分集梗概：每集以「### 第N集：标题」开头；第一个分集之前的内容是这一卷的概要（scripts/synopsis.py）。"""
        return SY.parse(d)

    def ep_path(d: pathlib.Path, ep: int) -> pathlib.Path:
        """本集镜头稿（镜头展开稿）。连续剧和单元剧一样一步写成，没有单独的单集剧本（用户 2026-12-06）。"""
        return d / "episodes" / f"ep{ep:02d}.md"

    def lint_report(d: pathlib.Path, ep: int) -> dict | None:
        if not ep_path(d, ep).exists():
            return None
        try:
            e = S.Episode(d, ep)
        except SystemExit as ex:
            return {"errors": [str(ex)], "warnings": [], "stats": ""}
        S.lint(e)
        return {"errors": e.errors, "warnings": e.warnings, "stats": S.stats(e)}

    def project_status(cfg: dict, ep: int) -> dict:
        pid = f"{cfg.get('project_prefix', 'series')}_ep{ep:02d}"
        p = S.WORKSPACE_OUTPUT / pid
        out = {"id": pid, "exists": (p / "script.json").exists()}
        if out["exists"]:
            try:
                scenes = json.loads((p / "script.json").read_text(encoding="utf-8")).get("scenes", [])
            except Exception:
                scenes = []
            ids = [s["id"] for s in scenes]
            out.update(scenes=len(ids),
                       storyboards=sum((p / "storyboard" / f"{i}.png").exists() for i in ids),
                       videos=sum((p / "videos" / f"{i}.mp4").exists() for i in ids))
        return out

    def card_list(name: str, d: pathlib.Path, sub: str, entries: list[dict]) -> list[dict]:
        mp = d / sub / "manifest.json"
        man = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
        out = []
        for x in entries:
            imgs = [pathlib.Path(p) for p in (man.get(x["id"]) or {}).get("images", [])]
            imgs = [p for p in imgs if p.exists()]
            order = {"sheet": 0, "full": 1, "close": 2, "expr": 3}
            imgs.sort(key=lambda p: order.get(p.stem.split("_")[-1], 9))
            out.append({**x, "images": [{"kind": p.stem.split("_")[-1], "url": file_url(name, p, d)} for p in imgs]})
        return out

    # ---------------- 页面 ----------------
    @app.route("/series.html")
    def series_page():
        data = (PUBLIC_DIR / "series.html").read_bytes()
        resp = Response(data, mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp

    @app.route("/pipeline.html")
    def pipeline_page():
        """制作流程图（public/pipeline.html）：十站流水线，每站喂什么提示词、产出什么文件、过什么检查。"""
        data = (PUBLIC_DIR / "pipeline.html").read_bytes()
        resp = Response(data, mimetype="text/html; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp

    @app.route("/api/series-files/<name>/<path:fp>")
    def series_file(name, fp):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        target = (d / fp).resolve()
        if not safe_paths.inside(d, target) or not target.is_file():
            return jsonify({"error": "文件不存在"}), 404
        return send_file(target)

    # ---------------- 剧集 ----------------
    @app.route("/api/series", methods=["GET"])
    def series_list():
        out = []
        if BASE.exists():
            for d in sorted(BASE.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not is_series(d):
                    continue
                rep = S.check_bible(d)
                eps = parse_synopsis(d)
                done = sum(1 for e in eps if ep_path(d, e["ep"]).exists())
                out.append({"name": d.name, "title": rep["params"].get("title", d.name), "ok": rep["ok"],
                            "kind": rep["params"].get("kind", "serial"),
                            "errors": len(rep["errors"]), "warnings": len(rep["warnings"]),
                            "stats": rep.get("stats", {}), "episodes": len(eps), "episodes_written": done})
        return jsonify({"series": out})

    @app.route("/api/series", methods=["POST"])
    def series_create():
        body = request.get_json(force=True, silent=True) or {}
        name = (body.get("name") or "").strip()
        if not NAME_RE.match(name):
            return jsonify({"error": "剧名不能为空，不能含 / \\ : * ? \" < > | 和空格，最多 40 个字"}), 400
        d = BASE / name
        if d.exists():
            return jsonify({"error": f"已经有「{name}」这部剧了"}), 400
        bible = (body.get("bible") or "").strip()
        if not bible:
            return jsonify({"error": "设定圣经不能为空"}), 400
        d.mkdir(parents=True)
        (d / "episodes").mkdir()
        (d / f"《{name}》设定圣经.md").write_text(bible + "\n", encoding="utf-8")
        if (body.get("synopsis") or "").strip():
            syn_name = IDEAS_FILE if S.is_anthology(S.parse_params(bible)) else f"《{name}》分集梗概.md"
            (d / syn_name).write_text(body["synopsis"].strip() + "\n", encoding="utf-8")
        if (body.get("prompts") or "").strip():
            (d / "提示词谱.md").write_text(body["prompts"].strip() + "\n", encoding="utf-8")
        return jsonify({"name": name, "check": S.check_bible(d)}), 201

    @app.route("/api/series/<name>", methods=["GET"])
    def series_get(name):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        rep = S.check_bible(d)
        try:
            cfg, bible = S.load_series(d)
        except SystemExit as ex:
            return jsonify({"name": name, "check": {**rep, "errors": rep["errors"] or [str(ex)]}})
        chars = []
        for c in bible.chars.values():
            ref = char_ref(d, c["id"])
            vr = voice_ref(d, c["id"])
            chars.append({"id": c["id"], "name": c["name"], "tier": c["tier_raw"], "aliases": c["aliases"][1:],
                          "visual": c["visual"], "voice": c["voice"],
                          "ref": file_url(name, ref, d) if ref else None,
                          "voice_ref": {"url": file_url(name, vr, d), "duration": round(audio_seconds(vr), 1),
                                        "auto": voice_auto(vr)} if vr else None})
        items = [{"id": i["id"], "name": i["name"], "form": i["form"], "mark": i["mark"]}
                 for i in bible.items.values()]
        scenes = [{"id": sid, "name": n, "form": bible.scenes[n], "mark": ""} for n, sid in bible.scene_ids.items()]
        eps = []
        for e in parse_synopsis(d):
            eps.append({"ep": e["ep"], "title": e["title"], "has_expansion": ep_path(d, e["ep"]).exists(),
                        "idea": e["text"], "project": project_status(cfg, e["ep"])})
        return jsonify({"name": name, "check": rep, "params": cfg,
                        "characters": card_list(name, d, "characters", chars),
                        "items": card_list(name, d, "items", items),
                        "scenes": card_list(name, d, "scenes", scenes), "episodes": eps,
                        "files": {k: [p.name for p in kind_files(d, k)] for k in FILE_KINDS}})

    @app.route("/api/series/<name>/file/<kind>", methods=["GET"])
    def series_file_get(name, kind):
        d = series_dir(name)
        if not d or kind not in FILE_KINDS:
            return jsonify({"error": "不存在"}), 404
        files = kind_files(d, kind)
        if not files and kind == "prompts":
            t = prompt_template(d).read_text(encoding="utf-8")
            return jsonify({"text": t, "file": None, "template": True})
        return jsonify({"text": files[0].read_text(encoding="utf-8") if files else "",
                        "file": files[0].name if files else None, "others": [p.name for p in files[1:]]})

    @app.route("/api/series/<name>/file/<kind>", methods=["PUT"])
    def series_file_put(name, kind):
        d = series_dir(name)
        if not d or kind not in FILE_KINDS:
            return jsonify({"error": "不存在"}), 404
        text = (request.get_json(force=True, silent=True) or {}).get("text", "")
        files = kind_files(d, kind)
        if files:
            path = files[0]
        elif kind == "prompts":
            path = d / "提示词谱.md"
        elif kind == "synopsis" and anthology(d):
            path = d / IDEAS_FILE
        else:
            path = d / f"《{name}》{FILE_KINDS[kind]}.md"
        backup(path)
        path.write_text(text.rstrip() + "\n", encoding="utf-8")
        return jsonify({"ok": True, "file": path.name, "check": S.check_bible(d)})

    @app.route("/api/series/<name>/batch", methods=["POST"])
    def series_batch(name):
        """批量分镜 / 批量视频（后台任务）：按集号逐集调用和项目页同一套生成逻辑，已有的分镜、视频跳过。
        stage：storyboard / videos / both（每集先分镜再视频）；episodes：集号列表，空 = 全部已转换的集。
        没转换的集、正被别的任务占用的集跳过；出视频前分镜不齐的集跳过；某集出错只记日志，接着跑下一集。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        stage = body.get("stage")
        if stage not in ("storyboard", "videos", "both"):
            return jsonify({"error": "stage 只能是 storyboard、videos 或 both"}), 400
        cfg, _ = S.load_series(d)
        eps = sorted({int(x) for x in (body.get("episodes") or []) if str(x).isdigit()})
        if not eps:
            eps = [e["ep"] for e in parse_synopsis(d) if project_status(cfg, e["ep"])["exists"]]
        if not eps:
            return jsonify({"error": "没有已转换的集"}), 400
        if any(j.get("task_type") == "series_batch" and j.get("series") == name
               and j.get("status") in ("pending", "running") for j in jobs.values()):
            return jsonify({"error": "这部剧已经有一个批量任务在跑"}), 409

        job_id = f"series_{uuid.uuid4().hex[:8]}_batch"
        jobs[job_id] = {"id": job_id, "project_id": f"series:{name}", "task_type": "series_batch", "series": name,
                        "status": "pending", "logs": [], "result": None, "created_at": time.time(),
                        "current_project": None}
        steps = ["storyboard", "videos"] if stage == "both" else [stage]
        label = {"storyboard": "分镜", "videos": "视频"}

        def _run():
            jobs[job_id]["status"] = "running"
            done, skipped, failed = [], [], []
            print(f"🚚 批量{'分镜+视频' if stage == 'both' else label[stage]}：第 {'、'.join(map(str, eps))} 集")
            for ep in eps:
                pid = project_status(cfg, ep)["id"]
                p = ctx["validate_project"](pid)
                script = ctx["load_script"](p) if p else None
                if not script:
                    print(f"⏭️ 第 {ep} 集还没转换，跳过")
                    skipped.append(ep)
                    continue
                if ctx["project_busy"](pid, exclude=job_id):
                    print(f"⏭️ 第 {ep} 集正在跑别的任务，跳过")
                    skipped.append(ep)
                    continue
                jobs[job_id]["current_project"] = pid
                print(f"\n━━ 第 {ep} 集（{pid}）━━")
                try:
                    for step in steps:
                        if step == "videos":
                            st = project_status(cfg, ep)
                            if st["storyboards"] < st["scenes"]:
                                print(f"⏭️ 分镜只有 {st['storyboards']}/{st['scenes']}，先补齐分镜再出视频，跳过本集")
                                skipped.append(ep)
                                break
                        ctx["reset_step"](p, step)
                        if step == "storyboard":
                            ctx["run_storyboard_all"](pid, p, script, print)
                        else:
                            ctx["run_videos_all"](p, script, job_id, print)
                    else:
                        done.append(ep)
                        print(f"✅ 第 {ep} 集完成")
                except Exception as ex:  # 一集出错不影响后面的集
                    failed.append(ep)
                    print(f"❌ 第 {ep} 集失败：{ex}")
                finally:
                    jobs[job_id]["current_project"] = None
            jobs[job_id]["result"] = {"done": done, "skipped": skipped, "failed": failed}
            jobs[job_id]["status"] = "failed" if failed and not done else "done"
            print(f"\n🏁 批量结束：完成 {len(done)} 集，跳过 {len(skipped)} 集，失败 {len(failed)} 集"
                  + (f"（失败：第 {'、'.join(map(str, failed))} 集）" if failed else ""))

        start_job_thread(job_id, _run)
        return jsonify({"job_id": job_id, "episodes": eps})

    @app.route("/api/series/<name>/cards", methods=["POST"])
    def series_cards(name):
        """出卡（后台任务）：only 为空 = 补齐所有缺的卡；redo = 先把这些 ID 的旧卡挪进 *_old/<时间>/ 再重出。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        rep = S.check_bible(d)
        if not rep["ok"]:
            return jsonify({"error": "圣经体检没通过，先改圣经"}), 400
        body = request.get_json(force=True, silent=True) or {}
        only = [x for x in (body.get("only") or []) if re.fullmatch(r"[CIL]\d{2,3}", x)] or None
        if body.get("redo") and only:
            ts = time.strftime("%Y%m%d_%H%M%S")
            for x in only:
                sub = {"C": "characters", "I": "items", "L": "scenes"}[x[0]]
                for f in (d / sub).glob(f"{x}*.png"):
                    if re.fullmatch(rf"{x}(_\w+)?\.png", f.name):
                        old = d / f"{sub}_old" / ts
                        old.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(f), str(old / f.name))
        job_id = f"series_{uuid.uuid4().hex[:8]}_cards"
        jobs[job_id] = {"id": job_id, "project_id": f"series:{name}", "task_type": "cards", "status": "pending",
                        "logs": [], "result": None, "created_at": time.time()}

        def _run():
            jobs[job_id]["status"] = "running"
            try:
                S.cards(d, only)
                jobs[job_id]["status"] = "done"
                print("✅ 卡片生成完成")
            except BaseException as ex:  # cards 失败时会 SystemExit
                jobs[job_id]["status"] = "failed"
                print(f"❌ {ex}")

        start_job_thread(job_id, _run)
        return jsonify({"job_id": job_id})

    # ---------------- 分集 ----------------
    def find_ep(d, ep):
        return next((e for e in parse_synopsis(d) if e["ep"] == ep), None)

    @app.route("/api/series/<name>/episodes/<int:ep>", methods=["GET"])
    def episode_get(name, ep):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        cfg, _ = S.load_series(d)
        syn = find_ep(d, ep)
        xp = ep_path(d, ep)
        shots = []
        if xp.exists():  # 镜头展开稿的人看版：镜号、秒数、机位、出场、台词
            try:
                e = S.Episode(d, ep)
                for s in e.shots:
                    shots.append({"id": s["id"], "seconds": s["seconds"], "camera": s["camera"],
                                  "location": s["location"],
                                  "people": [e.speaker_name(c) for c in s["characters"] + s["extras"]],
                                  "faces": [e.speaker_name(c) for c in s["faces"]],
                                  "lines": [{"type": l["type"], "name": l["name"], "emotion": l["emotion"],
                                             "text": l["text"]} for l in s["lines"]]})
            except SystemExit:
                pass
        return jsonify({"ep": ep, "title": syn["title"] if syn else "", "synopsis": syn["text"] if syn else "",
                        "kind": cfg.get("kind", "serial"), "shots": shots,
                        "gen_job": gen_jobs.get((name, ep)),
                        "expansion": xp.read_text(encoding="utf-8") if xp.exists() else "",
                        "lint": lint_report(d, ep), "project": project_status(cfg, ep),
                        "layers": None if S.is_anthology(cfg) else L.group_status(d, ep),
                        "skeleton_lint": L.lint_skeleton(d, ep) if L.skeleton_path(d, ep).exists() else None,
                        "prev": ep - 1 if find_ep(d, ep - 1) else None, "next": ep + 1 if find_ep(d, ep + 1) else None})

    PromptError = PB.PromptError

    def build_prompt(d: pathlib.Path, ep: int, stage: str, body: dict) -> str:
        """组装给 AI 的镜头稿提示词（scripts/prompt_builder.py）。body.mode：lean（默认，按梗概声明裁剪圣经）/ full（旧方式）。"""
        return PB.build(d, ep, body)["prompt"]

    @app.route("/api/series/<name>/episodes/<int:ep>/prompt", methods=["POST"])
    def episode_prompt(name, ep):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        try:
            r = PB.build(d, ep, body)
        except PromptError as ex:
            return jsonify({"error": str(ex)}), 400
        import drafts as DR  # 写稿对比（第三轮任务 5）：记下这次复制的提示词有多大、各层占多少，粘贴回来时挂到原始输出上
        DR.note_prompt(d, ep, "变体重写" if body.get("variant") else "一步写", r)
        return jsonify(r)

    # ---------------- 分层写：骨架 → 按场景填充（scripts/layered.py） ----------------
    @app.route("/api/series/<name>/episodes/<int:ep>/layer-prompt", methods=["POST"])
    def episode_layer_prompt(name, ep):
        """body：layer（skeleton / fill）、group（fill 用，从 1 起）、mode、include、exclude、revise。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        try:
            if body.get("layer") == "fill":
                r = L.fill_prompt(d, ep, int(body.get("group") or 1), body)
            else:
                r = L.skeleton_prompt(d, ep, body)
        except (PromptError, SystemExit) as ex:
            return jsonify({"error": str(ex)}), 400
        import drafts as DR
        DR.note_prompt(d, ep, "分层写·填充" if body.get("layer") == "fill" else "分层写·骨架", r)
        return jsonify(r)

    @app.route("/api/series/<name>/episodes/<int:ep>/skeleton", methods=["GET", "PUT"])
    def episode_skeleton(name, ep):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        sp = L.skeleton_path(d, ep)
        added = []
        if request.method == "PUT":
            text = (request.get_json(force=True, silent=True) or {}).get("text") or ""
            if not text.strip():
                return jsonify({"error": "内容是空的"}), 400
            import drafts as DR
            DR.save_raw(d, ep, text, "粘贴·分层写·骨架", "正式稿")  # AI 原始输出原样留一份（第三轮任务 5）
            L.save(sp, L.extract_markdown(text) if "```" in text else text)
            added = PB.check_missing(d, ep, "粘贴保存·骨架", layer="skeleton")
        return jsonify({"text": sp.read_text(encoding="utf-8") if sp.exists() else "",
                        "lint": L.lint_skeleton(d, ep) if sp.exists() else None,
                        "layers": L.group_status(d, ep), "context_added": added})

    @app.route("/api/series/<name>/episodes/<int:ep>/fill", methods=["PUT"])
    def episode_fill(name, ep):
        """粘贴某一组（或几组）的填充结果：按镜号合并进完整镜头稿，骨架字段以骨架为准。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        sp, fp = L.skeleton_path(d, ep), L.full_path(d, ep)
        if not sp.exists():
            return jsonify({"error": "还没有骨架"}), 400
        text = (request.get_json(force=True, silent=True) or {}).get("text") or ""
        import drafts as DR
        DR.save_raw(d, ep, text, "粘贴·分层写·填充", "正式稿")
        text = L.extract_markdown(text) if "```" in text else text
        merged, filled = L.merge(sp.read_text(encoding="utf-8"), text, fp.read_text(encoding="utf-8") if fp.exists() else "")
        if not filled:
            return jsonify({"error": "没认出镜头块（每镜要以「### S01」开头，镜号要在骨架里）"}), 400
        L.save(fp, merged)
        added = PB.check_missing(d, ep, "粘贴保存·填充")
        return jsonify({"ok": True, "filled": filled, "lint": lint_report(d, ep), "layers": L.group_status(d, ep),
                        "context_added": added})

    # ---------------- 系列层依赖（任务阶段 7）：圣经、镜头稿、卡片变了 → 哪些集要重新转换 ----------------
    @app.route("/api/series/<name>/deps", methods=["GET"])
    def series_deps(name):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        import deps
        try:
            return jsonify({str(k): v for k, v in deps.series_report(d).items()})
        except SystemExit as ex:
            return jsonify({"error": str(ex)}), 400

    # ---------------- 梗概声明字段：检查、补字段（scripts/synopsis.py） ----------------
    @app.route("/api/series/<name>/synopsis/check", methods=["GET"])
    def synopsis_check(name):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        cfg, bible = S.load_series(d)
        return jsonify(SY.lint_all(d, bible, S.is_anthology(cfg)))

    @app.route("/api/series/<name>/synopsis/backfill-prompt", methods=["POST"])
    def synopsis_backfill_prompt(name):
        """旧梗概一次性补字段的提示词：贴给网页 AI，补完人审，再用 backfill-apply 合并（程序不自己猜）。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        _, bible = S.load_series(d)
        eps = [int(x) for x in ((request.get_json(force=True, silent=True) or {}).get("episodes") or []) if str(x).isdigit()]
        p = SY.backfill_prompt(d, bible, eps or None)
        return jsonify({"prompt": p, "chars": len(p)})

    @app.route("/api/series/<name>/synopsis/backfill-apply", methods=["POST"])
    def synopsis_backfill_apply(name):
        """body: {text: AI 的回复, dry_run}。dry_run 只返回会改哪些集；合并前梗概备份到 _history/。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        r = SY.apply_backfill(d, body.get("text") or "", bool(body.get("dry_run")))
        if not r["fields"]:
            return jsonify({"error": "没找到「### 第N集」和声明字段，检查粘贴的内容"}), 400
        cfg, bible = S.load_series(d)
        r["check"] = SY.lint_all(d, bible, S.is_anthology(cfg))
        return jsonify(r)

    # ---------------- 单元剧：新短片、一键生成镜头稿 ----------------
    @app.route("/api/series/<name>/ideas", methods=["POST"])
    def idea_add(name):
        """新短片：往点子.md 末尾追加「### 第N集：标题」+ 点子，N = 现有最大编号 + 1。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        title, idea = (body.get("title") or "").strip(), (body.get("idea") or "").strip()
        if not title or not idea:
            return jsonify({"error": "标题和点子都要写"}), 400
        if "\n" in title or "#" in title:
            return jsonify({"error": "标题写一行，不要带 #"}), 400
        ep = max([e["ep"] for e in parse_synopsis(d)] or [0]) + 1
        path = d / IDEAS_FILE
        old = path.read_text(encoding="utf-8").rstrip() if path.exists() else "# 点子\n\n每集以「### 第N集：标题」开头，N 只是编号，不代表顺序。"
        backup(path)
        path.write_text(f"{old}\n\n### 第{ep}集：{title}\n{idea}\n", encoding="utf-8")
        return jsonify({"ep": ep}), 201

    def extract_markdown(text: str) -> str:
        """AI 回复里取出 ```markdown 代码块；没有代码块就整段用。"""
        m = re.search(r"```(?:markdown|md)?[ \t]*\n(.*?)```", text, re.S)
        return (m.group(1) if m else text).strip()

    @app.route("/api/series/<name>/episodes/<int:ep>/generate", methods=["POST"])
    def episode_generate(name, ep):
        """一键生成镜头稿（后台任务，agnes-3.0-flash）。旧稿先备份到 _history/。
        单元剧：一步写全 → 检查 → 回喂两轮。
        连续剧：分层（scripts/layered.py）。body.steps：["skeleton"] / ["fill"] / 两个都要（默认）；body.groups：只重填这几组。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        if not anthology(d):
            steps = [s for s in (body.get("steps") or ["skeleton", "fill"]) if s in ("skeleton", "fill")]
            if not steps:
                return jsonify({"error": "steps 只能是 skeleton、fill"}), 400
            if steps == ["fill"] and not L.skeleton_path(d, ep).exists():
                return jsonify({"error": "还没有骨架，先写骨架"}), 400
            running = gen_jobs.get((name, ep))
            if running and jobs.get(running, {}).get("status") in ("pending", "running"):
                return jsonify({"job_id": running})
            job_id = f"series_{uuid.uuid4().hex[:8]}_draft"
            jobs[job_id] = {"id": job_id, "project_id": f"series:{name}", "task_type": "draft", "status": "pending",
                            "logs": [], "result": None, "created_at": time.time()}
            gen_jobs[(name, ep)] = job_id
            only = [int(x) for x in (body.get("groups") or []) if str(x).isdigit()]
            opts = {k: body[k] for k in ("mode", "include", "exclude") if k in body}

            def _run_layered():
                jobs[job_id]["status"] = "running"
                try:
                    import drafts as DR
                    rec = DR.RunLog(d, ep, "一键分层写")  # 写稿对比（第三轮任务 5）
                    rep = L.run(S._client(), d, ep, steps, only or None, opts, log=print, rec=rec)
                    rec.done(rep)
                    jobs[job_id]["status"] = "done"
                    print("✅ 已保存" + ("，还有错误要手动改" if rep.get("errors") else ""))
                except BaseException as ex:
                    jobs[job_id]["status"] = "failed"
                    print(f"❌ {ex}")

            start_job_thread(job_id, _run_layered)
            return jsonify({"job_id": job_id})
        try:
            prompt = build_prompt(d, ep, "draft", {})
        except PromptError as ex:
            return jsonify({"error": str(ex)}), 400
        running = gen_jobs.get((name, ep))
        if running and jobs.get(running, {}).get("status") in ("pending", "running"):
            return jsonify({"job_id": running})
        xp = ep_path(d, ep)
        job_id = f"series_{uuid.uuid4().hex[:8]}_draft"
        jobs[job_id] = {"id": job_id, "project_id": f"series:{name}", "task_type": "draft", "status": "pending",
                        "logs": [], "result": None, "created_at": time.time()}
        gen_jobs[(name, ep)] = job_id

        def save(text: str) -> dict:
            xp.parent.mkdir(exist_ok=True)
            backup(xp)
            xp.write_text(S.canonicalize(text).strip() + "\n", encoding="utf-8")
            return lint_report(d, ep) or {"errors": ["保存失败"], "warnings": []}

        def shot_targets() -> list[str]:
            """按镜头算出具体要写多少字。模型听不懂「每秒 4.5–5.0 字」，给它每镜的目标字数才会补
            （2026-12-02 实测：只给警告时，它把秒数缩短了，台词还是每秒 1.6 字）。"""
            try:
                e = S.Episode(d, ep)
            except SystemExit:
                return []
            out = []
            for s in e.shots:
                talk = s["seconds"] - s["silence"]
                have = sum(S.clean_len(l["text"]) for l in s["lines"])
                mot = S.clean_len(s["motion"].replace(S.MOTION_TAIL, ""))
                need = []
                if s["lines"] and talk > 0 and have / talk < 4.0:
                    need.append(f"台词要 {round(talk * 4.5)}–{round(talk * 5)} 字，现在只有 {have} 字")
                if s["seconds"] and mot / s["seconds"] < 25:
                    need.append(f"motion 要不少于 {s['seconds'] * 25} 字，现在只有 {mot} 字")
                if need:
                    win = f"，其中 {s['silence']:g} 秒音效窗口" if s["silence"] else ""
                    out.append(f"- {s['id']}（{s['seconds']} 秒{win}）：" + "；".join(need))
            return out

        def _run():
            jobs[job_id]["status"] = "running"
            import drafts as DR
            rec = DR.RunLog(d, ep, "一键一步写")  # 写稿对比（第三轮任务 5）：原始输出和每轮剩多少问题
            try:
                client = S._client()
                msgs = [{"role": "user", "content": prompt}]
                print(f"✍️ 正在请 agnes-3.0-flash 写镜头稿（提示词 {len(prompt)} 字）…")
                reply = client.chat(msgs, max_tokens=32000)
                try:
                    rec.raw(reply, "", "初稿", PB.build(d, ep, {}))
                except Exception:  # noqa: BLE001  记录失败不影响写稿
                    pass
                rep = save(extract_markdown(reply))
                rec.round("", 0, rep, [m for m in rep["warnings"] if any(k in m for k in KEY_WARNINGS)])
                print(f"📋 初稿：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
                # 闭环（任务阶段 1 第 4 条）：用了没带进上下文的圣经条目 → 记进 include，带上它们重写一次
                added = PB.check_missing(d, ep, "一键生成")
                if added:
                    print(f"🧩 镜头稿用了提示词里没带的圣经条目：{'、'.join(added)}；补进上下文重写一次…")
                    msgs = [{"role": "user", "content": build_prompt(d, ep, "draft", {})}]
                    reply = client.chat(msgs, max_tokens=32000)
                    rec.raw(reply, "", "补圣经后重写", PB.build(d, ep, {}))
                    rep = save(extract_markdown(reply))
                    print(f"📋 重写后：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
                # 错误和关键警告发回去改，最多两轮。模型写的台词普遍偏少、motion 偏短，要给出每镜的具体字数
                for rnd in (1, 2):
                    key_warn = [m for m in rep["warnings"] if any(k in m for k in KEY_WARNINGS)]
                    if not rep["errors"] and not key_warn:
                        break
                    print(f"🔧 第 {rnd} 轮修改：{len(rep['errors'])} 个错误、{len(key_warn)} 条关键警告发回去…")
                    fb = ["程序检查了你的镜头稿，请逐条改好，输出改好的完整镜头稿"
                          "（同样放在一个 ```markdown 代码块里，代码块外面不要写任何东西）。剧情、结尾和镜头顺序不要改。"]
                    if rep["errors"]:
                        fb.append("【错误，必须改】\n" + "\n".join("- " + m for m in rep["errors"]))
                    targets = shot_targets()
                    if targets:
                        fb.append("【每镜要写够的字数（不含标点），不要靠缩短 seconds 来凑】\n" + "\n".join(targets)
                                  + "\n台词补法：让画面里的角色多说几句——斗嘴、撒娇、嘴硬、吐槽，口语短句，有态度，不播报画面。"
                                    "\nmotion 补法：每 2 秒写清谁、对什么、怎么动、引出下一拍什么，加上声音。")
                    other = [m for m in key_warn if "低于 4.0" not in m and "少于 25" not in m]
                    if other:
                        fb.append("【警告，也要改】\n" + "\n".join("- " + m for m in other))
                    msgs += [{"role": "assistant", "content": reply}, {"role": "user", "content": "\n\n".join(fb)}]
                    reply = client.chat(msgs, max_tokens=32000)
                    rec.raw(reply, "", f"回喂第 {rnd} 轮")
                    rep = save(extract_markdown(reply))
                    rec.round("", rnd, rep, [m for m in rep["warnings"] if any(k in m for k in KEY_WARNINGS)])
                    print(f"📋 改后：{rep.get('stats', '')}；{len(rep['errors'])} 个错误，{len(rep['warnings'])} 条警告")
                rec.done(rep)
                jobs[job_id]["status"] = "done"
                print("✅ 镜头稿已保存" + ("，还有错误要手动改" if rep["errors"] else ""))
            except BaseException as ex:
                jobs[job_id]["status"] = "failed"
                print(f"❌ {ex}")

        start_job_thread(job_id, _run)
        return jsonify({"job_id": job_id})

    # ---------------- 角色参考图：用户自己提供的正面图，出卡时以它为准 ----------------
    @app.route("/api/series/<name>/characters/<cid>/ref", methods=["PUT"])
    def char_ref_put(name, cid):
        """body: {data: "data:image/png;base64,..."}。存成 characters/refs/<cid>.<扩展名>，替换旧的（旧的进 _history/）。"""
        d = series_dir(name)
        if not d or not re.fullmatch(r"C\d{2,3}", cid):
            return jsonify({"error": "不存在"}), 404
        m = re.match(r"data:image/(png|jpe?g|webp);base64,(.+)", (request.get_json(force=True, silent=True) or {}).get("data", ""), re.S)
        if not m:
            return jsonify({"error": "只支持 PNG、JPG、WEBP 图片"}), 400
        import base64
        raw = base64.b64decode(m.group(2))
        if len(raw) > 15 * 1024 * 1024:
            return jsonify({"error": "图片太大（最多 15MB）"}), 400
        old = char_ref(d, cid)
        if old:
            backup(old)
            old.unlink()
        ext = {"jpeg": ".jpg", "jpg": ".jpg"}.get(m.group(1), "." + m.group(1))
        out = d / "characters" / "refs" / f"{cid}{ext}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        return jsonify({"ok": True, "url": file_url(name, out, d)})

    @app.route("/api/series/<name>/characters/<cid>/ref", methods=["DELETE"])
    def char_ref_delete(name, cid):
        d = series_dir(name)
        if not d or not re.fullmatch(r"C\d{2,3}", cid):
            return jsonify({"error": "不存在"}), 404
        old = char_ref(d, cid)
        if old:
            backup(old)
            old.unlink()
        return jsonify({"ok": True})

    # ---------------- 角色参考音：reference 模式出视频时挂上，固定角色音色（2026-12-03） ----------------
    # 存在 characters/voices/<cid>.mp3，全剧共用；出视频时直接读这里（run.project_voice_refs），换了马上生效。
    # Agnes 限制：参考音频合计 2–12 秒，所以单段也限制在 2–12 秒。
    def voice_ref(d: pathlib.Path, cid: str) -> pathlib.Path | None:
        p = d / "characters" / "voices" / f"{cid}.mp3"
        return p if p.exists() else None

    def voice_auto(vr: pathlib.Path) -> str | None:
        """参考音是出片后自动截的：返回「第1集 S03」这样的来源，手动上传 / 截取的返回 None。"""
        import run as R
        src = R.voice_auto_source(vr)
        if not src:
            return None
        m = re.search(r"_ep(\d+)", src.get("project") or "")
        return f"{'第' + str(int(m.group(1))) + '集 ' if m else ''}{src.get('sid') or ''}".strip()

    def audio_seconds(p: pathlib.Path) -> float:
        import subprocess
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                           capture_output=True, text=True)
        try:
            return float(r.stdout.strip())
        except ValueError:
            return 0.0

    def to_voice_mp3(src: pathlib.Path, dst: pathlib.Path, start: float | None = None, end: float | None = None) -> str:
        """转成单声道 mp3（可截取一段）；返回错误说明，成功返回空串。"""
        import subprocess
        cmd = ["ffmpeg", "-y", "-v", "error"]
        if start is not None:
            cmd += ["-ss", f"{start:.2f}", "-to", f"{end:.2f}"]
        cmd += ["-i", str(src), "-vn", "-ac", "1", "-ar", "44100", "-b:a", "128k", str(dst)]
        dst.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode or not dst.exists():
            return f"音频转码失败：{r.stderr[-200:]}"
        sec = audio_seconds(dst)
        if not 2.0 <= sec <= 12.05:
            dst.unlink(missing_ok=True)
            return f"参考音要 2–12 秒（现在 {sec:.1f} 秒）：Agnes 参考音频合计只收 2–12 秒"
        return ""

    def save_voice(d: pathlib.Path, cid: str, tmp: pathlib.Path) -> pathlib.Path:
        out = d / "characters" / "voices" / f"{cid}.mp3"
        if out.exists():
            backup(out)
        shutil.move(str(tmp), str(out))
        return out

    @app.route("/api/series/<name>/characters/<cid>/voice", methods=["PUT"])
    def char_voice_put(name, cid):
        """上传参考音。body: {data: "data:audio/...;base64,..."}，任意常见音频格式，转成 mp3 存起来（旧的进 _history/）。"""
        d = series_dir(name)
        if not d or not re.fullmatch(r"C\d{2,3}", cid):
            return jsonify({"error": "不存在"}), 404
        m = re.match(r"data:(?:audio|video)/[\w.+-]+;base64,(.+)", (request.get_json(force=True, silent=True) or {}).get("data", ""), re.S)
        if not m:
            return jsonify({"error": "只支持音频文件（mp3、wav、m4a 等）"}), 400
        import base64
        raw = base64.b64decode(m.group(1))
        if len(raw) > 20 * 1024 * 1024:
            return jsonify({"error": "文件太大（最多 20MB）"}), 400
        tmpd = d / "characters" / "voices" / "_tmp"
        tmpd.mkdir(parents=True, exist_ok=True)
        src = tmpd / f"{cid}_upload"
        src.write_bytes(raw)
        err = to_voice_mp3(src, tmpd / f"{cid}.mp3")
        src.unlink(missing_ok=True)
        if err:
            return jsonify({"error": err}), 400
        out = save_voice(d, cid, tmpd / f"{cid}.mp3")
        return jsonify({"ok": True, "url": file_url(name, out, d), "duration": round(audio_seconds(out), 1)})

    @app.route("/api/series/<name>/characters/<cid>/voice", methods=["DELETE"])
    def char_voice_delete(name, cid):
        d = series_dir(name)
        if not d or not re.fullmatch(r"C\d{2,3}", cid):
            return jsonify({"error": "不存在"}), 404
        old = voice_ref(d, cid)
        if old:
            backup(old)
            old.unlink()
        return jsonify({"ok": True})

    @app.route("/api/series/<name>/characters/<cid>/voice/clip", methods=["POST"])
    def char_voice_clip(name, cid):
        """从某集某镜的视频里截一段当参考音。body: {ep, sid, start, end, save}；save=false 只截出来试听。"""
        d = series_dir(name)
        if not d or not re.fullmatch(r"C\d{2,3}", cid):
            return jsonify({"error": "不存在"}), 404
        b = request.get_json(force=True, silent=True) or {}
        try:
            ep, start, end = int(b.get("ep")), float(b.get("start")), float(b.get("end"))
        except (TypeError, ValueError):
            return jsonify({"error": "集号、开始、结束秒数要填数字"}), 400
        sid = str(b.get("sid") or "")
        if not re.fullmatch(r"S\d{2,3}", sid) or end <= start:
            return jsonify({"error": "镜号或时间不对（结束要比开始晚）"}), 400
        cfg, _ = S.load_series(d)
        src = S.WORKSPACE_OUTPUT / project_status(cfg, ep)["id"] / "videos" / f"{sid}.mp4"
        if not src.exists():
            return jsonify({"error": f"第 {ep} 集 {sid} 还没有视频"}), 400
        tmpd = d / "characters" / "voices" / "_tmp"
        dst = tmpd / f"{cid}_clip.mp3"
        err = to_voice_mp3(src, dst, start, end)
        if err:
            return jsonify({"error": err}), 400
        if b.get("save"):
            out = save_voice(d, cid, dst)
            return jsonify({"ok": True, "saved": True, "url": file_url(name, out, d), "duration": round(audio_seconds(out), 1)})
        return jsonify({"ok": True, "saved": False, "url": file_url(name, dst, d), "duration": round(audio_seconds(dst), 1)})

    # ---------------- 群演（X 角色）参考音（2026-12-06） ----------------
    # 群演的 ID（X01…）每集各自编号，不能全剧共用，所以参考音存在该集项目的 characters/voices/X01.mp3；
    # 引擎（run.project_voice_refs）本来就读项目目录，这里只补上传、截取、删除的入口。
    def extras_project_dir(d: pathlib.Path, ep: int) -> pathlib.Path | None:
        cfg, _ = S.load_series(d)
        p = S.WORKSPACE_OUTPUT / project_status(cfg, ep)["id"]
        return p if (p / "script.json").exists() else None

    @app.route("/api/series/<name>/extras", methods=["GET"])
    def extras_list(name):
        """各集的群演和他们的参考音：[{ep, project, extras: [{id, name, voice, voice_ref}]}]。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        cfg, _ = S.load_series(d)
        out = []
        for e in parse_synopsis(d):
            p = extras_project_dir(d, e["ep"])
            if not p:
                continue
            try:
                chars = json.loads((p / "script.json").read_text(encoding="utf-8")).get("characters", [])
            except Exception:
                continue
            xs = []
            for c in chars:
                if not re.fullmatch(r"X\d{2,3}", str(c.get("id", ""))):
                    continue
                vr = p / "characters" / "voices" / f"{c['id']}.mp3"
                vr = vr if vr.exists() else None
                xs.append({"id": c["id"], "name": c.get("name"), "voice": c.get("voice", ""),
                           "voice_ref": {"url": f"/api/project-files/{p.name}/characters/voices/{vr.name}?v={int(vr.stat().st_mtime)}",
                                         "duration": round(audio_seconds(vr), 1), "auto": voice_auto(vr)} if vr else None})
            if xs:
                out.append({"ep": e["ep"], "title": e["title"], "extras": xs})
        return jsonify({"episodes": out})

    @app.route("/api/series/<name>/episodes/<int:ep>/extras/<xid>/voice", methods=["PUT", "DELETE"])
    def extra_voice(name, ep, xid):
        d = series_dir(name)
        p = extras_project_dir(d, ep) if d and re.fullmatch(r"X\d{2,3}", xid) else None
        if not p:
            return jsonify({"error": "不存在"}), 404
        cur = p / "characters" / "voices" / f"{xid}.mp3"
        if request.method == "DELETE":
            if cur.exists():
                backup(cur)
                cur.unlink()
            return jsonify({"ok": True})
        m = re.match(r"data:(?:audio|video)/[\w.+-]+;base64,(.+)", (request.get_json(force=True, silent=True) or {}).get("data", ""), re.S)
        if not m:
            return jsonify({"error": "只支持音频文件（mp3、wav、m4a 等）"}), 400
        import base64
        raw = base64.b64decode(m.group(1))
        if len(raw) > 20 * 1024 * 1024:
            return jsonify({"error": "文件太大（最多 20MB）"}), 400
        tmpd = p / "characters" / "voices" / "_tmp"
        tmpd.mkdir(parents=True, exist_ok=True)
        src = tmpd / f"{xid}_upload"
        src.write_bytes(raw)
        err = to_voice_mp3(src, tmpd / f"{xid}.mp3")
        src.unlink(missing_ok=True)
        if err:
            return jsonify({"error": err}), 400
        out = save_voice(p, xid, tmpd / f"{xid}.mp3")
        return jsonify({"ok": True, "duration": round(audio_seconds(out), 1)})

    @app.route("/api/series/<name>/episodes/<int:ep>/extras/<xid>/voice/clip", methods=["POST"])
    def extra_voice_clip(name, ep, xid):
        """从这一集某镜的视频里截一段当群演参考音。body: {sid, start, end, save}。"""
        d = series_dir(name)
        p = extras_project_dir(d, ep) if d and re.fullmatch(r"X\d{2,3}", xid) else None
        if not p:
            return jsonify({"error": "不存在"}), 404
        b = request.get_json(force=True, silent=True) or {}
        try:
            start, end = float(b.get("start")), float(b.get("end"))
        except (TypeError, ValueError):
            return jsonify({"error": "开始、结束秒数要填数字"}), 400
        sid = str(b.get("sid") or "")
        if not re.fullmatch(r"S\d{2,3}", sid) or end <= start:
            return jsonify({"error": "镜号或时间不对（结束要比开始晚）"}), 400
        src = p / "videos" / f"{sid}.mp4"
        if not src.exists():
            return jsonify({"error": f"{sid} 还没有视频"}), 400
        dst = p / "characters" / "voices" / "_tmp" / f"{xid}_clip.mp3"
        err = to_voice_mp3(src, dst, start, end)
        if err:
            return jsonify({"error": err}), 400
        if b.get("save"):
            out = save_voice(p, xid, dst)
            return jsonify({"ok": True, "saved": True, "duration": round(audio_seconds(out), 1)})
        return jsonify({"ok": True, "saved": False, "duration": round(audio_seconds(dst), 1),
                        "url": f"/api/project-files/{p.name}/characters/voices/_tmp/{dst.name}?v={int(dst.stat().st_mtime)}"})

    @app.route("/api/series/<name>/episodes/<int:ep>/shots", methods=["GET"])
    def episode_shots(name, ep):
        """某集已出视频的镜头（截参考音时选镜头用）：镜号、视频地址、台词。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        cfg, _ = S.load_series(d)
        pid = project_status(cfg, ep)["id"]
        p = S.WORKSPACE_OUTPUT / pid
        try:
            script = json.loads((p / "script.json").read_text(encoding="utf-8"))
        except Exception:
            return jsonify({"shots": []})
        shots = []
        for s in script.get("scenes", []):
            v = p / "videos" / f"{s['id']}.mp4"
            if v.exists():
                lines = s.get("lines") or s.get("dialogue") or []
                shots.append({"sid": s["id"], "video_url": f"/api/project-files/{pid}/videos/{s['id']}.mp4?v={int(v.stat().st_mtime)}",
                              "lines": [{"character": l.get("character"), "text": l.get("text")} for l in lines]})
        return jsonify({"shots": shots})

    def split_blocks(text: str) -> tuple[str, dict]:
        parts = re.split(r"(?m)^(?=###\s+S\d+\s*$)", text)
        head, blocks = parts[0], {}
        for b in parts[1:]:
            sid = re.match(r"###\s+(S\d+)", b).group(1)
            blocks[sid] = b.rstrip() + "\n"
        return head.strip(), blocks

    @app.route("/api/series/<name>/episodes/<int:ep>/expansion", methods=["PUT"])
    def episode_expansion_put(name, ep):
        """保存镜头展开稿。mode=merge：按镜号合并（分几次让 AI 展开时用），新稿里有集头就替换集头。"""
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        text = S.canonicalize(body.get("text") or "").strip()
        if not text:
            return jsonify({"error": "内容是空的"}), 400
        import drafts as DR  # AI 原始输出原样留一份（第三轮任务 5）；body.raw=false 是人手改稿，不算 AI 输出
        if body.get("raw", True):
            DR.save_raw(d, ep, body.get("text") or "", "粘贴·" + ("一步写" if body.get("mode") != "merge" else "一步写（分段合并）"),
                        "正式稿")
        xp = ep_path(d, ep)
        xp.parent.mkdir(exist_ok=True)
        if body.get("mode") == "merge" and xp.exists():
            old_head, old_blocks = split_blocks(xp.read_text(encoding="utf-8"))
            new_head, new_blocks = split_blocks(text)
            head = new_head if re.search(r"(?m)^episode\s*[:：]", new_head) else old_head
            old_blocks.update(new_blocks)
            text = head + "\n\n" + "\n".join(old_blocks[k] for k in sorted(old_blocks, key=lambda s: int(s[1:])))
        backup(xp)
        xp.write_text(text.strip() + "\n", encoding="utf-8")
        # 镜头稿用了这次没带进提示词的圣经条目：记下来，下次「复制提示词」自动带上（任务阶段 1 第 4 条）
        added = PB.check_missing(d, ep, "粘贴保存")
        return jsonify({"ok": True, "lint": lint_report(d, ep), "text": xp.read_text(encoding="utf-8"),
                        "context_added": added})

    @app.route("/api/series/<name>/episodes/<int:ep>/convert", methods=["POST"])
    def episode_convert(name, ep):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        force = bool((request.get_json(force=True, silent=True) or {}).get("force"))
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                e = S.Episode(d, ep)
                S.lint(e)
                if e.errors and not force:
                    return jsonify({"ok": False, "error": "检查有错误，先改镜头展开稿", "lint": lint_report(d, ep)}), 400
                p = S.convert(e)
        except SystemExit as ex:
            return jsonify({"ok": False, "error": str(ex), "log": buf.getvalue()}), 400
        return jsonify({"ok": True, "project": p.name, "log": buf.getvalue()})

    return {"series_dir": series_dir}  # 给别的路由模块用（写稿对比 web/draft_routes.py）
