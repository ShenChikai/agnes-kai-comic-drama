# -*- coding: utf-8 -*-
"""Seedance 2.5 视频提示词编译器（任务阶段 5；接口还没接入，只编译提示词和请求结构，网页可预览）。

依据（详见 docs/外部参考解构.md C1–C15、第三节映射表）：
- 官方公式：主体 + 动作/事件 + 场景环境 + 视觉风格 + 运镜/切镜 + 声音；时长、比例等生成参数不写进提示词（2.5 官方指南）。
- 素材写 @图片N / @音频N，**每份素材单独一句写清用途**，多人分别绑定（2.5 官方）；首帧单独一句「@图片1 作为首帧」（2.5 官方）。
- 超过 8 秒按时间段写（官方）；时间段是事件的时间预算，不是精确剪辑点，不用时间戳控制动作频率；普通叙事按阶段写（2.5 官方）。
- 台词写成「说话人在 a–b 秒（语气）说“……”，音色参考 @音频k」（官方示例整理，liyue-aigc/seedance-2-5-video-director，MIT）。
- 一个片段只用一种运镜（2.0 作者经验）；写明「无配乐」「无字幕」（2.0 作者经验 / 2.5 官方示例）；中文提示词不夹英文（2.0 作者经验）。
- 指令过载是最常见的失败（2.0 作者经验）：不展开定妆长文本（外观交给角色参考图），不带 Agnes 的稳脸、牙齿、real-time speed 尾巴。

接口（第二轮任务 3，2026-12-09 按 BytePlus ModelArk 文档核实，原文见进度记录）：
- 请求体：{model, content: [{type:text}, {type:image_url, image_url:{url}, role}, {type:audio_url, audio_url:{url}, role}],
  duration, ratio, resolution, generate_audio, watermark, omni_reference_task_type, output_format}。
- 图片、音频的 url 都可以是公网 URL、Base64（data:image/png;base64,…、data:audio/mp3;base64,…，格式名小写）或 asset://；
  视频只能 URL 或 asset://（我们不传参考视频）。所以分镜图、角色卡、参考音直接 Base64，不用上传公网。请求体 ≤64MB。
- **首帧模式（role=first_frame）和全能参考（reference_image / reference_audio）互斥，不能同一个请求里用**：
  · 没人说话（或项目页选了「首尾帧」）→ 首帧模式：只发首帧，ratio 必须 adaptive（跟首帧比例走）；
  · 有说话的角色带参考音 → 全能参考模式：分镜图当 @图片1，提示词里写「作为首帧」（文档说可以这样近似首帧），
    再挂角色卡、场景卡、道具卡和参考音，ratio 按项目画幅（16:9 / 9:16），omni_reference_task_type=reference（提交时就校验）。
  和 Agnes 的「首尾帧 / reference」用同一个判断（run.resolve_video_mode），项目页「视频模式」下拉照样管用。
- 图片：宽高 300–6000 像素、宽高比 0.4–2.5（三视图拼图可能超，超了左右或上下补白）；单张 <30MB。
- 音频：wav/mp3，单段 2–30 秒、合计 ≤30 秒；2.5 最多 10 段、Flash 5 段。图片 2.5 最多 30 张、Flash 10 张（注册表）。
- 提示词建议不超过 500 个汉字（官方），超了编译时提醒。
- 官方提示词规则里有符号约定：( ) 音乐、< > 音效、{ } 台词、【】字幕（BytePlus 2.5 文档 Prompt rules）。
  我们写「无配乐、无字幕」，台词仍用中文引号（API 文档 generate_audio 一节的官方建议是「台词放进双引号」），符号约定待 A/B。
- 没有参考强度参数（文档里没有）。
- 2026-12-09 补读火山方舟中文文档（创建 / 查询视频生成任务、Seedance 2.0 / 2.5 系列教程、模型列表、模型价格）：
  国内地址 https://ark.cn-beijing.volces.com/api/v3，参数和国际版一致，模型 ID 是 doubao-seedance-…（国际版 dreamina-…）。
  Seedance 2.0 系列（2.0 / fast / mini）同一个编译器：参考图 9 张、参考音 3 段合计 ≤15 秒、单次 4–15 秒；
  2.0 的提示词规则要求用「图片1」「音频1」引用素材（不带 @，不支持用素材 ID 指代），2.5 写「@图片1」。
"""
from __future__ import annotations

