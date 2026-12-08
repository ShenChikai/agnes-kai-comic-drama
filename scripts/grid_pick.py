# -*- coding: utf-8 -*-
"""宫格自动挑选（任务阶段 6）：用视觉模型按规则给每格打分，默认选最高分，分数和理由写进 grid.json，网页上可以改选。

做法沿用 sb_refine.identify()：拼一张对照图（上排是编了号的格子，下排是角色设定图和上一镜画面），交给 Agnes 对话模型，
只要 JSON。评分维度借 ViMax best_image_selector（角色一致 > 空间关系 > 符合文字；都不理想就挑相对最好并说缺点），
评分项换成本项目的规则：
  露脸   第一帧该露脸的人（faces）露脸了、人数对（7d、9a）——另外用本地 YuNet 数脸做一道不花钱的核对
  朝向   人物朝向、视线方向和 keyframe 写的一致（7b、7b-2）
  持握   道具在 keyframe 写的那只手、只有一份（8、11e）
  站桩   不是正面对称站桩、不是几个人朝镜头站一排（7c）
  文字   画面里没有文字、编号、水印（11）
  衔接   和上一镜的左右方向、站位一致（30；只在开了画面推演、有上一镜画面时评）
每项 0–2 分。模型调用失败时只用本地数脸结果（不自动选，留给人挑）。
"""
from __future__ import annotations

import base64
import io
import json
import pathlib
import re
import time

import continuity as C
import sb_refine

ITEMS = ("露脸", "朝向", "持握", "站桩", "文字", "衔接")
T = 300


def _kf_core(scene: dict) -> str:
    """keyframe 里写画面的部分（去掉转换器追加的外观长文本和参考图说明）。"""
    kf = scene.get("keyframe", "")
    kf = kf.split("画面中每个人的外观——")[0].split("参考图依次是")[0]
    return kf[:420]


