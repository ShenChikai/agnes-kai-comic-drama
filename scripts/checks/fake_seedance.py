# -*- coding: utf-8 -*-
"""Seedance 接入的假客户端全流程测试（第二轮任务 3.7）：不调真实接口、不花钱、不碰真实项目。

    .venv\\Scripts\\python.exe -X utf8 scripts\\checks\\fake_seedance.py [项目ID]（不给时用本机 scripts/checks/config.json 里的默认值）

做的事：把项目复制到临时目录 → 项目切到 Seedance 2.5 → 用假 HTTP 会话（FakeSession）替换真实接口：
提交返回任务号、查询依次返回 queued / running / succeeded、下载返回本地用 ffmpeg 生成的测试视频。
FakeSession 按 BytePlus 文档逐条检查请求体（首帧和参考素材不能混用、首帧模式 ratio 必须 adaptive、
Base64 格式名小写、图片宽高比 0.4–2.5、秒数、素材数量上限、请求体 ≤64MB），不合格就像接口一样返回 400。
然后：单镜接口出一镜、批量接口出剩下的、模拟断电后续跑（不重复提交）、检查出片记录和过期报告。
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
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))


class _Resp:
    def __init__(self, code, obj=None, raw=b""):
        self.status_code, self._obj, self.raw_bytes = code, obj, raw
        self.text = json.dumps(obj, ensure_ascii=False) if obj is not None else ""

    def json(self):
        return self._obj

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, n):
        for i in range(0, len(self.raw_bytes), n):
            yield self.raw_bytes[i:i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeSession:
    """假接口：记下每次提交的请求体，按文档校验。fail_polls：前几次查询直接抛网络错误（模拟断电/断网）。"""

    def __init__(self, video: pathlib.Path, fail_polls: int = 0):
        self.video = video.read_bytes()
        self.posts: list[dict] = []
        self.problems: list[str] = []
        self.tasks: dict[str, int] = {}
        self.fail_polls = fail_polls
        self.models: dict[str, str] = {}

    def check(self, body: dict, size: int) -> list[str]:
        from compilers import registry
        bad = []
        mk = next((k for k, v in registry.MODELS.items()
                   if body.get("model") in (v["model_id"], v.get("model_id_intl"))), None)
        if not mk:
            bad.append(f"模型 ID 不认识：{body.get('model')}")
            return bad
        spec = registry.MODELS[mk]
        c = body.get("content") or []
        if not c or c[0].get("type") != "text" or not c[0].get("text"):
            bad.append("第一项要是 text 提示词")
        roles = [x.get("role") for x in c[1:]]
        frame = {"first_frame", "last_frame"} & set(roles)
        ref = {"reference_image", "reference_audio", "reference_video"} & set(roles)
        if frame and ref:
            bad.append("首帧模式和全能参考混用了（文档：互斥）")
        if frame and body.get("ratio") != "adaptive":
            bad.append("首帧模式 ratio 必须 adaptive")
        if not (4 <= int(body.get("duration", 0)) <= 30) and body.get("duration") != -1:
            bad.append(f"duration 超范围：{body.get('duration')}")
        if roles.count("reference_image") > spec["max_images"]:
            bad.append("参考图超过上限")
        if roles.count("reference_audio") > spec["max_audios"]:
            bad.append("参考音超过上限")
        if roles.count("reference_audio") and not (roles.count("reference_image") or roles.count("reference_video")) \
                and mk.startswith("seedance2"):
            bad.append("2.0 系列不能只给音频")
        audio_sec = 0.0
        for x in c[1:]:
            if x.get("type") == "audio_url" and x["audio_url"]["url"].startswith("data:audio/"):
                import subprocess as _sp, tempfile as _tf
                with _tf.NamedTemporaryFile(suffix=".mp3", delete=False) as fh:
                    fh.write(base64.b64decode(x["audio_url"]["url"].split(",", 1)[1]))
                out = _sp.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", fh.name],
                              capture_output=True, text=True).stdout.strip()
                os.unlink(fh.name)
                d = float(out or 0)
                audio_sec += d
                if not (2 <= d <= 30):
                    bad.append(f"单段参考音 {d:.1f} 秒，不在 2–30 秒")
        if audio_sec > spec["max_audio_seconds"] + 0.2:
            bad.append(f"参考音合计 {audio_sec:.1f} 秒，超过 {spec['max_audio_seconds']} 秒")
        text = c[0].get("text", "") if c else ""
        if spec.get("ref_prefix") == "" and "@图片" in text:
            bad.append("2.0 系列提示词要写「图片1」，不带 @")
        if spec.get("ref_prefix") == "@" and "reference_image" in roles and "@图片1" not in text:
            bad.append("2.5 系列提示词要写「@图片1」")
        if body.get("resolution") not in spec.get("resolutions", ()):
            bad.append(f"分辨率 {body.get('resolution')} 这个模型不支持")
        for x in c[1:]:
            t = x.get("type")
            url = (x.get(t) or {}).get("url", "")
            if t == "image_url":
                if not url.startswith(("data:image/", "http", "asset://")):
                    bad.append("图片 url 格式不对")
                elif url.startswith("data:image/"):
                    fmt = url[11:url.index(";")]
                    if fmt != fmt.lower():
                        bad.append("Base64 图片格式名要小写")
                    from PIL import Image
                    im = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
                    w, h = im.size
                    if not (0.4 <= w / h <= 2.5) or min(w, h) < 300 or max(w, h) > 6000:
                        bad.append(f"图片 {w}×{h} 不合要求（宽高比 0.4–2.5、边长 300–6000）")
            elif t == "audio_url":
                if not url.startswith(("data:audio/", "http", "asset://")):
                    bad.append("音频 url 格式不对")
                if x.get("role") != "reference_audio":
                    bad.append("音频 role 要是 reference_audio")
            else:
                bad.append(f"不认识的 content 类型 {t}")
        if size > 64 * 1024 * 1024:
            bad.append(f"请求体 {size / 1e6:.1f}MB 超过 64MB")
        return bad

    def request(self, method, url, headers=None, data=None, timeout=None):
        assert headers and headers.get("Authorization", "").startswith("Bearer "), "没带 Key"
        if method == "POST":
            body = json.loads(data.decode("utf-8"))
            bad = self.check(body, len(data))
            self.posts.append(body)
            if bad:
                self.problems += bad
                return _Resp(400, {"error": {"code": "InvalidParameter", "message": "；".join(bad)}})
            tid = f"cgt-fake-{len(self.posts)}"
            self.tasks[tid] = 0
            self.models[tid] = body.get("model")
            return _Resp(200, {"id": tid})
        tid = url.rsplit("/", 1)[-1]
        if self.fail_polls > 0:
            self.fail_polls -= 1
            import requests
            raise requests.ConnectionError("模拟断网")
        n = self.tasks.get(tid, 2)
        self.tasks[tid] = n + 1
        if n == 0:
            return _Resp(200, {"id": tid, "status": "queued"})
        if n == 1:
            return _Resp(200, {"id": tid, "status": "running"})
        return _Resp(200, {"id": tid, "status": "succeeded", "model": self.models.get(tid, ""),
                           "content": {"video_url": f"https://fake.local/{tid}.mp4"}, "duration": 5,
                           "resolution": "720p", "ratio": "16:9", "usage": {"completion_tokens": 108000, "total_tokens": 108000}})

    def get(self, url, stream=False, timeout=None):
        return _Resp(200, raw=self.video)


def make_video(path: pathlib.Path):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=24:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=5", "-shortest", "-c:v", "libx264", "-pix_fmt",
                    "yuv420p", "-c:a", "aac", str(path)], check=True)


def main(pid: str | None = None) -> int:
    pid = pid or local_defaults.get("project")
    os.environ["SEEDANCE_API_KEY"] = "fake-key-for-test"  # 只在这个测试进程里
    sys.argv = ["server.py"]
    import server
    import run as R
    import seedance_client as SC
    import series as S

    real = pathlib.Path.home() / ".qclaw" / "workspace" / "output" / pid
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="fake_sd_"))
    dst = tmp / pid
    shutil.copytree(real, dst, copy_function=shutil.copy2,
                    ignore=shutil.ignore_patterns("*_old*", "_grid", "_derive", "*.raw.mp4"))
    server.OUTPUT_BASE = tmp
    S.WORKSPACE_OUTPUT = tmp
    server.generator.AUTO_VOICE_REF = False  # 剧目录不在临时副本里：别把假视频的声音存成真剧的参考音
    vid = tmp / "fake.mp4"
    make_video(vid)
    sess = FakeSession(vid)
    R.PROVIDER_FACTORIES["seedance"] = lambda: SC.SeedanceClient("fake-key-for-test", "https://fake.local/api/v3",
                                                                 session=sess, poll_interval=0.01)
    R.reset_provider_clients()
    c = server.app.test_client()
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
            time.sleep(0.5)
        return server.jobs.get(job_id) or {}

    print(f"临时副本：{dst}")
    r = c.put(f"/api/projects/{pid}/video-model", json={"model": "seedance"}).get_json()
    ok(r["status"]["ok"], f"项目切到 Seedance 2.5，Key 判定为已配置：{r}")
    script = json.loads((dst / "script.json").read_text(encoding="utf-8"))
    sids = [s["id"] for s in script["scenes"]]

    # 1. 单镜：挑一镜有视频的重出（reference 模式），一镜没视频的（首帧模式看说没说话）
    est = c.post(f"/api/projects/{pid}/video-estimate", json={"sids": sids[:2]}).get_json()
    ok(est["paid"] and est["total"]["cny"] > 0, f"估价：{est['total']}")
    cur_mp4 = dst / "videos" / f"{sids[1]}.mp4"
    sig_f = dst / "videos" / ".sigs" / f"{sids[1]}.json"
    had = cur_mp4.exists()
    old_bytes = cur_mp4.read_bytes() if had else None
    old_sig = sig_f.read_text(encoding="utf-8") if sig_f.exists() else None
    r = c.post(f"/api/projects/{pid}/videos/{sids[1]}/generate")
    j = wait_job(r.get_json()["job_id"])
    ok(j.get("status") == "done", f"单镜 {sids[1]} 出片：{j.get('status')}；" + " | ".join(l if isinstance(l, str) else str(l) for l in (j.get('logs') or [])[-3:]))
    # 第三轮任务 2：已有视频的镜头，新出的只另存版本，不替换当前版本、不改指纹记录
    tk = c.get(f"/api/projects/{pid}/takes/{sids[1]}").get_json()
    new = [x for x in tk["takes"] if not x.get("legacy")]
    if had:
        ok(cur_mp4.read_bytes() == old_bytes and (sig_f.read_text(encoding="utf-8") if sig_f.exists() else None) == old_sig
           and len(tk["takes"]) == 2 and tk["takes"][0].get("legacy") and tk["current"] == tk["takes"][0]["id"],
           f"已有视频：新版本另存、当前版本和指纹没动（版本 {[x['id'] for x in tk['takes']]}，当前 {tk['current']}）")
        rec_t = new[0]
        ok(rec_t["model"] == "seedance" and rec_t["mode"] in ("keyframe", "reference") and rec_t["segments"]
           and "".join(x["text"] for x in rec_t["segments"]) == rec_t["prompt"] and rec_t["refs"] and rec_t["tokens"] == 108000,
           f"版本记录：{rec_t['id']}，{rec_t['mode_label']}，{len(rec_t['refs'])} 张参考图，片段 {len(rec_t['segments'])} 段")
        r = c.post(f"/api/projects/{pid}/takes/{sids[1]}/{new[0]['id']}/adopt").get_json()
        legacy = next(x for x in c.get(f"/api/projects/{pid}/takes/{sids[1]}").get_json()["takes"] if x.get("legacy"))
        ok(r.get("ok") and cur_mp4.read_bytes() != old_bytes and (dst / legacy["file"]).read_bytes() == old_bytes
           and "_takes" in legacy["file"],
           f"设为当前：当前视频换成新版本；旧视频先复制进 {legacy['file']}，内容一字不差")
        r = c.post(f"/api/projects/{pid}/takes/{sids[1]}/{new[0]['id']}/discard", json={})
        ok(r.status_code == 409, "当前版本不能标废弃")
        r = c.post(f"/api/projects/{pid}/takes/{sids[1]}/{legacy['id']}/adopt").get_json()
        ok(r.get("ok") and cur_mp4.read_bytes() == old_bytes
           and (sig_f.read_text(encoding="utf-8") if sig_f.exists() else None) is not None,
           "再把旧版本设回当前：视频和旧的一样，指纹记录换回旧记录")
        back = json.loads(sig_f.read_text(encoding="utf-8")) if sig_f.exists() else {}
        ok(back.get("video_model", "agnes") == json.loads(old_sig or "{}").get("video_model", "agnes"),
           f"指纹记录的模型换回 {back.get('video_model', 'agnes')}")
        c.post(f"/api/projects/{pid}/takes/{sids[1]}/{new[0]['id']}/adopt")
    rec = json.loads(sig_f.read_text(encoding="utf-8"))
    ok(rec.get("video_model") == "seedance" and rec.get("model_id") == "doubao-seedance-2-5-260628"
       and rec.get("actual_seconds") and rec.get("task_id") and rec.get("tokens") == 108000,
       f"出片记录：模型 {rec.get('video_model')} / {rec.get('model_id')}，实际 {rec.get('actual_seconds')} 秒，"
       f"任务 {rec.get('task_id')}，token {rec.get('tokens')}")
    body = sess.posts[-1]
    roles = [x.get("role") for x in body["content"][1:]]
    print(f"  请求体：ratio={body['ratio']} duration={body['duration']} resolution={body['resolution']} 素材={roles}")

    # 1b. Seedance 2.0：同一镜换 2.0 重出，看请求体（素材写法、参考音合计 ≤15 秒、图 ≤9 张、国内模型 ID）
    c.put(f"/api/projects/{pid}/scenes/video-model", json={"sids": [sids[1]], "model": "seedance2"})
    r = c.post(f"/api/projects/{pid}/videos/{sids[1]}/generate", json={"adopt": True})  # 出完直接采用
    j = wait_job(r.get_json()["job_id"])
    b2 = sess.posts[-1]
    r2 = [x.get("role") for x in b2["content"][1:]]
    ok(j.get("status") == "done" and b2["model"] == "doubao-seedance-2-0-260128" and "@图片" not in b2["content"][0]["text"]
       and "图片1" in b2["content"][0]["text"],
       f"Seedance 2.0 出片：{j.get('status')}，模型 {b2['model']}，素材 {r2}，提示词开头「{b2['content'][0]['text'][:24]}…」")
    rec = json.loads((dst / "videos" / ".sigs" / f"{sids[1]}.json").read_text(encoding="utf-8"))
    ok(rec.get("video_model") == "seedance2" and rec.get("model_id") == "doubao-seedance-2-0-260128",
       f"出片记录：{rec.get('video_model')} / {rec.get('model_id')}")
    c.put(f"/api/projects/{pid}/scenes/video-model", json={"sids": [sids[1]], "model": ""})

    # 2. 断电续跑：查询时断网 → 不删任务号；再出一次 → 不重复提交
    sess.fail_polls = 99
    target = next(s for s in sids if not (dst / "videos" / f"{s}.mp4").exists())
    n_post = len(sess.posts)
    old = SC.SUBMIT_RETRIES
    SC.SUBMIT_RETRIES = 0
    r = c.post(f"/api/projects/{pid}/videos/{target}/generate")
    j = wait_job(r.get_json()["job_id"])
    ok(j.get("status") == "failed" and (dst / "videos" / ".incoming" / ".pending" / f"{target}.json").exists(),
       f"{target} 查询时断网：任务失败、任务号留在 .incoming/.pending（{j.get('status')}）")
    sess.fail_polls = 0
    SC.SUBMIT_RETRIES = old
    r = c.post(f"/api/projects/{pid}/videos/{target}/generate")
    j = wait_job(r.get_json()["job_id"])
    ok(j.get("status") == "done" and len(sess.posts) == n_post + 1, f"{target} 续跑：接着等旧任务，没有重复提交（提交 {len(sess.posts) - n_post} 次）")
    ok((dst / "videos" / f"{target}.mp4").exists(), f"{target} 原来没有视频：新版本自动设为当前")

    # 2b. 升级前提交的任务号（videos/.pending/）：挪到新位置接着等，不重复提交
    t2 = next(s for s in sids if not (dst / "videos" / f"{s}.mp4").exists())
    sess.fail_polls = 99
    SC.SUBMIT_RETRIES = 0
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{t2}/generate").get_json()["job_id"])
    newp = dst / "videos" / ".incoming" / ".pending" / f"{t2}.json"
    oldp = dst / "videos" / ".pending" / f"{t2}.json"
    oldp.parent.mkdir(parents=True, exist_ok=True)
    newp.replace(oldp)  # 假装是升级前的位置
    sess.fail_polls = 0
    SC.SUBMIT_RETRIES = old
    n_post = len(sess.posts)
    import takes as TK
    ok(t2 in TK.pending_sids(dst), f"{t2} 旧位置的任务号能被续跑扫到")
    j = wait_job(c.post(f"/api/projects/{pid}/videos/{t2}/generate").get_json()["job_id"])
    ok(j.get("status") == "done" and len(sess.posts) == n_post and not oldp.exists(),
       f"{t2} 旧位置任务号：接着等，没有重复提交（提交 {len(sess.posts) - n_post} 次）")

    # 3. 批量：剩下没视频的全部出
    left = [s for s in sids if not (dst / "videos" / f"{s}.mp4").exists()]
    est = c.post(f"/api/projects/{pid}/video-estimate", json={}).get_json()
    ok(est["total"]["n"] == len(left), f"批量估价：{est['total']}（应为 {len(left)} 条）")
    r = c.post(f"/api/projects/{pid}/videos/generate-all").get_json()
    j = wait_job(r["job_id"], 1200)
    done = [s for s in sids if (dst / "videos" / f"{s}.mp4").exists()]
    ok(len(done) == len(sids), f"批量出完：{len(done)}/{len(sids)} 镜有视频（任务 {j.get('status')}）")

    # 4. 过期报告：新出的不过期；还是 Agnes 出的旧视频标「模型已切换」
    meta = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    si = R.STYLE_PRESETS.get(R.project_style(dst, meta), R.STYLE_PRESETS["三渲二国风"])
    rep = R.stale_report(dst, json.loads((dst / "script.json").read_text(encoding="utf-8")), si)
    ok(not rep["video"], f"新出的视频不过期（硬过期 {rep['video']}）")
    print(f"  模型已切换：{sorted(rep['switched'])}")
    ok(not sess.problems, "所有请求体都符合文档约束" + (f"：{sess.problems}" if sess.problems else ""))
    modes = sorted({("首帧" if "first_frame" in [x.get("role") for x in b["content"]] else "全能参考") for b in sess.posts})
    print(f"  共提交 {len(sess.posts)} 次，用到的模式：{modes}")
    shutil.rmtree(tmp, ignore_errors=True)
    print("全部通过" if not fails else f"失败 {len(fails)} 项")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(*(sys.argv[1:2] or [])))
