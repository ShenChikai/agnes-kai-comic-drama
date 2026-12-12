# -*- coding: utf-8 -*-
"""第三轮任务 5 的检查：写稿对比全链路。在系列目录的临时副本上跑（另起一个 Flask 应用，SKILL_DIR 指到临时目录），
不动真实剧集、不调 API（一键生成用假模型）。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/drafts_check.py [剧名] [集号，默认 5]（不给时用本机 scripts/checks/config.json 里的默认值）
"""
from __future__ import annotations

import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import local_defaults  # noqa: E402  本机默认测试对象，见 local_defaults.py

import pathlib
import re
import shutil
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts"))


def main(series: str | None = None, ep: int = 5) -> int:
    series = series or local_defaults.get("series")
    sys.argv = ["server.py"]
    import server
    from flask import Flask
    import draft_routes
    import layered as L
    import series as S
    import series_routes

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="drafts_chk_"))
    src = ROOT / "output" / series
    d = tmp / "output" / series
    shutil.copytree(src, d, ignore=shutil.ignore_patterns("_history", "characters", "scenes", "items", "_raw"))
    app = Flask("drafts_check")
    jobs: dict = {}

    def start_job_thread(job_id, fn):
        fn()  # 测试里同步跑

    ctx = series_routes.register(app, {"SKILL_DIR": tmp, "PUBLIC_DIR": server.PUBLIC_DIR, "jobs": jobs,
                                       "start_job_thread": start_job_thread, "validate_project": server.validate_project,
                                       "load_script": server.load_script, "reset_step": server.reset_step,
                                       "project_busy": server.project_busy, "run_storyboard_all": None, "run_videos_all": None})
    draft_routes.register(app, {"series_dir": ctx["series_dir"]})
    c = app.test_client()
    fails = []

    def ok(cond, msg):
        print(("  ✅ " if cond else "  ❌ ") + msg)
        if not cond:
            fails.append(msg)

    base = f"/api/series/{series}/episodes/{ep}"
    orig = (d / "episodes" / f"ep{ep:02d}.md").read_text(encoding="utf-8")
    print(f"临时副本：{d}")
    # 1. 复制提示词 → 粘贴 AI 原文 → 手改（不算原文）
    r = c.post(base + "/prompt", json={"mode": "full"}).get_json()
    ok(r.get("pieces") and r.get("piece_stats"), f"复制提示词（整本模式 {r.get('chars')} 字）带片段统计")
    c.put(base + "/expansion", json={"text": "下面是镜头稿：\n```markdown\n" + orig + "\n```", "mode": "replace", "raw": True})
    edited = orig.replace("小拾，你趴这儿半天了", "小拾，你在这趴了老半天", 1)
    c.put(base + "/expansion", json={"text": edited, "mode": "replace", "raw": False})
    lst = c.get(base + "/drafts").get_json()
    ok(len(lst["raws"]) == 1 and lst["raws"][0]["prompt"]["mode"] == "full" and lst["raws"][0]["prompt"]["chars"] == r["chars"],
       f"粘贴原文存了 1 份原始输出，挂上了当时复制的提示词（{lst['raws'][0]['prompt']['chars'] if lst['raws'] else '—'} 字）；手改那次没存")
    # 2. 正式稿另存 full；非法名字被拦
    r = c.post(base + "/drafts/copy", json={"src": "正式稿", "name": "full"}).get_json()
    ok(r.get("ok") and (d / "episodes" / f"ep{ep:02d}.v-full.md").exists(), "正式稿另存为写法稿 v-full")
    ok(c.post(base + "/drafts/copy", json={"src": "正式稿", "name": "../x"}).status_code == 400, "非法写法稿名字被拦")
    # 3. 假模型一键分层写（覆盖正式稿，旧的进 _history），记回喂和原始输出
    head, blocks = L.split_shots(orig)
    skel = head + "\n\n" + "\n\n".join(L.render_block(sid, {k: v for k, v in L.block_fields(b).items() if k in L.SKELETON_FIELDS})
                                       for sid, b in blocks)
    full = dict(blocks)

    class Fake:
        def chat(self, msgs, max_tokens=0):
            m = re.search(r"【这一组：([S\d、]+)", msgs[0]["content"])
            if m:
                return "```markdown\n" + "\n\n".join(full[s] for s in m.group(1).split("、")) + "\n```"
            return "```markdown\n" + skel + "\n```"
    real_client = S._client
    S._client = lambda: Fake()
    try:
        r = c.post(base + "/generate", json={}).get_json()
    finally:
        S._client = real_client
    ok(jobs.get(r.get("job_id"), {}).get("status") == "done", f"一键分层写（假模型）：{jobs.get(r.get('job_id'), {}).get('status')}")
    lst = c.get(base + "/drafts").get_json()
    run = lst["runs"][0] if lst["runs"] else {}
    ok(run.get("method") == "一键分层写" and run.get("rounds") and run.get("prompts") and run.get("finished"),
       f"一键生成记录：{len(run.get('rounds', []))} 次检查、{len(run.get('prompts', []))} 份提示词")
    ok(sum(1 for x in lst["raws"] if x.get("run") == run.get("id")) >= 2, "每次回复都存了原始输出")
    # 4. 手改正式稿（分层写的定稿），粘贴一份写法稿，对比
    cur = (d / "episodes" / f"ep{ep:02d}.md").read_text(encoding="utf-8")
    c.put(base + "/expansion", json={"text": cur.replace("铁头压低身子稳住赵泥鳅", "铁头弯腰扶稳赵泥鳅", 1), "raw": False})
    c.post(base + "/drafts/copy", json={"src": "正式稿", "name": "layered"})
    rep = c.get(base + "/drafts/compare?a=v:full&b=v:layered").get_json()
    A, B = rep["a"], rep["b"]
    ok(A["structure"]["shots"] == B["structure"]["shots"] and "by_rule" in A["lint"], "两份稿的 lint 按规则分类、结构")
    ok(A["edits"] and A["edits"]["total_changed"] > 0 and A["edits"]["source"]["method"] == "粘贴·一步写",
       f"v-full 的人工改动量：{A['edits'] and A['edits']['total_changed']} 字，来源 {A['edits'] and A['edits']['source']['method']}")
    ok(B["edits"] and B["edits"]["total_changed"] > 0 and "填充" in B["edits"]["source"]["method"] and len(B["edits"]["source"]["files"]) >= 3,
       f"v-layered 的人工改动量：{B['edits'] and B['edits']['total_changed']} 字，来源是 {B['edits'] and len(B['edits']['source']['files'])} 份填充原文")
    ok(A["feedback"] is None and B["feedback"] and B["feedback"]["method"] == "一键分层写", "回喂：粘贴的没有记录，一键分层写有每轮记录")
    ok(A["prompt"] and A["prompt"]["mode"] == "full" and B["prompt"] and B["prompt"]["n_prompts"] >= 2 and B["prompt"]["chars_with_feedback"] >= B["prompt"]["chars"],
       f"提示词：A {A['prompt'] and A['prompt']['chars']} 字 1 次，B 初稿 {B['prompt'] and B['prompt']['chars']} 字 {B['prompt'] and B['prompt']['n_prompts']} 次")
    ok("哪个更好" not in str(rep) and "更好" not in str(rep), "报告里没有「哪个更好」的结论")
    c.put(base + "/drafts/note", json={"a": "v:layered", "b": "v:full", "note": "分层写的台词更顺"})
    md = c.get(base + "/drafts/compare?a=v:full&b=v:layered&format=md").data.decode("utf-8")
    ok("分层写的台词更顺" in md and "| 镜数 |" in md, "导出 Markdown 带数字表和人工备注（A、B 顺序反过来也认）")
    ok(c.get(base + "/drafts/compare?a=v:full&b=v:layered&format=download").status_code == 200, "导出 JSON")
    raw0 = lst["raws"][-1]["file"]
    ok(c.get(base + "/drafts/text?key=raw:" + raw0).get_json().get("text", "").startswith("下面是镜头稿"), "原始输出原样保存（含代码块外的话）")
    ok(c.get(base + "/drafts/text?key=raw:../../x").status_code == 404, "原始输出路径不能跳出目录")
    ok((src / "episodes" / f"ep{ep:02d}.md").read_text(encoding="utf-8") == orig and not (src / "episodes" / "_raw").exists(),
       "真实剧集一个字没动")
    shutil.rmtree(tmp, ignore_errors=True)
    print("全部通过" if not fails else f"失败 {len(fails)} 项")
    return 1 if fails else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    sys.exit(main(a[0] if a else None, int(a[1]) if len(a) > 1 else 5))
