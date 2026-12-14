#!/usr/bin/env python3
"""
Agnes 漫剧生成器 - Web 后端
Flask API 服务，三步工作流：脚本管理 → 人物管理 → 制作片子
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

import requests
from flask import Flask, request, jsonify, send_file, send_from_directory, Response
from flask_cors import CORS
from werkzeug.utils import secure_filename

# ============================================================
# 路径配置
# ============================================================
SKILL_DIR = pathlib.Path(__file__).parent.parent  # .../skills/agnes-comic-drama
SCRIPTS_DIR = SKILL_DIR / "scripts"
WORKSPACE = pathlib.Path.home() / ".qclaw" / "workspace"
OUTPUT_BASE = WORKSPACE / "output"
CONFIG_FILE = SKILL_DIR / "web" / "config.json"

sys.path.insert(0, str(SCRIPTS_DIR))

app = Flask(__name__, static_folder="static", static_url_path="/static")

# Also serve the new public/ directory (one-click UI)
PUBLIC_DIR = SKILL_DIR / "public"
CORS(app)

# 拼进文件路径的 URL 参数（镜号、项目 ID、角色 ID）统一校验（第二轮任务 1.5，web/safe_paths.py）
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import safe_paths  # noqa: E402

safe_paths.install(app)

# ============================================================
# 导入 run.py 的函数
# ============================================================
import agnes_client
import compilers  # 出图模型 / 视频模型编译器（scripts/compilers）
import run as generator

# ============================================================
# 任务状态存储
# ============================================================
jobs: dict[str, dict] = {}

# ============================================================
# 任务日志：把后台任务线程里所有 print（含 agnes_client / run.py 的过程输出，
# 如"队列繁忙重试""任务状态 pending""下载视频"）带时间戳写进该任务的 logs，供前端实时显示。
# ============================================================
_job_log_target = threading.local()


class _JobStdout:
    """sys.stdout 代理：照常输出到控制台，同时按当前线程绑定的 job_id 把整行写入 jobs[job_id]["logs"]。"""

    def __init__(self, real):
        self._real = real
        self._buf = threading.local()

    def write(self, s):
        self._real.write(s)
        jid = getattr(_job_log_target, "job_id", None)
        if jid and jid in jobs:
            text = getattr(self._buf, "text", "") + s
            *lines, rest = text.split("\n")
            self._buf.text = rest
            ts = time.strftime("%H:%M:%S")
            logs = jobs[jid]["logs"]
            prefix = getattr(_job_log_target, "prefix", "")  # 多 Key 并行时的「[Key#n] 」
            for ln in lines:
                if not ln.strip():
                    continue
                body = prefix + ln.rstrip()
                # 与上一行内容相同（如反复的"队列繁忙重试""任务状态"）：合并为一行，刷新时间并计数，
                # 前端看到行首时间在跳就知道任务还在动。
                # 只在日志最后一行确实是本线程写的那行时才合并：多个线程往同一个任务写日志时，
                # 否则会把别的线程刚写的行覆盖掉。
                last = getattr(self._buf, "last", None)
                if last and last[0] == body and logs and last[2] == len(logs) - 1:
                    cnt = last[1] + 1
                    logs[-1] = f"[{ts}] {body}（×{cnt}）"
                    self._buf.last = (body, cnt, last[2])
                else:
                    logs.append(f"[{ts}] {body}")
                    self._buf.last = (body, 1, len(logs) - 1)
        return len(s)

    def flush(self):
        self._real.flush()

    def __getattr__(self, name):
        return getattr(self._real, name)


sys.stdout = _JobStdout(sys.stdout)


class _QuietJobPolling(logging.Filter):
    """控制台不记录前端每 2 秒一次的任务状态轮询（GET /api/jobs/...），其余请求照常记录。"""
    def filter(self, record):
        return "GET /api/jobs/" not in record.getMessage()


logging.getLogger("werkzeug").addFilter(_QuietJobPolling())


def start_job_thread(job_id: str, fn):
    """启动后台任务线程，并把该线程的 print 输出绑定到 jobs[job_id]["logs"]。"""
    def runner():
        _job_log_target.job_id = job_id
        try:
            fn()
        finally:
            _job_log_target.job_id = None
            _job_log_target.prefix = ""
    threading.Thread(target=runner, daemon=True).start()


STATUS = {
    "pending": "等待中",
    "running": "生成中",
    "done": "已完成",
    "failed": "失败",
}


# ============================================================
# 工具函数
# ============================================================

def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text())
        except Exception:
            pass
    return {}


def save_config(cfg: dict):
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))


def send_video_email(to_email: str, project_title: str, video_path: str) -> bool:
    """通过 Resend API 发送视频邮件（附件模式）。

    Args:
        to_email: 收件人邮箱
        project_title: 项目标题
        video_path: 视频文件路径

    Returns:
        True 发送成功, False 发送失败
    """
    cfg = load_config()
    resend_key = cfg.get("RESEND_API_KEY", "")
    email_from = cfg.get("EMAIL_FROM", "Agnes漫剧 <noreply@publishmy.site>")

    if not resend_key:
        print("⚠️ 未配置 RESEND_API_KEY，跳过邮件发送")
        return False

    video_file = pathlib.Path(video_path)
    if not video_file.exists():
        print(f"⚠️ 视频文件不存在：{video_path}")
        return False

    import base64
    video_bytes = video_file.read_bytes()
    video_b64 = base64.b64encode(video_bytes).decode("utf-8")
    file_size_mb = len(video_bytes) / (1024 * 1024)

    print(f"📧 发送邮件到 {to_email}（附件 {file_size_mb:.1f}MB）...")

    html_body = f"""\
<div style="font-family: -apple-system, 'Segoe UI', sans-serif; max-width: 560px; margin: 0 auto; background: #13131a; color: #e8e8f0; border-radius: 16px; overflow: hidden;">
  <div style="background: linear-gradient(135deg, #6c5ce7, #a29bfe); padding: 28px 24px; text-align: center;">
    <h1 style="margin: 0; font-size: 22px; color: white;">🎬 漫剧生成完成</h1>
  </div>
  <div style="padding: 24px;">
    <p style="font-size: 15px; line-height: 1.6; color: #e8e8f0;">
      你好！你的 AI 漫剧 <strong style="color: #a29bfe;">「{project_title}」</strong> 已生成完毕。
    </p>
    <p style="font-size: 14px; color: #8888a0; line-height: 1.6;">
      视频文件（{file_size_mb:.1f} MB）已作为附件随本邮件发送，请下载查看。
    </p>
    <hr style="border: none; border-top: 1px solid #2a2a3a; margin: 20px 0;">
    <p style="font-size: 11px; color: #555570; text-align: center;">
      由 Agnes 漫剧生成器自动发送
    </p>
  </div>
