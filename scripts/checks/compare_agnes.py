# -*- coding: utf-8 -*-
"""阶段 5 验收：重构成 AgnesCompiler 前后，Agnes 的分镜/视频提示词和视频请求逐字一致（跑所有项目的所有镜头，不调 API）。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/compare_agnes.py --save 基线.json   # 重构前存一份
    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/compare_agnes.py --check 基线.json  # 重构后比对
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

R = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(R / "scripts"))
import run as g  # noqa: E402

W = pathlib.Path.home() / ".qclaw" / "workspace" / "output"


def collect() -> dict:
    out = {}
    for p in sorted(W.iterdir()):
        sp, mp = p / "script.json", p / "meta.json"
        if not sp.exists():
            continue
        try:
            script = json.loads(sp.read_text(encoding="utf-8"))
            meta = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
        except Exception:
            continue
        sb_man = {}
        if (p / "storyboard" / "manifest.json").exists():
            sb_man = json.loads((p / "storyboard" / "manifest.json").read_text(encoding="utf-8"))
        styles = {meta.get("style")} | {"三渲二国风", "3D粘土毛绒"}
        for st in sorted(x for x in styles if x in g.STYLE_PRESETS):
            si = g.STYLE_PRESETS[st]
            for s in script.get("scenes", []):
                k = f"{p.name}/{s['id']}/{st}"
                out[k + "/sb0"] = g.build_storyboard_prompt(s, si, False)
                out[k + "/sb1"] = g.build_storyboard_prompt(s, si, True, 1)
                out[k + "/sb2"] = g.build_storyboard_prompt(s, si, True, 2, ref_roles=["角色", "上一镜", "构图", "道具"])
                out[k + "/vid"] = g.build_video_prompt(s, si, script.get("characters"))
                out[k + "/vid_nochar"] = g.build_video_prompt(s, si, None)
                for mode in ("keyframe", "reference"):
                    sc = {**s, "video_mode": mode}
                    req, label = g.video_request(p, sc, script, si, sb_man.get(s["id"], {}), preview=True)
                    out[k + f"/req_{mode}"] = json.dumps(req, ensure_ascii=False, sort_keys=True) + "|" + label
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--save")
    ap.add_argument("--check")
    a = ap.parse_args()
    cur = collect()
    if a.save:
        pathlib.Path(a.save).write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        print(f"已保存 {len(cur)} 条")
        return
    base = json.loads(pathlib.Path(a.check).read_text(encoding="utf-8"))
    diff = [k for k in base if cur.get(k) != base[k]]
    miss = [k for k in base if k not in cur]
    print(f"{len(base) - len(diff)}/{len(base)} 逐字一致" + (f"；缺 {len(miss)} 条" if miss else ""))
    for k in diff[:10]:
        print("❌", k)
    sys.exit(1 if diff else 0)


if __name__ == "__main__":
    main()
