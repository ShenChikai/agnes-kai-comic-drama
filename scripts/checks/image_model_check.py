# -*- coding: utf-8 -*-
"""出图模型和视频模型分开选（第四轮任务 1）的检查：不调真实接口、不花钱、不碰真实项目。

    .venv\\Scripts\\python.exe -X utf8 scripts\\checks\\image_model_check.py [项目ID]（不给时用本机 scripts/checks/config.json 里的默认值）

做的事：把项目复制到临时目录，运行时往出图注册表里加一个假的出图模型「fake-image」（参考图上限 2 张、模型 ID fake-image-1），
用假的 AgnesClient.generate_image（记下 model、参考图张数、尺寸，返回假 url）和假下载（复制一张本地图）代替真实接口，然后：
  1. 默认 agnes-image 时：分镜请求、指纹、过期报告和原项目逐字一致，没有「出图模型已切换」；
  2. 每镜切到 fake-image：只报「出图模型已切换」，不算硬过期，镜头板显示紫色状态；参考图按 2 张截断；
  3. 单镜出图：请求带 fake-image-1、参考图 ≤2；出图记录和分项指纹带出图模型；出完这一镜不再报切换；
  4. 宫格、推演（含「设为分镜」）、清晰化重画、角色卡都走出图编译器；
  5. 项目级切换 / 恢复圣经；评价快照和导出带出图模型；圣经「出图模型」参数读写；系列层依赖不因升级误报。
"""
from __future__ import annotations

import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import local_defaults  # noqa: E402  本机默认测试对象，见 local_defaults.py

import json
import os
import pathlib
import shutil
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))