</div>
"""

    payload = {
        "from": email_from,
        "to": [to_email],
        "subject": f"🎬 漫剧已生成：{project_title}",
        "html": html_body,
        "attachments": [
            {
                "filename": f"{project_title}.mp4",
                "content": video_b64,
            }
        ],
    }

    try:
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=30,
        )
        if resp.status_code == 200:
            data = resp.json()
            print(f"✅ 邮件发送成功：{data.get('id', '')}")
            return True
        else:
            print(f"❌ Resend API 错误：{resp.status_code} {resp.text}")
            return False
    except Exception as e:
        print(f"❌ 邮件发送失败：{e}")
        return False


def get_env():
    local_cfg = load_config()
    api_key = local_cfg.get("AGNES_API_KEY", "")
    if api_key:
        return {"AGNES_API_KEY": api_key}
    api_key = os.environ.get("AGNES_API_KEY", "")
    if api_key:
        return {"AGNES_API_KEY": api_key}
    oc_path = pathlib.Path.home() / ".qclaw" / "openclaw.json"
    if oc_path.exists():
        try:
            cfg = json.loads(oc_path.read_text())
            skills = cfg.get("skills", {}).get("entries", {})
            for k, v in skills.items():
                if "agnes" in k.lower():
                    ak = v.get("env", {}).get("AGNES_API_KEY", "")
                    if ak:
                        return {"AGNES_API_KEY": ak}
        except Exception:
            pass
    return {"AGNES_API_KEY": ""}


def get_client_and_rl():
    """创建 AgnesClient 和 RateLimiter 实例"""
    env = get_env()
    if not env["AGNES_API_KEY"]:
        raise RuntimeError("未找到 AGNES_API_KEY，请在设置中配置")
    client = agnes_client.AgnesClient(api_key=env["AGNES_API_KEY"])
    rl = generator.RateLimiter(rpm=18)
    return client, rl


def get_video_clients() -> list:
    """批量生成视频用的客户端列表：config.json 里的 AGNES_API_KEYS_EXTRA 在前（去重），主 Key 排最后。

    每个 Key 在批量里各开一个工作线程（run.generate_videos），多一路抢免费视频队列的空位。
    主 Key 排最后：线程按顺序取活，剩下的镜头比 Key 少时，排在前面的先拿到。主 Key 平时用得最多，
    实测排队最慢（2026-11-30：额外 Key 约 7 分钟一镜，主 Key 约 25 分钟），收尾那几镜不该落到它手上。
    日志里主 Key 是编号最大的那个 [Key#n]。
    """
    client, _ = get_client_and_rl()
    keys = [client.api_key]
    clients = [client]
    for k in (load_config().get("AGNES_API_KEYS_EXTRA") or [])[::-1]:
        k = (k or "").strip()
        if k and k not in keys:
            keys.append(k)
            clients.append(agnes_client.AgnesClient(api_key=k))
    return clients[1:] + clients[:1]  # 主 Key 挪到最后


def get_video_clients_if_configured() -> None:
    """先把各个 Key 的客户端建好，续跑时才能按任务号找回提交它的 Key。没配 Key 就算了。"""
    try:
        get_video_clients()
    except Exception as e:
        print(f"⚠️ 还没有可用的 API Key：{e}")


def bind_job_thread(job_id: str):
    """返回给工作线程用的初始化函数：把线程日志绑定到任务上，多个线程时加「[Key#n] 」前缀。"""
    def init(idx: int, total: int):
        _job_log_target.job_id = job_id
        _job_log_target.prefix = f"[Key#{idx + 1}] " if total > 1 else ""
    return init


def get_project_dir(project_id: str) -> pathlib.Path:
    """获取项目目录，验证存在性"""
    p = OUTPUT_BASE / project_id
    return p


def validate_project(project_id: str):
    """验证项目存在，返回目录路径或 None"""
    p = get_project_dir(project_id)
    if not p.exists():
        return None
    return p


def load_script(project_dir: pathlib.Path) -> dict | None:
    """加载项目脚本"""
    sp = project_dir / "script.json"
    if sp.exists():
        try:
            return json.loads(sp.read_text())
        except Exception:
            pass
    return None


def save_script(project_dir: pathlib.Path, script: dict):
    """保存脚本"""
    sp = project_dir / "script.json"
    sp.write_text(json.dumps(script, ensure_ascii=False, indent=2))


def load_char_manifest(project_dir: pathlib.Path) -> dict:
    """加载角色卡 manifest"""
    mp = project_dir / "characters" / "manifest.json"
    if mp.exists():
        try:
            return json.loads(mp.read_text())
        except Exception:
            pass
    return {}


def load_sb_manifest(project_dir: pathlib.Path) -> dict:
    """加载分镜 manifest"""
    mp = project_dir / "storyboard" / "manifest.json"
    if mp.exists():
        try:
            return json.loads(mp.read_text())
        except Exception:
            pass
    return {}


_project_locks: dict[str, threading.Lock] = {}
_project_locks_guard = threading.Lock()


def project_image_lock(project_id: str) -> threading.Lock:
    """同一项目的角色卡/分镜生图任务串行执行（共用一把锁）。

    之前同时点多个「生成图片」会并发写同一个 C1_full.png，导致文件损坏、
    含该角色的分镜全部退化为无参考图生成；并发也会把 20 RPM 打满触发 429。
    """
    with _project_locks_guard:
        return _project_locks.setdefault(project_id, threading.Lock())


def project_style(p: pathlib.Path, meta: dict) -> str:
    """项目画风（逻辑在 scripts/run.py project_style，第二轮任务 1.4 挪过去给编译器共用）。"""
    return generator.project_style(p, meta)


def project_aspect(meta: dict) -> str:
    """画幅：portrait（竖屏 9:16，默认）/ landscape（横屏 16:9）。"""
    return "landscape" if meta.get("aspect") == "landscape" else "portrait"


def project_native_audio(meta: dict) -> bool:
    """音频方案：native（默认，保留 Agnes 视频原声：口型同步人声 + 音效）/ tts（edge-tts 配音 + 合成环境音）。"""
    return meta.get("audio_mode", "native") != "tts"


def project_transition(meta: dict) -> float:
    """镜头间交叉淡化时长（秒）：meta.transition，默认 0.1（见 run.DEFAULT_TRANSITION），限制在 0.1–2.0。"""
    try:
        return min(2.0, max(0.1, float(meta.get("transition", generator.DEFAULT_TRANSITION))))
    except (TypeError, ValueError):
        return generator.DEFAULT_TRANSITION


def load_project_meta(p: pathlib.Path) -> dict:
    mp = p / "meta.json"
    if mp.exists():
        try:
            return json.loads(mp.read_text())
        except Exception:
            pass
    return {}


def load_vid_manifest(project_dir: pathlib.Path) -> dict:
    """从视频目录重建视频 manifest"""
    vid_dir = project_dir / "videos"
    manifest = {}
    if vid_dir.exists():
        for f in vid_dir.glob("*.mp4"):
            sid = f.stem
            manifest[sid] = str(f)
    return manifest


# ============================================================
# 异步任务辅助
# ============================================================

def start_background_task(project_id: str, task_type: str, target_func, *args, **kwargs):
    """启动后台任务并返回 job_id"""
    job_id = f"{project_id}_{task_type}_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": task_type,
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def wrapper():
        jobs[job_id]["status"] = "running"
        try:
            result = target_func(*args, **kwargs)
            jobs[job_id]["status"] = "done"
            jobs[job_id]["result"] = result
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["logs"].append(f"❌ 错误：{e}")

    t = threading.Thread(target=wrapper, daemon=True)
    t.start()
    return job_id


# ============================================================
# 路由 — 页面
# ============================================================

@app.route("/")
def index():
    # Serve the new one-click UI from public/index.html
    return send_from_directory(PUBLIC_DIR, "index.html")


# ============================================================
# 路由 — 基础 API（模型/风格等）
# ============================================================

@app.route("/api/models", methods=["GET"])
def api_models():
    return jsonify({
        "text": ["agnes-2.0-flash", "agnes-1.5-flash"],
        "image": ["agnes-image-2.1-flash"],
        "video": ["agnes-video-v2.0"],
    })


@app.route("/api/styles", methods=["GET"])
def api_styles():
    return jsonify({
        "styles": list(generator.STYLE_PRESETS),
        "genres": ["仙侠", "宫斗", "江湖", "都市"],
    })


# ============================================================
# 路由 — 项目管理
# ============================================================

@app.route("/api/projects", methods=["GET"])
def api_list_projects():
    """列出所有项目"""
    projects = []
    if OUTPUT_BASE.exists():
        for d in sorted(OUTPUT_BASE.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if d.is_dir():
                script = load_script(d)
                try:  # 系列转换出的项目带剧名和集号，分镜页顶部的「切换集」下拉框用
                    pm = json.loads((d / "meta.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pm = {}
                projects.append({
                    "id": d.name,
                    "series": pm.get("series", ""),
                    "episode": pm.get("episode"),
                    "title": script.get("title", "") if script else d.name,
                    "has_script": (d / "script.json").exists(),
                    "has_characters": (d / "characters" / "manifest.json").exists(),
                    "has_storyboard": (d / "storyboard" / "manifest.json").exists(),
                    "has_videos": (d / "videos").exists() and any((d / "videos").glob("*.mp4")),
                    "has_final": (d / "final.mp4").exists(),
                    "modified": d.stat().st_mtime,
                })
    return jsonify({"projects": projects})


@app.route("/api/projects", methods=["POST"])
def api_create_project():
    """创建新项目"""
    body = request.get_json(force=True, silent=True) or {}
    theme = body.get("theme", "").strip()
    if not theme:
        return jsonify({"error": "请输入主题"}), 400

    style = body.get("style", "三渲二国风")
    genre = body.get("genre", "仙侠")
    duration = int(body.get("duration", 15))
    scene_duration = int(body.get("scene_duration", 5))
    n_scenes = int(body.get("n_scenes", 0)) or (duration // scene_duration)
    enable_tts = body.get("enable_tts", True)
    enable_sfx = body.get("enable_sfx", True)
    email = body.get("email", "").strip()
    aspect = "landscape" if body.get("aspect") == "landscape" else "portrait"
    audio_mode = "tts" if body.get("audio_mode") == "tts" else "native"

    # Use ASCII-safe slug for project ID
    slug = re.sub(r"[^a-zA-Z0-9]", "-", theme)[:20].strip("-") or "project"
    project_id = f"{slug}_{int(time.time())}"
    project_dir = OUTPUT_BASE / project_id
    project_dir.mkdir(parents=True, exist_ok=True)

    # 保存项目元信息
    meta = {
        "id": project_id,
        "theme": theme,
        "style": style,
        "genre": genre,
        "duration": duration,
        "scene_duration": scene_duration,
        "enable_tts": enable_tts,
        "enable_sfx": enable_sfx,
        "n_scenes": n_scenes,
        "email": email,
        "aspect": aspect,
        "audio_mode": audio_mode,
        "created_at": time.time(),
    }
    (project_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))

    return jsonify({"id": project_id, "meta": meta}), 201


@app.route("/api/projects/<project_id>", methods=["GET"])
def api_get_project(project_id: str):
    """获取项目详情"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    meta_path = p / "meta.json"
    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:
            pass

    script = load_script(p)
    char_manifest = load_char_manifest(p)
    sb_manifest = load_sb_manifest(p)
    vid_manifest = load_vid_manifest(p)

    return jsonify({
        "id": project_id,
        "meta": meta,
        "has_script": script is not None,
        "has_characters": bool(char_manifest),
        "has_storyboard": bool(sb_manifest),
        "has_videos": bool(vid_manifest),
        "has_final": (p / "final.mp4").exists(),
        "script": script,
        "character_count": len(char_manifest),
        "scene_count": len(script.get("scenes", [])) if script else 0,
    })


@app.route("/api/projects/<project_id>", methods=["DELETE"])
def api_delete_project(project_id: str):
    """删除项目"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    shutil.rmtree(p)
    return jsonify({"ok": True})


# ============================================================
# 路由 — 脚本管理
# ============================================================

@app.route("/api/projects/<project_id>/script", methods=["POST"])
def api_generate_script(project_id: str):
    """生成/重新生成脚本"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    meta_path = p / "meta.json"
    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:
            pass

    theme = meta.get("theme", "未命名")
    style = project_style(p, meta)
    genre = meta.get("genre", "仙侠")
    n_scenes = meta.get("n_scenes", 3)
    scene_duration = meta.get("scene_duration", 5)

    # 重置相关 checkpoint
    cp = generator.Checkpoint(p)
    cp.data.pop("script", None)
    cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))

    job_id = f"{project_id}_script_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "script",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            log(f"📝 开始生成脚本...")
            client, rl = get_client_and_rl()
            cp = generator.Checkpoint(p)
            script = generator.generate_script(
                client, theme, style, genre,
                n_scenes, scene_duration, rl,
                p / "script.json", cp,
            )
            jobs[job_id]["status"] = "done"
            jobs[job_id]["result"] = script
            log(f"✅ 脚本生成完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 脚本生成失败：{e}")

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


@app.route("/api/projects/<project_id>/script", methods=["GET"])
def api_get_script(project_id: str):
    """获取脚本"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本尚未生成"}), 404
    return jsonify(script)


@app.route("/api/projects/<project_id>/script", methods=["PUT"])
def api_update_script(project_id: str):
    """更新脚本（手动编辑保存）"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    body = request.get_json(force=True, silent=True)
    if not body:
        return jsonify({"error": "无效数据"}), 400

    save_script(p, body)
    return jsonify({"ok": True})


# ============================================================
# 路由 — 角色管理
# ============================================================

@app.route("/api/projects/<project_id>/characters", methods=["GET"])
def api_get_characters(project_id: str):
    """获取所有角色卡"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    char_manifest = load_char_manifest(p)
    char_dir = p / "characters"

    # 如果 manifest 缺少角色但图片存在，自动修复
    needs_fix = False
    if script:
        for char in script.get("characters", []):
            cid = char["id"]
            if cid not in char_manifest:
                # 检查磁盘上是否有该角色的图片
                char_images = []
                for img_type in ["sheet", "full", "close", "expr", "chibi"]:  # chibi：旧项目遗留
                    img_path = char_dir / f"{cid}_{img_type}.png"
                    if img_path.exists():
                        char_images.append(str(img_path))
                if char_images:
                    char_manifest[cid] = {"name": char.get("name", cid), "images": char_images}
                    needs_fix = True
    if needs_fix and char_dir.exists():
        (char_dir / "manifest.json").write_text(json.dumps(char_manifest, ensure_ascii=False, indent=2))

    characters = []
    if script:
        for char in script.get("characters", []):
            cid = char["id"]
            if char.get("no_card"):  # 系列剧只出现一镜的临时人物：不出卡，列表里不显示
                continue
            images = char_manifest.get(cid, {}).get("images", [])
            # 将绝对路径转为相对路径用于URL
            image_urls = []
            for img_path in images:
                img = pathlib.Path(img_path)
                if img.exists():
                    rel = img.relative_to(p)
                    image_urls.append(f"/api/project-files/{project_id}/{rel}")
            characters.append({
                **char,
                "images": image_urls,
                "has_images": len(image_urls) > 0,
            })

    return jsonify({"characters": characters})


@app.route("/api/projects/<project_id>/characters/<cid>", methods=["PUT"])
def api_update_character(project_id: str, cid: str):
    """更新角色信息（visual等）"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    body = request.get_json(force=True, silent=True) or {}
    found = False
    for char in script.get("characters", []):
        if char["id"] == cid:
            for k, v in body.items():
                if k in ("name", "visual", "personality", "age"):
                    char[k] = v
            found = True
            break

    if not found:
        return jsonify({"error": "角色不存在"}), 404

    save_script(p, script)
    return jsonify({"ok": True})


@app.route("/api/projects/<project_id>/characters/<cid>/generate", methods=["POST"])
def api_generate_character(project_id: str, cid: str):
    """为角色生成/重新生成图片"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    char_info = None
    for char in script.get("characters", []):
        if char["id"] == cid:
            char_info = char
            break
    if not char_info:
        return jsonify({"error": "角色不存在"}), 404

    char_dir = p / "characters"
    char_dir.mkdir(parents=True, exist_ok=True)

    def _reset_char():
        # 删除旧的角色图（在项目锁内执行，避免删掉另一个任务正在写的文件）
        for old in char_dir.glob(f"{cid}_*.png"):
            old.unlink(missing_ok=True)
        # 更新 manifest 移除该角色
        char_manifest = load_char_manifest(p)
        char_manifest.pop(cid, None)
        (char_dir / "manifest.json").write_text(json.dumps(char_manifest, ensure_ascii=False, indent=2))
        # generate_characters 使用 "characters" 作为整体 checkpoint key
        # 为了让单个角色能重新生成，需要重置整体 checkpoint
        cp = generator.Checkpoint(p)
        cp.data.pop("characters", None)
        cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))

    job_id = f"{project_id}_char_{cid}_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "character",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    # 传入完整脚本而非 mini_script，这样 generate_characters 会为所有角色生成
    # 但因为其他角色的图已存在，它们会被跳过，只有当前角色会被重新生成

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            lock = project_image_lock(project_id)
            if lock.locked():
                log(f"⏳ 本项目有其他生图任务在进行，排队等待...")
            with lock:
                _reset_char()
                log(f"🎨 生成角色 {char_info['name']} 的三联卡...")
                client, rl = get_client_and_rl()
                meta_path = p / "meta.json"
                meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
                style = project_style(p, meta)

                # 传入完整脚本，其他角色的已有图片会被跳过
                manifest = generator.generate_characters(
                    client, script, style,
                    char_dir, generator.Checkpoint(p), rl,
                    aspect=project_aspect(meta),
                )
            jobs[job_id]["status"] = "done"
            jobs[job_id]["result"] = manifest
            log(f"✅ 角色 {char_info['name']} 生成完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 角色生成失败：{e}")

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


# ============================================================
# 路由 — 分镜 & 视频
# ============================================================

@app.route("/api/projects/<project_id>/storyboard/manifest", methods=["GET"])
def api_get_storyboard_manifest(project_id: str):
    """获取分镜 manifest"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    return jsonify(load_sb_manifest(p))


@app.route("/api/projects/<project_id>/meta", methods=["PUT"])
def api_update_meta(project_id: str):
    """更新项目元信息"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    body = request.get_json(force=True, silent=True) or {}
    meta_path = p / "meta.json"
    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except Exception:
            pass
    for k, v in body.items():
        meta[k] = v
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return jsonify({"ok": True})

# ---------------- 批量生成的公用部分（项目页「生成分镜 / 生成视频」和系列页「批量」共用） ----------------

def reset_step(p: pathlib.Path, step: str) -> None:
    """清掉某一步（storyboard / videos）的进度记录，否则批量生成会以为已经做完而直接跳过。"""
    cp = generator.Checkpoint(p)
    for k in [k for k in cp.data if k == step or k.startswith(step + ".")]:
        cp.data.pop(k, None)
    cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))


def project_busy(project_id: str, exclude: str | None = None) -> list[str]:
    """这个项目上正在跑的任务（含系列批量任务当前处理到的项目）。"""
    return [j["id"] for j in jobs.values()
            if j["id"] != exclude and j.get("status") in ("pending", "running")
            and (j.get("project_id") == project_id or j.get("current_project") == project_id)]


def run_storyboard_all(project_id: str, p: pathlib.Path, script: dict, log) -> dict:
    """在任务线程里生成项目的全部分镜帧（已有的跳过）。"""
    lock = project_image_lock(project_id)
    if lock.locked():
        log(f"⏳ 本项目有其他生图任务在进行，排队等待...")
    with lock:
        log(f"🖼️ 开始生成分镜关键帧...")
        client, rl = get_client_and_rl()
        meta_path = p / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        style = project_style(p, meta)
        return generator.generate_storyboard(
            client, script, style, load_char_manifest(p),
            p / "storyboard", generator.Checkpoint(p), rl,
            aspect=project_aspect(meta),
        )


VIDEO_BATCH_MARKER = ".video_batch"


def run_videos_all(p: pathlib.Path, script: dict, job_id: str, log) -> dict:
    """在任务线程里生成项目的全部视频（已有的跳过），多 Key 并发，工作线程日志记到 job_id 上。"""
    log(f"📹 开始生成视频...")
    _, rl = get_client_and_rl()
    clients = get_video_clients()  # 主 Key + config.json 的 AGNES_API_KEYS_EXTRA，每个 Key 一个工作线程
    log(f"🔑 使用 {len(clients)} 个 API Key")
    meta_path = p / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    marker = p / VIDEO_BATCH_MARKER  # 批量进行中的标记：进程被停掉时留在盘上，下次启动据此接着做
    marker.write_text(str(time.time()), encoding="utf-8")
    try:
        manifest = generator.generate_videos(
            clients, script, load_sb_manifest(p),
            p / "videos", generator.Checkpoint(p), rl,
            scene_duration=meta.get("scene_duration", 5),
            style=project_style(p, meta),
            thread_init=bind_job_thread(job_id),
        )
    except Exception:
        marker.unlink(missing_ok=True)  # 任务自己报错结束的不自动重来
        raise
    marker.unlink(missing_ok=True)
    return manifest