import json
import pathlib
import re

import run as R
import series as S

from .segments import Segs, checked, seg

MAX_REFS = 9  # 一镜最多挂几张参考图（首帧 + 角色/场景/道具卡）：接口上限 30/10（注册表），挂太多指令过载，先收 9 张
PHASE_SEC = 4  # 把「第0–2秒」式的 2 秒节拍合并成约 4 秒一段的阶段（时间段是预算不是剪辑点）
VOICE_TOTAL = 30.0  # 2.5 系列：参考音频合计 ≤30 秒、单段 2–30 秒；2.0 系列合计 ≤15 秒（注册表 max_audio_seconds）
VOICE_MIN = 2.0
PROMPT_MAX = 500  # 官方建议提示词不超过 500 个汉字


def _beats(motion: str) -> list[tuple[float, float, str]]:
    """「第0–2秒……；第2–4秒……」→ [(0, 2, 文本)…]；没有节拍格式就整段当一拍。"""
    motion = re.sub(r"[，,]?\s*(real-time speed, quick decisive movements, no slow motion|" + re.escape(S.SLOWMO_TAIL) + ")", "",
                    motion or "").strip("，,；; ")
    parts = list(re.finditer(r"第\s*(\d+(?:\.\d+)?)\s*[–\-~到至]\s*(\d+(?:\.\d+)?)\s*秒", motion))
    if not parts:
        return [(0, 0, motion)] if motion else []
    out = []
    for i, m in enumerate(parts):
        end = parts[i + 1].start() if i + 1 < len(parts) else len(motion)
        text = motion[m.end():end].strip("，,；;：: ")
        out.append((float(m.group(1)), float(m.group(2)), text))
    return out


def phases(motion: str, seconds: int) -> list[tuple[float, float, str]]:
    """相邻节拍合并成约 PHASE_SEC 秒一段。最后一段不足 2 秒并进前一段。"""
    bs = _beats(motion)
    if not bs or bs[0][1] == 0:
        return [(0, seconds, bs[0][2] if bs else "")]
    out = []
    for a, b, t in bs:
        if out and (b - out[-1][0] <= PHASE_SEC or b - a < 1.5):
            out[-1] = (out[-1][0], b, out[-1][2] + "；" + t)
        else:
            out.append((a, b, t))
    if len(out) > 1 and out[-1][1] - out[-1][0] < 2:
        last = out.pop()
        out[-1] = (out[-1][0], last[1], out[-1][2] + "；" + last[2])
    return out


def _sec(x: float) -> str:
    return f"{x:g}"


_MODEL_ID_OVERRIDE: dict[str, str] = {}  # 设置页改过的模型 ID（国内方舟可能不同），server 启动和保存设置时写入