def contact_sheet(cells: list[str], refs: list[tuple[str, str]]):
    """上排：格子（红色数字）；下排：参考图（蓝色字母 + 名字）。"""
    from PIL import Image, ImageDraw
    n, m = len(cells), max(1, len(refs))
    cols = max(n if n <= 4 else 3, m)
    rows_top = 1 if n <= 4 else (n + 2) // 3
    W, H = cols * T, (rows_top + 1) * T + 8
    sheet = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    per_row = n if n <= 4 else 3
    for i, c in enumerate(cells):
        im = Image.open(c).convert("RGB")
        im.thumbnail((T - 6, T - 6))
        x, y = (i % per_row) * T, (i // per_row) * T
        sheet.paste(im, (x + (T - im.width) // 2, y + (T - im.height) // 2))
        d.rectangle((x, y, x + 44, y + 44), fill=(255, 255, 255))
        d.text((x + 8, y + 2), str(i + 1), fill=(220, 0, 0), font=sb_refine._font(38))
    letters = "ABCDEFG"
    y0 = rows_top * T + 8
    for j, (label, path) in enumerate(refs):
        im = Image.open(path).convert("RGB")
        im.thumbnail((T - 6, T - 40))
        sheet.paste(im, (j * T + (T - im.width) // 2, y0 + 36))
        # 只画字母：默认字体画不了中文（会成方框），字母对应谁写在提示词文字里
        d.text((j * T + 6, y0 + 2), letters[j], fill=(0, 0, 220), font=sb_refine._font(28))
    return sheet


def local_faces(cells: list[str], want: int) -> list[dict]:
    """本地 YuNet 数脸（不花钱）：每格检测到几张脸，和 faces 人数对不对得上。"""
    from PIL import Image
    out = []
    for c in cells:
        try:
            n = len(sb_refine.detect_faces(Image.open(c).convert("RGB")))
        except Exception:
            n = None
        out.append({"faces": n, "ok": None if n is None else (n == want or (want == 0 and n == 0))})
    return out


def score(client, rl, p: pathlib.Path, scene: dict, script: dict, grid: dict, log=print) -> dict:
    """返回 {"cells": [{cell, scores{项: 0–2}, total, reason, local_faces}], "best": 格号或 None, "by": "model"|"local"}。"""
    import run as generator
    cells = grid["cells"]
    names = {c["id"]: c.get("name", c["id"]) for c in script.get("characters", [])}
    faces = [names.get(c, c) for c in scene.get("faces", [])]
    people = [names.get(c, c) for c in scene.get("characters", []) + (scene.get("extras") or [])]
    loc = local_faces(cells, len(faces))
    refs = []
    cm = generator.load_char_manifest_from(p)
    for cid in scene.get("characters", [])[:3]:
        img = generator.pick_storyboard_ref((cm.get(cid) or {}).get("images", []))
        if img:
            refs.append((names.get(cid, cid), img))
    prev = C.prev_frame(p, scene, script)
    if prev:
        refs.append(("上一镜", prev["path"]))
    items = [x for x in ITEMS if x != "衔接" or prev]
    sheet = contact_sheet(cells, refs)
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=88)
    letters = "ABCDEFG"
    ref_hint = "；".join(f"{letters[j]}={lab}" for j, (lab, _) in enumerate(refs))
    rule = {
        "露脸": f"第一帧看得清脸的应该是：{'、'.join(faces) or '没有人露脸'}；画面里的人：{'、'.join(people) or '无人'}。人数和露脸的人对不对",
        "朝向": "人物身体和脸的朝向、视线方向和下面的画面描述一致吗",
        "持握": "道具在描述里写的那只手、怎么拿；同一件道具只出现一份",
        "站桩": "不是正面对称站着、不是几个人朝镜头站一排（这种 0 分）",
        "文字": "画面里没有文字、数字、编号、水印",
        "衔接": "和下排「上一镜」的左右站位、视线方向、光线一致吗",
    }
    text = (f"上排是同一个镜头的 {len(cells)} 种构图方案，红色数字编号；下排是参考：{ref_hint}。"
            f"这一镜的画面描述：{_kf_core(scene)}\n"
            "请逐格按下面每一项打 0、1、2 分（2 = 完全符合，0 = 明显不符），客观比较，不凭喜好；"
            "如果没有完全理想的，就选相对最好的并写出它的缺点。\n"
            + "\n".join(f"- {k}：{rule[k]}" for k in items)
            + "\n只输出 JSON：{\"cells\":[{\"cell\":1,\"scores\":{" + ",".join(f"\"{k}\":2" for k in items)
            + "},\"reason\":\"一句话\"}],\"best\":1}")
    msg = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
        {"type": "text", "text": text}]}]
    out = {"cells": [], "best": None, "by": "local", "items": list(items), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        rl.wait()
        ans = client.chat(msg, max_tokens=1500, temperature=0.1, retries=2)
        data = json.loads(re.search(r"\{.*\}", ans, re.S).group(0))
        by_cell = {int(c["cell"]): c for c in data.get("cells", []) if str(c.get("cell", "")).isdigit()}
        for i in range(1, len(cells) + 1):
            c = by_cell.get(i, {})
            sc = {k: max(0, min(2, int((c.get("scores") or {}).get(k, 0)))) for k in items}
            # 本地数脸和露脸分打架时，以本地为准扣分（YuNet 不认人，只数数）
            if loc[i - 1]["ok"] is False and sc.get("露脸", 0) == 2:
                sc["露脸"] = 1
            out["cells"].append({"cell": i, "scores": sc, "total": sum(sc.values()), "reason": str(c.get("reason", ""))[:120],
                                 "local_faces": loc[i - 1]["faces"]})
        out["best"] = max(out["cells"], key=lambda x: (x["total"], x["scores"].get("露脸", 0), x["scores"].get("站桩", 0)))["cell"]
        out["by"] = "model"
    except Exception as ex:
        log(f"  ⚠️ 视觉模型打分失败（{ex}），只给本地数脸结果，不自动选")
        out["cells"] = [{"cell": i + 1, "scores": {}, "total": None, "reason": "", "local_faces": l["faces"]}
                        for i, l in enumerate(loc)]
    return out


def score_and_pick(client, rl, p: pathlib.Path, sid: str, script: dict, grid_name: str | None = None, log=print) -> dict:
    """给某张宫格（默认最新一张）打分，写进 grid.json；用户没手动选过这张宫格时，自动选最高分。"""
    scene = next(s for s in script.get("scenes", []) if s["id"] == sid)
    st = C.grid_state(p, sid)
    grids = st.get("grids", [])
    if not grids:
        raise ValueError("这一镜还没有宫格")
    g = next((x for x in grids if pathlib.Path(x["file"]).name == grid_name), None) if grid_name else grids[-1]
    if not g:
        raise ValueError("没有这张宫格")
    res = score(client, rl, p, scene, script, g, log)
    g["scores"] = res
    ch = st.get("chosen") or {}
    manual = ch.get("source") == "manual"
    if res["best"] and not manual:
        st["chosen"] = {"grid": pathlib.Path(g["file"]).name, "cell": res["best"], "path": g["cells"][res["best"] - 1],
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "auto"}
        log(f"  🏆 自动选第 {res['best']} 格（{next(c for c in res['cells'] if c['cell'] == res['best'])['total']} 分）")
    elif manual:
        log("  已经手动选过格子，保持你的选择")
    C.save_json(C.grid_dir(p, sid) / "grid.json", st)
    return res