@app.route("/api/projects/<project_id>/storyboard/generate-all", methods=["POST"])
def api_generate_all_storyboard(project_id: str):
    """生成全部分镜帧"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    reset_step(p, "storyboard")

    job_id = f"{project_id}_sb_all_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "storyboard",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            manifest = run_storyboard_all(project_id, p, script, log)
            jobs[job_id]["status"] = "done"
            jobs[job_id]["result"] = manifest
            log(f"✅ 分镜关键帧全部生成完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 分镜生成失败：{e}")

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


def storyboard_one(project_id: str, p: pathlib.Path, script: dict, scene: dict, log) -> dict:
    """出一镜分镜（单镜接口、顺推重出共用）：等本项目的生图锁，出图、下载、写 manifest、构图相似度检查、自动清晰化。"""
    sid = scene["id"]
    sb_dir = p / "storyboard"
    old_frame = sb_dir / f"{sid}.png"
    lock = project_image_lock(project_id)
    if lock.locked():
        log(f"⏳ 本项目有其他生图任务在进行，排队等待...")
    with lock:
        log(f"🖼️ 生成场景 {sid} 的分镜帧...")
        client, rl = get_client_and_rl()
        meta_path = p / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        style = project_style(p, meta)
        style_info = generator.STYLE_PRESETS.get(style, generator.STYLE_PRESETS["三渲二国风"])
        char_manifest = load_char_manifest(p)

        # 与批量生成共用：角色优先三视图（规则 7c），开了画面推演再挂上一镜画面，选过构图格子挂格子，
        # 再挂场景卡、道具卡，合计不超过出图模型的参考图上限（Agnes 4 张，scripts/continuity.py）
        import continuity
        req = continuity.storyboard_request(p, scene, style_info, script, char_manifest)
        ic = compilers.image_get(req["image_model"])  # 这一镜的出图模型（第四轮任务 1）
        ist = MODEL_CTX["image_status"](ic.key)
        if not ist["ok"]:  # 没接入 / 没配 Key：出图前就拦下
            raise RuntimeError(ist["why"])
        ref_images, missing, dropped = req["refs"], req["missing"], req["dropped"]
        if missing:
            # 缺参考图时直接失败，不再静默退化为文生图（否则会画出错误的角色）
            raise RuntimeError(f"出场角色 {missing} 缺少全身立绘参考图，请先生成角色卡")
        if dropped:
            log(f"⚠️ 参考图超过 {ic.max_refs} 张（{ic.label}），没挂上：{dropped}")
        if req["prev"]:
            log(f"🔗 挂上一镜 {req['prev']['sid']} 的画面（{req['prev']['source']}）")
        if ic.key != compilers.registry.DEFAULT_IMAGE:
            log(f"🖼️ 出图模型：{ic.label}")

        # 与批量生成共用同一套提示词（含 visual/blocking/负面词/角色一致性约束）
        prompt = req["prompt"]

        rl.wait()
        img_url = ic.generate(client, prompt, ic.size_for(project_aspect(meta)), ref_images if ref_images else None)

        # 下载：临时文件 + 校验 + 原子替换（成功后才覆盖旧分镜，失败时旧图保留）
        sb_dir.mkdir(parents=True, exist_ok=True)
        generator.download_image(img_url, old_frame)

        # 更新 manifest（锁内重新读取，避免覆盖其他任务刚写入的记录）
        sb_manifest = load_sb_manifest(p)
        import deps  # 分项指纹（任务阶段 7）：过期时说得出是哪一项变了
        sb_manifest[sid] = {"path": str(old_frame), "url": img_url, "prompt": prompt,
                            "sig": req["sig"], **continuity.manifest_extra(req),
                            "parts": deps.sb_parts(scene, style_info, req)}
        corr = continuity.layout_check(p, sid, req)
        if corr is not None:
            sb_manifest[sid]["layout_corr"] = corr
            if corr < continuity.GRID_LAYOUT_MIN_CORR:
                log(f"⚠️ 正式图和选中的构图格子对不上（相似度 {corr}），可能被参考图拽成了正面站桩，看一眼")
        (sb_dir / "manifest.json").write_text(json.dumps(sb_manifest, ensure_ascii=False, indent=2))

        # 脸太小的自动清晰化（失败只打印，不影响出图；项目 meta.json 的 auto_refine=false 可关）
        generator.auto_refine(client, rl, sb_dir, scene, script)
        return sb_manifest[sid]


@app.route("/api/projects/<project_id>/storyboard/<sid>/generate", methods=["POST"])
def api_generate_storyboard_scene(project_id: str, sid: str):
    """为某个场景生成分镜帧"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    scene = None
    for s in script.get("scenes", []):
        if s["id"] == sid:
            scene = s
            break
    if not scene:
        return jsonify({"error": "场景不存在"}), 404

    sb_dir = p / "storyboard"
    old_frame = sb_dir / f"{sid}.png"

    job_id = f"{project_id}_sb_{sid}_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "storyboard",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            storyboard_one(project_id, p, script, scene, log)
            jobs[job_id]["status"] = "done"
            log(f"✅ 场景 {sid} 分镜帧生成完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 分镜帧生成失败：{e}")

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


@app.route("/api/projects/<project_id>/storyboard/<sid>/refine", methods=["POST"])
def api_refine_storyboard_scene(project_id: str, sid: str):
    """手动清晰化一镜（不看脸大小阈值）。body: {"mode": "body" 一遍（身体） | "face" 二遍（面部） | "both" 两遍}，默认 both。
    原图备份在 storyboard/_orig/，处理结果直接换掉分镜图；视频首帧改发 base64（没有 Agnes url 了）。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    script = load_script(p)
    scene = next((s for s in (script or {}).get("scenes", []) if s["id"] == sid), None)
    if not scene:
        return jsonify({"error": "场景不存在"}), 404
    if not (p / "storyboard" / f"{sid}.png").exists():
        return jsonify({"error": "这一镜还没有分镜图"}), 400
    mode = (request.get_json(force=True, silent=True) or {}).get("mode", "both")
    if mode not in ("body", "face", "both"):
        return jsonify({"error": "mode 只能是 body / face / both"}), 400

    job_id = f"{project_id}_refine_{sid}_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {"id": job_id, "project_id": project_id, "task_type": "storyboard", "status": "pending",
                    "logs": [], "result": None, "created_at": time.time()}

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)
        try:
            import sb_refine
            lock = project_image_lock(project_id)
            if lock.locked():
                log("⏳ 本项目有其他生图任务在进行，排队等待...")
            with lock:
                log(f"✨ 清晰化 {sid}（{ {'body': '一遍·身体', 'face': '二遍·面部', 'both': '一遍加二遍'}[mode] }）...")
                client, rl = get_client_and_rl()
                sb_refine.refine_scene(client, rl, p / "storyboard", scene, script.get("characters", []),
                                       load_char_manifest(p), mode=mode, log=log)
            jobs[job_id]["status"] = "done"
            log(f"✅ {sid} 清晰化完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ {sid} 清晰化失败：{e}")

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


@app.route("/api/projects/<project_id>/storyboard/<sid>/refine/restore", methods=["POST"])
def api_restore_storyboard_scene(project_id: str, sid: str):
    """把清晰化过的分镜图还原成处理前的原图（和原 url）。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    if project_busy(project_id):
        return jsonify({"error": "这个项目还有任务在跑，等它结束再还原"}), 409
    import sb_refine
    try:
        with project_image_lock(project_id):
            entry = sb_refine.restore(p / "storyboard", sid)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "refine": entry.get("refine")})


@app.route("/api/projects/<project_id>/videos/generate-all", methods=["POST"])
def api_generate_all_videos(project_id: str):
    """生成全部视频"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    return jsonify({"job_id": start_videos_all_job(project_id, p, script), "status": "pending"})


def start_videos_all_job(project_id: str, p: pathlib.Path, script: dict) -> str:
    reset_step(p, "videos")

    job_id = f"{project_id}_vid_all_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "videos",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            manifest = run_videos_all(p, script, job_id, log)
            jobs[job_id]["status"] = "done"
            jobs[job_id]["result"] = manifest
            log(f"✅ 全部视频生成完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 视频生成失败：{e}")

    start_job_thread(job_id, _run)
    return job_id


@app.route("/api/projects/<project_id>/videos/<sid>/generate", methods=["POST"])
def api_generate_video_scene(project_id: str, sid: str):
    """为某个场景生成视频"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    scene = None
    for s in script.get("scenes", []):
        if s["id"] == sid:
            scene = s
            break
    if not scene:
        return jsonify({"error": "场景不存在"}), 404

    # 检查分镜帧
    sb_manifest = load_sb_manifest(p)
    frame_info = sb_manifest.get(sid, {})
    frame_url = frame_info.get("url", "")
    frame_path = frame_info.get("path", "")
    if not frame_url and not (frame_path and pathlib.Path(frame_path).exists()):
        return jsonify({"error": "该场景尚无分镜帧，请先生成分镜帧"}), 400
    st = MODEL_CTX["model_status"](compilers.model_of(p, scene))
    if not st["ok"]:  # 没接入 / 没配 Key：出片前就明确拦下（第二轮任务 2.5）
        return jsonify({"error": st["why"]}), 400

    adopt = bool((request.get_json(force=True, silent=True) or {}).get("adopt"))  # 出完直接采用（第三轮任务 2）
    return jsonify({"job_id": start_video_scene_job(project_id, p, script, scene, frame_info, adopt), "status": "pending"})


@app.route("/api/projects/<project_id>/scenes/<sid>/prompt-preview", methods=["GET"])
def api_prompt_preview(project_id: str, sid: str):
    """提示词预览（?kind=storyboard|video）：和真正出分镜/出视频走同一套函数，看到的就是会发出去的。不调接口、不花钱。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    script = load_script(p) or {}
    scene = next((s for s in script.get("scenes", []) if s["id"] == sid), None)
    if not scene:
        return jsonify({"error": "场景不存在"}), 404
    meta_path = p / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    style = project_style(p, meta)
    style_info = generator.STYLE_PRESETS.get(style, generator.STYLE_PRESETS["三渲二国风"])
    files = f"/api/project-files/{project_id}/"

    def url_of(path: str) -> str:
        try:
            return files + pathlib.Path(path).relative_to(p).as_posix()
        except ValueError:
            return ""

    if request.args.get("kind") == "video":
        frame_info = load_sb_manifest(p).get(sid, {})
        req, label = generator.video_request(p, scene, script, style_info, frame_info, preview=True, style_name=style,
                                             segments=True)
        image = req.get("first_frame") or (req.get("images") or [None])[0]
        sig_path = p / "videos" / ".sigs" / f"{sid}.json"
        used = json.loads(sig_path.read_text(encoding="utf-8")).get("prompt") if sig_path.exists() else None
        # 按这一镜当前选的视频模型编译（第二轮任务 2.5）；编译器给了逐张参考图（preview_refs）就逐张列出用途
        from compilers import registry
        mkey = compilers.model_of(p, scene)
        status = MODEL_CTX["model_status"](mkey)
        if req.get("preview_refs"):
            refs = [{"label": r["label"], "url": r["path"] if str(r["path"]).startswith("http") else url_of(r["path"])}
                    for r in req["preview_refs"]]
        else:
            refs = ([{"label": "第一帧（分镜图）", "url": image if str(image).startswith("http") else url_of(image)}]
                    if image else [])
        warnings = ([] if image or req.get("preview_refs") else ["这一镜还没有分镜图，出视频会失败"]) + list(req.get("warnings") or [])
        if not status["ok"]:
            warnings.insert(0, status["why"] + "：现在只能预览，出片会被拦下")
        est = registry.estimate(mkey, req.get("duration") or generator.scene_seconds(scene, meta.get("scene_duration", 5)),
                                req.get("resolution") or (req.get("body") or {}).get("resolution"))
        return jsonify({
            "kind": "video", "style": style, "mode": label, "prompt": req["prompt"], "segments": req.get("segments"),
            "model": mkey, "model_label": registry.label(mkey), "model_ok": status["ok"],
            "estimate": est,
            "seconds": generator.scene_seconds(scene, meta.get("scene_duration", 5)),
            "refs": refs,
            "audios": req.get("audios", []),
            "warnings": warnings,
            "used_prompt": used,
        })
    import continuity
    req = continuity.storyboard_request(p, scene, style_info, script, load_char_manifest(p), segments=True)
    ref_images, missing, dropped = req["refs"], req["missing"], req["dropped"]
    ic = compilers.image_get(req["image_model"])
    warnings = []
    if missing:
        warnings.append(f"出场角色 {missing} 缺少角色卡，出分镜会失败")
    if dropped:
        warnings.append(f"参考图超过 {ic.max_refs} 张（{ic.label}），没挂上：{dropped}")
    sw = generator.image_switch_reason(p, scene, load_sb_manifest(p).get(sid) or {})         if (p / "storyboard" / f"{sid}.png").exists() else None
    if sw:
        warnings.append(sw)
    return jsonify({
        "kind": "storyboard", "style": style, "prompt": req["prompt"], "segments": req.get("segments"),
        "image_model": ic.key, "image_model_label": ic.label, "image_model_id": ic.model_id(),
        "size": ic.size_for(project_aspect(meta)),
        "refs": [{"label": f"{role}·{pathlib.Path(r).stem}", "url": url_of(r)} for r, role in zip(ref_images, req["roles"])],
        "warnings": warnings,
        "used_prompt": (load_sb_manifest(p).get(sid) or {}).get("prompt") or None,
    })


@app.route("/api/projects/<project_id>/stale", methods=["GET"])
def api_stale(project_id: str):
    """已出的分镜/视频里，哪些和现在会发出去的提示词、参考图对不上（圣经、画风、卡片、展开稿改过之后）。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    meta_path = p / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    style_info = generator.STYLE_PRESETS.get(project_style(p, meta), generator.STYLE_PRESETS["三渲二国风"])
    script = load_script(p) or {}
    out = generator.stale_report(p, script, style_info)
    out["refs"] = storyboard_ref_issues(p, script, style_info)
    return jsonify(out)


