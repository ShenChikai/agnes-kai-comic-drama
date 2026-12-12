# -*- coding: utf-8 -*-
"""审片服务（web/review_server.py）只读检查：Flask 测试客户端跑，不起端口、不调 API。

    PYTHONUTF8=1 .venv/Scripts/python scripts/checks/review_check.py [项目ID]（不给时用本机 scripts/checks/config.json 里的默认值）

默认项目选的是一个旧视频还没登记进版本记录，正好用来查「只读时 list_takes 不补记录」。
查：
- 只注册了白名单里的接口；主服务的出图 / 出片 / 改稿 / 设置接口一个都没有；POST / PUT / DELETE 一律 405；
- 文件只给图片 / 视频 / 音频，json、md、跳出目录（..）都拿不到；
- 追溯视图数据能读，没登记的旧视频临时列成「旧视频」，项目目录没多出 _takes、没改任何文件；
- 剧本原文、设定文档列表能读，文档参数不能读剧目录以外的文件；
- 访问密码：没登录首页给密码页、接口和文件 401；密码错进不去；登录后才能看；
- 只放出部分剧：没放出去的剧列表里看不到，按项目 ID / 剧名直接请求也 404。
"""
from __future__ import annotations

import pathlib as _pl
import sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import local_defaults  # noqa: E402  本机默认测试对象，见 local_defaults.py

import hashlib
import pathlib
import sys
import urllib.parse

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


def snapshot(p: pathlib.Path) -> dict:
    """项目目录里所有文件（大小 + mtime + 小文件内容哈希），用来确认一个字节都没写。"""
    out = {}
    for f in sorted(p.rglob("*")):
        if f.is_file():
            st = f.stat()
            h = hashlib.md5(f.read_bytes()).hexdigest() if st.st_size < 2_000_000 else ""
            out[f.relative_to(p).as_posix()] = (st.st_size, int(st.st_mtime), h)
    return out


