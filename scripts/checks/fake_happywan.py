# -*- coding: utf-8 -*-
"""HappyWan（阿里云百炼）接入的假客户端全流程测试（第四轮任务 2）：不调真实接口、不花钱、不碰真实项目和本机设置。

    .venv\\Scripts\\python.exe -X utf8 scripts\\checks\\fake_happywan.py [项目ID]（不给时用本机 scripts/checks/config.json 里的默认值）

做的事：把项目复制到临时目录 → 用假设置（不写 web/config.json）和假 HTTP 会话（FakeSession）替换真实接口。
FakeSession 按百炼 HappyWan API 参考（中文版，2026-12-11 读）逐条检查请求，不合格就像接口一样报错：
  - 地址：https://{WorkspaceId}.{region}.maas.aliyuncs.com，不能是 dashscope.aliyuncs.com；创建 / 查询的路径；
  - 请求头：Authorization: Bearer、Content-Type: application/json、X-DashScope-Async: enable（不带就报不支持同步调用）；
  - 请求体：model；input.prompt（≤25 000 字）；input.media 每项 {type, url}，type 只能是五种之一；
    首帧 / 尾帧最多各 1 张，参考图 ≤50、参考音 ≤10；首尾帧和 reference_* 不能混用；
  - parameters：resolution 只能 1080P / 720P / 480P（大写 P）；ratio 在允许的值里；duration 2–45 的整数或 -1；
    reference_task_type 在 auto / reference / edit / extend 里，图生视频必须 auto；audio、watermark 是布尔；
  - 图片：data:image/<格式>;base64,…，每边 240–8000 像素、宽高比 ≤8:1、≤30MB；
  - 音频：data:audio/(mp3|wav);base64,…，每段 2–45 秒、合计 ≤45 秒、单段 ≤15MB；
  - 提示词引用素材写「图1」「音频1」（中文文档写法），不写「@图片」「图片1」「Image 1」。
查询依次返回 PENDING / RUNNING / SUCCEEDED（带 video_url 和 usage），下载返回本地用 ffmpeg 生成的测试视频。
然后：没配 Workspace ID 时只能预览、出片被拦；单镜（全能参考、首帧各一次，再用 Prime 出一次）；断网续跑（不重复提交）；
批量；估价按秒；出片记录、视频版本、追溯视图、评价导出都认 HappyWan。
"""
from __future__ import annotations

import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import local_defaults  # noqa: E402  本机默认测试对象，见 local_defaults.py

import base64
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts" / "checks"))

from fake_seedance import _Resp, make_video  # noqa: E402  同一套假响应和测试视频

WS, REGION = "ws-fake-123", "cn-beijing"
HOST = f"https://{WS}.{REGION}.maas.aliyuncs.com"
TYPES = ("first_frame", "last_frame", "reference_image", "reference_video", "reference_audio")
RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")