def storyboard_ref_issues(p: pathlib.Path, script: dict, style_info: dict) -> dict:
    """每镜出分镜时参考图的问题（按现在的设置算，没出图的镜头也算，出图前就能看到）：
    {镜号: {"dropped": [超出出图模型上限、挂不上的参考图名], "missing": [缺角色卡的角色名], "limit": 上限, "model": 出图模型名}}。
    用户 2026-12-14：Agnes 出图只能挂 4 张，挂不全时要在镜头格子里提醒。"""
    import continuity
    names = {c.get("id"): c.get("name") or c.get("id") for c in script.get("characters", [])}
    try:
        names.update({k: v.get("name") or k for k, v in json.loads((p / "items" / "manifest.json").read_text(encoding="utf-8")).items()})
    except Exception:
        pass
    role_names = {"场景": "场景卡", "上一镜": "上一镜画面", "构图": "构图格子", "道具": "道具卡"}
    out = {}
    for scene in script.get("scenes", []):
        try:
            req = continuity.storyboard_request(p, scene, style_info, script)
        except Exception:
            continue
        if req.get("dropped") or req.get("missing"):
            ic = compilers.image_get(req["image_model"])
            out[scene["id"]] = {"dropped": [names.get(d) or role_names.get(d) or d for d in req.get("dropped") or []],
                                "missing": [names.get(m) or m for m in req.get("missing") or []],
                                "limit": ic.max_refs, "model": ic.label}
    return out


def start_video_scene_job(project_id: str, p: pathlib.Path, script: dict, scene: dict, frame_info: dict,
                          adopt: bool = False) -> str:
    """单镜出片。第三轮任务 2：每次出片另存一个版本（videos/_takes/），这一镜已经有视频时默认不替换，
    adopt=True（出片时勾了「出完直接采用」）才替换当前版本。"""
    sid = scene["id"]
    # 不提前删除旧视频：新视频下载校验成功后才原子替换，重做失败时旧视频保留
    vid_dir = p / "videos"
    old_vid = vid_dir / f"{sid}.mp4"

    job_id = f"{project_id}_vid_{sid}_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "video",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            log(f"📹 生成场景 {sid} 的视频...")
            # Agnes 的客户端只在这一镜用 Agnes 时才建（项目全切到 Seedance 时不要求有 Agnes Key）
            client = get_client_and_rl()[0] if generator.scene_provider(p, scene) == "agnes" else None
            meta_path = p / "meta.json"
            meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
            scene_duration = meta.get("scene_duration", 5)

            style = project_style(p, meta)
            style_info = generator.STYLE_PRESETS.get(style, generator.STYLE_PRESETS["三渲二国风"])
            vid_dir.mkdir(parents=True, exist_ok=True)
            # 与批量生成共用（run.generate_scene_video）：按这一镜的视频模型选客户端；首尾帧 / reference 按镜头选；
            # 出完插帧补一拍二（原片留成 .raw.mp4），记指纹和出片信息（模型、模型 ID、实际时长）
            res = generator.generate_scene_video(client, p, scene, script, style_info, frame_info, old_vid,
                                                 scene_duration, None, style, log=log, adopt=adopt)
            jobs[job_id]["result"] = {"take": res.get("take"), "adopted": res.get("adopted")}

            # 更新 checkpoint
            cp = generator.Checkpoint(p)
            cp.data[f"videos.{sid}"] = "done"
            cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))

            jobs[job_id]["status"] = "done"
            log(f"✅ 场景 {sid} 视频生成完成")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 视频生成失败：{e}")

    start_job_thread(job_id, _run)
    return job_id


def resume_interrupted_videos() -> None:
    """启动时接着做上次被打断的出片：批量任务按标记整批续上，单镜任务按 videos/.pending 里的任务号续上。"""
    if not OUTPUT_BASE.is_dir():
        return
    for p in sorted(OUTPUT_BASE.iterdir()):
        if not p.is_dir() or p.name.startswith("_"):
            continue
        batch = (p / VIDEO_BATCH_MARKER).exists()
        import takes as T
        pending = T.pending_sids(p)  # videos/.pending（升级前提交的）和 videos/.incoming/.pending（第三轮任务 2 起）
        if not batch and not pending:
            continue
        script = load_script(p)
        if not script:
            continue
        try:
            if batch:
                job = start_videos_all_job(p.name, p, script)
                print(f"♻️ 续跑批量出片：{p.name}（{len(pending)} 镜已提交过）→ {job}")
                continue
            sb = load_sb_manifest(p)
            for sid in pending:
                scene = next((s for s in script.get("scenes", []) if s["id"] == sid), None)
                if scene:
                    job = start_video_scene_job(p.name, p, script, scene, sb.get(sid, {}))  # 采用与否看 .incoming/<镜号>.adopt
                    print(f"♻️ 续跑单镜：{p.name} {sid} → {job}")
        except Exception as e:
            print(f"⚠️ {p.name} 续跑失败：{e}")


# ============================================================
# 路由 — 成片 & 场景管理
# ============================================================

@app.route("/api/projects/<project_id>/render", methods=["POST"])
def api_render(project_id: str):
    """拼接成片"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    # 删除旧成片
    for f in ["final.mp4", "final_with_sub.mp4", "final_with_audio.mp4", "final_lipsync.mp4"]:
        (p / f).unlink(missing_ok=True)

    # 重置 edit checkpoint
    cp = generator.Checkpoint(p)
    cp.data.pop("edit", None)
    cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))

    job_id = f"{project_id}_render_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "render",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            log(f"🎬 开始拼接成片...")
            meta_path = p / "meta.json"
            meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
            scene_duration = meta.get("scene_duration", 5)
            vid_manifest = load_vid_manifest(p)

            native = project_native_audio(meta)
            transition = project_transition(meta)
            result = generator.edit_final(
                p, script, vid_manifest,
                generator.Checkpoint(p),
                scene_duration=scene_duration,
                keep_audio=native,
                transition=transition,
            )
            if native:
                log(f"🎙️ 原声模式：保留视频原声（人声+音效），跳过 TTS 与合成环境音")

            # 可选 TTS + 音效（原声模式下跳过）
            if not native and (meta.get("enable_tts") or meta.get("enable_sfx")):
                log(f"🎙️ 生成 TTS 配音...")
                tts_manifest = {}
                if meta.get("enable_tts"):
                    tts_manifest = generator.generate_tts(
                        script, p / "audio", generator.Checkpoint(p),
                        scene_duration=scene_duration,
                        vid_manifest=vid_manifest,
                        transition=transition,
                    )

                sfx_manifest = {}
                if meta.get("enable_sfx"):
                    log(f"🔊 合成场景背景音...")
                    client, rl = get_client_and_rl()
                    sfx_manifest = generator.generate_sfx(
                        client, script, p / "sfx",
                        generator.Checkpoint(p), rl,
                        vid_manifest=vid_manifest,
                        transition=transition,
                        scene_duration=scene_duration,
                    )

                if tts_manifest or sfx_manifest:
                    log(f"🎚️ 混音...")
                    final_with_audio = generator.mix_audio(
                        p, script, tts_manifest, sfx_manifest,
                        generator.Checkpoint(p),
                        scene_duration=scene_duration,
                        vid_manifest=vid_manifest,
                        transition=transition,
                    )
                    if final_with_audio:
                        log(f"✅ 混音成片：{final_with_audio}")

            if result:
                jobs[job_id]["status"] = "done"
                jobs[job_id]["result"] = str(result)
                log(f"✅ 成片已生成")
            else:
                jobs[job_id]["status"] = "failed"
                log(f"❌ 成片拼接失败")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 成片生成失败：{e}")

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


@app.route("/api/projects/<project_id>/scenes/order", methods=["PUT"])
def api_update_scene_order(project_id: str):
    """调整场景顺序"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    body = request.get_json(force=True, silent=True) or {}
    order = body.get("order", [])  # ["S03", "S01", "S02"]
    if not order:
        return jsonify({"error": "无效顺序"}), 400

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    # 重新排列场景
    scene_map = {s["id"]: s for s in script.get("scenes", [])}
    new_scenes = []
    for sid in order:
        if sid in scene_map:
            new_scenes.append(scene_map[sid])
    # 追加不在 order 中的场景
    for s in script.get("scenes", []):
        if s["id"] not in order:
            new_scenes.append(s)

    script["scenes"] = new_scenes
    save_script(p, script)
    return jsonify({"ok": True})


@app.route("/api/projects/<project_id>/scenes/<sid>", methods=["DELETE"])
def api_delete_scene(project_id: str, sid: str):
    """删除场景"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    removed = [s for s in script.get("scenes", []) if s["id"] == sid]
    script["scenes"] = [s for s in script.get("scenes", []) if s["id"] != sid]
    save_script(p, script)

    # 不真删：镜头数据、分镜图、视频一起挪进 _deleted/<时间>_<镜号>/，点错了还能拿回来
    dest = p / "_deleted" / f"{time.strftime('%Y%m%d_%H%M%S')}_{sid}"
    dest.mkdir(parents=True, exist_ok=True)
    if removed:
        (dest / "scene.json").write_text(json.dumps(removed[0], ensure_ascii=False, indent=2), encoding="utf-8")
    for f in (p / "storyboard" / f"{sid}.png", p / "videos" / f"{sid}.mp4"):
        if f.exists():
            shutil.move(str(f), str(dest / f.name))

    return jsonify({"ok": True, "backup": str(dest.relative_to(p)).replace("\\", "/")})


# 一键清空：批量生成会跳过已经存在的分镜/视频，要整批重出就得先清空。
# 不真删，挪进 <目录>_old/<时间>/，点错了还能拿回来。
CLEAR_TARGETS = {
    "storyboard": ("storyboard", ("*.png", "manifest.json")),
    "videos": ("videos", ("*.mp4",)),
}


@app.route("/api/projects/<project_id>/<kind>/clear", methods=["POST"])
def api_clear_outputs(project_id: str, kind: str):
    """把项目的全部分镜帧（kind=storyboard）或全部视频（kind=videos）挪到 *_old/<时间>/，并重置对应进度。"""
    if kind not in CLEAR_TARGETS:
        return jsonify({"error": "只能清空 storyboard 或 videos"}), 400
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    if project_busy(project_id):  # 正在生成时挪走文件，视频会找不到首帧、新出的图也会被一起挪走
        return jsonify({"error": "这个项目还有任务在跑，等它结束再清空"}), 409

    sub, patterns = CLEAR_TARGETS[kind]
    src = p / sub
    files = sorted({f for pat in patterns for f in src.glob(pat) if f.is_file()}) if src.exists() else []
    dest = None
    if files:
        dest = p / f"{sub}_old" / time.strftime("%Y%m%d_%H%M%S")
        dest.mkdir(parents=True, exist_ok=True)
        for f in files:
            shutil.move(str(f), str(dest / f.name))

    reset_step(p, kind)  # 不然「生成分镜 / 生成视频」会以为已经做完而直接跳过

    moved = [f.name for f in files if f.name != "manifest.json"]
    return jsonify({"ok": True, "moved": len(moved),
                    "backup": str(dest.relative_to(p)).replace("\\", "/") if dest else None})


# ============================================================
# 路由 — 编辑器（剪辑）
# ============================================================

@app.route("/editor.html")
def editor_page():
    """编辑器独立页面。"""
    # 直接读文件返回，完全接管缓存头，避免 send_file 覆盖导致界面更新后看不到变化
    data = (PUBLIC_DIR / "editor.html").read_bytes()
    resp = Response(data, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/result.html")
def result_page():
    """剪辑成片结果页。"""
    data = (PUBLIC_DIR / "result.html").read_bytes()
    resp = Response(data, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/jobs.html")
def jobs_page():
    """任务看板：查看所有生成请求的实时进度。"""
    data = (PUBLIC_DIR / "jobs.html").read_bytes()
    resp = Response(data, mimetype="text/html; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/theme.css")
def theme_css():
    """统一设计系统样式。"""
    data = (PUBLIC_DIR / "theme.css").read_bytes()
    resp = Response(data, mimetype="text/css; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@app.route("/sidebar.css")
def sidebar_css():
    """统一左侧菜单栏样式组件。"""
    data = (PUBLIC_DIR / "sidebar.css").read_bytes()
    resp = Response(data, mimetype="text/css; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@app.route("/sidebar.js")
def sidebar_js():
    """统一左侧菜单栏逻辑组件。"""
    data = (PUBLIC_DIR / "sidebar.js").read_bytes()
    resp = Response(data, mimetype="application/javascript; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@app.route("/videos/<filename>")
def serve_example_video(filename: str):
    """示例作品视频（public/videos/）。本地直接由 Flask 托管；
    线上由 Vercel 静态目录优先命中，不会走到此路由。"""
    vid_dir = (PUBLIC_DIR / "videos").resolve()
    target = (vid_dir / filename).resolve()
    if not safe_paths.inside(vid_dir, target):
        return jsonify({"error": "非法路径"}), 403
    if not target.exists():
        return jsonify({"error": "文件不存在"}), 404
    return send_file(target)


@app.route("/music/<filename>")
def serve_builtin_music(filename: str):
    """内置音乐（public/music/）。"""
    music_dir = (PUBLIC_DIR / "music").resolve()
    target = (music_dir / filename).resolve()
    if not safe_paths.inside(music_dir, target):
        return jsonify({"error": "非法路径"}), 403
    if not target.exists():
        return jsonify({"error": "文件不存在"}), 404
    return send_file(target)


# ============================================================
# 曲库：自动扫描 public/music/ 下的音频文件（放新曲子刷新即可，无需改代码）
# 命名约定：中文名_作者-曲名.mp3（第一个 "_" 前为中文名，其后第一个 "-" 分隔作者与曲名）
# ============================================================
MUSIC_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac"}
_BUILTIN_MUSIC_META = {
    "builtin-lofi.mp3": ("轻快活泼", "Monkeys Spinning Monkeys · Kevin MacLeod（CC BY 3.0，25s 循环片段）"),
    "builtin-epic.mp3": ("诙谐史诗", "Fluffing a Duck · Kevin MacLeod（CC BY 3.0，25s 循环片段）"),
    "builtin-suspense.mp3": ("悬疑紧张", "Investigations · Kevin MacLeod（CC BY 3.0，25s 循环片段）"),
}
_music_dur_cache: dict[str, tuple[float, float]] = {}


def music_library() -> list[dict]:
    """曲库清单：显示名优先取 public/music/library.json，其次内置表，最后按文件名解析。"""
    music_dir = PUBLIC_DIR / "music"
    items = []
    if not music_dir.exists():
        return items
    manifest = {}
    lib_json = music_dir / "library.json"
    if lib_json.exists():
        try:
            for it in json.loads(lib_json.read_text(encoding="utf-8")).get("items", []):
                if it.get("file"):
                    manifest[it["file"]] = it
        except Exception as e:
            print(f"⚠️ public/music/library.json 解析失败：{e}")
    order_of = {name: i for i, name in enumerate(manifest)}  # 清单内按清单顺序，其余排在后面
    for f in sorted(music_dir.iterdir(), key=lambda x: (order_of.get(x.name, 10_000), x.name)):
        if not f.is_file() or f.suffix.lower() not in MUSIC_EXTS:
            continue
        mtime = f.stat().st_mtime
        cached = _music_dur_cache.get(f.name)
        if cached and cached[0] == mtime:
            dur = cached[1]
        else:
            dur = generator.get_video_duration(f)
            _music_dur_cache[f.name] = (mtime, dur)
        if f.name in manifest:
            name = manifest[f.name].get("name") or f.stem
            desc = manifest[f.name].get("desc") or ""
        elif f.name in _BUILTIN_MUSIC_META:
            name, desc = _BUILTIN_MUSIC_META[f.name]
        else:
            stem = f.stem
            name, rest = (stem.split("_", 1) + [""])[:2] if "_" in stem else (stem, "")
            artist, title = (rest.split("-", 1) + [""])[:2] if "-" in rest else (rest, "")
            title = title.replace("-", " ").replace("_", " ").strip().title()
            desc = " · ".join(x for x in (title, artist) if x) + "（Pixabay）"
        items.append({"file": f.name, "name": name, "desc": desc,
                      "duration": round(dur, 1) if dur else None})
    return items


@app.route("/api/music/library", methods=["GET"])
def api_music_library():
    return jsonify({"items": music_library()})


# ---------------- 视频模式（首尾帧 / reference 挂角色参考音） ----------------

def _voice_ref_url(project_id: str, p: pathlib.Path, f: pathlib.Path) -> str:
    """参考音文件的访问地址：剧目录里的走 series-files，项目里的走 project-files。"""
    v = f"?v={int(f.stat().st_mtime)}"
    for d in generator.voice_ref_dirs(p):
        if f.parent == d and d != p / "characters" / "voices":
            series = d.parent.parent.name
            return f"/api/series-files/{series}/characters/voices/{f.name}{v}"
    return f"/api/project-files/{project_id}/characters/voices/{f.name}{v}"


@app.route("/api/projects/<project_id>/video-modes", methods=["GET"])
def api_video_modes(project_id: str):
    """每镜的视频模式设置和实际会用的模式、要挂的参考音；以及本项目能用的角色参考音。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    script = load_script(p) or {}
    refs = generator.project_voice_refs(p)
    names = {c["id"]: c.get("name", c["id"]) for c in script.get("characters", [])}
    scenes = {}
    for s in script.get("scenes", []):
        mode, voices = generator.resolve_video_mode(s, refs)
        scenes[s["id"]] = {"setting": s.get("video_mode") or "auto", "mode": mode, "voices": voices}
    return jsonify({"scenes": scenes,
                    "voices": {cid: {"name": names.get(cid, cid), "url": _voice_ref_url(project_id, p, f)}
                               for cid, f in refs.items()}})


