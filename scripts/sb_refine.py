"""分镜清晰化：中远景里脸太小、五官糊的镜头，对每个角色单独裁出来放大、用角色设定图让 Agnes 重画一遍，再羽化贴回原图。

流程（2026-12-07 在 ep02 S05、S09 上试出来的，见 docs/漫剧剧本规则.md「分镜清晰化」）：
  检测：本地 YuNet 人脸检测（CPU，不占 RPM）。取最大的 N 张脸（N = 剧本这镜 faces 的人数，滤掉树叶之类的误检），
        一个人就直接对上；多人时把截出的脸和角色设定照拼成一张图，问 Agnes 对话模型每张脸是谁（对不上就跳过，绝不张冠李戴）。
  一遍（body）：按脸推出 9:16 的身体框（高约脸高 10 倍），放大后附角色设定图重画，补衣服、道具和轮廓，羽化贴回。
  二遍（face）：在一遍结果里再裁头部（约脸高 2.4 倍）放大，附角色特写图重画，补五官和眼神，羽化贴回。
  自动：脸高 < FACE_MAX_H 像素的脸才做（一遍加二遍）；脸够大、背影（剧本 faces 为空）都不动。手动按钮不看阈值。
  视频首帧：处理后的图没有 Agnes 的 url，视频提交时发 base64（服务器接受，2026-12-07 实测）。

处理前原图备份在 storyboard/_orig/<镜头>.png，restore() 一键还原。manifest 里 refine 字段记录做过什么。
"""
from __future__ import annotations

import base64
import io
import json
import pathlib
import shutil
import tempfile
import time

FACE_MAX_H = 90          # 脸高（像素，分镜原图坐标）小于它才自动处理；S01 的 99 够大、S05 的 69/79、S09 的 63/71 要处理
BODY_FACTOR = 10         # 一遍身体框高 = 脸高 × 10（S09 刚好框住全身）
HEAD_FACTOR = 2.4        # 二遍头部框边长 = 一遍结果里脸高 × 2.4
HEAD_FACTOR_DIRECT = 3.2  # 只做面部（没有一遍）时，直接从分镜图裁头部，多留点上下文
MODEL_PATH = pathlib.Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
ORIG_DIR = "_orig"


# ===================== 检测 =====================

def detect_faces(img, min_score: float = 0.5) -> list[dict]:
    """返回 [{x,y,w,h,score}]（原图坐标）。放大 2 倍再检测，小脸才找得到。"""
    import cv2
    import numpy as np
    W, H = img.size
    s = 2
    bgr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    big = cv2.resize(bgr, (W * s, H * s), interpolation=cv2.INTER_CUBIC)
    det = cv2.FaceDetectorYN.create(str(MODEL_PATH), "", (W * s, H * s), min_score, 0.3, 5000)
    _, faces = det.detect(big)
    out = []
    for f in (faces if faces is not None else []):
        x, y, w, h = [float(v) / s for v in f[:4]]
        out.append({"x": x, "y": y, "w": w, "h": h, "score": float(f[-1])})
    return out


def pick_faces(faces: list[dict], n: int) -> list[dict]:
    """取面积最大的 n 张（滤掉树叶、墙面之类的误检），再按从左到右排。"""
    top = sorted(faces, key=lambda f: f["w"] * f["h"], reverse=True)[:n]
    return sorted(top, key=lambda f: f["x"])


