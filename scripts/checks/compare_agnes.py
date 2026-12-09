# -*- coding: utf-8 -*-
"""阶段 5 验收：重构成 AgnesCompiler 前后，Agnes 的分镜/视频提示词和视频请求逐字一致（跑所有项目的所有镜头，不调 API）。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/compare_agnes.py --save 基线.json   # 重构前存一份
    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/compare_agnes.py --check 基线.json  # 重构后比对

第三轮任务 1（2026-12-10）起另查一项：带来源的片段（分镜、Agnes / Seedance 2.5 / 2.0 视频）按顺序拼起来和提示词逐字一致。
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
SEG = {"n": 0, "bad": []}


def seg_ok(key: str, prompt: str, segs: list) -> None:
    SEG["n"] += 1
    if "".join(x["text"] for x in segs) != prompt or any(x["ref"] == "片段拼接和提示词对不上" for x in segs):
        SEG["bad"].append(key)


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
                    if st == meta.get("style"):
                        for m in ("agnes", "seedance", "seedance2"):
                            r2, _ = g.video_request(p, {**sc, "video_model": m}, script, si, sb_man.get(s["id"], {}),
                                                    preview=True, segments=True)
                            seg_ok(f"{k}/{m}/{mode}", r2["prompt"], r2["segments"])
                if st == meta.get("style"):
                    import continuity
                    r3 = continuity.storyboard_request(p, s, si, script, segments=True)
                    seg_ok(f"{k}/sb", r3["prompt"], r3["segments"])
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
    print(f"片段拼接 {SEG['n'] - len(SEG['bad'])}/{SEG['n']} 和提示词逐字一致")
    for k in SEG["bad"][:10]:
        print("❌ 片段", k)
    for k in diff[:10]:
        print("❌", k)
    sys.exit(1 if diff or SEG["bad"] else 0)


if __name__ == "__main__":
    main()
