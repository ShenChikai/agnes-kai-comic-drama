# -*- coding: utf-8 -*-
"""每个阶段改完跑一遍：不调 API、不动用户数据。
1. 所有系列剧的所有集：parse + lint（只读）；
2. convert 到临时目录（改 series.WORKSPACE_OUTPUT），和现有项目的 script.json 比对（不一样的只报出来，可能是圣经改过还没重新转换）；
3. 镜头稿提示词 full 模式和 baseline 快照逐字比对（--snap 目录；--save-snap 先存一份）。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/selfcheck.py [--snap DIR] [--save-snap DIR]
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import pathlib
import sys
import tempfile

R = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(R / "scripts"))
import prompt_builder as PB  # noqa: E402
import series as S  # noqa: E402


def series_dirs():
    for d in sorted((R / "output").iterdir()):
        if d.is_dir() and any(".bak" not in p.name for p in d.glob("*设定圣经*.md")) and (d / "episodes").exists():
            yield d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snap")
    ap.add_argument("--save-snap")
    args = ap.parse_args()
    bad = 0
    real_ws = S.WORKSPACE_OUTPUT
    with tempfile.TemporaryDirectory() as tmp:
        S.WORKSPACE_OUTPUT = pathlib.Path(tmp)
        for d in series_dirs():
            for ep in S._episodes(d, "all"):
                try:
                    e = S.Episode(d, ep)
                    S.lint(e)
                except SystemExit as ex:
                    print(f"❌ {d.name} 第{ep}集 解析失败：{ex}")
                    bad += 1
                    continue
                with contextlib.redirect_stdout(io.StringIO()):
                    p = S.convert(e)
                new = json.loads((p / "script.json").read_text(encoding="utf-8"))
                old_p = real_ws / p.name / "script.json"
                diff = ""
                if old_p.exists():
                    old = json.loads(old_p.read_text(encoding="utf-8"))
                    keys = ("keyframe", "motion", "visual", "lines", "characters", "items", "camera")
                    ob = {s["id"]: s for s in old.get("scenes", [])}
                    ch = [s["id"] for s in new["scenes"] if any(ob.get(s["id"], {}).get(k) != s.get(k) for k in keys)]
                    diff = f"，和现有项目不同的镜头：{'、'.join(ch)}" if ch else "，和现有项目一致"
                print(f"✅ {d.name} 第{ep}集：{len(e.shots)} 镜，{len(e.errors)} 错 {len(e.warnings)} 警{diff}")
    S.WORKSPACE_OUTPUT = real_ws
    snap = args.snap or args.save_snap
    if snap:
        sd = pathlib.Path(snap)
        sd.mkdir(parents=True, exist_ok=True)
        n = same = 0
        for d in series_dirs():
            for ep in S._episodes(d, "all") + [max(S._episodes(d, "all") or [0]) + 1]:
                for extra in ({}, {"from": 3, "to": 5}):
                    try:
                        txt = PB.build(d, ep, {"mode": "full", **extra})["prompt"]
                    except PB.PromptError:
                        continue
                    f = sd / f"{d.name}_{ep}{'_part' if extra else ''}.txt"
                    n += 1
                    if args.save_snap:
                        f.write_text(txt, encoding="utf-8")
                    elif f.exists() and f.read_text(encoding="utf-8") == txt:
                        same += 1
                    else:
                        print(f"❌ full 模式提示词和快照不一致：{f.name}")
                        bad += 1
        print(f"提示词快照：{'已保存' if args.save_snap else f'{same}/{n} 逐字一致'}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