@app.route("/api/projects/<project_id>/scenes/<sid>/video-mode", methods=["POST"])
def api_set_video_mode(project_id: str, sid: str):
    """设置某镜的视频模式。body: {mode: auto | keyframe | reference}"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    mode = (request.get_json(force=True, silent=True) or {}).get("mode")
    if mode not in generator.VIDEO_MODES:
        return jsonify({"error": "模式只能是 auto、keyframe、reference"}), 400
    script = load_script(p)
    scene = next((s for s in (script or {}).get("scenes", []) if s["id"] == sid), None)
    if not scene:
        return jsonify({"error": "镜头不存在"}), 404
    if mode == "auto":
        scene.pop("video_mode", None)
    else:
        scene["video_mode"] = mode
    save_script(p, script)
    m, voices = generator.resolve_video_mode(scene, generator.project_voice_refs(p))
    return jsonify({"ok": True, "setting": mode, "mode": m, "voices": voices})


@app.route("/api/projects/<project_id>/edit/scenes", methods=["GET"])
def api_edit_scenes(project_id: str):
    """列出可用于剪辑的场景：时长、视频/分镜 URL、对白、站位等。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    vid_manifest = load_vid_manifest(p)
    scenes = []
    for s in script.get("scenes", []):
        sid = s["id"]
        vp = pathlib.Path(vid_manifest[sid]) if vid_manifest.get(sid) else None
        dur = generator.get_video_duration(vp) if (vp and vp.exists()) else None
        scenes.append({
            "sid": sid,
            "location": s.get("location", ""),
            "time": s.get("time", ""),
            "camera": s.get("camera", ""),
            "mood": s.get("mood", ""),
            "action": s.get("action", ""),
            "visual": s.get("visual", ""),
            "blocking": s.get("blocking", ""),
            "dialogue": s.get("dialogue", []),
            "caption": s.get("caption") or "",
            "intros": generator.intros_with_positions(p, sid, s.get("intros")),  # 人物出场竖排字幕，拼片时画上去，剪辑器预览照着叠
            "duration": round(dur, 3) if dur else None,
            "video_url": (
                f"/api/project-files/{project_id}/videos/{sid}.mp4"
                if (vp and vp.exists()) else None
            ),
            "thumb_url": f"/api/project-files/{project_id}/storyboard/{sid}.png",
        })

    # 已导出的剪辑成片
    edited_with_audio = (p / "edited_final_with_audio.mp4")
    edited_silent = (p / "edited_final.mp4")
    edited_url = None
    if edited_with_audio.exists():
        edited_url = f"/api/project-files/{project_id}/edited_final_with_audio.mp4"
    elif edited_silent.exists():
        edited_url = f"/api/project-files/{project_id}/edited_final.mp4"

    # 音频轨可用性（供前端分轨编辑器展示）
    tts_avail = (p / "tts_mixed.m4a").exists() or (p / "edit_audio" / "tts_manifest.json").exists()
    sfx_manifest = p / "sfx" / "sfx_manifest.json"
    amb_avail = False
    if sfx_manifest.exists():
        try:
            _sm = json.loads(sfx_manifest.read_text())
            amb_avail = any(v.get("path") for v in _sm.values())
        except Exception:
            amb_avail = False
    music_dir = p / "music"
    music_file = None
    music_url = None
    if music_dir.exists():
        for ext in ("mp3", "wav", "m4a", "ogg"):
            cand = [f for f in music_dir.glob(f"*.{ext}") if f.is_file()]
            if cand:
                chosen = load_project_meta(p).get("music_file")
                music_file = chosen if any(c.name == chosen for c in cand) else cand[0].name
                music_url = f"/api/project-files/{project_id}/music/{music_file}"
                break
    audio_tracks = {
        "tts": {"label": "🎙️ 配音", "available": bool(tts_avail),
                "enabled": bool(tts_avail), "volume": 1.0},
        "ambient": {"label": "🌊 场景音", "available": bool(amb_avail),
                    "enabled": bool(amb_avail), "volume": 0.32},
        "music": {"label": "🎵 音乐", "available": music_file is not None,
                  "enabled": False, "volume": 0.5, "url": music_url, "filename": music_file},
    }

    return jsonify({
        "scenes": scenes,
        "edited_url": edited_url,
        "has_audio": edited_with_audio.exists(),
        "audio_tracks": audio_tracks,
        "characters": [
            {"id": c.get("id"), "name": c.get("name", c.get("id"))}
            for c in script.get("characters", [])
        ],
        "total_duration": round(sum((s.get("duration") or 0) for s in scenes), 2),
    })


@app.route("/api/projects/<project_id>/edit/narration", methods=["GET", "PUT"])
def api_edit_narration(project_id: str):
    """剪辑器旁白轨：读 / 存声音设置和逐句覆盖（项目的 narration.json）。GET 顺带配好每句音频，返回时长。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404
    scenes = script.get("scenes", [])
    if request.method == "PUT":
        body = request.get_json(force=True, silent=True) or {}
        try:
            generator.save_narration(p, scenes, body.get("settings") or {}, body.get("items") or [])
        except (TypeError, ValueError):
            return jsonify({"error": "旁白数据格式不对"}), 400
    settings, items = generator.load_narration(p, scenes)
    for it in items:
        it.update(_narration_audio_info(project_id, p, it["text"], settings))
    return jsonify({"settings": settings, "items": items, "defaults": generator.narration_settings()})


def _narration_audio_info(project_id: str, p: pathlib.Path, text: str, settings: dict) -> dict:
    mp3 = generator.narration_audio(p, text, settings)
    if not mp3:
        return {"url": None, "duration": None}
    return {"url": f"/api/project-files/{project_id}/narration/{mp3.name}",
            "duration": round(generator.get_audio_duration(mp3), 2)}


@app.route("/api/projects/<project_id>/edit/narration/tts", methods=["POST"])
def api_edit_narration_tts(project_id: str):
    """试听：按给定文字和声音设置配一句（不改 narration.json）。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    body = request.get_json(force=True, silent=True) or {}
    text = str(body.get("text") or "").strip()
    if not text or len(text) > 200:
        return jsonify({"error": "旁白文字要 1–200 字"}), 400
    info = _narration_audio_info(project_id, p, text, generator.narration_settings(body.get("settings")))
    if not info["url"]:
        return jsonify({"error": "配音失败（检查网络，或声音名写错了）"}), 502
    return jsonify(info)


@app.route("/api/projects/<project_id>/edit/subtitles", methods=["GET", "PUT"])
def api_edit_subtitles(project_id: str):
    """剪辑器字幕轨：每条字幕挂在哪一镜、几秒到几秒。PUT 只存手动调过的。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404
    if request.method == "PUT":
        body = request.get_json(force=True, silent=True) or {}
        try:
            generator.save_subtitles(p, script, body.get("items") or [])
        except (TypeError, ValueError, KeyError):
            return jsonify({"error": "字幕数据格式不对"}), 400
    return jsonify({"items": generator.load_subtitles(p, script)})


@app.route("/api/projects/<project_id>/edit/intro-position", methods=["PUT"])
def api_edit_intro_position(project_id: str):
    """人物竖排字幕拖到的位置。body: {sid, name, x, y}（画面比例）；x 为 null 恢复默认。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    body = request.get_json(force=True, silent=True) or {}
    sid, name = str(body.get("sid") or ""), str(body.get("name") or "")
    if not safe_paths.valid_sid(sid) or not name:
        return jsonify({"error": "参数不完整"}), 400
    try:
        generator.save_intro_position(p, sid, name, body.get("x"), body.get("y"))
    except (TypeError, ValueError):
        return jsonify({"error": "位置格式不对"}), 400
    return jsonify({"ok": True})


@app.route("/api/projects/<project_id>/edit/render", methods=["POST"])
def api_edit_render(project_id: str):
    """按 edits 重新剪辑导出成片。

    body: {"edits": [{"sid","in","out","enabled"}], "with_audio": bool}
    """
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404

    body = request.get_json(force=True, silent=True) or {}
    edits = body.get("edits", [])
    with_audio = body.get("with_audio", True)
    audio_tracks = body.get("audio_tracks")
    audio_clips = body.get("audio_clips")
    subtitle_disabled = body.get("subtitle_disabled")
    # 转场：请求里带了就用请求的（剪辑器可调），否则用项目设置（默认 0.8s）
    edit_transition = project_transition({"transition": body["transition"]} if body.get("transition") is not None
                                         else load_project_meta(p))
    if not edits:
        return jsonify({"error": "edits 为空"}), 400

    job_id = f"{project_id}_edit_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "edit",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            log("✂️ 开始剪辑导出...")
            out = generator.edit_render(
                p, script, edits,
                generator.Checkpoint(p),
                scene_duration=int((load_meta_duration(p))),
                with_audio=bool(with_audio),
                audio_tracks=audio_tracks,
                audio_clips=audio_clips,
                subtitle_disabled=subtitle_disabled,
                native_audio=project_native_audio(load_project_meta(p)),
                transition=edit_transition,
            )
            if out:
                jobs[job_id]["status"] = "done"
                jobs[job_id]["result"] = str(out)
                log(f"✅ 剪辑成片：{out}")
            else:
                jobs[job_id]["status"] = "failed"
                log("❌ 剪辑失败")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 剪辑异常：{e}")
            import traceback
            traceback.print_exc()

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


def _extract_json(text):
    """从模型输出里尽量解析出 JSON 对象（容忍 ```json 包裹）。"""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        nl = t.find("\n")
        end = t.rfind("```")
        if nl != -1 and end != -1:
            t = t[nl + 1:end].strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    s = t.find("{"); e = t.rfind("}")
    if s != -1 and e != -1 and e > s:
        try:
            return json.loads(t[s:e + 1])
        except Exception:
            return None
    return None


