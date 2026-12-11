# -*- coding: utf-8 -*-
"""审片服务（只读，2026-12-12）：给 PM 用手机看剧本、镜头稿、提示词全文、分镜图和视频。

和主服务（web/server.py，7788）分开跑，默认 127.0.0.1:7789，用 Tailscale 只把这个端口挂出去：
    tailscale serve --bg 7789
（别用 funnel，那是公网。）主服务继续只听本机，出图出片、改稿、设置这些接口在这个进程里**根本不存在**。

只读怎么保证：
- 这里只注册下面这几类 GET 接口；before_request 再兜一层：不是 GET/HEAD、或者不在白名单里的端点一律拒绝。
- 文件只给 output 下面的图片 / 视频 / 音频（按扩展名），路径用 safe_paths.inside 确认没跳出目录。
- 追溯视图接口（web/trace_routes.py）原样复用，只关掉一处写文件：takes.list_takes 遇到没登记的旧视频会顺手补记录
  （migrate），这里换成不写、临时列出来。编译提示词时可能补一张角色三视图拼图缓存（和桌面版追溯视图一样，
  写临时文件再替换，不会写坏）。
- 低码率预览转出来的文件放 ~/.qclaw/workspace/review_cache/，不写项目目录。

接口：
- GET /                                   审片页（public/review.html）
- GET /api/review/projects                剧集 → 各集项目列表
- GET /api/projects/<pid>/trace           追溯视图数据（只读复用）
- GET /api/review/<pid>/script            本集镜头稿 md 原文
- GET /api/review/series/<name>/docs      剧目录下的 md 文档列表（圣经、大纲、分集梗概）
- GET /api/review/series/<name>/doc?f=    某个文档原文
- GET /api/project-files/<pid>/<path>     项目里的图片 / 视频 / 音频
- GET /api/series-files/<name>/<path>     剧目录里的图片 / 音频（参考音、角色卡）
- GET /api/low/<pid>/<path>               视频低码率版（第一次访问时用 ffmpeg 转，之后走缓存）

启动：.venv\\Scripts\\python.exe -X utf8 -u web\\review_server.py --port 7789
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
import threading
import time

WEB_DIR = pathlib.Path(__file__).resolve().parent
SKILL_DIR = WEB_DIR.parent
sys.path.insert(0, str(SKILL_DIR / "scripts"))
sys.path.insert(0, str(WEB_DIR))

from flask import Flask, Response, abort, jsonify, request, send_file  # noqa: E402

import safe_paths  # noqa: E402
import run as generator  # noqa: E402
import takes as T  # noqa: E402

PUBLIC_DIR = SKILL_DIR / "public"
WORKSPACE = pathlib.Path.home() / ".qclaw" / "workspace"
OUTPUT_BASE = WORKSPACE / "output"          # 项目（和 server.py 一致）
SERIES_BASE = SKILL_DIR / "output"          # 剧目录（和 series_routes.py 一致）
CACHE_DIR = WORKSPACE / "review_cache"       # 低码率预览

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
VID_EXT = {".mp4", ".webm", ".mov"}
AUD_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
MEDIA_EXT = IMG_EXT | VID_EXT | AUD_EXT

app = Flask(__name__, static_folder=None)
safe_paths.install(app)


# ---------------- 只读：关掉 list_takes 里的补记录 ----------------
def _no_migrate(p, sid):
    return None


_orig_list_takes = T.list_takes


def _ro_list_takes(p, sid, full=False):
    """不写记录的 list_takes：没登记过的旧视频（videos/S01.mp4）临时当一个「旧视频」版本列出来。"""
    res = _orig_list_takes(p, sid, full)
    cur = T.current_path(p, sid)
    if not res["takes"] and cur.exists():
        res = {"current": "legacy", "takes": [{
            "id": "legacy", "file": f"videos/{sid}.mp4", "exists": True, "current": True, "legacy": True,
            "created_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(cur.stat().st_mtime))}]}
    return res


T.migrate = _no_migrate
T.list_takes = _ro_list_takes


# ---------------- 和 server.py 一样的几个小函数（trace_routes 要用） ----------------
def validate_project(project_id: str):
    p = OUTPUT_BASE / project_id
    return p if p.is_dir() else None


def load_script(p: pathlib.Path) -> dict | None:
    try:
        return json.loads((p / "script.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def project_style(p: pathlib.Path, meta: dict) -> str:
    return generator.project_style(p, meta)


def voice_url(project_id: str, p: pathlib.Path, f: pathlib.Path) -> str:
    """同 server._voice_ref_url：剧目录里的参考音走 series-files，项目里的走 project-files。"""
    f = pathlib.Path(f)
    v = f"?v={int(f.stat().st_mtime)}"
    for d in generator.voice_ref_dirs(p):
        if f.parent == d and d != p / "characters" / "voices":
            return f"/api/series-files/{d.parent.parent.name}/characters/voices/{f.name}{v}"
    return f"/api/project-files/{project_id}/characters/voices/{f.name}{v}"


import trace_routes  # noqa: E402

trace_routes.register(app, {"validate_project": validate_project, "load_script": load_script,
                            "project_style": project_style, "voice_url": voice_url, "PUBLIC_DIR": PUBLIC_DIR})

ALLOWED = {"index", "projects", "trace", "script", "series_docs", "series_doc", "project_file", "series_file", "low"}


@app.before_request
def _readonly_guard():
    if request.method not in ("GET", "HEAD"):
        return jsonify({"error": "审片服务只读"}), 405
    if request.endpoint not in ALLOWED:
        return jsonify({"error": "审片服务没有这个接口"}), 404
    return None


@app.after_request
def _headers(resp):
    resp.headers["X-Robots-Tag"] = "noindex"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


# ---------------- 工具 ----------------
def read_meta(p: pathlib.Path) -> dict:
    try:
        return json.loads((p / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


NAME_RE = re.compile(r"^[^/\\.][^/\\]{0,80}$")


def series_dir(name: str) -> pathlib.Path | None:
    if not NAME_RE.match(name or ""):
        return None
    d = (SERIES_BASE / name).resolve()
    if d.parent != SERIES_BASE.resolve() or not d.is_dir():
        return None
    if not any(".bak" not in x.name for x in d.glob("*设定圣经*.md")):
        return None
    return d


def series_docs_of(d: pathlib.Path) -> list[pathlib.Path]:
    """剧目录根上的 md：圣经、全剧大纲、各卷分集梗概（不含备份、修订记录目录）。"""
    def order(f):
        n = f.name
        ep = re.search(r"第(\d+)", n)  # 各卷分集梗概按起始集号排（按文件名排「卷三」会跑到「卷二」前面）
        return (0 if "圣经" in n else 1 if "大纲" in n else 2 if "梗概" in n else 3, int(ep.group(1)) if ep else 0, n)
    return sorted((f for f in d.glob("*.md") if ".bak" not in f.name), key=order)


def media_file(base: pathlib.Path, fp: str) -> pathlib.Path:
    target = (base / fp).resolve()
    if not safe_paths.inside(base, target) or target.suffix.lower() not in MEDIA_EXT or not target.is_file():
        abort(404)
    return target


# ---------------- 页面和接口 ----------------
@app.route("/")
def index():
    resp = Response((PUBLIC_DIR / "review.html").read_bytes(), mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/review/projects")
def projects():
    """系列项目按剧分组、按集号排；不是系列的项目放「其他」。"""
    groups: dict[str, dict] = {}
    others = []
    if OUTPUT_BASE.exists():
        for p in OUTPUT_BASE.iterdir():
            if not p.is_dir() or p.name.startswith(("_", ".")) or not (p / "script.json").exists():
                continue
            m = read_meta(p)
            item = {"pid": p.name, "title": m.get("theme") or p.name, "episode": m.get("episode"),
                    "shots": m.get("n_scenes"), "mtime": int((p / "script.json").stat().st_mtime)}
            if m.get("series"):
                g = groups.setdefault(m["series"], {"series": m["series"], "has_docs": bool(series_dir(m["series"])),
                                                    "episodes": []})
                g["episodes"].append(item)
            else:
                others.append(item)
    out = []
    for g in groups.values():
        g["episodes"].sort(key=lambda x: (x["episode"] or 0, x["pid"]))
        g["mtime"] = max(e["mtime"] for e in g["episodes"])
        out.append(g)
    out.sort(key=lambda g: -g["mtime"])
    others.sort(key=lambda x: -x["mtime"])
    return jsonify({"series": out, "others": others})


@app.route("/api/review/<pid>/script")
def script(pid):
    p = validate_project(pid)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    m = read_meta(p)
    src = pathlib.Path(m.get("source") or "")
    if m.get("series") and src.suffix == ".md" and safe_paths.inside(SERIES_BASE, src) and src.is_file():
        return jsonify({"series": m["series"], "episode": m.get("episode"), "file": src.name,
                        "text": src.read_text(encoding="utf-8")})
    return jsonify({"series": m.get("series"), "episode": m.get("episode"), "file": None, "text": None})


@app.route("/api/review/series/<name>/docs")
def series_docs(name):
    d = series_dir(name)
    if not d:
        return jsonify({"error": "剧集不存在"}), 404
    return jsonify({"docs": [{"file": f.name, "title": f.stem.replace(f"《{name}》", "")} for f in series_docs_of(d)]})


@app.route("/api/review/series/<name>/doc")
def series_doc(name):
    d = series_dir(name)
    if not d:
        return jsonify({"error": "剧集不存在"}), 404
    f = request.args.get("f") or ""
    hit = next((x for x in series_docs_of(d) if x.name == f), None)
    if not hit:
        return jsonify({"error": "文档不存在"}), 404
    return jsonify({"file": hit.name, "text": hit.read_text(encoding="utf-8")})


@app.route("/api/project-files/<project_id>/<path:fp>")
def project_file(project_id, fp):
    p = validate_project(project_id)
    if not p:
        abort(404)
    return send_file(media_file(p, fp), conditional=True, max_age=3600)


@app.route("/api/series-files/<name>/<path:fp>")
def series_file(name, fp):
    d = series_dir(name)
    if not d:
        abort(404)
    return send_file(media_file(d, fp), conditional=True, max_age=3600)


# ---------------- 低码率预览 ----------------
_low_locks: dict[str, threading.Lock] = {}
_low_guard = threading.Lock()
LOW_SHORT_SIDE = 480


def low_version(src: pathlib.Path, dst: pathlib.Path) -> pathlib.Path:
    """短边 480、CRF 30、faststart（手机边下边播）。源文件比缓存新就重转。"""
    with _low_guard:
        lock = _low_locks.setdefault(str(dst), threading.Lock())
    with lock:
        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            return dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.stem + ".tmp.mp4")
        s = LOW_SHORT_SIDE
        vf = f"scale='if(gt(iw,ih),-2,{s})':'if(gt(iw,ih),{s},-2)'"
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-c:v", "libx264",
                            "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k",
                            "-movflags", "+faststart", str(tmp)], capture_output=True, timeout=300)
        if r.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise RuntimeError(r.stderr.decode("utf-8", "replace")[-300:])
        tmp.replace(dst)
        return dst


@app.route("/api/low/<project_id>/<path:fp>")
def low(project_id, fp):
    p = validate_project(project_id)
    if not p:
        abort(404)
    src = media_file(p, fp)
    if src.suffix.lower() not in VID_EXT:
        abort(404)
    rel = src.relative_to(p.resolve()).with_suffix(".mp4")
    try:
        out = low_version(src, CACHE_DIR / project_id / rel)
    except Exception as ex:  # noqa: BLE001  转不了就给原片
        print(f"⚠️ 低码率转换失败，给原片：{src}：{ex}")
        out = src
    return send_file(out, conditional=True, max_age=3600)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="审片服务（只读）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7789)
    a = ap.parse_args()
    print(f"🎬 审片服务（只读）：http://{a.host}:{a.port}  （Tailscale：tailscale serve --bg {a.port}）")
    app.run(host=a.host, port=a.port, debug=False, threaded=True)