def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def identify(client, rl, img, faces: list[dict], cids: list[str], cards: dict, names: dict, descs: dict, log=print):
    """多个脸时认人：{脸序号: 角色 id}。拼一张图（上排截出的脸编号 1..N，下排角色设定照编号 A..），让 Agnes 对话模型配对。
    返回 None = 认不出（模型报错、答案不是一一对应），调用方跳过本镜。"""
    from PIL import Image, ImageDraw
    n = len(faces)
    T = 300
    sheet = Image.new("RGB", (T * n, T * 2 + 8), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    for i, f in enumerate(faces):
        cx, cy, side = f["x"] + f["w"] / 2, f["y"] + f["h"] / 2, max(f["w"], f["h"]) * 1.8
        box = (int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))
        sheet.paste(img.crop(box).resize((T, T), Image.LANCZOS), (i * T, 0))
        d.rectangle((i * T, 0, i * T + 44, 44), fill=(255, 255, 255))
        d.text((i * T + 8, 2), str(i + 1), fill=(220, 0, 0), font=_font(38))
    letters = "ABCDEF"
    for j, cid in enumerate(cids):
        card = Image.open(cards[cid]).convert("RGB")
        card.thumbnail((T, T))
        tile = Image.new("RGB", (T, T), (255, 255, 255))
        tile.paste(card, ((T - card.width) // 2, 0))
        sheet.paste(tile, (j * T, T + 8))
        d.rectangle((j * T, T + 8, j * T + 44, T + 52), fill=(255, 255, 255))
        d.text((j * T + 8, T + 10), letters[j], fill=(0, 0, 220), font=_font(38))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=88)
    hint = "；".join(f"{letters[j]}={names.get(c, c)}（{descs.get(c, '')}）" for j, c in enumerate(cids))
    msg = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
        {"type": "text", "text": f"上排是从一个画面里截出的 {n} 张脸，红色数字编号；下排是 {len(cids)} 个角色的设定照，蓝色字母编号。{hint}。"
                                 f"请为每张脸找出它是哪个角色，每个角色只能用一次。只输出 JSON，例如 {{\"1\":\"A\",\"2\":\"B\"}}。"}]}]
    try:
        rl.wait()
        ans = client.chat(msg, max_tokens=200, temperature=0.1, retries=2)
        import re
        m = json.loads(re.search(r"\{.*?\}", ans, re.S).group(0))
        res = {int(k) - 1: cids[letters.index(str(v).strip().upper()[:1])] for k, v in m.items()}
    except Exception as e:
        log(f"    ⚠️ 认人失败：{e}")
        return None
    if sorted(res) != list(range(n)) or len(set(res.values())) != n:
        log(f"    ⚠️ 认人结果不是一一对应：{ans[:80]}")
        return None
    return res


# ===================== 裁切框 =====================

def body_box(face: dict, W: int, H: int) -> tuple[int, int, int, int]:
    """脸 → 9:16 身体框。高 = min(画面高, 脸高×10)，顶部在脸上沿往上 0.8 倍脸高（贴边就贴边）。"""
    hc = min(H, face["h"] * BODY_FACTOR)
    wc = hc * 9 / 16
    if wc > W:
        wc, hc = W, W * 16 / 9
    cx = face["x"] + face["w"] / 2
    left = min(max(cx - wc / 2, 0), W - wc)
    top = min(max(face["y"] - 0.8 * face["h"], 0), H - hc)
    return int(left), int(top), int(left + wc), int(top + hc)


def head_box(face: dict, W: int, H: int, factor: float) -> tuple[int, int, int, int]:
    side = min(face["h"] * factor, W, H)
    cx, cy = face["x"] + face["w"] / 2, face["y"] + face["h"] / 2 - 0.04 * side
    left = min(max(cx - side / 2, 0), W - side)
    top = min(max(cy - side / 2, 0), H - side)
    return int(left), int(top), int(left + side), int(top + side)