@app.route("/api/projects/<project_id>/edit/ai", methods=["POST"])
def api_edit_ai(project_id: str):
    """自然语言剪辑：把当前编辑器状态 + 指令交给大模型，返回结构化操作。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    body = request.get_json(force=True, silent=True) or {}
    command = (body.get("command") or "").strip()
    state = body.get("state") or {}
    if not command:
        return jsonify({"error": "缺少 command"}), 400

    env = get_env()
    api_key = env.get("AGNES_API_KEY", "")
    if not api_key:
        return jsonify({"error": "no_key",
                         "msg": "未配置 AGNES_API_KEY，无法使用 AI 大模型。可在生成器设置中配置，或将走本地规则解析。"}), 200
    try:
        client = agnes_client.AgnesClient(api_key=api_key)
    except Exception as e:
        return jsonify({"error": "no_key", "msg": str(e)}), 200

    state_json = json.dumps(state, ensure_ascii=False)
    system = (
        "你是一个视频剪辑助手的指令解析器。用户用中文描述想对时间轴做的剪辑操作，"
        "你需要把它转成一组结构化操作 JSON。\n"
        "剪辑模型：\n"
        "- order 是片段顺序（1-based 下标即「第N段」）。每条轨道按镜头对齐：video/tts/ambient/sub 都按 order 中的 sid 索引。\n"
        "  注意：缩短某条视频片段不会改变字幕/音频片段的长度，它们各自独立。\n"
        "- 每个片段状态：{in: 入点秒, out: 出点秒, enabled: 是否启用}；duration = out - in。\n"
        "- 音乐是整轨(music)，状态在 mState：{enabled, in, out}；out=0 表示到结尾。\n"
        "- 字幕(sub)按镜头，subAll 表示全局是否显示，subOff 是被单独隐藏的 sid 列表。\n"
        "- 轨道开关：tracksCfg 含 tts/ambient/music 的 enabled 与 volume（0~1.5）。solo 为独奏的轨道集合。\n\n"
        "请只输出一个 JSON 对象，不要任何解释或 markdown，格式：\n"
        "{\"reply\":\"给用户的简短中文确认（30字内）\",\"operations\":[ ... ]}\n"
        "operations 可用类型（index 均为 1-based；省略字段表示保持原值）：\n"
        "1) {\"op\":\"trim\",\"track\":\"video|tts|ambient|sub|music\",\"index\":N,\"in\":数,\"out\":数}  // 设置入/出点（music 无需 index）\n"
        "2) {\"op\":\"setDuration\",\"track\":\"video|tts|ambient|sub\",\"index\":N,\"duration\":数}  // out=in+duration\n"
        "3) {\"op\":\"enable\",\"track\":\"video|tts|ambient\",\"index\":N,\"enabled\":true|false}\n"
        "4) {\"op\":\"trackEnable\",\"track\":\"tts|ambient|music\",\"enabled\":true|false}\n"
        "5) {\"op\":\"trackSolo\",\"track\":\"tts|ambient|music\"}  // 独奏该轨\n"
        "6) {\"op\":\"trackVolume\",\"track\":\"tts|ambient|music\",\"volume\":0.0~1.5}\n"
        "7) {\"op\":\"subtitle\",\"scope\":\"scene\",\"index\":N,\"enabled\":true|false}  // 单镜字幕显隐\n"
        "8) {\"op\":\"subtitle\",\"scope\":\"all\",\"enabled\":true|false}  // 全部字幕显隐\n"
        "9) {\"op\":\"swap\",\"a\":N,\"b\":M}  // 调换第N段与第M段\n"
        "10) {\"op\":\"reorder\",\"from\":N,\"to\":M}  // 把第N段移到第M位\n"
        "11) {\"op\":\"play\"} / {\"op\":\"stop\"} / {\"op\":\"reset\"}\n"
        "12) {\"op\":\"setDialogue\",\"index\":N,\"dialogue\":[{\"character\":\"原角色id\",\"text\":\"新对白\"}]}  // 重写第N段台词（高阶内容调整）\n"
        "内容调整（高阶）：当用户要『改写/调整某段内容、对白、台词、让某段更XX』时，用 setDialogue 给出该段新的全部对白行（可增删行）。"
        "要求：character 必须沿用原对白里的角色 id（不要改名/不要造新角色），text 为改写后的台词，保持与画面/情绪一致；字幕只显示台词文本，不含角色名。\n"
        "约束：in>=0 且 in<out；out 不超过该片段原始时长(duration 字段)；duration>=0.2；dialogue 为数组，每项 {character, text}，text 非空，行数<=6。\n"
        "若指令无法映射为剪辑操作，operations 设为 [] 并在 reply 中礼貌说明。\n"
    )
    user = f"当前编辑器状态（JSON）：\n{state_json}\n\n用户指令：{command}"
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    try:
        raw = client.chat(messages, model="agnes-3.0-flash", temperature=0.2,
                          max_tokens=1024, enable_thinking=False)
    except Exception as e:
        return jsonify({"error": "llm_fail", "msg": str(e)}), 200

    parsed = _extract_json(raw)
    if parsed is None:
        return jsonify({"error": "parse_fail", "msg": "模型返回无法解析", "raw": raw[:500]}), 200

    # 高阶内容调整：把 setDialogue 操作持久化到 script.json，
    # 这样导出时的配音(TTS)与烧录字幕(SRT)都会使用新台词。
    script = load_script(p)
    if script:
        scenes_by_id = {s["id"]: s for s in script.get("scenes", [])}
        order_list = state.get("order") or []
        char_ids = {c.get("id") for c in script.get("characters", [])}
        name_to_id = {c.get("name"): c.get("id") for c in script.get("characters", [])}
        changed = False
        for op in parsed.get("operations", []):
            if op.get("op") != "setDialogue":
                continue
            idx = op.get("index")
            if not isinstance(idx, int) or not (1 <= idx <= len(order_list)):
                continue
            sid = order_list[idx - 1]
            sc = scenes_by_id.get(sid)
            if not sc:
                continue
            dlg_in = op.get("dialogue")
            if not isinstance(dlg_in, list):
                continue
            new_dlg = []
            for d in dlg_in[:8]:
                if not isinstance(d, dict):
                    continue
                text = str(d.get("text") or "").strip()
                if not text:
                    continue
                char = str(d.get("character") or "").strip()
                # 角色名 <-> id 互转，找不到则沿用该场景首条对白角色
                if char and char not in char_ids and char in name_to_id:
                    char = name_to_id[char]
                if not char and sc.get("dialogue"):
                    char = sc["dialogue"][0].get("character", "")
                new_dlg.append({"character": char, "text": text})
            if new_dlg:
                sc["dialogue"] = new_dlg
                changed = True
        if changed:
            save_script(p, script)

    return jsonify({"operations": parsed.get("operations", []), "reply": parsed.get("reply", "")})


@app.route("/api/projects/<project_id>/edit/music", methods=["POST"])
def api_edit_music_upload(project_id: str):
    """上传背景音乐到项目 music/ 目录，返回可回传的 path 与播放 url。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "未收到文件"}), 400
    fn = secure_filename(f.filename)
    ext = pathlib.Path(f.filename).suffix.lower()
    if not fn or not pathlib.Path(fn).suffix:
        # 纯中文文件名会被 secure_filename 清空：改用时间戳命名，保留扩展名
        fn = f"upload_{int(time.time())}{ext if ext in MUSIC_EXTS else '.mp3'}"
    music_dir = p / "music"
    music_dir.mkdir(parents=True, exist_ok=True)
    save = music_dir / fn
    f.save(str(save))
    _remember_music(p, fn)
    return jsonify({
        "ok": True,
        "path": f"music/{fn}",
        "url": f"/api/project-files/{project_id}/music/{fn}",
        "filename": fn,
    })


@app.route("/api/projects/<project_id>/edit/dialogue", methods=["POST"])
def api_edit_dialogue(project_id: str):
    """更新指定场景的对白/字幕，持久化到 script.json。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    script = load_script(p)
    if not script:
        return jsonify({"error": "脚本不存在"}), 404
    body = request.get_json(force=True, silent=True) or {}
    sid = body.get("sid")
    dialogue = body.get("dialogue")
    if not sid or not isinstance(dialogue, list):
        return jsonify({"error": "参数不完整"}), 400
    scenes = script.get("scenes", [])
    scene = next((s for s in scenes if s.get("id") == sid), None)
    if not scene:
        return jsonify({"error": "场景不存在"}), 404
    # 清洗对白数据
    cleaned = []
    for d in dialogue[:12]:
        if not isinstance(d, dict):
            continue
        text = str(d.get("text") or "").strip()
        if not text:
            continue
        char = str(d.get("character") or "").strip()
        cleaned.append({"character": char, "text": text})
    scene["dialogue"] = cleaned
    save_script(p, script)
    return jsonify({"ok": True, "dialogue": cleaned})


@app.route("/api/projects/<project_id>/edit/music/builtin", methods=["POST"])
def api_edit_music_builtin(project_id: str):
    """把 public/music/ 下的内置音乐复制到项目 music/ 目录。"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404
    body = request.get_json(force=True, silent=True) or {}
    filename = body.get("filename")
    if not filename or not isinstance(filename, str):
        return jsonify({"error": "缺少 filename"}), 400
    # 只允许曲库清单里的文件（支持中文文件名；拒绝路径穿越）
    if filename not in {it["file"] for it in music_library()} or "/" in filename or "\\" in filename:
        return jsonify({"error": "曲库中没有该音乐文件"}), 400
    src = PUBLIC_DIR / "music" / filename
    if not src.exists():
        return jsonify({"error": "内置音乐不存在"}), 404
    music_dir = p / "music"
    music_dir.mkdir(parents=True, exist_ok=True)
    dst = music_dir / filename
    shutil.copy2(src, dst)
    _remember_music(p, filename)
    return jsonify({
        "ok": True,
        "path": f"music/{filename}",
        "url": f"/api/project-files/{project_id}/music/{filename}",
        "filename": filename,
    })


def _remember_music(p: pathlib.Path, filename: str):
    """记住项目当前选用的配乐（项目 music/ 目录可能有多首历史选择）。"""
    meta = load_project_meta(p)
    meta["music_file"] = filename
    (p / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))


def load_meta_duration(p: pathlib.Path) -> int:
    """从 meta.json 读 scene_duration，缺省 5。"""
    mp = p / "meta.json"
    if mp.exists():
        try:
            return int(json.loads(mp.read_text()).get("scene_duration", 5))
        except Exception:
            pass
    return 5


# ============================================================
# 路由 — 文件服务
# ============================================================