class FakeSession:
    """假百炼接口：记下每次提交的请求体，按文档校验。fail_polls：前几次查询直接抛网络错误（模拟断网）。"""

    def __init__(self, video: pathlib.Path, fail_polls: int = 0):
        self.video = video.read_bytes()
        self.posts: list[dict] = []
        self.problems: list[str] = []
        self.tasks: dict[str, int] = {}
        self.fail_polls = fail_polls
        self.body_of: dict[str, dict] = {}

    def check_headers(self, url: str, headers: dict, post: bool) -> list[str]:
        bad = []
        if "dashscope.aliyuncs.com" in url:
            bad.append("用了 dashscope.aliyuncs.com 域名（HappyWan 不支持）")
        if not url.startswith(HOST + "/api/v1/"):
            bad.append(f"地址不是业务空间专属域名：{url}")
        if not (headers or {}).get("Authorization", "").startswith("Bearer "):
            bad.append("没带 Authorization: Bearer")
        if post:
            if not url.endswith("/api/v1/services/aigc/video-generation/video-synthesis"):
                bad.append(f"创建任务路径不对：{url}")
            if headers.get("X-DashScope-Async") != "enable":
                bad.append("current user api does not support synchronous calls（没带 X-DashScope-Async: enable）")
            if headers.get("Content-Type") != "application/json":
                bad.append("Content-Type 要是 application/json")
        return bad

    def check(self, body: dict, size: int) -> list[str]:
        from compilers import registry
        bad = []
        mk = next((k for k, v in registry.MODELS.items() if v["provider"] == "happywan" and body.get("model") == v["model_id"]), None)
        if not mk:
            return [f"模型不认识：{body.get('model')}"]
        spec = registry.MODELS[mk]
        inp, par = body.get("input") or {}, body.get("parameters") or {}
        prompt, media = inp.get("prompt") or "", inp.get("media") or []
        if not prompt and not media:
            bad.append("prompt 和 media 至少要有一个")
        if len(prompt) > 25000:
            bad.append(f"提示词 {len(prompt)} 字，超过 25000")
        types = [m.get("type") for m in media]
        if any(t not in TYPES for t in types):
            bad.append(f"不认识的 media 类型：{types}")
        if any(set(m) - {"type", "url"} for m in media):
            bad.append("media 每项只有 type 和 url")
        if types.count("first_frame") > 1 or types.count("last_frame") > 1:
            bad.append("首帧 / 尾帧最多各 1 张")
        frame = {"first_frame", "last_frame"} & set(types)
        ref = {"reference_image", "reference_video", "reference_audio"} & set(types)
        if frame and ref:
            bad.append("The two modes are mutually exclusive. Do not pass reference_xx and first_frame/last_frame at the same time.")
        if types.count("reference_image") > min(50, spec["max_images"]):
            bad.append("参考图超过 50 张")
        if types.count("reference_audio") > 10:
            bad.append("参考音超过 10 段")
        if par.get("resolution") not in ("1080P", "720P", "480P"):
            bad.append(f"resolution 只能 1080P / 720P / 480P（大写 P）：{par.get('resolution')}")
        if par.get("ratio", "adaptive") not in RATIOS:
            bad.append(f"ratio 不对：{par.get('ratio')}")
        d = par.get("duration", -1)
        if not (isinstance(d, int) and (2 <= d <= 45 or d == -1)):
            bad.append(f"duration 要是 2–45 的整数或 -1：{d}")
        tt = par.get("reference_task_type", "auto")
        if tt not in ("auto", "reference", "edit", "extend"):
            bad.append(f"reference_task_type 不对：{tt}")
        if frame and tt != "auto":
            bad.append("图生视频 reference_task_type 必须 auto")
        for k in ("audio", "watermark", "return_last_frame"):
            if k in par and not isinstance(par[k], bool):
                bad.append(f"{k} 要是布尔值")
        if set(par) - {"reference_task_type", "resolution", "ratio", "duration", "audio", "watermark", "output_format",
                       "return_last_frame"}:
            bad.append(f"多了文档里没有的参数：{set(par)}")
        audio_sec = 0.0
        from PIL import Image
        for m in media:
            t, url = m.get("type"), m.get("url") or ""
            if t in ("first_frame", "last_frame", "reference_image"):
                mm = re.match(r"data:image/([a-z]+);base64,", url)
                if not mm and not url.startswith(("http://", "https://", "oss://")):
                    bad.append("图片 url 要是公网 URL、oss:// 或 data:image/…;base64,…")
                    continue
                if mm:
                    raw = base64.b64decode(url[mm.end():])
                    im = Image.open(io.BytesIO(raw))
                    w, h = im.size
                    if not (240 <= w <= 8000 and 240 <= h <= 8000) or max(w / h, h / w) > 8 or len(raw) > 30 * 1024 * 1024:
                        bad.append(f"图片 {w}×{h}、{len(raw) / 1e6:.1f}MB 不合要求（每边 240–8000、宽高比 ≤8:1、≤30MB）")
            elif t == "reference_audio":
                mm = re.match(r"data:audio/(mp3|wav|mpeg);base64,", url)
                if not mm and not url.startswith(("http://", "https://", "oss://")):
                    bad.append("音频 url 要是公网 URL、oss:// 或 data:audio/mp3|wav;base64,…")
                    continue
                if mm:
                    raw = base64.b64decode(url[mm.end():])
                    if len(raw) > 15 * 1024 * 1024:
                        bad.append("单段音频超过 15MB")
                    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as fh:
                        fh.write(raw)
                    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                          fh.name], capture_output=True, text=True).stdout.strip()
                    os.unlink(fh.name)
                    sec = float(out or 0)
                    audio_sec += sec
                    if not (2 <= sec <= 45):
                        bad.append(f"单段参考音 {sec:.1f} 秒，不在 2–45 秒")
            elif t == "reference_video" and url.startswith("data:"):
                bad.append("视频不支持 Base64")
        if audio_sec > 45.2:
            bad.append(f"参考音合计 {audio_sec:.1f} 秒，超过 45 秒")
        if ref:
            if "图1" not in prompt:
                bad.append("全能参考模式提示词要用「图1」引用素材（中文文档写法）")
            if "reference_audio" in types and "音频1" not in prompt:
                bad.append("挂了参考音，提示词要用「音频1」引用")
        if re.search(r"@图|图片\d|Image \d|Audio \d", prompt):
            bad.append("素材引用写法不对：要写「图1」「音频1」，不带 @、不写「图片1」「Image 1」")
        return bad

    def request(self, method, url, headers=None, data=None, timeout=None):
        hb = self.check_headers(url, headers or {}, method == "POST")
        if method == "POST":
            body = json.loads(data.decode("utf-8"))
            bad = hb + self.check(body, len(data))
            self.posts.append(body)
            if bad:
                self.problems += bad
                return _Resp(400, {"code": "InvalidParameter", "message": "；".join(bad), "request_id": "req-fake"})
            tid = f"hw-fake-{len(self.posts)}"
            self.tasks[tid] = 0
            self.body_of[tid] = body
            return _Resp(200, {"output": {"task_status": "PENDING", "task_id": tid}, "request_id": "req-fake"})
        if hb:
            self.problems += hb
            return _Resp(400, {"code": "InvalidParameter", "message": "；".join(hb)})
        tid = url.rsplit("/", 1)[-1]
        if self.fail_polls > 0:
            self.fail_polls -= 1
            import requests
            raise requests.ConnectionError("模拟断网")
        if tid not in self.tasks:
            return _Resp(200, {"output": {"task_id": tid, "task_status": "UNKNOWN"}, "request_id": "req-fake"})
        n = self.tasks[tid]
        self.tasks[tid] = n + 1
        if n == 0:
            return _Resp(200, {"output": {"task_id": tid, "task_status": "PENDING"}, "request_id": "req-fake"})
        if n == 1:
            return _Resp(200, {"output": {"task_id": tid, "task_status": "RUNNING"}, "request_id": "req-fake"})
        p = self.body_of[tid]["parameters"]
        return _Resp(200, {"request_id": "req-fake",
                           "output": {"task_id": tid, "task_status": "SUCCEEDED", "video_url": f"https://fake.oss/{tid}.mp4",
                                      "orig_prompt": self.body_of[tid]["input"]["prompt"][:50]},
                           "usage": {"video_count": 1, "duration": float(p["duration"]), "input_video_duration": 0.0,
                                     "output_video_duration": float(p["duration"]), "fps": 24,
                                     "SR": int(p["resolution"][:-1]), "ratio": "16:9"}})

    def get(self, url, stream=False, timeout=None):
        return _Resp(200, raw=self.video)