def feather_paste(dst, src, box, margin: int = 16, blur: int = 12):
    """把 src 缩到 box 大小，用羽化边缘的蒙版贴到 dst。"""
    from PIL import Image, ImageDraw, ImageFilter
    w, h = box[2] - box[0], box[3] - box[1]
    mask = Image.new("L", (w, h), 0)
    m = min(margin, w // 4, h // 4)
    ImageDraw.Draw(mask).rectangle((m, m, w - m, h - m), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(blur))
    dst.paste(src.resize((w, h), Image.LANCZOS), (box[0], box[1]), mask)


# ===================== 重画 =====================

def _ref_card(char_manifest: dict, cid: str, kind: str = "close") -> str | None:
    imgs = [i for i in (char_manifest.get(cid) or {}).get("images", []) if pathlib.Path(i).exists()]
    return (next((i for i in imgs if f"_{kind}" in pathlib.Path(i).name), None)
            or next((i for i in imgs if "_close" in pathlib.Path(i).name), None)
            or next((i for i in imgs if "_full" in pathlib.Path(i).name), None))


SAME_LAYOUT_MIN_CORR = 0.9  # 重画结果和输入缩到 64×64 灰度后的相关系数。正常重画 ≥0.99，被参考图拽成正面站姿的失败例 0.16（2026-12-07 S05 阿荞）
STAY_PUT = "人物的姿势、身体朝向、头的朝向、在画面里的位置和大小必须和第一张完全一致：侧身就保持侧身，不要转成正面，不要换成站桩的姿势。"


def same_layout(a, b) -> float:
    """两张图的整体明暗布局相似度（相关系数）：重画是不是换了姿势、换了构图。"""
    import numpy as np
    from PIL import Image, ImageFilter

    def small(im):
        return np.asarray(im.convert("L").resize((64, 64), Image.BILINEAR).filter(ImageFilter.GaussianBlur(1)), float).ravel()
    x, y = small(a), small(b)
    if x.std() < 1e-6 or y.std() < 1e-6:
        return 1.0
    return float(np.corrcoef(x, y)[0, 1])


def _redraw(client, rl, crop, ref: str, prompt: str, size: tuple[int, int], log=print, tries: int = 2, ic=None):
    """crop 放大到 size，连同角色参考图交给 Agnes 重画，返回 PIL 图（分辨率是 Agnes 给的，比 size 略小一点）。
    重画后和输入比整体布局，被参考图拽偏了（换姿势、换构图）就重来，tries 次都不行就报错，调用方保持原图。
    ic：这一镜的出图编译器（第四轮任务 1，重画用这一镜的出图模型）；不给 = 直接调 client.generate_image（agnes-image）。"""
    from PIL import Image
    from agnes_client import download_image
    last = 0.0
    for k in range(tries):
        with tempfile.TemporaryDirectory() as td:
            up = pathlib.Path(td) / "crop.png"
            crop.resize(size, Image.LANCZOS).save(up)
            rl.wait()
            if ic is not None:
                url = ic.generate(client, prompt + (STAY_PUT if k else ""), f"{size[0]}x{size[1]}", [str(up), ref])
            else:
                url = client.generate_image(prompt + (STAY_PUT if k else ""), size=f"{size[0]}x{size[1]}",
                                            reference_images=[str(up), ref], response_format="url")
            out = pathlib.Path(td) / "out.png"
            download_image(url, out)
            res = Image.open(out).convert("RGB")
        last = same_layout(crop, res)
        if last >= SAME_LAYOUT_MIN_CORR:
            return res
        log(f"      ⚠️ 重画结果和原图布局对不上（相似度 {last:.2f}，姿势或构图被改了），{'重来一次' if k + 1 < tries else '放弃'}")
    raise RuntimeError(f"重画结果换了姿势或构图（相似度 {last:.2f}），已保持原图")


def _expr_clause(expr: str) -> str:
    return (f"这张脸的表情是：{expr}。必须保持这个表情，设定图只用来参考五官长相，不要参考它的表情。" if expr else "")


def _prompt_body(name: str, expr: str = "") -> str:
    return ("第一张图是一个电影画面的局部，请严格保持它的姿势、朝向、表情、构图、服装、光线和背景不变；"
            f"画面里的角色是{name}。第二张图是这个角色的高清设定图，请按它还原脸部五官和服装的真实细节，"
            "让整体清晰锐利、皮肤和布料纹理清楚。不要增加或删除任何物体，不要改变任何物体的颜色和形状，不要改变视角。" + _expr_clause(expr) + STAY_PUT)


def _prompt_face(name: str, expr: str = "") -> str:
    return ("第一张图是一个角色的头部特写局部，请严格保持头的朝向、表情、发型、光线、肤色和背景不变；"
            f"画面里是{name}。第二张图是该角色的高清设定图，请按它精确还原五官（眼睛、眉毛、鼻子、嘴唇、脸型）和皮肤质感，"
            "让面部清晰锐利、细节丰富，眼神有神。眼睛大小、脸型、年龄感必须和第一张保持一致，只提升清晰度，不要换脸。不要改变视角和表情。" + _expr_clause(expr) + STAY_PUT)


def describe_expression(client, rl, img, face: dict, log=print) -> str:
    """让 Agnes 用一句话描述这张脸的表情（嘴型、眉眼、头的朝向）。设定图是中性脸，不写明的话重画时笑容、皱眉会被抹平
    （2026-12-07 S05 周拾：原图咧嘴笑，重画成了严肃脸；写进提示词后 3/3 保住）。失败返回空串，不影响重画。"""
    try:
        crop = img.crop(head_box(face, img.width, img.height, HEAD_FACTOR_DIRECT)).resize((512, 512))
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=90)
        msg = [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()}},
            {"type": "text", "text": "用一句话（20字以内）描述这个人脸的表情：嘴型、眉眼神态、头的朝向。不要描述其它。"}]}]
        rl.wait()
        return client.chat(msg, max_tokens=60, temperature=0.1, retries=2).strip().strip("。")[:40]
    except Exception as e:
        log(f"    ⚠️ 表情描述失败（照常重画）：{e}")
        return ""