def main(pid: str | None = None) -> int:
    pid = pid or local_defaults.get("review_project")
    sys.argv = ["review_server.py"]
    import review_server as RS

    app = RS.app
    c = app.test_client()
    p = RS.OUTPUT_BASE / pid
    check(p.is_dir(), f"项目 {pid} 存在")

    # ---- 访问密码 ----
    pw = RS._password()
    check(pw, f"设了访问密码（{RS.CONFIG_FILE.name}）")
    r = c.get("/")
    check(r.status_code == 401 and "访问密码" in r.get_data(as_text=True), "没登录：首页给密码页")
    for path in (f"/api/projects/{pid}/trace", "/api/review/projects", f"/api/review/{pid}/script"):
        check(c.get(path).status_code == 401, f"没登录：接口 401：{path}")
    sb0 = next(iter(sorted((p / "storyboard").glob("S*.png"))), None)
    if sb0:
        check(c.get(f"/api/project-files/{pid}/storyboard/{sb0.name}").status_code == 401, "没登录：图片也拿不到")
    check(c.get("/", headers={"Cookie": f"{RS.COOKIE}=0000"}).status_code == 401, "伪造 cookie 进不去")
    RS.time.sleep, _sleep = (lambda s: None), RS.time.sleep  # 输错密码会故意慢 1 秒，检查时跳过
    try:
        check(c.post("/login", data={"pw": pw + "x"}).status_code == 401, "密码错进不去")
        RS._fails.clear()
    finally:
        RS.time.sleep = _sleep
    r = c.post("/login", data={"pw": pw})
    check(r.status_code == 303, "密码对：跳回首页并发 cookie")

    # ---- 接口白名单 ----
    rules = {r.endpoint for r in app.url_map.iter_rules()}
    check(rules - {"trace_page", "login"} <= RS.ALLOWED, f"注册的接口都在白名单里：{sorted(rules)}")
    for path in ["/api/config", f"/api/projects/{pid}/videos", f"/api/projects/{pid}/storyboard", "/api/series",
                 f"/api/projects/{pid}/evaluations/export", "/trace.html", "/board.html", "/index.html"]:
        check(c.get(path).status_code == 404, f"主服务接口 / 页面在这里不存在：{path}")
    for m in ("post", "put", "delete", "patch"):
        r = getattr(c, m)(f"/api/projects/{pid}/trace")
        check(r.status_code == 405, f"{m.upper()} 一律拒绝（{r.status_code}）")
    check(c.get("/login").status_code in (404, 405), "登录接口只收 POST")

    # ---- 文件 ----
    check(c.get(f"/api/project-files/{pid}/meta.json").status_code == 404, "meta.json 拿不到（只给媒体文件）")
    check(c.get(f"/api/project-files/{pid}/script.json").status_code == 404, "script.json 拿不到")
    check(c.get(f"/api/project-files/{pid}/../../../web/config.json").status_code in (400, 404), "../ 跳出目录拿不到")
    check(c.get(f"/api/project-files/{pid}/..%2f..%2fconfig.json").status_code in (400, 404), "编码过的 ../ 也拿不到")
    check(c.get("/api/project-files/..%2f/x.png").status_code in (400, 404), "项目 ID 带 .. 拿不到")
    sb = next(iter(sorted((p / "storyboard").glob("S*.png"))), None)
    if sb:
        r = c.get(f"/api/project-files/{pid}/storyboard/{sb.name}")
        check(r.status_code == 200 and r.mimetype == "image/png", f"分镜图能看：{sb.name}")
        r.close()

    # ---- 追溯数据：只读 ----
    before = snapshot(p)
    r = c.get(f"/api/projects/{pid}/trace")
    check(r.status_code == 200, "追溯视图数据能读")
    d = r.get_json()
    check(d["rows"], f"有 {len(d['rows'])} 镜")
    legacy = [row["id"] for row in d["rows"] if any(t.get("id") == "legacy" for t in row["takes"]["list"])]
    if any((p / "videos").glob("S*.mp4")) and not (p / "videos" / "_takes").exists():
        check(legacy, f"没登记的旧视频临时列成「旧视频」：{', '.join(legacy[:5])}…")
    after = snapshot(p)
    added = sorted(set(after) - set(before))
    changed = sorted(k for k in before if k in after and before[k] != after[k])
    # 三视图拼图缓存（characters/*_sheet.png）编译时可能补出来，和桌面版一样，不算违规
    added = [k for k in added if not k.endswith("_sheet.png")]
    changed = [k for k in changed if not k.endswith("_sheet.png")]
    check(not added and not changed, f"项目目录没被写（新增 {added[:3]}，改动 {changed[:3]}）")

    # ---- 剧本、设定 ----
    r = c.get(f"/api/review/{pid}/script").get_json()
    if r.get("series"):
        check(r.get("text"), f"镜头稿原文能读：{r.get('file')}")
        s = urllib.parse.quote(r["series"])
        docs = c.get(f"/api/review/series/{s}/docs").get_json()["docs"]
        check(docs and "圣经" in docs[0]["title"], f"设定文档 {len(docs)} 份，圣经排第一")
        check(c.get(f"/api/review/series/{s}/doc?f={urllib.parse.quote(docs[0]['file'])}").status_code == 200, "圣经能读")
        for bad in ("../README.md", "..\\README.md", "episodes/ep01.md", "C:/Windows/win.ini"):
            check(c.get(f"/api/review/series/{s}/doc?f={urllib.parse.quote(bad)}").status_code == 404, f"文档参数读不到别处：{bad}")
        check(c.get(f"/api/review/series/{urllib.parse.quote('..')}/docs").status_code == 404, "剧名 .. 拿不到")
        # 资产：角色 / 道具 / 场景卡 + 出图提示词；缩略图只写审片缓存，不写剧目录
        sd = RS.series_dir(r["series"])
        before_sd = snapshot(sd)
        a = c.get(f"/api/review/series/{s}/assets").get_json()
        check(a.get("characters") and all(x["prompts"] and all(q["text"] for q in x["prompts"]) for x in a["characters"]),
              f"资产：{len(a['characters'])} 个角色都有出图提示词")
        img = next((i for x in a["characters"] + a["items"] + a["scenes"] for i in x["images"]), None)
        if img:
            t = c.get(img["thumb"])
            check(t.status_code == 200 and t.mimetype == "image/jpeg", "资产缩略图能看（JPEG）")
            t.close()
        check(c.get(f"/api/series-thumb/{s}/{urllib.parse.quote('../README.md')}").status_code in (400, 404), "缩略图接口跳不出剧目录")
        check(snapshot(sd) == before_sd, "看资产、做缩略图没写剧目录")
    lst =c.get("/api/review/projects").get_json()
    check(any(e["pid"] == pid for g in lst["series"] for e in g["episodes"]) or any(e["pid"] == pid for e in lst["others"]),
          "项目列表里有这一集")
    check(c.get("/").status_code == 200, "审片页能打开")

    # ---- 只放出部分剧：没放出去的剧列表里没有、直接请求也 404 ----
    series = RS.read_meta(p).get("series")
    if series:
        real = RS.review_config
        try:
            RS.review_config = lambda: {**real(), "series": ["__别的剧__"], "show_others": False}
            check(c.get("/").status_code == 200, "换配置后登录不掉（密码没变）")
            lst = c.get("/api/review/projects").get_json()
            check(not any(g["series"] == series for g in lst["series"]) and not lst["others"],
                  f"没放出去的剧（{series}）、其他项目在列表里看不到")
            s = urllib.parse.quote(series)
            for path in (f"/api/projects/{pid}/trace", f"/api/review/{pid}/script", f"/api/review/series/{s}/docs",
                         f"/api/review/series/{s}/assets"):
                check(c.get(path).status_code == 404, f"没放出去：直接请求也 404：{path}")
            if sb:
                check(c.get(f"/api/project-files/{pid}/storyboard/{sb.name}").status_code == 404, "没放出去：图片也 404")
            RS.review_config = lambda: {**real(), "series": [series]}
            check(c.get(f"/api/projects/{pid}/trace").status_code == 200, f"放出 [{series}] 后能看")
        finally:
            RS.review_config = real
    print(f"\n全部通过（{ok_n} 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:2]))
