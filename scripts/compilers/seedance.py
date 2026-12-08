# -*- coding: utf-8 -*-
"""Seedance 2.5 视频提示词编译器（任务阶段 5；接口还没接入，只编译提示词和请求结构，网页可预览）。

依据（详见 docs/外部参考解构.md C1–C15、第三节映射表）：
- 官方公式：主体 + 动作/事件 + 场景环境 + 视觉风格 + 运镜/切镜 + 声音；时长、比例等生成参数不写进提示词（2.5 官方指南）。
- 素材写 @图片N / @音频N，**每份素材单独一句写清用途**，多人分别绑定（2.5 官方）；首帧单独一句「@图片1 作为首帧」（2.5 官方）。
- 超过 8 秒按时间段写（官方）；时间段是事件的时间预算，不是精确剪辑点，不用时间戳控制动作频率；普通叙事按阶段写（2.5 官方）。
- 台词写成「说话人在 a–b 秒（语气）说“……”，音色参考 @音频k」（官方示例整理，liyue-aigc/seedance-2-5-video-director，MIT）。
- 一个片段只用一种运镜（2.0 作者经验）；写明「无配乐」「无字幕」（2.0 作者经验 / 2.5 官方示例）；中文提示词不夹英文（2.0 作者经验）。
- 指令过载是最常见的失败（2.0 作者经验）：不展开定妆长文本（外观交给角色参考图），不带 Agnes 的稳脸、牙齿、real-time speed 尾巴。

TODO（不确定，要接入时按火山方舟接口文档核实，记在任务文档进度记录里）：
- 接口参数名（model、content 里图片/音频的写法、duration、ratio）；
- 单次参考图、参考音上限（整理稿说图最多 30 张、音频合计 ≤30 秒，方舟教程摘要说 1–5 张效果好）；
- 2.5 官方整理稿里的符号约定（音乐 ( )、音效 < >、台词 { }、字幕 【 】）只见于第三方整理，这里没用，先用官方示例里的中文引号写台词；
- 参考强度参数（作者经验 70–80%），接口里有没有、叫什么。
"""
from __future__ import annotations

import pathlib
import re

import run as R
import series as S