def media_uri(path: str, kind: str = "image", ratio_range: tuple = (0.4, 2.5), min_side: int = 300,
              max_bytes: int = 8 * 1024 * 1024) -> str:
    """本地图 → data:image/<格式>;base64,…（文档要求格式名小写）。公网 URL 原样返回。
    宽高比超出 0.4–2.5（三视图拼图常见）就补白到范围内；短边不到 300 像素放大；超过 8MB 转 JPEG 压缩。
    第四轮任务 2：比例范围、最短边、大小上限可以按模型传（HappyWan：宽高比 ≤8:1、每边 ≥240 像素、≤30MB），默认值是 Seedance 的。"""
    import base64
    import io
    s = str(path)
    if s.startswith(("http://", "https://", "data:", "asset://")):
        return s
    from PIL import Image
    img = Image.open(s)
    img.load()
    fmt = (img.format or "PNG").lower()
    w, h = img.size
    changed = False
    lo_r, hi_r = ratio_range
    if w / h > hi_r or w / h < lo_r:
        nw, nh = (w, int(w / hi_r) + 1) if w / h > hi_r else (int(h * lo_r) + 1, h)
        canvas = Image.new("RGB", (max(nw, w), max(nh, h)), "white")
        canvas.paste(img.convert("RGB"), ((canvas.width - w) // 2, (canvas.height - h) // 2))
        img, changed = canvas, True
    if min(img.size) < min_side:
        k = min_side / min(img.size)
        img, changed = img.resize((int(img.width * k) + 1, int(img.height * k) + 1)), True
    raw = pathlib.Path(s).read_bytes()
    if changed or len(raw) > max_bytes or fmt not in ("png", "jpeg", "webp"):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=90)
        raw, fmt = buf.getvalue(), "jpeg"
    return f"data:image/{fmt};base64,{base64.b64encode(raw).decode()}"


def voice_uris(paths: list, cache_dir: pathlib.Path, total: float = VOICE_TOTAL) -> list[str]:
    """参考音 → data:audio/mp3;base64,…：每段截到 min(15, 30÷段数) 秒，合计不超过 30 秒；不到 2 秒的补静音到 2 秒（文档：单段 2–30 秒）。"""
    import base64
    import subprocess
    cap = min(15.0, total / max(1, len(paths))) - 0.05  # 2.0 系列 total=15：每段 ≤15÷段数
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for p in paths:
        p = pathlib.Path(p)
        dst = cache_dir / f"{p.stem}_{int(p.stat().st_mtime)}_{cap:.1f}s.mp3"
        if not dst.exists():
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-t", f"{cap:.2f}", "-i", str(p), "-vn",
                                "-af", f"apad=whole_dur={VOICE_MIN}", "-ac", "1", "-ar", "44100", "-b:a", "128k", str(dst)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode or not dst.exists():
                raise RuntimeError(f"参考音转码失败：{p.name}：{r.stderr[-300:]}")
        out.append("data:audio/mp3;base64," + base64.b64encode(dst.read_bytes()).decode())
    return out


def one_camera(camera: str) -> tuple[str, list[str]]:
    """一个片段只用一种运镜：camera 里有多种时只留第一种，其余报给调用方（外部参考 C6）。

    按分句处理（第二轮任务 1.1，2026-12-09；原来逐字 replace 会留下「推近后为」这种残句，还会把「转身」的「转」删掉）：
    - 按标点切分句；只含多余运镜、不含第一种运镜的分句整句去掉；
    - 和第一种运镜同在一个分句里的多余运镜，连同它前面的连接短语（后转为、然后、再……）、修饰词（缓慢、镜头……）
      和它后面的宾语（「摇向门口」的「门口」）一起去掉，一直去到下一个运镜或分句结尾；
    - 不含运镜的分句一字不动。
    """
    camera = camera or ""
    moves = S.CAMERA_MOVE_WORDS.findall(camera)
    if len(set(moves)) <= 1:
        return camera.strip("，,、 "), []
    first = moves[0]
    extra = list(dict.fromkeys(m for m in moves if m != first))
    out = []
    for clause, delim in re.findall(r"([^，,、；;。]*)([，,、；;。]?)", camera):
        if not clause and not delim:
            continue
        ms = list(S.CAMERA_MOVE_WORDS.finditer(clause))
        if not any(m.group() != first for m in ms):
            out.append(clause + delim)  # 没有多余运镜：原样
            continue
        if not any(m.group() == first for m in ms):
            continue  # 整个分句只讲多余运镜：整句去掉（连标点）
        keep, pos = [], 0
        for i, m in enumerate(ms):
            if m.group() == first:
                continue
            cut = m.start()
            gap = clause[pos:m.start()]
            g = re.search(rf"(?:{_CONN})\s*(?:{_MOD})\s*$", gap) or re.search(rf"(?:{_MOD})\s*$", gap)
            if g:
                cut = pos + g.start()
            keep.append(clause[pos:cut])
            nxt = next((x for x in ms[i + 1:] if x.group() == first), None)
            pos = nxt.start() if nxt else len(clause)  # 多余运镜的宾语一起去掉，直到下一个第一种运镜
        keep.append(clause[pos:])
        out.append("".join(keep).rstrip() + delim)
    return "".join(out).strip("，,、；; "), extra


# one_camera 用：多余运镜前面的连接短语和修饰词
_CONN = "后转为|后转成|后改为|转为|转成|改为|然后|随后|接着|之后|同时|再|后|并|且|时"
_MOD = "(?:镜头|缓慢地?|缓缓地?|慢慢地?|快速地?|迅速地?|轻轻地?|稍稍|微微|一点点?|再|又|继续|开始|向)*"


class SeedanceCompiler:
    """Seedance 2.5 / 2.5 Flash 共用一个编译器，区别（模型 ID、参考素材上限）从注册表读（第二轮任务 2.4）。"""
    name = "seedance"

    def __init__(self, model: str = "seedance"):
        from . import registry
        self.model = registry.normalize(model) or "seedance"
        self.spec = registry.MODELS[self.model]
        self.seconds_range = tuple(self.spec["seconds"])

    # ---- 素材：首帧（分镜图）+ 角色卡 + 场景卡 + 道具卡 + 参考音，每份一句用途 ----
    def assets(self, project_dir, scene: dict, script: dict, frame_info: dict, voice_refs: dict,
               mode: str = "reference", speakers: list | None = None) -> dict:
        """mode=keyframe：只有首帧（role=first_frame，不挂别的，提示词里不写素材说明）；
        mode=reference：分镜图当 @图片1 并写明作为首帧，再挂角色/场景/道具卡和参考音。
        notes 是 [(素材说明句, 来源说明)]（第三轮任务 1：片段要知道每句说的是哪份素材）。"""
        names = {c["id"]: c.get("name", c["id"]) for c in script.get("characters", [])}
        images, notes = [], []
        P = self.spec.get("ref_prefix", "@")  # 2.5 写「@图片1」，2.0 写「图片1」（注册表 ref_prefix）
        IW, AW = self.spec.get("ref_image_word", "图片"), self.spec.get("ref_audio_word", "音频")  # HappyWan 写「图1」（第四轮任务 2）
        frame = frame_info.get("path") if frame_info.get("path") and pathlib.Path(frame_info["path"]).exists() \
            else frame_info.get("url")  # 本地图优先（Base64；清晰化过的图没有 url，url 也可能过期）
        if mode == "keyframe":
            if frame:
                images.append(("首帧", frame))
            return {"images": images, "audios": [], "audio_of": {}, "notes": [], "names": names}
        cap = min(self.spec.get("ref_cap", MAX_REFS), self.spec["max_images"])  # ref_cap：注册表可调（第四轮任务 2）
        if frame:
            images.append(("首帧", frame))
            notes.append((f"{P}{IW}{len(images)} 作为首帧：第 0 秒的画面就是它，人物站位、朝向、景别都从这一帧开始。",
                          f"素材说明·{P}{IW}{len(images)} 首帧（分镜图）"))
        cm = R.load_char_manifest_from(project_dir)
        for cid in scene.get("characters", []):
            img = R.pick_storyboard_ref((cm.get(cid) or {}).get("images", []))
            if img and len(images) < cap:
                images.append((names.get(cid, cid), img))
                notes.append((f"{P}{IW}{len(images)} 用于{names.get(cid, cid)}的长相、发型和服装，不采用图片里的背景、姿势和构图。",
                              f"素材说明·{P}{IW}{len(images)} 角色卡 {cid}"))
        sid = scene.get("scene_ref")
        if sid:
            imgs = [i for i in (R.load_scene_manifest(project_dir).get(sid) or {}).get("images", []) if pathlib.Path(i).exists()]
            if imgs and len(images) < cap:
                images.append(("场景", imgs[0]))
                notes.append((f"{P}{IW}{len(images)} 只用来确定这个场景的布局和陈设，光线按文字。",
                              f"素材说明·{P}{IW}{len(images)} 场景卡 {sid}"))
        im = R.load_item_manifest(project_dir)
        for iid in (scene.get("ref_items") if "ref_items" in scene else scene.get("items")) or []:
            imgs = [i for i in (im.get(iid) or {}).get("images", []) if pathlib.Path(i).exists()]
            if imgs and len(images) < cap:
                nm = (im.get(iid) or {}).get("name", iid)
                images.append((nm, imgs[0]))
                notes.append((f"{P}{IW}{len(images)} 只用于{nm}的形状、材质和辨认标记，大小和位置按文字。",
                              f"素材说明·{P}{IW}{len(images)} 道具卡 {iid}"))
        if speakers is None:
            speakers = [c for c in R.scene_speakers(scene) if c in voice_refs and c != "N"]
        audios, audio_of = [], {}
        for c in speakers[:self.spec["max_audios"]]:
            audios.append(voice_refs[c])
            audio_of[c] = len(audios)
            notes.append((f"{P}{AW}{len(audios)} 是{names.get(c, c)}的嗓音，只参考音色和腔调，不要把参考音频里的台词、音效和背景声放进视频。",
                          f"素材说明·{P}{AW}{len(audios)} 参考音 {c}"))
        return {"images": images, "audios": audios, "audio_of": audio_of, "notes": notes, "names": names}

    def video_segments(self, scene: dict, style_info: dict, names: dict, audio_of: dict, notes: list,
                       style_name: str = "") -> tuple[Segs, list[str]]:
        """返回 (片段, 编译提醒)。片段拼起来就是提示词；提醒同时挂在对应片段的 warnings 上（第三轮任务 1）。
        notes：assets() 给的 [(素材说明句, 来源说明)]，也接受纯字符串。"""
        warn = []
        P = self.spec.get("ref_prefix", "@")
        AW = self.spec.get("ref_audio_word", "音频")
        sec = int(R.scene_seconds(scene))
        cam, extra = one_camera(scene.get("camera", ""))
        out = Segs()
        for n in notes:
            txt, ref = (n, "素材说明") if isinstance(n, str) else n
            out.add(txt, "model", ref)
        on = list(scene.get("characters", [])) + list(scene.get("extras") or [])
        who = "、".join(names.get(c, c) for c in on) or "无人"
        out.add(f"{sec}", "field", "seconds").glue(" 秒单镜头。场景：").add(scene.get("location", ""), "field", "location")
        out.glue("，").add(scene.get("time", ""), "field", "time").glue("。画面里：").add(who, "field", "characters").glue("。")
        if cam:
            cw = []
            if extra:
                cw = [f"camera 里有多种运镜，只留了第一种（去掉：{'、'.join(extra)}）"]
                warn += cw
            out.glue("镜头：").add(cam, "field", "camera", warnings=cw).add("，全程只用这一种运镜，不切镜。", "model", "一镜一种运镜")
        elif extra:  # 不会发生（有多余运镜就一定有第一种），留着防止提醒丢失
            warn.append(f"camera 里有多种运镜，只留了第一种（去掉：{'、'.join(extra)}）")
        if (scene.get("expression") or "").strip():
            out.glue("表情：").add(scene["expression"].strip(), "field", "expression").glue("。")
        ph = phases(scene.get("motion") or scene.get("action", ""), sec)
        mfield = "motion" if scene.get("motion") else "action"
        body = [(a, b, t) for a, b, t in ph if t]
        first_body = len(out.items)
        for a, b, t in body:
            out.glue(f"{_sec(a)}–{_sec(b)} 秒：").add(t.rstrip("。；;"), "field", f"{mfield}（{_sec(a)}–{_sec(b)} 秒）").glue("。")
        # 台词：按顺序，说话人 + 语气 + 引号里的话；OS 写画外音；旁白剪辑时叠，不进视频
        speech = Segs()
        n_speech = 0
        for i, l in enumerate(R._scene_lines(scene)):
            if l.get("character") == "N":
                continue
            c = l.get("character", "")
            nm = names.get(c, c)
            emo = (l.get("emotion") or l.get("intent") or "").strip()
            one = Segs()
            if l.get("type") == "os":
                one.add(f"画外是{nm}的内心独白（{nm}不张嘴", "model", "画外音写法（OS 不张嘴）")
                if emo:
                    one.glue("，").add(emo, "field", f"lines[{i}].emotion")
                one.glue("）：“")
            elif c not in on:
                one.add(f"画外传来{nm}的声音（{nm}不在画面里，画面里的人不张嘴", "model", "画外音写法（不在画面）")
                if emo:
                    one.glue("，").add(emo, "field", f"lines[{i}].emotion")
                one.glue("）：“")
            else:
                one.glue(nm)
                if emo:
                    one.glue("（").add(emo, "field", f"lines[{i}].emotion").glue("）")
                one.glue("说：“")
            one.add(l["text"], "field", f"lines[{i}]").glue("”")
            if c in audio_of:
                one.add(f"，音色参考 {P}{AW}{audio_of[c]}", "model", f"素材引用·{P}{AW}{audio_of[c]}")
            speech.items += ([{"text": "；", "source": "glue", "ref": ""}] if n_speech else []) + one.items
            n_speech += 1
        if n_speech:
            sw = []
            if n_speech > 2:
                sw = [f"这一镜有 {n_speech} 句台词：Seedance 建议每镜一两句短句，长独白口型容易对不上（外部参考 C8，待验证）"]
                warn += sw
            out.add("台词按顺序：", "glue", "", warnings=sw).extend(speech).glue("。")
        if scene.get("silence"):
            out.glue("其中有 ").add(_sec(float(scene["silence"])), "field", "silence").glue(" 秒没有人声，只有动作里写的音效。")
        style = style_name or ""
        if style:
            out.glue("画风：").add(style, "style", f"{style}·预设名").glue("，和首帧一致。")
        else:
            out.glue("画风和首帧一致。")
        out.add("真实速度。无配乐，无字幕，画面里没有任何文字。", "model", "固定尾巴·真实速度、无配乐、无字幕")
        n_ins = len(body) + n_speech + len(notes)
        if n_ins > 12:
            msg = f"指令 {n_ins} 条（素材说明 + 阶段 + 台词），Seedance 指南说超过 8 条只命中一半，考虑拆镜（外部参考 C9，待验证）"
            warn.append(msg)
            tgt = out.items[first_body + 1] if body and len(out.items) > first_body + 1 else (out.items[0] if out.items else None)
            if tgt is not None:
                tgt.setdefault("warnings", []).append(msg)
        return out, warn

    def video_prompt(self, scene: dict, style_info: dict, names: dict, audio_of: dict, notes: list,
                     style_name: str = "") -> tuple[str, list[str]]:
        """返回 (提示词, 编译提醒)。"""
        s, warn = self.video_segments(scene, style_info, names, audio_of, notes, style_name)
        return s.text(), warn

    def video_request(self, project_dir, scene, script, style_info, frame_info, voice_refs=None, preview=False,
                      style_name=None, segments=False):
        """→ (请求, 日志说明)。请求里：prompt、body（发给接口的请求体；preview 时素材写文件名，不编码）、model（模型 ID，
        进过期指纹）、mode、duration、ratio、audios（参考音文件名，进指纹）、preview_refs（网页逐张显示用途）、warnings。
        出片：SeedanceClient.generate_video_full(out_path, **请求) 只用 body。
        segments=True 时请求里另带 segments（带来源的片段，第三轮任务 1），只给网页和出片记录用。"""
        if voice_refs is None:
            voice_refs = R.project_voice_refs(project_dir)
        mode, speakers = R.resolve_video_mode(scene, voice_refs)  # 和 Agnes 同一个判断：有说话的角色带参考音 → reference
        a = self.assets(project_dir, scene, script, frame_info, voice_refs, mode, speakers)
        # 中文提示词不夹英文：画风只写预设的中文名，不带英文技术词（外部参考 C12）
        # 画风名显式传进来（第二轮任务 1.4）；没传按项目配置读，不再拿 style_info 对象去反查
        style_name = R.style_key(style_name or R.project_style(project_dir))
        segs, warn = self.video_segments(scene, style_info, a["names"], a["audio_of"], a["notes"], style_name)
        prompt = segs.text()
        if len(prompt) > PROMPT_MAX:
            warn.append(f"提示词 {len(prompt)} 字，官方建议不超过 {PROMPT_MAX} 字（太长模型会只抓重点、漏细节）")
        lo, hi = self.seconds_range
        sec = min(hi, max(lo, int(scene.get("seconds") or 5)))
        try:
            meta = json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        model_id = (_MODEL_ID_OVERRIDE.get(self.model) or self.spec["model_id"])
        res = meta.get("seedance_resolution") if meta.get("seedance_resolution") in self.spec.get("resolutions", ()) \
            else self.spec["price"]["resolution"]
        if not a["images"]:
            warn.insert(0, "这一镜还没有分镜图，出视频会失败")
        content = [{"type": "text", "text": prompt}]
        if mode == "keyframe":
            ratio = "adaptive"  # 首帧模式 ratio 必须 adaptive（文档），比例跟分镜图走
            for _, path in a["images"]:
                content.append({"type": "image_url", "image_url": {"url": path if preview else media_uri(path, "image")},
                                "role": "first_frame"})
        else:
            ratio = "16:9" if meta.get("aspect") == "landscape" else "9:16"
            for _, path in a["images"]:
                content.append({"type": "image_url", "image_url": {"url": path if preview else media_uri(path, "image")},
                                "role": "reference_image"})
            if a["audios"]:
                urls = ([str(x) for x in a["audios"]] if preview else
                        voice_uris(a["audios"], pathlib.Path(project_dir) / "videos" / ".voice_refs_seedance",
                                   float(self.spec.get("max_audio_seconds") or VOICE_TOTAL)))
                for u in urls:
                    content.append({"type": "audio_url", "audio_url": {"url": u}, "role": "reference_audio"})
        body = {"model": model_id, "content": content, "duration": sec, "ratio": ratio, "resolution": res,
                "generate_audio": True, "watermark": False}
        if mode != "keyframe":
            body["omni_reference_task_type"] = "reference"  # 提交时就校验约束，不等异步报错
        label = (f"{self.spec['label']}·{'首帧' if mode == 'keyframe' else '全能参考'}"
                 + (f"，参考音：{'、'.join(a['names'].get(c, c) for c in a['audio_of'])}" if a["audio_of"] else "")
                 + f"，{len(a['images'])} 张图，{sec} 秒，{res}")
        IW = self.spec.get("ref_image_word", "图片")
        req = {"prompt": prompt, "body": body, "model": model_id, "mode": mode, "duration": sec, "ratio": ratio,
               "audios": [pathlib.Path(x).name for x in a["audios"]],
               "preview_refs": [{"label": f"{self.spec.get('ref_prefix', '@')}{IW}{i}·{r}", "path": str(pth)} for i, (r, pth) in enumerate(a["images"], 1)],
               "warnings": warn}
        if segments:
            req["segments"] = checked(prompt, segs, "视频提示词")
        return req, label + (f"；⚠️ {'；'.join(warn)}" if warn else "")

    # ---- 生成单元：同场景连续正反打合成一个多镜头请求（数据结构 + 开关，见 units.py） ----
    def unit_prompt(self, unit: dict, scenes: list[dict], names: dict) -> str:
        """多镜头请求：「镜头1（0–5 秒）：……切镜到 镜头2（5–9 秒）：……」。只编译提示词，不发请求。"""
        t, parts = 0.0, []
        for k, s in enumerate(scenes, 1):
            sec = float(s.get("seconds") or 5)
            on = "、".join(names.get(c, c) for c in s.get("characters", [])) or "无人"
            said = "；".join(f"{names.get(l['character'], l['character'])}说：“{l['text']}”"
                            for l in R._scene_lines(s) if l.get("character") != "N")
            mot = "；".join(x[2] for x in phases(s.get("motion", ""), int(sec)) if x[2])
            parts.append(f"{'切镜到 ' if k > 1 else ''}镜头{k}（{_sec(t)}–{_sec(t + sec)} 秒）：{s.get('camera', '')}，画面里 {on}；{mot}"
                         + (f"；{said}" if said else "") + "。")
            t += sec
        return f"{_sec(t)} 秒，{len(scenes)} 个镜头，同一场景：{scenes[0].get('location', '')}。" + "".join(parts) + \
            "无配乐，无字幕，画面里没有任何文字。"
