# -*- coding: utf-8 -*-
"""审片服务（只读，2026-12-12）：给 PM 用手机看剧本、镜头稿、提示词全文、分镜图和视频。

和主服务（web/server.py，7788）分开跑，默认 127.0.0.1:7789，用 Tailscale 只把这个端口挂出去：
    tailscale serve --bg 7789      （只有 tailnet 里的设备能开）
    tailscale funnel --bg 7789     （公网，PM 不用装 Tailscale；12-12 起这么挂）
配置在 web/review_config.json（不进 git）：访问密码、放出去哪几部剧。没登录什么都拿不到，没放出去的剧在列表里
看不见、按项目 ID / 剧名直接请求也是 404。主服务继续只听本机，出图出片、改稿、设置这些接口在这个进程里**根本不存在**。

只读怎么保证：
- 这里只注册下面这几类 GET 接口；before_request 再兜一层：不是 GET/HEAD、或者不在白名单里的端点一律拒绝。
- 文件只给 output 下面的图片 / 视频 / 音频（按扩展名），路径用 safe_paths.inside 确认没跳出目录。
- 追溯视图接口（web/trace_routes.py）原样复用，只关掉一处写文件：takes.list_takes 遇到没登记的旧视频会顺手补记录
  （migrate），这里换成不写、临时列出来。编译提示词时可能补一张角色三视图拼图缓存（和桌面版追溯视图一样，
  写临时文件再替换，不会写坏）。
- 低码率预览转出来的文件放 ~/.qclaw/workspace/review_cache/，不写项目目录。

接口：
- GET /                                   审片页（public/review.html；没登录给密码页）
- POST /login                             输密码，对了发 cookie（唯一的非 GET 接口，不写任何项目文件）
- GET /api/review/projects                剧集 → 各集项目列表
- GET /api/projects/<pid>/trace           追溯视图数据（只读复用）
- GET /api/review/<pid>/script            本集镜头稿 md 原文
- GET /api/review/series/<name>/docs      剧目录下的 md 文档列表（圣经、大纲、分集梗概）
- GET /api/review/series/<name>/doc?f=    某个文档原文
- GET /api/review/series/<name>/assets    资产：角色卡、道具卡、场景卡的图和出图提示词
- GET /api/series-thumb/<name>/<path>      剧目录里图片的缩略图（JPEG 高 480，缓存在 review_cache/_series/）
- GET /api/project-files/<pid>/<path>     项目里的图片 / 视频 / 音频
- GET /api/series-files/<name>/<path>     剧目录里的图片 / 音频（参考音、角色卡）
- GET /api/low/<pid>/<path>               视频低码率版（第一次访问时用 ffmpeg 转，之后走缓存）

启动：.venv\\Scripts\\python.exe -X utf8 -u web\\review_server.py --port 7789
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import pathlib
import re
import secrets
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
    """项目存在、而且属于配置里放出去的剧（或者放出了「其他项目」）才认。所有按项目取数据的接口都走这里。"""
    if not NAME_RE.match(project_id or ""):
        return None
    p = OUTPUT_BASE / project_id
    if not p.is_dir() or not project_visible(read_meta(p)):
        return None
    return p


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

ALLOWED = {"index", "projects", "trace", "script", "series_docs", "series_doc", "series_assets", "series_thumb", "project_file", "series_file", "low"}


# ---------------- 配置：web/review_config.json（不进 git，样例见 review_config.example.json） ----------------
# {"password": "访问密码", "series": ["剧名"], "show_others": false}
# - password：没有或为空 → 谁都进不来（宁可打不开也不裸奔）。
# - series：放出去的剧名列表；"*" = 全部剧；没写 / 空列表 = 一部都不放。
# - show_others：不属于任何剧的单独项目要不要放出去，默认不放。
# 每次请求按文件修改时间重读，改了不用重启。
CONFIG_FILE = WEB_DIR / "review_config.json"
_cfg_cache: dict = {"mtime": None, "data": {}}
_cfg_lock = threading.Lock()


def review_config() -> dict:
    try:
        mt = CONFIG_FILE.stat().st_mtime
    except OSError:
        return {}
    with _cfg_lock:
        if _cfg_cache["mtime"] != mt:
            try:
                _cfg_cache["data"] = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            except Exception as ex:  # noqa: BLE001  写坏了就当没配置（谁都进不来），别把东西放出去
                print(f"⚠️ {CONFIG_FILE.name} 读不了，先全部关上：{ex}")
                _cfg_cache["data"] = {}
            _cfg_cache["mtime"] = mt
        return _cfg_cache["data"]


def series_visible(name: str | None) -> bool:
    allow = review_config().get("series")
    if not name:
        return False
    return allow == "*" or (isinstance(allow, list) and name in allow)


def project_visible(meta: dict) -> bool:
    if meta.get("series"):
        return series_visible(meta["series"])
    return review_config().get("show_others") is True


# ---------------- 访问密码（12-12：用 tailscale funnel 挂到公网后必须有） ----------------
# 登录后发一个 cookie：HMAC(本机随机密钥, 密码)，一年有效；改密码后旧 cookie 自动失效。
# 防猜：全局 15 分钟内最多错 10 次，超了这段时间内谁都登不了。
SECRET_FILE = WORKSPACE / "review_secret.bin"
COOKIE = "review_auth"
FAIL_WINDOW, FAIL_MAX = 15 * 60, 10
_fails: list[float] = []
_fail_lock = threading.Lock()


def _password() -> str:
    return str(review_config().get("password") or "").strip()


def _secret() -> bytes:
    try:
        b = SECRET_FILE.read_bytes()
        if len(b) >= 32:
            return b
    except OSError:
        pass
    b = secrets.token_bytes(32)
    SECRET_FILE.write_bytes(b)
    return b


def _token(pw: str) -> str:
    return hmac.new(_secret(), pw.encode("utf-8"), hashlib.sha256).hexdigest()


def _authed() -> bool:
    pw = _password()
    return bool(pw) and hmac.compare_digest(request.cookies.get(COOKIE, ""), _token(pw))


LOGIN_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>审片</title><style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;font-family:system-ui,sans-serif;background:#f4f4f5;color:#18181b}
@media (prefers-color-scheme:dark){body{background:#111113;color:#e4e4e7}input{background:#1c1c1f;color:#e4e4e7;border-color:#3f3f46}}
form{width:min(300px,86vw);display:flex;flex-direction:column;gap:12px}
input{font-size:20px;padding:12px;border:1px solid #d4d4d8;border-radius:10px;text-align:center;letter-spacing:4px}
button{font-size:17px;padding:12px;border:0;border-radius:10px;background:#2563eb;color:#fff}
.msg{color:#dc2626;text-align:center;min-height:1.2em;font-size:14px}
</style></head><body><form method="post" action="/login">
<div style="text-align:center;font-size:18px">🎬 审片 · 请输入访问密码</div>
<input name="pw" type="password" inputmode="numeric" autocomplete="current-password" autofocus required>
<button type="submit">进入</button><div class="msg">__MSG__</div></form></body></html>"""