MAX_REFS = 9  # TODO 核实：2.0 指南 9 图，2.5 整理稿最多 30 张、推荐 1–8 个主体；先按 9 收（首帧 + 角色/道具/场景卡）
PHASE_SEC = 4  # 把「第0–2秒」式的 2 秒节拍合并成约 4 秒一段的阶段（时间段是预算不是剪辑点）
VOICE_TOTAL = 30.0  # 2.5：参考音频合计 ≤30 秒（方舟教程摘要；TODO 核实）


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
    def assets(self, project_dir, scene: dict, script: dict, frame_info: dict, voice_refs: dict) -> dict:
        names = {c["id"]: c.get("name", c["id"]) for c in script.get("characters", [])}
        images, notes = [], []
        frame = frame_info.get("url") or frame_info.get("path")
        if frame:
            images.append(("首帧", frame))
            notes.append(f"@图片{len(images)} 作为首帧：第 0 秒的画面就是它，人物站位、朝向、景别都从这一帧开始。")
        cm = R.load_char_manifest_from(project_dir)
        for cid in scene.get("characters", []):
            img = R.pick_storyboard_ref((cm.get(cid) or {}).get("images", []))
            if img and len(images) < MAX_REFS:
                images.append((names.get(cid, cid), img))
                notes.append(f"@图片{len(images)} 用于{names.get(cid, cid)}的长相、发型和服装，不采用图片里的背景、姿势和构图。")
        sid = scene.get("scene_ref")
        if sid:
            imgs = [i for i in (R.load_scene_manifest(project_dir).get(sid) or {}).get("images", []) if pathlib.Path(i).exists()]
            if imgs and len(images) < MAX_REFS:
                images.append(("场景", imgs[0]))
                notes.append(f"@图片{len(images)} 只用来确定这个场景的布局和陈设，光线按文字。")
        im = R.load_item_manifest(project_dir)
        for iid in (scene.get("ref_items") if "ref_items" in scene else scene.get("items")) or []:
            imgs = [i for i in (im.get(iid) or {}).get("images", []) if pathlib.Path(i).exists()]
            if imgs and len(images) < MAX_REFS:
                nm = (im.get(iid) or {}).get("name", iid)
                images.append((nm, imgs[0]))
                notes.append(f"@图片{len(images)} 只用于{nm}的形状、材质和辨认标记，大小和位置按文字。")
        speakers = [c for c in R.scene_speakers(scene) if c in voice_refs and c != "N"]
        audios, audio_of = [], {}
        for c in speakers:
            audios.append(voice_refs[c])
            audio_of[c] = len(audios)
            notes.append(f"@音频{len(audios)} 是{names.get(c, c)}的嗓音，只参考音色和腔调，不要把参考音频里的台词、音效和背景声放进视频。")
        return {"images": images, "audios": audios, "audio_of": audio_of, "notes": notes, "names": names}

    def video_prompt(self, scene: dict, style_info: dict, names: dict, audio_of: dict, notes: list[str],
                     style_name: str = "") -> tuple[str, list[str]]:
        """返回 (提示词, 编译提醒)。"""
        warn = []
        sec = int(R.scene_seconds(scene))
        cam, extra = one_camera(scene.get("camera", ""))
        if extra:
            warn.append(f"camera 里有多种运镜，只留了第一种（去掉：{'、'.join(extra)}）")
        on = list(scene.get("characters", [])) + list(scene.get("extras") or [])
        who = "、".join(names.get(c, c) for c in on) or "无人"
        head = [f"{sec} 秒单镜头。场景：{scene.get('location', '')}，{scene.get('time', '')}。画面里：{who}。"
                + (f"镜头：{cam}，全程只用这一种运镜，不切镜。" if cam else "")]
        if (scene.get("expression") or "").strip():
            head.append(f"表情：{scene['expression'].strip()}。")
        ph = phases(scene.get("motion") or scene.get("action", ""), sec)
        body = [f"{_sec(a)}–{_sec(b)} 秒：{t.rstrip('。；;')}。" for a, b, t in ph if t]
        # 台词：按顺序，说话人 + 语气 + 引号里的话；OS 写画外音；旁白剪辑时叠，不进视频
        lines = [l for l in R._scene_lines(scene) if l.get("character") != "N"]
        speech = []
        for l in lines:
            c = l.get("character", "")
            nm = names.get(c, c)
            emo = (l.get("emotion") or l.get("intent") or "").strip()
            voice = f"，音色参考 @音频{audio_of[c]}" if c in audio_of else ""
            if l.get("type") == "os":
                speech.append(f"画外是{nm}的内心独白（{nm}不张嘴{('，' + emo) if emo else ''}）：“{l['text']}”{voice}")
            elif c not in on:
                speech.append(f"画外传来{nm}的声音（{nm}不在画面里，画面里的人不张嘴{('，' + emo) if emo else ''}）：“{l['text']}”{voice}")
            else:
                speech.append(f"{nm}{('（' + emo + '）') if emo else ''}说：“{l['text']}”{voice}")
        sound = []
        if speech:
            sound.append("台词按顺序：" + "；".join(speech) + "。")
            if len(speech) > 2:
                warn.append(f"这一镜有 {len(speech)} 句台词：Seedance 建议每镜一两句短句，长独白口型容易对不上（外部参考 C8，待验证）")
        if scene.get("silence"):
            sound.append(f"其中有 {_sec(float(scene['silence']))} 秒没有人声，只有动作里写的音效。")
        style = style_name or ""
        tail = [f"画风：{style}，和首帧一致。" if style else "画风和首帧一致。",
                "真实速度。无配乐，无字幕，画面里没有任何文字。"]
        prompt = "".join(notes) + "".join(head) + "".join(body) + "".join(sound) + "".join(tail)
        n_ins = len(body) + len(speech) + len(notes)
        if n_ins > 12:
            warn.append(f"指令 {n_ins} 条（素材说明 + 阶段 + 台词），Seedance 指南说超过 8 条只命中一半，考虑拆镜（外部参考 C9，待验证）")
        return prompt, warn

    def video_request(self, project_dir, scene, script, style_info, frame_info, voice_refs=None, preview=False,
                      style_name=None):
        if voice_refs is None:
            voice_refs = R.project_voice_refs(project_dir)
        a = self.assets(project_dir, scene, script, frame_info, voice_refs)
        # 中文提示词不夹英文：画风只写预设的中文名，不带英文技术词（外部参考 C12）
        # 画风名显式传进来（第二轮任务 1.4）；没传按项目配置读，不再拿 style_info 对象去反查
        style_name = R.style_key(style_name or R.project_style(project_dir))
        prompt, warn = self.video_prompt(scene, style_info, a["names"], a["audio_of"], a["notes"], style_name)
        if not preview:
            # TODO：接入火山方舟 Seedance 2.5 接口（参数名、上传方式待核实），现在只能预览
            raise NotImplementedError("Seedance 2.5 接口还没接入：这一镜（model: seedance）只能预览提示词，不能出视频")
        lo, hi = self.seconds_range
        sec = min(hi, max(lo, int(scene.get("seconds") or 5)))
        req = {"model": "seedance-2.5", "prompt": prompt,
               "images": [pathlib.Path(p).name if not str(p).startswith("http") else p for _, p in a["images"]],
               "image_roles": [r for r, _ in a["images"]],
               "audios": [pathlib.Path(p).name for p in a["audios"]],
               "duration": sec, "ratio": "adaptive",  # TODO 核实：2.5 推荐 ratio=adaptive、duration 可为 -1
               "warnings": warn}
        return req, "Seedance 2.5（预览，接口未接入）" + (f"；⚠️ {'；'.join(warn)}" if warn else "")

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