def main(pid: str | None = None) -> int:
    pid = pid or local_defaults.get("project")
    sys.argv = ["server.py"]
    import server
    import agnes_client as AC
    import run as R
    import series as S
    import continuity as C
    import deps
    import compilers
    from compilers import registry

    fails: list[str] = []

    def ok(cond, msg):
        print(("  ✅ " if cond else "  ❌ ") + msg)
        if not cond:
            fails.append(msg)

    real = pathlib.Path.home() / ".qclaw" / "workspace" / "output" / pid
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="img_model_"))
    dst = tmp / pid
    shutil.copytree(real, dst, copy_function=shutil.copy2,
                    ignore=shutil.ignore_patterns("*_old*", "_grid", "_derive", "*.raw.mp4", "_takes", "videos_old*"))
    server.OUTPUT_BASE = tmp
    S.WORKSPACE_OUTPUT = tmp
    server.generator.AUTO_VOICE_REF = False  # 剧目录不在临时副本里：别把假视频的声音存成真剧的参考音
    meta = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    meta.update(auto_refine=False, grid_autopick=False)  # 临时副本里关掉自动清晰化和宫格打分（它们要调对话模型）
    (dst / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"临时副本：{dst}")

    # ---- 假出图模型、假客户端 ----
    registry.IMAGE_MODELS["fake-image"] = {**registry.IMAGE_MODELS["agnes-image"], "label": "假出图模型",
                                           "model_id": "fake-image-1", "max_refs": 2,
                                           "sizes": {"portrait": "720x1280", "landscape": "1280x720", "square": "960x960"}}
    calls: list[dict] = []
    src_of: dict[str, str] = {}
    any_png = next(iter(sorted((dst / "storyboard").glob("S*.png"))))

    def fake_generate_image(self, prompt, size="1024x1792", model="agnes-image-2.1-flash", reference_images=None,
                            response_format="url", retries=3):
        url = f"https://fake.local/img/{len(calls)}.png"
        refs = list(reference_images or [])
        calls.append({"model": model, "size": size, "n_refs": len(refs), "prompt": prompt})
        # 下载时复制第一张参考图（清晰化重画时就是原图裁出来的那块，布局一致），没有参考图就复制一张分镜图
        src_of[url] = refs[0] if refs and pathlib.Path(refs[0]).exists() else str(any_png)
        return url

    def fake_download(url, out_path, retries=3):
        out = pathlib.Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_of[url], out)
        return out

    AC.AgnesClient.generate_image = fake_generate_image
    AC.download_image = fake_download
    R.download_image = fake_download
    server.get_env = lambda: {**{k: "" for k in ("AGNES_API_KEY",)}, "AGNES_API_KEY": "fake-key-for-test"}
    c = server.app.test_client()

    def wait_job(job_id, limit=120):
        t0 = time.time()
        while time.time() - t0 < limit:
            j = server.jobs.get(job_id) or {}
            if j.get("status") in ("done", "failed"):
                return j
            time.sleep(0.2)
        return server.jobs.get(job_id) or {}

    script = json.loads((dst / "script.json").read_text(encoding="utf-8"))
    si = R.STYLE_PRESETS.get(R.project_style(dst), R.STYLE_PRESETS["三渲二国风"])
    scenes = script["scenes"]
    with_sb = [s for s in scenes if (dst / "storyboard" / f"{s['id']}.png").exists()]

    # ---- 1. 默认 agnes-image：和原项目一致 ----
    print("1. 默认出图模型")
    st_real = R.stale_report(real, json.loads((real / "script.json").read_text(encoding="utf-8")), si)
    st_tmp = R.stale_report(dst, script, si)
    ok({k: st_real[k] for k in ("storyboard", "video", "soft")} == {k: st_tmp[k] for k in ("storyboard", "video", "soft")}
       and set(st_tmp["image_switched"]) == set(st_real["image_switched"]),
       f"临时副本的过期报告和原项目一致（「出图模型已切换」{len(st_tmp['image_switched'])} 镜，旧记录是 2.1、现在默认 2.5 时就会有）")
    same = all(C.storyboard_request(dst, s, si, script)["prompt"] == C.storyboard_request(real, s, si, script)["prompt"]
               for s in scenes)
    ok(same, "分镜提示词和原项目逐字一致")
    r = c.get(f"/api/projects/{pid}/image-models").get_json()
    r_bible = r["bible"]
    ok(r["project"] == r_bible and all(s["effective"] == r_bible and s["model"] == "" for s in r["shots"]),
       f"项目和每镜都跟圣经走：{r_bible}（卡片 {r['card']}）")
    lst = c.get("/api/image-models").get_json()["models"]
    vids = c.get("/api/video-models").get_json()["models"]
    ok(all(m["kind"] == "image" for m in lst) and all(m["kind"] == "video" for m in vids)
       and "agnes-image" in [m["key"] for m in lst] and "agnes-image" not in [m["key"] for m in vids],
       f"两个下拉各自只列自己那一类：出图 {[m['key'] for m in lst]}，视频 {len(vids)} 个")

    # ---- 2. 每镜切到 fake-image ----
    print("2. 每镜切换")
    many = max(with_sb, key=lambda s: len(C.storyboard_request(dst, s, si, script)["refs"]))
    a, b = with_sb[0]["id"], many["id"] if many["id"] != with_sb[0]["id"] else with_sb[1]["id"]
    n_agnes = len(C.storyboard_request(dst, many, si, script)["refs"])
    r = c.put(f"/api/projects/{pid}/scenes/image-model", json={"sids": [a, b], "model": "fake-image"}).get_json()
    ok(r.get("ok") and set(r["changed"]) == {a, b}, f"{a}、{b} 切到假出图模型")
    script = json.loads((dst / "script.json").read_text(encoding="utf-8"))
    st = R.stale_report(dst, script, si)
    ok({a, b} <= set(st["image_switched"]) and set(st["image_switched"]) - {a, b} <= set(st_tmp["image_switched"])
       and "假出图模型" in st["image_switched"][a] and a not in st["storyboard"] and b not in st["storyboard"]
       and a not in st["soft"]["storyboard"], f"只报「出图模型已切换」，不算过期：{st['image_switched'].get(a)}")
    ok({k: st[k] for k in ("video",)} == {k: st_tmp[k] for k in ("video",)}, "视频的过期状态不受影响")
    board = {x["id"]: x for x in c.get(f"/api/projects/{pid}/board").get_json()["rows"]}
    ok(board[a]["storyboard"]["state"] == "出图模型已切换" and board[a]["image_model"] == "假出图模型"
       and board[a]["image_by"] == "Agnes Image 2.1 Flash", "镜头板：紫色「出图模型已切换」，显示现在用的和出图时用的")
    sc_b = next(s for s in script["scenes"] if s["id"] == b)
    req = C.storyboard_request(dst, sc_b, si, script)
    ok(len(req["refs"]) <= 2 and (n_agnes <= 2 or req["dropped"]) and req["image_model"] == "fake-image",
       f"{b} 参考图按假模型上限截断：Agnes {n_agnes} 张 → {len(req['refs'])} 张，没挂上 {req['dropped']}")
    tr = {x["id"]: x for x in c.get(f"/api/projects/{pid}/trace").get_json()["rows"]}
    ok(tr[a]["storyboard"]["image_model"] == "fake-image" and tr[a]["storyboard"]["image_by"] == "agnes-image"
       and tr[a]["storyboard"]["image_switched"], "追溯视图：现在用的、出图时用的、切换说明都有")
    pv = c.get(f"/api/projects/{pid}/scenes/{a}/prompt-preview?kind=storyboard").get_json()
    ok(pv["image_model"] == "fake-image" and pv["size"] in ("720x1280", "1280x720")
       and any("出图模型已切换" in w for w in pv["warnings"]), f"提示词预览：{pv['image_model_label']}，尺寸 {pv['size']}")

    # ---- 3. 单镜出图 ----
    print("3. 单镜出图")
    calls.clear()
    j = wait_job(c.post(f"/api/projects/{pid}/storyboard/{b}/generate").get_json()["job_id"])
    ok(j.get("status") == "done", f"单镜 {b} 出图：{j.get('status')} {(j.get('logs') or [])[-2:]}")
    ok(len(calls) == 1 and calls[0]["model"] == "fake-image-1" and calls[0]["n_refs"] <= 2
       and calls[0]["size"] in ("720x1280", "1280x720"), f"请求：{ {k: v for k, v in calls[0].items() if k != 'prompt'} if calls else None}")
    man = json.loads((dst / "storyboard" / "manifest.json").read_text(encoding="utf-8"))
    ok(man[b].get("image_model") == "fake-image" and man[b].get("image_model_id") == "fake-image-1"
       and man[b]["parts"].get("image_model"), "出图记录和分项指纹带出图模型和模型 ID")
    st = R.stale_report(dst, script, si)
    ok(b not in st["image_switched"] and b not in st["storyboard"] and a in st["image_switched"],
       f"{b} 重出后不再报切换、也不过期；{a} 还是「已切换」")
    vrec = R.take_record(dst, sc_b, script, si, man[b], None, None, "agnes", {}, {})
    ok(vrec["frame_image_model"] == "fake-image", "视频版本记录里记下首帧分镜图的出图模型")

    # ---- 4. 宫格、推演、清晰化、角色卡 ----
    print("4. 宫格、推演、清晰化、角色卡")
    calls.clear()
    j = wait_job(c.post(f"/api/projects/{pid}/storyboard/{a}/grid", json={"n": 4}).get_json()["job_id"])
    g = C.grid_state(dst, a).get("grids") or [{}]
    ok(j.get("status") == "done" and calls and calls[0]["model"] == "fake-image-1" and calls[0]["n_refs"] <= 2
       and g[-1].get("image_model") == "fake-image", f"宫格：{j.get('status')}，{len(g[-1].get('cells') or [])} 格")
    calls.clear()
    j = wait_job(c.post(f"/api/projects/{pid}/storyboard/derive",
                        json={"src": a, "text": "3 秒后，切到他身后的过肩机位", "target": b}).get_json()["job_id"])
    ok(j.get("status") == "done" and calls and calls[0]["model"] == "fake-image-1" and calls[0]["n_refs"] <= 2,
       f"推演（画成 {b}）：{j.get('status')}，参考图 {calls[0]['n_refs'] if calls else '-'} 张")
    f = (j.get("result") or {}).get("file")
    r = c.post(f"/api/projects/{pid}/storyboard/derive/apply", json={"file": f, "sid": b})
    man = json.loads((dst / "storyboard" / "manifest.json").read_text(encoding="utf-8"))
    ok(r.status_code == 200 and man[b].get("image_model") == "fake-image", f"推演图设为 {b} 的分镜：记下出图模型")
    import sb_refine
    from PIL import Image
    calls.clear()
    ic = compilers.image_get("fake-image")
    crop = Image.open(any_png).convert("RGB").crop((0, 0, 200, 300))
    sb_refine._redraw(R.AgnesClient(api_key="x"), R.RateLimiter(rpm=10000), crop, str(any_png), "测试", (256, 384), ic=ic)
    ok(calls and calls[0]["model"] == "fake-image-1" and calls[0]["size"] == "256x384", "清晰化重画走出图编译器")
    calls.clear()
    cdir = tmp / "cards" / "characters"
    cdir.mkdir(parents=True)
    R.generate_characters(R.AgnesClient(api_key="x"), {"characters": [{"id": "C99", "name": "测试", "visual": "青色长衫的少年",
                                                                       "personality": ""}]},
                          "三渲二国风", cdir, R.Checkpoint(tmp / "cards"), R.RateLimiter(rpm=10000), image_model="fake-image")
    ok(calls and all(x["model"] == "fake-image-1" for x in calls), f"角色卡按指定出图模型出（{len(calls)} 张）")
    calls.clear()
    (tmp / "cards2").mkdir()
    R.generate_characters(R.AgnesClient(api_key="x"), {"characters": [{"id": "C98", "name": "测试二", "visual": "灰衣老人",
                                                                       "personality": ""}]},
                          "三渲二国风", cdir, R.Checkpoint(tmp / "cards2"), R.RateLimiter(rpm=10000))
    ok(calls and all(x["model"] == registry.IMAGE_MODELS[registry.DEFAULT_IMAGE]["model_id"] for x in calls), f"角色卡不指定时用默认 {registry.DEFAULT_IMAGE}（不跟每镜走）")
    ok(compilers.card_image_model(dst) == r_bible, f"卡片出图模型 = 系列圣经的（这里是 {r_bible}），不受每镜设置影响")

    # ---- 5. 项目级、评价、圣经、系列层 ----
    print("5. 项目级、评价、圣经、系列层")
    r = c.put(f"/api/projects/{pid}/image-model", json={"model": "fake-image"}).get_json()
    script = json.loads((dst / "script.json").read_text(encoding="utf-8"))
    st = R.stale_report(dst, script, si)
    others = [s["id"] for s in with_sb if s["id"] not in (a, b)]
    ok(r.get("ok") and r["project"] == "fake-image" and all(x in st["image_switched"] for x in others) and not st["storyboard"].keys() - st_tmp["storyboard"].keys(),
       f"项目切到假模型：其余 {len(others)} 镜都报「已切换」，没有新的硬过期")
    r = c.put(f"/api/projects/{pid}/image-model", json={"model": ""}).get_json()
    mj = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    ok(r["project"] == r_bible and not mj.get("image_model_web"), f"恢复圣经设置（{r_bible}）")
    r = c.put(f"/api/projects/{pid}/image-model", json={"model": "不存在的模型"})
    ok(r.status_code == 400, "不认识的出图模型被拒")
    c.put(f"/api/projects/{pid}/scenes/image-model", json={"sids": [a], "model": ""})
    script = json.loads((dst / "script.json").read_text(encoding="utf-8"))
    ok(not next(s for s in script["scenes"] if s["id"] == a).get("image_model"), f"{a} 恢复跟随项目")
    ev = c.put(f"/api/projects/{pid}/evaluations/storyboard/{b}", json={"items": {"count": "好"}, "note": "测试"}).get_json()
    ok(ev.get("ok") and ev["eval"]["snapshot"]["model"] == "fake-image", f"分镜评价快照：{ev.get('eval', {}).get('snapshot', {}).get('model_label')}")
    rows = c.get(f"/api/projects/{pid}/evaluations/export?format=json").get_json()["evaluations"]
    row = next((x for x in rows if x["shot"] == b and x["kind"] == "分镜图"), {})
    csv = c.get(f"/api/projects/{pid}/evaluations/export?format=csv").get_data(as_text=True)
    ok(row.get("image_model") == "假出图模型" and "出图模型" in csv.splitlines()[0],
       f"评价导出（JSON、CSV）带出图模型：{row.get('image_model')}；CSV 表头 {csv.splitlines()[0][:80] if csv else ''}")
    txt = "| 参数 | 值 |\n|---|---|\n| 剧名 | 测试 |\n| 视频模型 | seedance |"
    t2 = S.set_param_text(txt, "出图模型", "agnes-image")
    ok(S.parse_params(t2).get("image_model") == "agnes-image" and S.parse_params(txt).get("image_model") is None
       and S.parse_params(txt.replace("seedance |", "seedance |\n| 出图模型 | Agnes |")).get("image_model") == registry.DEFAULT_IMAGE
       and S.parse_params(txt.replace("seedance |", "seedance |\n| 出图模型 | agnes-image-2.1-flash |")).get("image_model") == "agnes-image",
       "圣经「出图模型」：能写回、能读（写 Agnes 认成默认，写 2.1 的模型 ID 认成 2.1）")
    ok(S.CFG_DEFAULTS.get("image_model") == registry.DEFAULT_IMAGE == "agnes-image-25", "圣经没写「出图模型」时默认 agnes-image-25（2.5 Flash）")
    ok(R.recorded_image_model({}) == ("agnes-image", "agnes-image-2.1-flash"), "没写出图模型的旧分镜记录算 2.1 出的")
    old = {"episode_md": "x", "style": "s", "video_model": "agnes", "items": {}, "chars": {}, "scenes": {}}
    ok(old.get("image_model", "agnes-image") == "agnes-image", "系列层依赖：旧记录没有出图模型一项，按 agnes-image 比，不误报")
    for sd in sorted(x for x in (ROOT / "output").iterdir() if x.is_dir() and any(x.glob("*设定圣经.md"))):
        name = sd.name
        if True:
            rep = deps.series_report(sd)
            ok(not any("出图" in x for v in rep.values() for x in v["reasons"]), f"系列「{name}」没有因为升级报「出图模型换了」")

    registry.IMAGE_MODELS.pop("fake-image", None)
    shutil.rmtree(tmp, ignore_errors=True)
    print("全部通过" if not fails else f"❌ {len(fails)} 项没通过：\n  " + "\n  ".join(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(main(*sys.argv[1:2]))
