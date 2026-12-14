# -*- coding: utf-8 -*-
"""制作页 ✏️ 改一镜（web/shot_source_routes.py）检查：剧目录和项目都拷到临时目录，Flask 测试客户端跑，不起端口、不调 API。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/shot_source_check.py [项目ID]（不给时用本机 scripts/checks/config.json 的 project）

查：
- 每一镜读出来原样写回，镜头稿一字不变；
- 预览按改后的稿子拼分镜提示词，真文件不动；
- 保存：镜头稿只改这一镜的字段、旧稿备份到 _history/；script.json 只换这一镜，别的镜和网页设置（视频模式等）不动；
- 改出检查错误（不认识的角色）时不保存；不是剧集转换来的项目、不存在的镜号报错。
"""
from __future__ import annotations

import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import local_defaults  # noqa: E402

import json
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts"))

ok_n = 0


def check(cond, msg):
    global ok_n
    if not cond:
        raise SystemExit(f"❌ {msg}")
    ok_n += 1
    print(f"  ✅ {msg}")


def main(pid: str):
    import series as S
    import run as generator
    from flask import Flask
    import shot_source_routes

    real_p = S.WORKSPACE_OUTPUT / pid
    meta = json.loads((real_p / "meta.json").read_text(encoding="utf-8"))
    real_src = pathlib.Path(meta["source"])
    real_d = real_src.parent.parent
    before = {f: f.read_bytes() for f in (real_src, real_p / "script.json")}

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="shot_src_check_"))
    try:
        base, ws = tmp / "output", tmp / "ws"
        d = base / real_d.name
        shutil.copytree(real_d, d, ignore=shutil.ignore_patterns("_history", "_drafts", "*.mp4", "*.mp3", "*.wav"))
        p = ws / pid
        shutil.copytree(real_p, p, ignore=shutil.ignore_patterns("videos*", "_*", "*.mp4", "script.*.json"))
        src = d / "episodes" / real_src.name
        meta["source"] = str(src)
        (p / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        S.WORKSPACE_OUTPUT = ws

        def cm(pp):
            f = pp / "characters" / "manifest.json"
            return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        app = Flask(__name__)
        shot_source_routes.register(app, {"validate_project": lambda x: (ws / x) if (ws / x).is_dir() else None,
                                          "load_char_manifest": cm, "project_style": generator.project_style,
                                          "generator": generator, "SERIES_BASE": base})
        c = app.test_client()

        text0 = src.read_text(encoding="utf-8")
        script0 = json.loads((p / "script.json").read_text(encoding="utf-8"))
        sids = [s["id"] for s in script0["scenes"]]
        for sid in sids:
            fields = S.shot_source(text0, sid)
            if S.set_shot_source(text0, sid, fields) != S.canonicalize(text0):
                check(False, f"{sid} 原样写回不一致")
        check(True, f"{len(sids)} 镜逐镜读出原样写回，镜头稿一字不变")

        sid = sids[1] if len(sids) > 1 else sids[0]
        r = c.get(f"/api/projects/{pid}/scenes/{sid}/source")
        f0 = dict(r.json["fields"]) if r.status_code == 200 else {}
        check(list(f0) == list(S.shot_source(text0, sid)), f"读 {sid} 的字段，顺序和稿里一样：{list(f0)}")
        mark = "（检查用改动）"
        r = c.post(f"/api/projects/{pid}/scenes/{sid}/source/preview",
                   json={"fields": {"keyframe": f0["keyframe"] + mark}})
        check(r.status_code == 200 and mark in (r.json.get("prompt") or ""), "预览的分镜提示词带上了改动")
        check(src.read_text(encoding="utf-8") == text0, "预览不写镜头稿")

        # 给另一镜设个网页设置，保存后要还在
        other = sids[0] if sid != sids[0] else sids[-1]
        sc = json.loads((p / "script.json").read_text(encoding="utf-8"))
        next(s for s in sc["scenes"] if s["id"] == other)["video_mode"] = "keyframe"
        next(s for s in sc["scenes"] if s["id"] == sid)["video_mode"] = "reference"
        (p / "script.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding="utf-8")
        sc_before = sc

        r = c.put(f"/api/projects/{pid}/scenes/{sid}/source", json={"fields": {"keyframe": f0["keyframe"] + mark}})
        check(r.status_code == 200 and r.json.get("ok"), f"保存成功：{ {k: r.json.get(k) for k in ('mode', 'redo', 'others_stale')} }")
        text1 = src.read_text(encoding="utf-8")
        check(text1 == S.set_shot_source(text0, sid, {"keyframe": f0["keyframe"] + mark}), "镜头稿只改了这一镜的 keyframe")
        check(any((d / "episodes" / "_history").glob(f"*_{src.name}")), "旧镜头稿备份到了 _history/")
        sc1 = json.loads((p / "script.json").read_text(encoding="utf-8"))
        by0 = {s["id"]: s for s in sc_before["scenes"]}
        by1 = {s["id"]: s for s in sc1["scenes"]}
        if r.json["mode"] == "shot":
            check(all(by0[x] == by1[x] for x in sids if x != sid), "script.json 别的镜一个字没动")
        check(mark in by1[sid]["keyframe"], "script.json 这一镜换成了新的 keyframe")
        check(by1[sid].get("video_mode") == "reference" and by1[other].get("video_mode") == "keyframe",
              "网页上选的视频模式都保留了")
        check(r.json["redo"] == "storyboard", "提示这一镜分镜要重出")

        r = c.put(f"/api/projects/{pid}/scenes/{sid}/source", json={"fields": {"characters": "根本没有这个人"}})
        check(r.status_code == 400 and src.read_text(encoding="utf-8") == text1, f"改出检查错误不保存：{r.json.get('errors')}")
        r = c.get(f"/api/projects/{pid}/scenes/S999/source")
        check(r.status_code == 404, "不存在的镜号 404")
        r = c.put(f"/api/projects/{pid}/scenes/{sid}/source", json={"fields": {"nosuch": "x"}})
        check(r.status_code == 400, "不认识的字段 400")
        meta.pop("series")
        (p / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        r = c.get(f"/api/projects/{pid}/scenes/{sid}/source")
        check(r.status_code == 400, "不是剧集转换来的项目报错")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    check(all(f.read_bytes() == b for f, b in before.items()), "真剧的镜头稿和 script.json 没被动过")
    print(f"\n全部通过（{ok_n} 项）")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else local_defaults.get("project"))