def login_page(msg: str = "", status: int = 401) -> Response:
    resp = Response(LOGIN_HTML.replace("__MSG__", msg), status=status, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/login", methods=["POST"])
def login():
    now = time.time()
    with _fail_lock:
        _fails[:] = [t for t in _fails if now - t < FAIL_WINDOW]
        if len(_fails) >= FAIL_MAX:
            return login_page("错误次数太多，请 15 分钟后再试", 429)
    pw = _password()
    if not pw:
        print(f"⚠️ 没设访问密码，谁都进不来：在 {CONFIG_FILE} 里写 password")
        return login_page("服务端还没设置密码", 503)
    if not hmac.compare_digest((request.form.get("pw") or "").strip().encode("utf-8"), pw.encode("utf-8")):
        with _fail_lock:
            _fails.append(now)
        time.sleep(1)
        return login_page("密码不对")
    resp = Response(status=303, headers={"Location": "/"})
    resp.set_cookie(COOKIE, _token(pw), max_age=365 * 86400, httponly=True, samesite="Lax",
                    secure=request.is_secure or request.headers.get("X-Forwarded-Proto") == "https")
    return resp


@app.before_request
def _readonly_guard():
    if request.endpoint == "login":
        return None if request.method == "POST" else (jsonify({"error": "审片服务只读"}), 405)
    if request.method not in ("GET", "HEAD"):
        return jsonify({"error": "审片服务只读"}), 405
    if request.endpoint not in ALLOWED:
        return jsonify({"error": "审片服务没有这个接口"}), 404
    if not _authed():
        return login_page() if request.endpoint == "index" else (jsonify({"error": "请先输入访问密码"}), 401)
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
    if not series_visible(name):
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
            if not project_visible(m):  # 配置里没放出去的剧 / 其他项目，列表里也不出现
                continue
            item = {"pid": p.name, "title": m.get("theme") or p.name, "episode": m.get("episode"),
                    "shots": m.get("n_scenes"), "mtime": int((p / "script.json").stat().st_mtime)}
            if m.get("series"):
                g = groups.setdefault(m["series"], {"series": m["series"], "has_docs": bool(series_dir(m["series"])),
                                                    "episodes": []})
                g["episodes"].append(item)
            else:
                others.append(item)
    # 还没出任何一集、只有设定文档（圣经、大纲）的剧也列出来，只能看设定
    if SERIES_BASE.exists():
        for d in SERIES_BASE.iterdir():
            if d.is_dir() and d.name not in groups and series_dir(d.name):
                groups[d.name] = {"series": d.name, "has_docs": True, "episodes": []}
    out = []
    for g in groups.values():
        g["episodes"].sort(key=lambda x: (x["episode"] or 0, x["pid"]))
        if g["episodes"]:
            g["mtime"] = max(e["mtime"] for e in g["episodes"])
        else:
            g["mtime"] = max(int(f.stat().st_mtime) for f in series_docs_of(series_dir(g["series"])))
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


THUMB_H = 480  # 资产卡缩略图高度（原图 PNG 一张 1–2MB，一部剧几十张，手机流量吃不消）
_thumb_lock = threading.Lock()


@app.route("/api/series-thumb/<name>/<path:fp>")
def series_thumb(name, fp):
    """剧目录里图片的缩略图（JPEG，高 480），缓存在 review_cache/_series/，原图比缓存新就重做。点开大图仍走原图。"""
    d = series_dir(name)
    if not d:
        abort(404)
    src = media_file(d, fp)
    if src.suffix.lower() not in IMG_EXT:
        abort(404)
    dst = CACHE_DIR / "_series" / name / src.resolve().relative_to(d.resolve()).with_suffix(".jpg")
    with _thumb_lock:
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            try:
                from PIL import Image
                dst.parent.mkdir(parents=True, exist_ok=True)
                with Image.open(src) as im:
                    im = im.convert("RGB")
                    if im.height > THUMB_H:
                        im = im.resize((max(1, round(im.width * THUMB_H / im.height)), THUMB_H), Image.LANCZOS)
                    tmp = dst.with_name(dst.stem + ".tmp.jpg")
                    im.save(tmp, "JPEG", quality=82)
                tmp.replace(dst)
            except Exception as ex:  # noqa: BLE001  做不了缩略图就给原图
                print(f"⚠️ 缩略图失败，给原图：{src}：{ex}")
                return send_file(src, conditional=True, max_age=3600)
    return send_file(dst, conditional=True, max_age=3600)


CARD_KINDS = {"sheet": "三视图", "full": "全身", "close": "特写", "expr": "表情", "sideback": "侧面+背面"}


def _card_images(name: str, d: pathlib.Path, sub: str, aid: str, man: dict) -> list[dict]:
    """manifest 里记的图（绝对路径），只认在剧目录里、还存在的；按 三视图 / 全身 / 特写 / 表情 排。"""
    out = []
    for raw in (man.get(aid) or {}).get("images") or []:
        f = pathlib.Path(raw)
        if not f.is_file() or not safe_paths.inside(d, f.resolve()):
            continue
        kind = f.stem.split("_")[-1] if "_" in f.stem else ""
        rel, v = f.resolve().relative_to(d.resolve()).as_posix(), int(f.stat().st_mtime)
        out.append({"kind": kind, "label": CARD_KINDS.get(kind, ""),
                    "url": f"/api/series-files/{name}/{rel}?v={v}", "thumb": f"/api/series-thumb/{name}/{rel}?v={v}"})
    order = list(CARD_KINDS)
    out.sort(key=lambda x: order.index(x["kind"]) if x["kind"] in order else 9)
    return out


@app.route("/api/review/series/<name>/assets")
def series_assets(name):
    """资产：角色卡、道具卡、场景卡的图和出图提示词。
    提示词优先用出卡时记进 manifest 的原文（saved），没记的（旧卡）按当前圣经重新拼一份（rebuilt，圣经改过可能和图对不上）。"""
    d = series_dir(name)
    if not d:
        return jsonify({"error": "剧集不存在"}), 404
    import series as S
    import run as R
    try:
        cfg, bible = S.load_series(d)
    except SystemExit as ex:
        return jsonify({"error": f"圣经读不了：{ex}"}), 500
    style = cfg.get("style", "国风厚涂")

    def man_of(sub):
        try:
            return json.loads((d / sub / "manifest.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    def prompt_list(saved: dict, rebuilt: dict) -> list[dict]:
        return [{"kind": k, "label": CARD_KINDS.get(k, k), "text": saved.get(k) or rebuilt[k],
                 "saved": bool(saved.get(k))} for k in rebuilt]

    out = {"style": style, "characters": [], "items": [], "scenes": []}
    man = man_of("characters")
    for c in bible.chars.values():
        ref = S.char_ref(d, c["id"])
        c2 = {**c, "ref_image": str(ref)} if ref else c
        rebuilt = R.character_card_prompts(c2, style)
        saved = (man.get(c["id"]) or {}).get("prompts") or {}
        out["characters"].append({
            "id": c["id"], "name": c["name"], "tier": c.get("tier_raw") or "", "desc": c.get("visual") or "",
            "no_card": bool(c.get("no_card")),
            "ref": (f"/api/series-files/{name}/{ref.relative_to(d).as_posix()}?v={int(ref.stat().st_mtime)}" if ref else None),
            "images": _card_images(name, d, "characters", c["id"], man),
            "prompts": prompt_list(saved, rebuilt)})
    man = man_of("items")
    for it in bible.items.values():
        saved = (man.get(it["id"]) or {}).get("prompt")
        out["items"].append({"id": it["id"], "name": it["name"], "desc": it.get("form") or "",
                             "images": _card_images(name, d, "items", it["id"], man),
                             "prompts": prompt_list({"card": saved} if saved else {},
                                                    {"card": S.item_card_prompt(style, it, bible)})})
    man = man_of("scenes")
    for n, sid in bible.scene_ids.items():
        saved = (man.get(sid) or {}).get("prompt")
        out["scenes"].append({"id": sid, "name": n, "desc": bible.scenes[n],
                              "images": _card_images(name, d, "scenes", sid, man),
                              "prompts": prompt_list({"card": saved} if saved else {},
                                                     {"card": S.scene_card_prompt(style, n, bible.scenes[n], bible)})})
    for k in ("items", "scenes"):
        for x in out[k]:
            for p in x["prompts"]:
                p["label"] = "出图提示词"
    return jsonify(out)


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