def main(pid: str | None = None) -> int:
    pid = pid or local_defaults.get("project")
    sys.argv = ["server.py"]
    import server
    import run as R
    import happywan_client as HC
    import series as S
    from compilers import registry

    real = pathlib.Path.home() / ".qclaw" / "workspace" / "output" / pid
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="fake_hw_"))
    dst = tmp / pid
    shutil.copytree(real, dst, copy_function=shutil.copy2,
                    ignore=shutil.ignore_patterns("*_old*", "_grid", "_derive", "*.raw.mp4"))
    server.OUTPUT_BASE = tmp
    S.WORKSPACE_OUTPUT = tmp
    server.generator.AUTO_VOICE_REF = False  # 剧目录不在临时副本里：别把假视频的声音存成真剧的参考音
    vid = tmp / "fake.mp4"
    make_video(vid)
    sess = FakeSession(vid)
    fails = []

    def ok(cond, msg):
        print(("  ✅ " if cond else "  ❌ ") + msg)
        if not cond:
            fails.append(msg)

    def wait_job(job_id, limit=600):
        t0 = time.time()
        while time.time() - t0 < limit:
            j = server.jobs.get(job_id) or {}
            if j.get("status") in ("done", "failed"):
                return j
            time.sleep(0.3)
        return server.jobs.get(job_id) or {}

    # 假设置：不读写本机 web/config.json
    settings = {"api_key": "sk-fake-dashscope", "key_from_env": False, "workspace_id": "", "region": REGION,
                "model_ids": {"happywan": "happywan", "happywan-prime": "happywan-prime"}}
    server.happywan_settings = lambda: dict(settings)
    R.PROVIDER_FACTORIES["happywan"] = lambda: HC.HappyWanClient(settings["api_key"], settings["workspace_id"],
                                                                settings["region"], session=sess, poll_interval=0.01)
    R.reset_provider_clients()
    c = server.app.test_client()
    print(f"临时副本：{dst}")

    # 0. 注册表、没配 Workspace ID 时
    print("0. 注册表和「未配置」")
    ms = {m["key"]: m for m in c.get("/api/video-models").get_json()["models"]}
    ok("happywan" in ms and "happywan-prime" in ms and ms["happywan"]["price_per_sec_cny"] == 0.6
       and ms["happywan-prime"]["price_per_sec_cny"] == 0.9, f"下拉框有两个 HappyWan，720p 单价 {ms['happywan']['price_per_sec_cny']} / {ms['happywan-prime']['price_per_sec_cny']} 元/秒")
    ok(not ms["happywan"]["status"]["ok"] and ms["happywan"]["status"].get("short") == "未配置"
       and "Workspace ID" in ms["happywan"]["status"]["why"], f"没填 Workspace ID：{ms['happywan']['status']}")
    ok(registry.normalize("HappyWan Prime") == "happywan-prime" and "happywan" in S.VIDEO_MODELS
       and S.SECONDS_RANGE["happywan"] == (4, 15), "镜头稿 model: 和圣经「视频模型」认 happywan / happywan-prime，秒数 4–15")
    r = c.put(f"/api/projects/{pid}/video-model", json={"model": "happywan"}).get_json()
    ok(r.get("ok") and not r["status"]["ok"], f"项目切到 HappyWan：{r['status']['why']}")
    script = json.loads((dst / "script.json").read_text(encoding="utf-8"))
    sids = [s["id"] for s in script["scenes"]]
    pv = c.get(f"/api/projects/{pid}/scenes/{sids[0]}/prompt-preview?kind=video").get_json()
    ok(pv.get("prompt") and pv["model"] == "happywan" and not pv["model_ok"] and pv["estimate"]["cny"] > 0,
       f"能预览提示词：{pv['prompt'][:30]}…，估价 ¥{pv['estimate']['cny']}")
    r = c.post(f"/api/projects/{pid}/videos/{sids[0]}/generate")
    ok(r.status_code == 400 and "Workspace ID" in (r.get_json() or {}).get("error", ""), f"出片被拦下：{(r.get_json() or {}).get('error')}")
    cfg = {}
    ok(server._apply_happywan_body({"HAPPYWAN_WORKSPACE_ID": "ws/../x"}, cfg) and
       server._apply_happywan_body({"HAPPYWAN_REGION": "cn-shanghai"}, cfg) and
       not server._apply_happywan_body({"HAPPYWAN_WORKSPACE_ID": WS, "HAPPYWAN_REGION": "cn-beijing",
                                        "HAPPYWAN_API_KEY": "sk-x", "HAPPYWAN_MODEL_IDS": {"happywan": "happywan"}}, cfg)
       and cfg == {"HAPPYWAN_WORKSPACE_ID": WS, "HAPPYWAN_API_KEY": "sk-x"},
       f"设置保存：Workspace ID、地域格式不对被拒；默认地域和默认模型 ID 不存（{cfg}）")
    settings["workspace_id"] = WS
    R.reset_provider_clients()
    ms = {m["key"]: m for m in c.get("/api/video-models").get_json()["models"]}
    ok(ms["happywan"]["status"]["ok"], "填了 Workspace ID：可以出片")

    # 1. 单镜：全能参考（有说话的角色）
    print("1. 单镜")
    vr = R.project_voice_refs(dst)
    talk = next(s for s in script["scenes"] if R.resolve_video_mode(s, vr)[0] == "reference")["id"]
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{talk}/generate", json={"adopt": True}).get_json()["job_id"])
    b = sess.posts[-1]
    types = [m["type"] for m in b["input"]["media"]]
    ok(j.get("status") == "done" and b["model"] == "happywan" and "first_frame" not in types and "reference_audio" in types
       and b["parameters"]["reference_task_type"] == "reference" and b["parameters"]["resolution"] == "720P",
       f"{talk} 全能参考：{j.get('status')}，素材 {types}，参数 {b['parameters']}；" + " | ".join(str(x) for x in (j.get('logs') or [])[-2:]))
    print(f"  提示词开头：{b['input']['prompt'][:70]}…")
    rec = json.loads((dst / "videos" / ".sigs" / f"{talk}.json").read_text(encoding="utf-8"))
    ok(rec.get("video_model") == "happywan" and rec.get("model_id") == "happywan" and rec.get("task_id", "").startswith("hw-fake")
       and rec.get("actual_seconds") and rec.get("resolution") == "720P",
       f"出片记录：{rec.get('video_model')} / {rec.get('model_id')}，任务 {rec.get('task_id')}，{rec.get('resolution')}，实际 {rec.get('actual_seconds')} 秒")
    tk = c.get(f"/api/projects/{pid}/takes/{talk}").get_json()
    cur = next(t for t in tk["takes"] if t["id"] == tk["current"])
    ok(cur["model"] == "happywan" and cur["mode"] == "reference" and cur["segments"]
       and "".join(x["text"] for x in cur["segments"]) == cur["prompt"] and cur["frame_image_model"] == "agnes-image",
       f"视频版本记录：{cur['model_label']}，{cur['mode_label']}，片段 {len(cur['segments'])} 段")

    # 首帧模式
    kf = next(s for s in sids if s != talk)
    c.post(f"/api/projects/{pid}/scenes/{kf}/video-mode", json={"mode": "keyframe"})
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{kf}/generate", json={"adopt": True}).get_json()["job_id"])
    b = sess.posts[-1]
    ok(j.get("status") == "done" and [m["type"] for m in b["input"]["media"]] == ["first_frame"]
       and b["parameters"]["ratio"] == "adaptive" and b["parameters"]["reference_task_type"] == "auto",
       f"{kf} 首帧模式：{j.get('status')}，素材 {[m['type'] for m in b['input']['media']]}，ratio {b['parameters']['ratio']}")

    # Prime + 480P
    c.put(f"/api/projects/{pid}/video-resolution", json={"resolution": "480p"})
    c.put(f"/api/projects/{pid}/scenes/video-model", json={"sids": [talk], "model": "happywan-prime"})
    est = c.post(f"/api/projects/{pid}/video-estimate", json={"sids": [talk]}).get_json()
    sec = next(s for s in script["scenes"] if s["id"] == talk).get("seconds") or 5
    ok(abs(est["total"]["cny"] - round(0.45 * min(15, max(4, int(sec))), 2)) < 0.01,
       f"估价按秒：Prime 480P {sec} 秒 = ¥{est['total']['cny']}")
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{talk}/generate").get_json()["job_id"])
    b = sess.posts[-1]
    ok(j.get("status") == "done" and b["model"] == "happywan-prime" and b["parameters"]["resolution"] == "480P",
       f"Prime 出片：{j.get('status')}，{b['model']}，{b['parameters']['resolution']}")
    c.put(f"/api/projects/{pid}/scenes/video-model", json={"sids": [talk], "model": ""})

    # 2. 断网续跑
    print("2. 断网续跑")
    target = next(s for s in sids if not (dst / "videos" / f"{s}.mp4").exists())
    sess.fail_polls = 99
    old = HC.SUBMIT_RETRIES
    HC.SUBMIT_RETRIES = 0
    n_post = len(sess.posts)
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{target}/generate").get_json()["job_id"])
    ok(j.get("status") == "failed" and (dst / "videos" / ".incoming" / ".pending" / f"{target}.json").exists(),
       f"{target} 查询时断网：任务失败、任务号留着（{j.get('status')}）")
    sess.fail_polls = 0
    HC.SUBMIT_RETRIES = old
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{target}/generate").get_json()["job_id"])
    ok(j.get("status") == "done" and len(sess.posts) == n_post + 1,
       f"{target} 续跑：接着等旧任务，没有重复提交（共提交 {len(sess.posts) - n_post} 次）")

    # 3. 批量
    print("3. 批量")
    left = [s for s in sids if not (dst / "videos" / f"{s}.mp4").exists()]
    est = c.post(f"/api/projects/{pid}/video-estimate", json={}).get_json()
    ok(est["total"]["n"] == len(left) and est["paid"], f"批量估价：{est['total']}（应为 {len(left)} 条）")
    j = wait_job(c.post(f"/api/projects/{pid}/videos/generate-all").get_json()["job_id"], 1200)
    done = [s for s in sids if (dst / "videos" / f"{s}.mp4").exists()]
    ok(len(done) == len(sids), f"批量出完：{len(done)}/{len(sids)} 镜（任务 {j.get('status')}）")

    # 4. 过期、追溯视图、评价导出
    print("4. 过期、追溯视图、评价")
    meta = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    si = R.STYLE_PRESETS.get(R.project_style(dst, meta), R.STYLE_PRESETS["三渲二国风"])
    rep = R.stale_report(dst, json.loads((dst / "script.json").read_text(encoding="utf-8")), si)
    ok(not rep["video"], f"新出的视频不过期（硬过期 {rep['video']}）")
    tr = {x["id"]: x for x in c.get(f"/api/projects/{pid}/trace?compare=seedance").get_json()["rows"]}
    ok(tr[talk]["video"]["model"] == "happywan" and tr[talk]["video"].get("compare", {}).get("model_label") == "Seedance 2.5"
       and any(t["model"] == "happywan-prime" for t in tr[talk]["takes"]["list"]),
       "追溯视图：显示 HappyWan、能和 Seedance 对照、版本里有 Prime 那条")
    ev = c.put(f"/api/projects/{pid}/evaluations/video/{talk}/{tk['current']}",
               json={"items": {"lipsync": "好"}, "usable": "能用"}).get_json()
    rows = c.get(f"/api/projects/{pid}/evaluations/export?format=json").get_json()["evaluations"]
    row = next((x for x in rows if x["shot"] == talk and x["kind"] == "视频"), {})
    ok(ev.get("ok") and row.get("model") == "happywan" and row.get("model_label", "").startswith("HappyWan"),
       f"评价导出：模型 {row.get('model_label')}，出图模型 {row.get('image_model')}")

    ok(not sess.problems, "所有请求都符合文档约束" + (f"：{sess.problems}" if sess.problems else ""))
    modes = sorted({("首帧" if any(m["type"] == "first_frame" for m in b["input"]["media"]) else "全能参考") for b in sess.posts})
    print(f"  共提交 {len(sess.posts)} 次，用到的模式：{modes}")
    shutil.rmtree(tmp, ignore_errors=True)
    print("全部通过" if not fails else f"失败 {len(fails)} 项")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(*(sys.argv[1:2] or [])))
