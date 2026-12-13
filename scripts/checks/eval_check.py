# -*- coding: utf-8 -*-
"""第三轮任务 2–4 的接口检查：在项目的临时副本上跑，不动真实项目、不调 API。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/eval_check.py [项目ID]（不给时用本机 scripts/checks/config.json 里的默认值）

查：版本列表（旧视频补记录）、追溯视图接口（片段、对照、评价字段）、评一个视频版本和当前分镜图、
评价快照、按集 / 按系列导出 CSV 和 JSON、镜头板带评价摘要、script.json 和镜头稿没被改。
"""
from __future__ import annotations

import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import local_defaults  # noqa: E402  本机默认测试对象，见 local_defaults.py

import csv
import io
import json
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts"))


def main(pid: str | None = None) -> int:
    pid = pid or local_defaults.get("project")
    sys.argv = ["server.py"]
    import server
    import series as S

    real = pathlib.Path.home() / ".qclaw" / "workspace" / "output" / pid
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="eval_chk_"))
    dst = tmp / pid
    shutil.copytree(real, dst, copy_function=shutil.copy2,
                    ignore=shutil.ignore_patterns("*_old*", "_grid", "_derive", "*.raw.mp4", "_takes"))
    server.OUTPUT_BASE = tmp
    S.WORKSPACE_OUTPUT = tmp
    server.generator.AUTO_VOICE_REF = False  # 剧目录不在临时副本里：别把假视频的声音存成真剧的参考音
    c = server.app.test_client()
    fails = []

    def ok(cond, msg):
        print(("  ✅ " if cond else "  ❌ ") + msg)
        if not cond:
            fails.append(msg)

    script_before = (dst / "script.json").read_bytes()
    print(f"临时副本：{dst}")
    t = c.get(f"/api/projects/{pid}/trace?compare=seedance").get_json()
    rows = t["rows"]
    with_vid = [r for r in rows if r["takes"]["current"]]
    ok(len(rows) > 0 and all("eval" in r for r in rows) and "eval_defs" in t, f"追溯视图 {len(rows)} 镜，带评价字段")
    ok(all("".join(x["text"] for x in r["video"]["segments"]) == r["video"]["prompt"] for r in rows if not r["video"].get("error")),
       "每镜视频片段拼起来等于提示词")
    ok(all(r["video"].get("compare") for r in rows if r["video"]["model"] != "seedance"), "模型对照：每镜都有 Seedance 2.5 的编译结果")
    ok(bool(with_vid), f"有视频的镜头 {len(with_vid)} 个，旧视频都补成了版本（{[r['takes']['current'] for r in with_vid][:3]}）")
    r = with_vid[0]
    sid, tid = r["id"], r["takes"]["current"]
    res = c.put(f"/api/projects/{pid}/evaluations/video/{sid}/{tid}",
                json={"items": {"lipsync": "差", "voice": "好", "bogus": "好", "face": "随便"}, "usable": "不能用", "note": "第2秒吞字"})
    ev = res.get_json().get("eval", {})
    ok(res.status_code == 200 and ev["items"] == {"lipsync": "差", "voice": "好"} and ev["usable"] == "不能用"
       and ev["snapshot"]["take"] == tid and ev["snapshot"]["model"],
       f"评视频版本 {sid}/{tid}：只收合法的项和等级，快照带模型 {ev.get('snapshot', {}).get('model')}")
    sb_sid = next(x["id"] for x in rows if x["eval"]["sb_version"])
    res = c.put(f"/api/projects/{pid}/evaluations/storyboard/{sb_sid}", json={"items": {"count": "好", "facing": "一般"}, "note": "构图挤"})
    sev = res.get_json().get("eval", {})
    ok(res.status_code == 200 and sev["items"] == {"count": "好", "facing": "一般"} and sev["snapshot"].get("prompt"),
       f"评分镜图 {sb_sid}：快照带出图时的提示词，{'带' if sev['snapshot'].get('segments') else '不带'}片段（提示词没变才带）")
    res = c.put(f"/api/projects/{pid}/evaluations/storyboard/{sb_sid}", json={"items": {}, "version": "旧版本"})
    ok(res.status_code == 409, "分镜图重出过（版本对不上）时拒绝保存")
    res = c.put(f"/api/projects/{pid}/evaluations/video/{sid}/不存在的版本", json={})
    ok(res.status_code == 404, "没有的版本 404")
    js = json.loads(c.get(f"/api/projects/{pid}/evaluations/export?format=json").data)
    e0 = next(x for x in js["evaluations"] if x["kind"] == "视频")
    ok(js["n"] == 2 and e0["shot"] == sid and e0["version"] == tid and e0["items"].get("口型对不对") == "差"
       and e0["note"] == "第2秒吞字" and "segments" in e0 and e0["model"],
       f"按集导出 JSON：{js['n']} 条，带镜号、版本、模型、模式、写法、片段、各项、备注")
    raw = c.get(f"/api/projects/{pid}/evaluations/export?format=csv").data.decode("utf-8")
    rows_csv = list(csv.reader(io.StringIO(raw.lstrip("﻿"))))
    ok(raw.startswith("﻿") and len(rows_csv) == 3 and "口型对不对" in rows_csv[0], f"按集导出 CSV：{len(rows_csv) - 1} 行，带 BOM")
    meta = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    if meta.get("series"):
        sj = json.loads(c.get(f"/api/series/{meta['series']}/evaluations/export?format=json").data)
        ok(sj["n"] == 2 and {x["project"] for x in sj["evaluations"]} == {pid}, f"按系列导出：{sj['n']} 条（临时目录里只有这一集）")
    b = c.get(f"/api/projects/{pid}/board").get_json()
    br = next(x for x in b["rows"] if x["id"] == sid)
    ok(br["eval"].get("video", {}).get("current") == "有差评" and br["takes"] >= 1, f"镜头板：{sid} 标「当前版本有差评」")
    t2 = c.get(f"/api/projects/{pid}/trace").get_json()
    ok(next(x for x in t2["rows"] if x["id"] == sid)["eval"]["video"][tid]["note"] == "第2秒吞字", "追溯视图读回评价")
    ok((dst / "script.json").read_bytes() == script_before, "script.json 一个字节没变")
    shutil.rmtree(tmp, ignore_errors=True)
    print("全部通过" if not fails else f"失败 {len(fails)} 项")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(*(sys.argv[1:2] or [])))
