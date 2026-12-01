# -*- coding: utf-8 -*-
"""网页「剧集」页的接口（public/series.html）。系列剧流水线本体在 scripts/series.py。

一部剧 = output/<剧名>/ 目录：设定圣经（必需）、分集梗概、提示词谱（可选）、episodes/、characters/、items/。
每一集按「单集剧本（人看）→ 镜头展开（程序读）→ 检查 → 转换成项目」推进；写剧本由用户把网页组装好的
提示词复制给任意网页版 AI，再把结果粘贴回来（第 3 期方案，2026-12-01 用户定）。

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

NAME_RE = re.compile(r"^[^\\/:*?\"<>|.\s][^\\/:*?\"<>|]{0,39}$")
FILE_KINDS = {"bible": "设定圣经", "synopsis": "分集梗概", "prompts": "提示词谱"}


def register(app, ctx: dict):
    SKILL_DIR: pathlib.Path = ctx["SKILL_DIR"]
    PUBLIC_DIR: pathlib.Path = ctx["PUBLIC_DIR"]
    jobs: dict = ctx["jobs"]
    start_job_thread = ctx["start_job_thread"]
    BASE = SKILL_DIR / "output"
    DOCS = SKILL_DIR / "docs"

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
        return sorted(p for p in d.glob(f"*{FILE_KINDS[kind]}*.md") if ".bak" not in p.name)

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
        """分集梗概：每集以「### 第N集：标题」开头；第一个分集之前的内容是这一卷的概要。"""
        eps = []
        for f in kind_files(d, "synopsis"):
            text = f.read_text(encoding="utf-8")
            parts = re.split(r"(?m)^###\s*第\s*(\d+)\s*集\s*[:：]?\s*(.*)$", text)
            intro = parts[0].strip()
            for i in range(1, len(parts) - 2, 3):
                body = parts[i + 2]
                body = re.split(r"(?m)^(?:---\s*$|##\s)", body)[0].strip()  # 到分隔线或下一个大标题为止
                eps.append({"ep": int(parts[i]), "title": parts[i + 1].strip(), "text": body,
                            "volume_intro": intro, "file": f.name})
        eps.sort(key=lambda x: x["ep"])
        return eps

    def ep_paths(d: pathlib.Path, ep: int) -> tuple[pathlib.Path, pathlib.Path]:
        return d / "episodes" / f"ep{ep:02d}_剧本.md", d / "episodes" / f"ep{ep:02d}.md"

    def lint_report(d: pathlib.Path, ep: int) -> dict | None:
        if not ep_paths(d, ep)[1].exists():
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

    @app.route("/api/series-files/<name>/<path:fp>")
    def series_file(name, fp):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        target = (d / fp).resolve()
        if not str(target).startswith(str(d)) or not target.is_file():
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
                done = sum(1 for e in eps if ep_paths(d, e["ep"])[1].exists())
                out.append({"name": d.name, "title": rep["params"].get("title", d.name), "ok": rep["ok"],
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
            (d / f"《{name}》分集梗概.md").write_text(body["synopsis"].strip() + "\n", encoding="utf-8")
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
        chars = [{"id": c["id"], "name": c["name"], "tier": c["tier_raw"], "aliases": c["aliases"][1:],
                  "visual": c["visual"], "voice": c["voice"]} for c in bible.chars.values()]
        items = [{"id": i["id"], "name": i["name"], "form": i["form"], "mark": i["mark"]}
                 for i in bible.items.values()]
        eps = []
        for e in parse_synopsis(d):
            sp, xp = ep_paths(d, e["ep"])
            eps.append({"ep": e["ep"], "title": e["title"], "has_script": sp.exists(), "has_expansion": xp.exists(),
                        "project": project_status(cfg, e["ep"])})
        return jsonify({"name": name, "check": rep, "params": cfg,
                        "characters": card_list(name, d, "characters", chars),
                        "items": card_list(name, d, "items", items), "episodes": eps,
                        "files": {k: [p.name for p in kind_files(d, k)] for k in FILE_KINDS}})

    @app.route("/api/series/<name>/file/<kind>", methods=["GET"])
    def series_file_get(name, kind):
        d = series_dir(name)
        if not d or kind not in FILE_KINDS:
            return jsonify({"error": "不存在"}), 404
        files = kind_files(d, kind)
        if not files and kind == "prompts":
            t = (DOCS / "提示词谱模板.md").read_text(encoding="utf-8")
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
        path = files[0] if files else d / ("提示词谱.md" if kind == "prompts" else f"《{name}》{FILE_KINDS[kind]}.md")
        backup(path)
        path.write_text(text.rstrip() + "\n", encoding="utf-8")
        return jsonify({"ok": True, "file": path.name, "check": S.check_bible(d)})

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
        only = [x for x in (body.get("only") or []) if re.fullmatch(r"[CI]\d{2,3}", x)] or None
        if body.get("redo") and only:
            ts = time.strftime("%Y%m%d_%H%M%S")
            for x in only:
                sub = "characters" if x.startswith("C") else "items"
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
        sp, xp = ep_paths(d, ep)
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
                        "shots": shots,
                        "script": sp.read_text(encoding="utf-8") if sp.exists() else "",
                        "expansion": xp.read_text(encoding="utf-8") if xp.exists() else "",
                        "lint": lint_report(d, ep), "project": project_status(cfg, ep),
                        "prev": ep - 1 if find_ep(d, ep - 1) else None, "next": ep + 1 if find_ep(d, ep + 1) else None})

    def prompt_sections(d: pathlib.Path, cfg: dict) -> dict:
        files = kind_files(d, "prompts")
        t = files[0].read_text(encoding="utf-8") if files else (DOCS / "提示词谱模板.md").read_text(encoding="utf-8")
        hero = (cfg.get("os_only") or ["主角"])[0]
        t = t.replace("【主角】", hero)
        secs = {}
        for block in re.split(r"(?m)^(?=# )", t):
            first = block.split("\n", 1)[0]
            if "单集剧本" in first:
                secs["script"] = block
            elif "镜头展开" in first:
                secs["expand"] = block
        return secs

    @app.route("/api/series/<name>/episodes/<int:ep>/prompt", methods=["POST"])
    def episode_prompt(name, ep):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        body = request.get_json(force=True, silent=True) or {}
        stage = body.get("stage")
        cfg, bible = S.load_series(d)
        syn = find_ep(d, ep)
        if not syn:
            return jsonify({"error": f"分集梗概里没有第 {ep} 集"}), 400
        secs = prompt_sections(d, cfg)
        if stage not in secs:
            return jsonify({"error": "提示词谱里找不到这一步的提示词（一级标题要含「单集剧本」或「镜头展开」）"}), 400
        sp, xp = ep_paths(d, ep)
        head = secs[stage].replace("【N】", str(ep))
        parts = [head.strip()]
        if stage == "script":
            parts.append(f"请写第{ep}集的单集剧本，严格按上面的要求和【输出格式】。只输出剧本本身，不要输出解释和客套话。")
        else:
            if not sp.exists():
                return jsonify({"error": "先保存本集的单集剧本，镜头展开要以它为准"}), 400
            a, b = body.get("from"), body.get("to")
            rng = f"S{int(a):02d}–S{int(b):02d}" if a and b else "全部镜头"
            head = head.replace("【X–Y】", rng)
            parts[0] = head.strip()
            fmt = (DOCS / "镜头展开格式.md").read_text(encoding="utf-8")
            parts.append("【输出格式——程序会直接解析，必须一字不差地遵守】\n" + fmt)
            hdr = "集头（episode、title、extras、states）和" if (not a or int(a) == 1) else ""
            parts.append(f"请把第{ep}集的{rng}展开成上面格式的镜头展开稿，输出{hdr}每一镜的完整字段。"
                         "角色和道具一律写圣经里的名字。把整份镜头展开稿放在一个 ```markdown 代码块里（方便复制原文，"
                         "不会丢掉 ### 和 - 这些符号），代码块外面不要写任何东西。")
        parts.append("=" * 20 + " 以下是参考资料 " + "=" * 20)
        parts.append("【设定圣经】\n" + bible.text)
        if syn.get("volume_intro"):
            parts.append("【本卷概要与通用约定】\n" + syn["volume_intro"])
        prev = find_ep(d, ep - 1)
        if stage == "script" and prev:
            parts.append(f"【上一集（第{ep - 1}集：{prev['title']}）梗概】\n" + prev["text"])
            psp, pxp = ep_paths(d, ep - 1)
            # 上一集以定稿的镜头展开稿为准（单集剧本可能没改干净，展开稿才是实际生产用的）
            final = []
            if pxp.exists():
                try:
                    pe = S.Episode(d, ep - 1)
                    for s in pe.shots:
                        who = "、".join(pe.speaker_name(c) for c in s["characters"] + s["extras"]) or "无人"
                        said = "；".join(f"{'OS ' if l['type'] == 'os' else ''}{l['name']}：{l['text']}" for l in s["lines"])
                        final.append(f"{s['id']}｜{s['location']}｜画面里：{who}｜{said or '（无台词）'}")
                except SystemExit:
                    final = []
            if final:
                parts.append("【上一集定稿（镜头展开稿里的场景、出场和台词，衔接以它为准）】\n" + "\n".join(final))
            elif psp.exists():
                parts.append(f"【上一集的单集剧本（衔接用）】\n" + psp.read_text(encoding="utf-8"))
        parts.append(f"【本集梗概：第{ep}集：{syn['title']}】\n" + syn["text"])
        nxt = find_ep(d, ep + 1)
        if nxt:  # 规则 22：写的 AI 要知道后面有什么，才能避免提前写出来
            parts.append(f"【下一集（第{ep + 1}集：{nxt['title']}）梗概——只用来知道哪些信息、现象、反转属于后面，"
                         f"不能提前写进本集，不要写进本集】\n" + nxt["text"])
        if stage == "expand":
            parts.append("【本集单集剧本（已审定，镜头、秒数、台词以它为准）】\n" + sp.read_text(encoding="utf-8"))
            if xp.exists() and body.get("from"):
                parts.append("【本集已经展开的部分（保持一致，不要重复输出）】\n" + xp.read_text(encoding="utf-8"))
        prompt = "\n\n".join(parts)
        return jsonify({"prompt": prompt, "chars": len(prompt)})

    @app.route("/api/series/<name>/episodes/<int:ep>/script", methods=["PUT"])
    def episode_script_put(name, ep):
        d = series_dir(name)
        if not d:
            return jsonify({"error": "剧集不存在"}), 404
        text = ((request.get_json(force=True, silent=True) or {}).get("text") or "").strip()
        if not text:
            return jsonify({"error": "内容是空的"}), 400
        sp, _ = ep_paths(d, ep)
        sp.parent.mkdir(exist_ok=True)
        backup(sp)
        sp.write_text(text + "\n", encoding="utf-8")
        return jsonify({"ok": True})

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
        _, xp = ep_paths(d, ep)
        xp.parent.mkdir(exist_ok=True)
        if body.get("mode") == "merge" and xp.exists():
            old_head, old_blocks = split_blocks(xp.read_text(encoding="utf-8"))
            new_head, new_blocks = split_blocks(text)
            head = new_head if re.search(r"(?m)^episode\s*[:：]", new_head) else old_head
            old_blocks.update(new_blocks)
            text = head + "\n\n" + "\n".join(old_blocks[k] for k in sorted(old_blocks, key=lambda s: int(s[1:])))
        backup(xp)
        xp.write_text(text.strip() + "\n", encoding="utf-8")
        return jsonify({"ok": True, "lint": lint_report(d, ep), "text": xp.read_text(encoding="utf-8")})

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