@app.route("/api/project-files/<project_id>/<path:filepath>", methods=["GET"])
def api_serve_project_file(project_id: str, filepath: str):
    """提供项目文件的访问（图片/视频预览）"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    target = (p / filepath).resolve()
    if not safe_paths.inside(p, target):
        return jsonify({"error": "非法路径"}), 403
    if not target.exists():
        return jsonify({"error": "文件不存在"}), 404

    return send_file(target)


# 保留原有文件服务接口（兼容旧 job 模式）
@app.route("/api/files/<job_id>/<path:filepath>", methods=["GET"])
def api_serve_file(job_id: str, filepath: str):
    job = jobs.get(job_id)
    if job:
        out = pathlib.Path(job.get("output_dir", ""))
    else:
        # 尝试作为 project_id
        out = OUTPUT_BASE / job_id

    if not out.exists():
        return jsonify({"error": "目录不存在"}), 404

    target = (out / filepath).resolve()
    if not safe_paths.inside(out, target):
        return jsonify({"error": "非法路径"}), 403
    if not target.exists():
        return jsonify({"error": "文件不存在"}), 404

    return send_file(target)


# ============================================================
# 路由 — 任务状态（通用）
# ============================================================

@app.route("/api/jobs/<job_id>", methods=["GET"])
def api_job_status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({
        "id": job["id"],
        "project_id": job.get("project_id", ""),
        "task_type": job.get("task_type", ""),
        "status": job["status"],
        "logs": job.get("logs", [])[-200:],
        "result": job.get("result"),
    })


# ============================================================
# 路由 — 兼容旧一键生成接口
# ============================================================

def run_generator(theme: str, duration: int, style: str, genre: str,
                  scene_duration: int, output_dir: str, job_id: str,
                  enable_tts: bool = True, enable_sfx: bool = True):
    """后台执行 run.py（旧一键模式）"""
    jobs[job_id]["status"] = "running"
    jobs[job_id]["logs"] = []

    def log(msg: str):
        print(msg, flush=True)
        jobs[job_id]["logs"].append(msg)

    try:
        env = get_env()
        if not env["AGNES_API_KEY"]:
            raise RuntimeError("未找到 AGNES_API_KEY")

        run_py = SCRIPTS_DIR / "run.py"
        cmd = [
            "python3", "-u", str(run_py),
            "--theme", theme,
            "--duration", str(duration),
            "--style", style,
            "--genre", genre,
            "--scene-duration", str(scene_duration),
            "--output", output_dir,
        ]
        if not enable_tts:
            cmd.append("--no-tts")
        if not enable_sfx:
            cmd.append("--no-sfx")

        log(f"🚀 启动生成任务...")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**os.environ, **env, "PYTHONUNBUFFERED": "1"},
            cwd=str(SCRIPTS_DIR.parent),
            bufsize=0,
        )

        for line in iter(proc.stdout.readline, b""):
            line_str = line.decode("utf-8", errors="replace").rstrip()
            if line_str:
                log(line_str)

        proc.wait()
        if proc.returncode == 0:
            jobs[job_id]["status"] = "done"
            final = pathlib.Path(output_dir) / "final.mp4"
            if final.exists():
                jobs[job_id]["result"] = str(final)
                log(f"🎉 成片已生成：{final}")
        else:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 进程退出码：{proc.returncode}")
    except Exception as e:
        jobs[job_id]["status"] = "failed"
        log(f"❌ 异常：{e}")


@app.route("/api/generate", methods=["POST"])
def api_generate():
    """一键生成（兼容旧接口）"""
    body = request.get_json(force=True, silent=True) or {}
    theme = body.get("theme", "").strip()
    if not theme:
        return jsonify({"error": "请输入主题"}), 400

    duration = int(body.get("duration", 15))
    style = body.get("style", "三渲二国风")
    genre = body.get("genre", "仙侠")
    scene_duration = int(body.get("scene_duration", 5))
    enable_tts = body.get("enable_tts", True)
    enable_sfx = body.get("enable_sfx", True)

    slug = re.sub(r"[^\w\u4e00-\u9fff]", "-", theme)[:30] or "untitled"
    output_dir = str(OUTPUT_BASE / f"{slug}_{int(time.time())}")

    job_id = str(uuid.uuid4())[:8]
    jobs[job_id] = {
        "id": job_id,
        "status": "pending",
        "theme": theme,
        "output_dir": output_dir,
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    t = threading.Thread(
        target=run_generator,
        args=(theme, duration, style, genre, scene_duration, output_dir, job_id,
              enable_tts, enable_sfx),
        daemon=True,
    )
    t.start()
    return jsonify({"job_id": job_id, "status": "pending"})


@app.route("/api/jobs/<job_id>/files", methods=["GET"])
def api_job_files(job_id: str):
    """列出任务输出目录中的文件（兼容旧接口）"""
    job = jobs.get(job_id)
    if not job:
        return jsonify({"files": []})

    out = pathlib.Path(job.get("output_dir", ""))
    if not out.exists():
        return jsonify({"files": []})

    files = []
    for fp in out.rglob("*"):
        if fp.is_file():
            rel = fp.relative_to(out)
            files.append({
                "path": str(rel),
                "size": fp.stat().st_size,
                "is_video": fp.suffix.lower() in [".mp4", ".mov", ".webm"],
                "is_image": fp.suffix.lower() in [".png", ".jpg", ".jpeg", ".webp"],
            })
    return jsonify({"files": files})


@app.route("/api/jobs", methods=["GET"])
def api_list_jobs():
    """列出所有任务（供任务看板用）"""
    return jsonify({
        "jobs": [
            {
                "id": j["id"],
                "project_id": j.get("project_id", ""),
                "task_type": j.get("task_type", ""),
                "status": j["status"],
                "theme": j.get("theme", ""),
                "created_at": j.get("created_at", 0),
                "log_tail": (j.get("logs") or [])[-1] if j.get("logs") else "",
            }
            for j in sorted(jobs.values(), key=lambda x: x.get("created_at", 0), reverse=True)
        ]
    })


# ============================================================
# 路由 — 配置接口
# ============================================================

def _mask_key(k: str) -> str:
    return k[:4] + "*" * (len(k) - 8) + k[-4:] if len(k) > 8 else "****"


def _video_key_rows(cfg: dict) -> list:
    """按 get_video_clients 的顺序列出所有 Key（额外 Key 在前、主 Key 最后），编号与日志 [Key#n] 一致。
    额外 Key 带 extra_index（在 AGNES_API_KEYS_EXTRA 里的下标，删除时用）；与主 Key 或前面重复的标 dup，批量时不会用到。"""
    main = get_env()["AGNES_API_KEY"]
    seen = {main} if main else set()
    rows = []
    for i, k in enumerate(cfg.get("AGNES_API_KEYS_EXTRA") or []):
        k = (k or "").strip()
        dup = (not k) or k in seen
        seen.add(k)
        rows.append({"role": "extra", "extra_index": i, "masked": _mask_key(k) if k else "(空)", "dup": dup})
    if main:
        rows.append({"role": "main", "masked": _mask_key(main), "dup": False,
                     "from_config": bool(cfg.get("AGNES_API_KEY"))})
    n = 0
    for r in rows:
        if not r["dup"]:
            n += 1
            r["label"] = f"Key#{n}"
    return rows


@app.route("/api/config", methods=["GET"])
def api_get_config():
    cfg = load_config()
    api_key = cfg.get("AGNES_API_KEY", "")
    masked = _mask_key(api_key) if api_key else ""
    resend_key = cfg.get("RESEND_API_KEY", "")
    resend_masked = ""
    if resend_key:
        resend_masked = resend_key[:6] + "*" * (len(resend_key) - 10) + resend_key[-4:] if len(resend_key) > 10 else "****"
    return jsonify({
        "AGNES_API_KEY": masked,
        "has_key": bool(api_key),
        "video_keys": _video_key_rows(cfg),
        "RESEND_API_KEY": resend_masked,
        "has_resend_key": bool(resend_key),
        "EMAIL_FROM": cfg.get("EMAIL_FROM", ""),
        # Seedance（第二轮任务 3.3）：Key 只显示打码值；地址、模型 ID 显示实际用的值（没填就是默认）
        "seedance": {"has_key": bool(cfg.get("SEEDANCE_API_KEY")),
                     "SEEDANCE_API_KEY": _mask_key(cfg["SEEDANCE_API_KEY"]) if cfg.get("SEEDANCE_API_KEY") else "",
                     "SEEDANCE_BASE_URL": seedance_settings()["base_url"],
                     # 每个模型：显示名、现在用的 ID、默认 ID（按接口地址是国内还是国际版）
                     "models": [{"key": k, "label": _seedance_label(k), "id": v,
                                 "default": _seedance_default_id(k, cfg)} for k, v in seedance_settings()["model_ids"].items()],
                     "default_base": _seedance_defaults()["default_base"], "intl_base": _seedance_defaults()["intl_base"]},
        # HappyWan（阿里云百炼，第四轮任务 2）：Key 只显示打码值；Workspace ID、地域、模型 ID 显示实际用的值
        "happywan": happywan_public(cfg),
    })


@app.route("/api/config", methods=["POST"])
def api_set_config():
    body = request.get_json(force=True, silent=True) or {}
    cfg = load_config()
    if "AGNES_API_KEY" in body:
        key = body["AGNES_API_KEY"].strip()
        if key:
            cfg["AGNES_API_KEY"] = key
        else:
            cfg.pop("AGNES_API_KEY", None)
    # 额外 Key 在页面上只显示打码值，所以不整体回写列表，只支持「加一个」「按下标删一个」
    extra = [k for k in (cfg.get("AGNES_API_KEYS_EXTRA") or [])]
    if "remove_extra_index" in body:
        try:
            i = int(body["remove_extra_index"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "remove_extra_index 无效"}), 400
        if not 0 <= i < len(extra):
            return jsonify({"ok": False, "error": "要删除的 Key 不存在（页面可能过期，请刷新）"}), 400
        extra.pop(i)
    if "add_extra_key" in body:
        k = (body["add_extra_key"] or "").strip()
        if k:
            if k == cfg.get("AGNES_API_KEY", "") or k in extra:
                return jsonify({"ok": False, "error": "这个 Key 已经在列表里了"}), 400
            extra.append(k)
    if "remove_extra_index" in body or "add_extra_key" in body:
        if extra:
            cfg["AGNES_API_KEYS_EXTRA"] = extra
        else:
            cfg.pop("AGNES_API_KEYS_EXTRA", None)
    if "RESEND_API_KEY" in body:
        key = body["RESEND_API_KEY"].strip()
        if key:
            cfg["RESEND_API_KEY"] = key
        else:
            cfg.pop("RESEND_API_KEY", None)
    if "EMAIL_FROM" in body:
        cfg["EMAIL_FROM"] = body["EMAIL_FROM"].strip()
    if isinstance(body.get("SEEDANCE_MODEL_IDS"), dict):  # 只存和默认不一样的；空 = 回到默认
        from compilers import registry
        base = (body.get("SEEDANCE_BASE_URL") if "SEEDANCE_BASE_URL" in body else cfg.get("SEEDANCE_BASE_URL")) \
            or registry.PROVIDERS["seedance"]["default_base"]
        ids = {}
        for k, v in body["SEEDANCE_MODEL_IDS"].items():
            v = (v or "").strip()
            if k in registry.MODELS and v and v != registry.default_model_id(k, base):
                ids[k] = v
        cfg.pop("SEEDANCE_MODEL_ID", None)
        cfg.pop("SEEDANCE_FLASH_MODEL_ID", None)
        if ids:
            cfg["SEEDANCE_MODEL_IDS"] = ids
        else:
            cfg.pop("SEEDANCE_MODEL_IDS", None)
    for k in ("SEEDANCE_API_KEY", "SEEDANCE_BASE_URL"):
        if k in body:  # 空 = 删掉（地址回到默认值）
            v = (body[k] or "").strip()
            if k == "SEEDANCE_BASE_URL" and v and not v.startswith("https://"):
                return jsonify({"ok": False, "error": "接口地址要以 https:// 开头"}), 400
            if v:
                cfg[k] = v
            else:
                cfg.pop(k, None)
    err = _apply_happywan_body(body, cfg)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    save_config(cfg)
    apply_provider_settings()
    return jsonify({"ok": True})


@app.route("/api/config/test", methods=["POST"])
def api_test_config():
    body = request.get_json(force=True, silent=True) or {}
    api_key = get_env().get("AGNES_API_KEY", "")
    if "extra_index" in body:  # 测某一个额外 Key
        extra = load_config().get("AGNES_API_KEYS_EXTRA") or []
        try:
            api_key = (extra[int(body["extra_index"])] or "").strip()
        except (TypeError, ValueError, IndexError):
            return jsonify({"ok": False, "error": "Key 不存在（页面可能过期，请刷新）"})
    if not api_key:
        return jsonify({"ok": False, "error": "未配置 API KEY"})
    try:
        import urllib.request
        import ssl
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
        req = urllib.request.Request(
            "https://apihub.agnes-ai.com/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            if resp.status == 200:
                return jsonify({"ok": True, "message": "API KEY 有效 ✅"})
            else:
                return jsonify({"ok": False, "error": f"HTTP {resp.status}"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


# ====================================================================
# 路由 — 邮件测试
# ====================================================================

@app.route("/api/config/test-email", methods=["POST"])
def api_test_email():
    """发送测试邮件验证 Resend API 配置。"""
    body = request.get_json(force=True) or {}
    test_to = body.get("to", "").strip()
    if not test_to:
        return jsonify({"ok": False, "error": "请提供收件人邮箱"}), 400
    # 测试邮件：找一个已生成的视频文件作为附件，没有则跳过
    test_video = None
    for proj_dir in OUTPUT_BASE.iterdir():
        if not proj_dir.is_dir():
            continue
        for name in ("final_with_audio.mp4", "final.mp4"):
            candidate = proj_dir / name
            if candidate.exists() and candidate.stat().st_size > 0:
                test_video = str(candidate)
                break
        if test_video:
            break
    if not test_video:
        return jsonify({"ok": False, "error": "未找到已生成的视频文件用于测试，请先运行一次漫剧生成"}), 400
    ok = send_video_email(test_to, "测试邮件 - Agnes 漫剧生成器", test_video)
    if ok:
        return jsonify({"ok": True, "message": f"测试邮件已发送到 {test_to}"})
    else:
        return jsonify({"ok": False, "error": "邮件发送失败，请检查 Resend API Key 和 EMAIL_FROM 配置"})


# ====================================================================
# 路由 — 自动模式（一键到底）
# ============================================================

@app.route("/api/projects/<project_id>/auto", methods=["POST"])
def api_auto_run(project_id: str):
    """自动模式：从脚本生成到成片拼接，全自动执行"""
    p = validate_project(project_id)
    if not p:
        return jsonify({"error": "项目不存在"}), 404

    # 重置所有 checkpoint
    cp = generator.Checkpoint(p)
    for key in ["script", "characters", "storyboard", "videos", "edit"]:
        cp.data.pop(key, None)
    keys_to_remove = [k for k in cp.data if k.startswith(("storyboard.", "videos."))]
    for k in keys_to_remove:
        cp.data.pop(k, None)
    cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))

    job_id = f"{project_id}_auto_{uuid.uuid4().hex[:6]}"
    jobs[job_id] = {
        "id": job_id,
        "project_id": project_id,
        "task_type": "auto",
        "status": "pending",
        "logs": [],
        "result": None,
        "created_at": time.time(),
    }

    def _run():
        jobs[job_id]["status"] = "running"
        def log(msg):
            print(msg, flush=True)  # 经 _JobStdout 带时间戳写入 jobs[job_id]["logs"]
        try:
            meta_path = p / "meta.json"
            meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
            theme = meta.get("theme", "未命名")
            style = project_style(p, meta)
            genre = meta.get("genre", "仙侠")
            n_scenes = meta.get("n_scenes", 3)
            scene_duration = meta.get("scene_duration", 5)
            enable_tts = meta.get("enable_tts", True)
            enable_sfx = meta.get("enable_sfx", True)

            client, rl = get_client_and_rl()
            cp = generator.Checkpoint(p)

            # Step 1: Script
            log(f"📝 步骤 1/5：生成剧本（{n_scenes} 个镜头）...")
            script = generator.generate_script(
                client, theme, style, genre,
                n_scenes, scene_duration, rl,
                p / "script.json", cp,
            )
            log(f"✅ 剧本生成完成：{script.get('title', '')}")

            # Step 2: Characters
            log(f"🎨 步骤 2/5：生成角色卡（{len(script.get('characters', []))} 个角色）...")
            char_dir = p / "characters"
            char_dir.mkdir(parents=True, exist_ok=True)
            char_manifest = generator.generate_characters(
                client, script, style, char_dir, cp, rl,
                aspect=project_aspect(meta),
            )
            log(f"✅ 角色卡生成完成")

            # Step 3: Storyboard
            log(f"🖼️ 步骤 3/5：生成分镜关键帧（{len(script.get('scenes', []))} 个镜头）...")
            sb_dir = p / "storyboard"
            sb_dir.mkdir(parents=True, exist_ok=True)
            sb_manifest = generator.generate_storyboard(
                client, script, style, char_manifest,
                sb_dir, cp, rl,
                aspect=project_aspect(meta),
            )
            log(f"✅ 分镜关键帧生成完成")

            # Step 4: Videos
            log(f"📹 步骤 4/5：生成视频...")
            vid_dir = p / "videos"
            vid_dir.mkdir(parents=True, exist_ok=True)
            vid_manifest = generator.generate_videos(
                client, script, sb_manifest,
                vid_dir, cp, rl,
                scene_duration=scene_duration,
                style=style,
            )
            log(f"✅ 视频生成完成")

            # Step 5: Edit + TTS/SFX
            log(f"🎬 步骤 5/5：拼接成片...")
            native = project_native_audio(meta)
            transition = project_transition(meta)
            result = generator.edit_final(
                p, script, vid_manifest, cp,
                scene_duration=scene_duration,
                keep_audio=native,
                transition=transition,
            )
            if native:
                log(f"🎙️ 原声模式：保留视频原声（人声+音效），跳过 TTS 与合成环境音")

            # Optional TTS + SFX（原声模式下跳过）
            if not native and (enable_tts or enable_sfx):
                tts_manifest = {}
                if enable_tts:
                    log(f"🎙️ 生成 TTS 配音...")
                    tts_manifest = generator.generate_tts(
                        script, p / "audio", cp,
                        scene_duration=scene_duration,
                        vid_manifest=vid_manifest,
                        transition=transition,
                    )

                sfx_manifest = {}
                if enable_sfx:
                    log(f"🔊 合成场景背景音...")
                    sfx_manifest = generator.generate_sfx(
                        client, script, p / "sfx", cp, rl,
                        vid_manifest=vid_manifest,
                        transition=transition,
                        scene_duration=scene_duration,
                    )

                if tts_manifest or sfx_manifest:
                    log(f"🎚️ 混音...")
                    final_with_audio = generator.mix_audio(
                        p, script, tts_manifest, sfx_manifest, cp,
                        scene_duration=scene_duration,
                        vid_manifest=vid_manifest,
                        transition=transition,
                    )
                    if final_with_audio:
                        log(f"✅ 混音成片：{final_with_audio}")

            if result:
                jobs[job_id]["status"] = "done"
                jobs[job_id]["result"] = str(result)
                log(f"🎉 全流程完成！")

                # 发送邮件
                email = meta.get("email", "").strip()
                if email:
                    # 优先发送带音频的成片，否则发送无声成片
                    video_to_send = p / "final_with_audio.mp4"
                    if not video_to_send.exists():
                        video_to_send = p / "final.mp4"
                    if video_to_send.exists():
                        title = script.get("title", meta.get("theme", "漫剧"))
                        log(f"📧 正在发送邮件到 {email}...")
                        ok = send_video_email(email, title, str(video_to_send))
                        if ok:
                            log(f"✅ 邮件已发送到 {email}")
                        else:
                            log(f"⚠️ 邮件发送失败，请检查 Resend API Key 配置")
                    else:
                        log(f"⚠️ 无成片文件可发送")
            else:
                jobs[job_id]["status"] = "failed"
                log(f"❌ 成片拼接失败")
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            log(f"❌ 自动模式失败：{e}")
            import traceback
            traceback.print_exc()

    start_job_thread(job_id, _run)
    return jsonify({"job_id": job_id, "status": "pending"})


# ============================================================
# 剧集（系列剧流水线）：接口在 web/series_routes.py
# ============================================================

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import series_routes  # noqa: E402

SERIES_CTX = series_routes.register(app, {"SKILL_DIR": SKILL_DIR, "PUBLIC_DIR": PUBLIC_DIR, "jobs": jobs,
                             "start_job_thread": start_job_thread,
                             # 系列页「批量分镜 / 批量视频」：逐集调用和项目页同一套生成逻辑
                             "validate_project": validate_project, "load_script": load_script,
                             "reset_step": reset_step, "project_busy": project_busy,
                             "run_storyboard_all": run_storyboard_all, "run_videos_all": run_videos_all})

# 写稿对比：原始输出、写法稿、对比报告，接口在 web/draft_routes.py（第三轮任务 5）
import draft_routes  # noqa: E402

draft_routes.register(app, {"series_dir": SERIES_CTX["series_dir"]})

# 视频模型切换（下拉框）、出片估价：接口在 web/model_routes.py（第二轮任务 2）
import model_routes  # noqa: E402

def has_provider_key(provider: str) -> bool:
    """出片客户端的 Key 配没配：Agnes 走 get_env（config.json / 环境变量 / 旧配置），Seedance 看 config.json 的
    SEEDANCE_API_KEY 或环境变量 SEEDANCE_API_KEY / ARK_API_KEY（第二轮任务 3.3）。"""
    if provider == "agnes":
        return bool(get_env()["AGNES_API_KEY"])
    if provider == "seedance":
        return bool(seedance_settings()["api_key"])
    if provider == "happywan":  # Key 和 Workspace ID 都要有（地址里要用 Workspace ID）
        s = happywan_settings()
        return bool(s["api_key"] and s["workspace_id"])
    return False


def provider_missing(provider: str) -> str:
    """出片客户端缺什么配置（给下拉框和出片前的提示）；什么都不缺返回空串。"""
    from compilers import registry
    lab = (registry.PROVIDERS.get(provider) or {}).get("label", provider)
    if provider == "happywan":
        s = happywan_settings()
        if not s["api_key"]:
            return f"还没配 {lab} 的 API Key（设置页填写，或设环境变量 DASHSCOPE_API_KEY）"
        if not s["workspace_id"]:
            return f"还没配 {lab} 的 Workspace ID（设置页填写，百炼控制台「业务空间」里能看到）"
        return ""
    return "" if has_provider_key(provider) else f"还没配 {lab} 的 API Key（设置页填写）"


# ---------------- HappyWan（阿里云百炼，第四轮任务 2） ----------------
_WORKSPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


def happywan_settings() -> dict:
    """HappyWan 的 Key、Workspace ID、地域、模型 ID（设置页填，只存本地 web/config.json；Key 也认环境变量
    HAPPYWAN_API_KEY / DASHSCOPE_API_KEY，Workspace ID 也认 HAPPYWAN_WORKSPACE_ID；地域没填用 cn-beijing）。"""
    from compilers import registry
    cfg = load_config()
    prov = registry.PROVIDERS["happywan"]
    env_key = next((os.environ[k] for k in prov["env_keys"] if os.environ.get(k)), "")
    custom = dict(cfg.get(prov["models_field"]) or {})
    return {"api_key": cfg.get(prov["key_field"]) or env_key, "key_from_env": not cfg.get(prov["key_field"]) and bool(env_key),
            "workspace_id": cfg.get(prov["workspace_field"]) or os.environ.get("HAPPYWAN_WORKSPACE_ID", ""),
            "region": cfg.get(prov["region_field"]) or prov["default_region"],
            "model_ids": {k: custom.get(k) or v["model_id"] for k, v in registry.MODELS.items() if v["provider"] == "happywan"}}


def happywan_public(cfg: dict) -> dict:
    from compilers import registry
    import happywan_client
    s = happywan_settings()
    prov = registry.PROVIDERS["happywan"]
    return {"has_key": bool(s["api_key"]), "key_from_env": s["key_from_env"],
            "HAPPYWAN_API_KEY": _mask_key(s["api_key"]) if s["api_key"] else "",
            "HAPPYWAN_WORKSPACE_ID": s["workspace_id"], "HAPPYWAN_REGION": s["region"],
            "regions": [{"id": k, "label": v} for k, v in prov["regions"].items()],
            "base_url": happywan_client.base_url(s["workspace_id"] or "{WorkspaceId}", s["region"]),
            "models": [{"key": k, "label": registry.label(k), "id": v, "default": registry.MODELS[k]["model_id"]}
                       for k, v in s["model_ids"].items()],
            "missing": provider_missing("happywan")}


def _apply_happywan_body(body: dict, cfg: dict) -> str:
    """设置页「HappyWan」一栏保存：空 = 删掉这一项（地域回到 cn-beijing，模型 ID 回到默认）。返回错误说明或空串。"""
    from compilers import registry
    prov = registry.PROVIDERS["happywan"]
    if "HAPPYWAN_WORKSPACE_ID" in body:
        v = (body["HAPPYWAN_WORKSPACE_ID"] or "").strip()
        if v and not _WORKSPACE_RE.match(v):
            return "Workspace ID 只能是字母、数字和连字符（百炼控制台「业务空间」里复制）"
    if "HAPPYWAN_REGION" in body:
        v = (body["HAPPYWAN_REGION"] or "").strip()
        if v and v not in prov["regions"]:
            return f"地域只能是 {' / '.join(prov['regions'])}"
    for k in ("HAPPYWAN_API_KEY", "HAPPYWAN_WORKSPACE_ID", "HAPPYWAN_REGION"):
        if k in body:
            v = (body[k] or "").strip()
            if v and not (k == "HAPPYWAN_REGION" and v == prov["default_region"]):
                cfg[k] = v
            else:
                cfg.pop(k, None)
    if isinstance(body.get("HAPPYWAN_MODEL_IDS"), dict):  # 只存和默认不一样的
        ids = {}
        for k, v in body["HAPPYWAN_MODEL_IDS"].items():
            v = (v or "").strip()
            if k in registry.MODELS and registry.MODELS[k]["provider"] == "happywan" and v and v != registry.MODELS[k]["model_id"]:
                ids[k] = v
        if ids:
            cfg["HAPPYWAN_MODEL_IDS"] = ids
        else:
            cfg.pop("HAPPYWAN_MODEL_IDS", None)
    return ""


def seedance_settings() -> dict:
    """Seedance 的 Key、接口地址、模型 ID（设置页填，只存本地 web/config.json；没填用默认值）。"""
    from compilers import registry
    cfg = load_config()
    prov = registry.PROVIDERS["seedance"]
    return {"api_key": cfg.get("SEEDANCE_API_KEY") or os.environ.get("SEEDANCE_API_KEY") or os.environ.get("ARK_API_KEY", ""),
            "base_url": (cfg.get("SEEDANCE_BASE_URL") or prov["default_base"]).rstrip("/"),
            "model_ids": seedance_model_ids(cfg)}


def seedance_model_ids(cfg: dict) -> dict:
    """每个 Seedance 模型实际用的模型 ID：设置页改过的（SEEDANCE_MODEL_IDS）> 旧字段（SEEDANCE_MODEL_ID、
    SEEDANCE_FLASH_MODEL_ID，兼容）> 按接口地址取默认（国内 doubao-…，国际版 dreamina-…）。"""
    from compilers import registry
    base = cfg.get("SEEDANCE_BASE_URL") or registry.PROVIDERS["seedance"]["default_base"]
    custom = dict(cfg.get("SEEDANCE_MODEL_IDS") or {})
    legacy = {"seedance": cfg.get("SEEDANCE_MODEL_ID"), "seedance-flash": cfg.get("SEEDANCE_FLASH_MODEL_ID")}
    return {k: custom.get(k) or legacy.get(k) or registry.default_model_id(k, base)
            for k, v in registry.MODELS.items() if v["provider"] == "seedance"}


def _seedance_label(k: str) -> str:
    from compilers import registry
    return registry.label(k)


def _seedance_default_id(k: str, cfg: dict) -> str:
    from compilers import registry
    return registry.default_model_id(k, cfg.get("SEEDANCE_BASE_URL") or registry.PROVIDERS["seedance"]["default_base"])


def _seedance_defaults() -> dict:
    from compilers import registry
    return registry.PROVIDERS["seedance"]


def apply_provider_settings() -> None:
    """设置改了以后：Seedance 客户端按新 Key / 地址重建，模型 ID 覆盖写给编译器（进请求体和过期指纹）。"""
    from compilers import seedance as seedance_compiler
    s = seedance_settings()
    seedance_compiler._MODEL_ID_OVERRIDE.clear()
    seedance_compiler._MODEL_ID_OVERRIDE.update(s["model_ids"])
    seedance_compiler._MODEL_ID_OVERRIDE.update(happywan_settings()["model_ids"])  # HappyWan 编译器继承 Seedance，共用这张表
    generator.reset_provider_clients()


def _make_seedance_client():
    import seedance_client
    s = seedance_settings()
    return seedance_client.SeedanceClient(s["api_key"], s["base_url"], s["model_ids"],
                                          log=lambda m: print(m, flush=True))


def _make_happywan_client():
    import happywan_client
    s = happywan_settings()
    return happywan_client.HappyWanClient(s["api_key"], s["workspace_id"], s["region"], log=lambda m: print(m, flush=True))


generator.PROVIDER_FACTORIES["seedance"] = _make_seedance_client
generator.PROVIDER_FACTORIES["happywan"] = _make_happywan_client
apply_provider_settings()

MODEL_CTX = model_routes.register(app, {"SKILL_DIR": SKILL_DIR, "validate_project": validate_project,
                                        "load_script": load_script, "has_key": has_provider_key,
                                        "provider_missing": provider_missing,
                                        "project_busy": project_busy})

# 同一镜的多个视频版本：接口在 web/take_routes.py（第三轮任务 2）
import take_routes  # noqa: E402

take_routes.register(app, {"validate_project": validate_project, "load_script": load_script})

# 评价栏和导出：接口在 web/eval_routes.py（第三轮任务 4）
import eval_routes  # noqa: E402

eval_routes.register(app, {"validate_project": validate_project, "load_script": load_script,
                           "output_base": lambda: OUTPUT_BASE})

# 追溯视图（只读）：接口和页面在 web/trace_routes.py（第三轮任务 3）
import trace_routes  # noqa: E402

trace_routes.register(app, {"validate_project": validate_project, "load_script": load_script, "project_style": project_style,
                            "voice_url": _voice_ref_url, "PUBLIC_DIR": PUBLIC_DIR})

# 制作页 ✏️ 改一镜：写回系列剧镜头稿，script.json 只换这一镜（web/shot_source_routes.py）
import shot_source_routes  # noqa: E402

shot_source_routes.register(app, {"validate_project": validate_project, "load_char_manifest": load_char_manifest,
                                  "project_style": project_style, "generator": generator})

# 分镜的构图预览（宫格）、画面推演、锁定、顺推重出：接口在 web/storyboard_routes.py（任务阶段 4）
import storyboard_routes  # noqa: E402

storyboard_routes.register(app, {"jobs": jobs, "start_job_thread": start_job_thread, "PUBLIC_DIR": PUBLIC_DIR,
                                 "validate_project": validate_project, "load_script": load_script,
                                 "get_client_and_rl": get_client_and_rl, "project_image_lock": project_image_lock,
                                 "project_style": project_style, "project_aspect": project_aspect,
                                 "storyboard_one": storyboard_one})


# ============================================================
# 启动
# ============================================================

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Agnes 漫剧生成器 Web 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7788)
    parser.add_argument("--no-resume", action="store_true", help="启动时不续跑上次被打断的出片")
    args = parser.parse_args()

    print(f"🎭 Agnes 漫剧生成器 Web UI（三步工作流版）")
    print(f"   访问地址：http://{args.host}:{args.port}")
    print(f"   输出目录：{OUTPUT_BASE}")
    if not args.no_resume:
        get_video_clients_if_configured()
        resume_interrupted_videos()
    app.run(host=args.host, port=args.port, debug=False)