def refine_image(client, rl, img, faces_todo: list[tuple[dict, str]], char_manifest: dict, names: dict,
                 do_body: bool, do_face: bool, log=print, ic=None) -> tuple["Image.Image", list[dict]]:
    """对 faces_todo [(脸框, 角色id)] 逐个处理，返回 (新图, 每张脸的处理记录)。某张脸失败只记录、不影响其他脸。"""
    work = img.copy()
    W, H = work.size
    report = []
    for face, cid in faces_todo:
        rec = {"cid": cid, "face_h": round(face["h"]), "body": False, "face": False}
        name = names.get(cid, cid)
        try:
            ref = _ref_card(char_manifest, cid, "close")
            if not ref:
                raise RuntimeError("没有这个角色的设定图")
            expr = describe_expression(client, rl, work, face, log)
            if expr:
                log(f"    {name} 表情：{expr}")
            if do_body:
                box = body_box(face, W, H)
                log(f"    {name}：一遍（身体框 {box}）")
                p1 = _redraw(client, rl, work.crop(box), ref, _prompt_body(name, expr), (1024, 1792), log, ic=ic)
                rec["body"] = True
                if do_face:
                    # 在一遍结果里再找这张脸，裁头部做二遍；找不到就按比例推
                    sx, sy = p1.width / (box[2] - box[0]), p1.height / (box[3] - box[1])
                    exp = {"x": (face["x"] - box[0]) * sx, "y": (face["y"] - box[1]) * sy, "w": face["w"] * sx, "h": face["h"] * sy}
                    # 位置和大小以按比例推算的为准；检测框只在大小相近、离得近时用来微调中心（以前直接信检测框，S05 选到了尺寸不对的框，头部框偏了一大截）
                    ex, ey = exp["x"] + exp["w"] / 2, exp["y"] + exp["h"] / 2
                    near = [c for c in detect_faces(p1)
                            if 0.7 < c["h"] / exp["h"] < 1.4
                            and ((c["x"] + c["w"] / 2 - ex) ** 2 + (c["y"] + c["h"] / 2 - ey) ** 2) ** 0.5 < exp["h"]]
                    if near:
                        b = min(near, key=lambda c: (c["x"] + c["w"] / 2 - ex) ** 2 + (c["y"] + c["h"] / 2 - ey) ** 2)
                        bx, by = b["x"] + b["w"] / 2, b["y"] + b["h"] / 2
                        exp = {"x": bx - exp["w"] / 2, "y": by - exp["h"] / 2, "w": exp["w"], "h": exp["h"]}
                    hb = head_box(exp, p1.width, p1.height, HEAD_FACTOR)
                    log(f"    {name}：二遍（头部框 {hb}）")
                    try:
                        p2 = _redraw(client, rl, p1.crop(hb), ref, _prompt_face(name, expr), (1024, 1024), log, ic=ic)
                        feather_paste(p1, p2, hb, 16, 12)
                        rec["face"] = True
                    except Exception as e:  # 二遍失败不连累一遍：一遍的结果照样贴回
                        rec["face_error"] = str(e)[:200]
                        log(f"    ⚠️ {name} 二遍失败，只保留一遍：{e}")
                feather_paste(work, p1, box, 18, 14)
            elif do_face:
                hb = head_box(face, W, H, HEAD_FACTOR_DIRECT)
                log(f"    {name}：面部（头部框 {hb}）")
                p2 = _redraw(client, rl, work.crop(hb), ref, _prompt_face(name, expr), (1024, 1024), log, ic=ic)
                feather_paste(work, p2, hb, 14, 10)
                rec["face"] = True
        except Exception as e:
            rec["error"] = str(e)[:200]
            log(f"    ❌ {name} 处理失败：{e}")
        report.append(rec)
    return work, report


# ===================== 镜头级入口（批量、单镜接口、按钮共用） =====================

def _read_manifest(sb_dir: pathlib.Path) -> dict:
    mp = sb_dir / "manifest.json"
    try:
        return json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    except Exception:
        return {}


def _save_entry(sb_dir: pathlib.Path, sid: str, entry: dict) -> None:
    man = _read_manifest(sb_dir)
    man[sid] = entry
    (sb_dir / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")


def refine_scene(client, rl, sb_dir: pathlib.Path, scene: dict, script_chars: list[dict], char_manifest: dict,
                 mode: str = "auto", log=print) -> dict:
    """处理一镜，返回更新后的 manifest 条目。
    mode：auto（脸高 < FACE_MAX_H 的脸，一遍加二遍；已检查过的镜头跳过）/ body（一遍）/ face（二遍）/ both，
    后三种是手动按钮：不看阈值、检查过也重做，只处理识别出来的脸。"""
    from PIL import Image
    sid = scene["id"]
    img_path = sb_dir / f"{sid}.png"
    entry = dict((_read_manifest(sb_dir).get(sid)) or {"path": str(img_path)})
    if not img_path.exists():
        raise RuntimeError(f"{sid} 没有分镜图")
    auto = mode == "auto"
    if auto and "refine" in entry:
        return entry

    def done(note: str, passes=None, faces=None):
        """收尾。自动流程：记成「已检查」（下次不再检测）；手动按钮：没做成就报错给界面看。"""
        if not auto and not passes:
            raise RuntimeError(note)
        entry["refine"] = {"passes": passes or [], "note": note, "faces": faces or [], "at": int(time.time())}
        _save_entry(sb_dir, sid, entry)
        log(f"  {sid} 清晰化：{note}")
        return entry

    want = [c for c in (scene.get("faces") or [])]
    if not want:
        return done("本镜没有露脸的角色（背影、空镜），不处理")
    names = {c["id"]: c.get("name", c["id"]) for c in script_chars}
    descs = {c["id"]: (c.get("visual") or "")[:40] for c in script_chars}

    img = Image.open(img_path).convert("RGB")
    picked = pick_faces(detect_faces(img), len(want))
    if len(picked) < len(want):
        return done(f"只检测到 {len(picked)} 张脸，剧本有 {len(want)} 个露脸角色，认不准，不处理（可手动点按钮）" if auto
                    else f"只检测到 {len(picked)} 张脸，剧本有 {len(want)} 个露脸角色")
    small = [f for f in picked if f["h"] < FACE_MAX_H]
    if auto and not small:
        return done(f"脸够大（脸高 {[round(f['h']) for f in picked]} 像素，阈值 {FACE_MAX_H}），不处理")

    # 认人
    if len(want) == 1:
        who = {0: want[0]}
    else:
        cards = {c: _ref_card(char_manifest, c, "close") for c in want}
        if not all(cards.values()):
            return done("缺角色设定图，认不了人，不处理")
        who = identify(client, rl, img, picked, want, cards, names, descs, log)
        if who is None:
            return done("认不出每张脸是谁，不处理（避免换错脸）")

    todo = [(f, who[i]) for i, f in enumerate(picked) if (not auto) or f["h"] < FACE_MAX_H]
    do_body = mode in ("auto", "body", "both")
    do_face = mode in ("auto", "face", "both")
    desc = "、".join("%s脸高%d" % (names.get(c, c), round(f["h"])) for f, c in todo)
    log(f"  {sid} 清晰化（{mode}）：{desc}")

    import compilers
    ic = compilers.image_for_scene(sb_dir.parent, scene)  # 重画用这一镜的出图模型（第四轮任务 1）
    new, report = refine_image(client, rl, img, todo, char_manifest, names, do_body, do_face, log, ic=ic)
    if not any(r["body"] or r["face"] for r in report):
        return done("全部失败，保持原图：" + "；".join(r.get("error", "") for r in report)[:200], faces=report)

    # 备份原图（当前图还没处理过才备份，之后重复处理不覆盖真正的原图）
    prev = entry.get("refine") or {}
    orig = sb_dir / ORIG_DIR / f"{sid}.png"
    if not prev.get("passes") or not orig.exists():
        orig.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(img_path, orig)
        if entry.get("url"):
            entry["orig_url"] = entry["url"]
    tmp = img_path.with_name(f".{sid}.refine.png")
    new.save(tmp)
    tmp.replace(img_path)
    entry["path"] = str(img_path)
    entry.pop("url", None)  # 本地合成图没有 Agnes 的 url；视频首帧改发 base64
    passes = sorted(set(prev.get("passes") or []) | {p for r in report for p, ok in (("body", r["body"]), ("face", r["face"])) if ok})
    entry["refine_image_model"] = ic.key
    return done("已处理：" + "、".join({"body": "一遍(身体)", "face": "二遍(面部)"}[p] for p in passes), passes, report)


def restore(sb_dir: pathlib.Path, sid: str) -> dict:
    """还原到处理前的原图（和原 url）。之后自动流程不会再处理这一镜（refine 记成已检查、passes 为空）。"""
    entry = dict(_read_manifest(sb_dir).get(sid) or {})
    orig = sb_dir / ORIG_DIR / f"{sid}.png"
    if not (entry.get("refine") or {}).get("passes") or not orig.exists():
        raise RuntimeError("这一镜没有处理过，或找不到备份的原图")
    shutil.copy2(orig, sb_dir / f"{sid}.png")
    if entry.get("orig_url"):
        entry["url"] = entry.pop("orig_url")
    entry["refine"] = {"passes": [], "note": "已还原为原图", "faces": [], "at": int(time.time())}
    _save_entry(sb_dir, sid, entry)
    return entry
