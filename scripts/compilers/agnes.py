# -*- coding: utf-8 -*-
"""Agnes（agnes-image 出分镜、Agnes Video 2.5 出视频）的提示词编译器（任务阶段 5）。

镜头稿 / script.json 的镜头是统一的中间表示；每个模型一个 compiler，把镜头编译成这个模型的提示词和请求。
这里的代码从 scripts/run.py 原样搬过来（build_storyboard_prompt、build_video_prompt、reference_prompt_prefix、
video_request、strip_material_notes），Agnes 专属的写法都在这里：<Picture 1> / <Audio k> 引用、牙齿提示、
real-time speed 英文尾巴、video_face 稳脸词、画风首尾各压一次、avoid 尾巴、参考图用途说明。
重构前后的输出用 scripts/checks/compare_agnes.py 逐字比对（所有项目的所有镜头）。
run.py 里保留同名函数，转调这里，老代码和网页照常调用。
"""
from __future__ import annotations

import json
import pathlib
import re

import run as R
import series as S

from .segments import Segs, checked, seg

REF_ROLE_HINTS = {  # 画面推演 / 构图预览挂的参考图（scripts/continuity.py，任务阶段 4）
    "上一镜": "是上一镜的画面，只用来保持场景、光线、人物服装和站位的连续；机位、景别和动作按本镜文字来，"
             "不要照搬它的构图（动作接上一镜时机位或景别要明显换，至少 30 度）",
    "构图": "是这一镜的构图草稿，只参考机位、景别、构图、人物站位和朝向，不参考它的画质、细节和画风",
}


RT_TAILS = ("real-time speed, quick decisive movements, no slow motion",)  # 剧集转换接在 motion 末尾的英文尾巴


def _field_with_tails(text: str, field: str) -> Segs:
    """镜头稿字段里夹着转换时接上的英文速度尾巴：拆成「字段 + 模型写法」两段（逐字不变）。"""
    out = Segs()
    tails = RT_TAILS + (S.SLOWMO_TAIL,)
    pat = re.compile("|".join(re.escape(x) for x in tails))
    pos = 0
    for m in pat.finditer(text or ""):
        out.add(text[pos:m.start()], "field", field)
        out.add(m.group(), "model", "real-time speed（转换时接在 motion 末尾）" if m.group() in RT_TAILS else "慢动作尾巴（转换时接上）")
        pos = m.end()
    out.add((text or "")[pos:], "field", field)
    return out


def _kf_split(text: str, field: str) -> Segs:
    """keyframe 里剧集转换（series.py convert）接上的部分拆出来标来源，逐字不变：
    镜头稿原文 +「；场景——…」（场景卡描述）+「某某笑或张嘴时：…。」（牙齿补丁）+「参考图依次是：…」（参考图顺序）。"""
    out = Segs()
    body, refm, refs = text.partition("参考图依次是")
    k = body.find("笑或张嘴时：")
    cut = body.rfind("。", 0, k) + 1 if k >= 0 else len(body)
    base, teeth = body[:cut], body[cut:]
    i = base.find("；场景——")
    if i >= 0:
        out.add(base[:i], "field", field).add(base[i:], "scene", "场景描述（转换时并入 keyframe）")
    else:
        out.add(base, "field", field)
    out.add(teeth, "model", "牙齿（转换时并入 keyframe）")
    out.add(refm + refs, "model", "参考图顺序（转换时并入 keyframe）")
    return out


def _visual_split(scene: dict, visual: str) -> Segs:
    """视频用的 visual = 本镜光线（sb_visual）+ 转换时接上的道具、场景长描述：拆成两段标来源。"""
    sb = scene.get("sb_visual")
    if sb is not None and visual.startswith(sb) and len(visual) > len(sb):
        return Segs().add(sb, "field", "visual").add(visual[len(sb):], "item", "道具、场景描述（转换时并入 visual）")
    return seg(visual, "field", "visual")


def storyboard_segments(scene: dict, style_info: dict, has_refs: bool, n_item_refs: int = 0,
                        ref_roles: list | None = None, style_name: str = "") -> Segs:
    """分镜关键帧提示词的片段（第三轮任务 1）：build_storyboard_prompt 就是把它拼起来。

    v2 剧本有 keyframe（起始画面）时只画起始画面——分镜图就是视频第一帧，
    必须是本镜动作的起点（避免"已在终点、视频只能原地空演"的问题）。
    """
    sn = style_name or "画风预设"
    # 画风预设可以给分镜单独配精简的质量词、负面词和参考图说明（sb_*，规则 11f）
    q_key = "sb_quality" if style_info.get("sb_quality") else "quality"
    quality_tags = style_info.get("sb_quality") or style_info.get("quality", "masterpiece, best quality")
    n_key = "sb_negative" if style_info.get("sb_negative") else "negative"
    negative_tags = style_info.get("sb_negative") or style_info.get("negative", "")
    subj_field = "keyframe" if scene.get("keyframe") else "action"
    subject = scene.get("keyframe") or scene.get("action", "")
    expression = (scene.get("expression") or "").strip()
    head, mark, tail = subject.partition("画面中每个人的外观——")
    subj = Segs()
    if mark:  # 剧本转换时追加的定妆文字：按本镜过滤
        looks, ref_mark, rest = tail.partition("参考图依次是")
        looks = R.look_for_shot(looks.rstrip("。"), head + expression)  # 整段过滤：定妆里大段描述自带分号，切开后匹配不到
        subj.extend(_kf_split(head, subj_field)).add(mark + looks + "。", "char", "定妆（转换时并入 keyframe，按本镜过滤）")
        subj.add(ref_mark + rest, "model", "参考图顺序（转换时并入 keyframe）")
    else:
        subj.extend(_kf_split(subject, subj_field))
    blocking = scene.get("blocking", "")
    # 剧集转换出的剧本带 sb_visual（只有本镜光线）；旧剧本退回按分句去重
    vis_field = "sb_visual" if "sb_visual" in scene else "visual"
    visual = scene["sb_visual"] if "sb_visual" in scene else R.drop_repeated(scene.get("visual", ""), subject)

    # 角色一致性约束：只锁长相和服装；姿势、朝向、构图按文字来，不照搬参考图（规则 7c）
    hint = Segs()
    if has_refs:
        hint.glue("，").add(
            "画面中角色外观必须与参考图严格一致，"
            "发型、服饰、脸型五官和配色保持同一角色形象；"
            "参考图是没有表情的定妆照，表情、神态、眼睛开合一律按本镜文字画，不要照搬参考图的表情；"
            "参考图只用来确定人物的长相、发型和服装，人物的姿势、朝向、景别、机位、构图和背景"
            "全部按文字描述来画，不要照搬参考图里的站姿、正面朝向和构图", "model", "参考图说明·角色卡")
        if scene.get("scene_ref"):
            hint.add(
                "；角色参考图后面那张是场景图，只用来确定这个场景的布局、陈设、材质和灯具摆在哪，"
                "光亮不亮、从哪来、什么颜色，以及镜头机位、景别和人物，都按文字描述来画", "model", "参考图说明·场景卡")
        if n_item_refs:
            hint.add(
                f"；最后 {n_item_refs} 张参考图是道具，只用来确定道具的形状、材质和辨认标记，"
                "道具的大小、位置、朝向和谁怎么拿着按文字描述来画，不要把道具单独摆在画面中央", "model", "参考图说明·道具卡")
    if has_refs and style_info.get("sb_ref_hint"):
        hint = Segs().glue("，").add(style_info["sb_ref_hint"], "style", f"{sn}·sb_ref_hint")
    if ref_roles and any(r in REF_ROLE_HINTS for r in ref_roles):
        # 挂了上一镜画面或构图草稿：逐张说清每张参考图的用途（借鉴 Seedance 指南「每份素材写明用途」）
        hint.add("；参考图一共 " + str(len(ref_roles)) + " 张，依次是：" + "、".join(ref_roles) + "；" + "；".join(
            f"第 {i + 1} 张{REF_ROLE_HINTS[r]}" for i, r in enumerate(ref_roles) if r in REF_ROLE_HINTS),
            "model", "参考图用途（上一镜 / 构图格子）")
    # 画风锚点放最前、末尾再压一次（2026-12-06）：分镜提示词有 1700–3300 字，画风放中间时排在 25%–61% 的位置，
    # 人多的镜头前面压着上千字定妆，模型按自己的默认画法走，同一集里 3D CG 和厚涂来回跳。卡片早就是画风放最前。
    # 现在的 prefix 是一行英文技术词，不会冲淡姿势和朝向描述
    parts = [Segs().glue("画风：").add(style_info["prefix"], "style", f"{sn}·prefix")]
    if expression:
        parts.append(Segs().glue("人物表情（本图最重要，一眼就能看出）：").add(expression, "field", "expression"))
    parts += [
        Segs().glue("画面主体（定格瞬间）：").extend(subj),
        Segs().glue("镜头语言：").add(scene.get("camera", ""), "field", "camera"),
        Segs().glue("场景：").add(scene.get("location", ""), "field", "location").glue("，").add(scene.get("time", ""), "field", "time"),
    ]
    if visual:
        parts.append(Segs().glue("视觉细节：").add(visual, "field", vis_field))
    if blocking:
        parts.append(Segs().glue("人物站位与构图：").add(blocking, "field", "blocking"))
    parts += [
        seg("景深层次，前中后景分明", "model", "固定写法·景深"),
        Segs().add(scene.get("mood", ""), "field", "mood").glue("氛围，").add(style_info["lighting"], "style", f"{sn}·lighting")
        .glue("，").add(style_info["palette"], "style", f"{sn}·palette"),
        seg("cinematic composition，画面中不要出现任何文字", "model", "固定写法·构图与无字"),
        Segs().glue("整张图统一画风：").add(style_info["prefix"], "style", f"{sn}·prefix"),
    ]
    # 构建提示词——层次化：主体→镜头→环境→细节→站位→风格→氛围→品质
    out = Segs().join(parts, "，").extend(hint).glue("，").add(quality_tags, "style", f"{sn}·{q_key}")
    if negative_tags:
        out.glue(" avoid: ").add(negative_tags, "style", f"{sn}·{n_key}")
    if has_refs:
        out.add(", symmetrical frontal standing pose, character lineup", "model", "avoid 尾巴（挂了参考图）")
    return out


def build_storyboard_prompt(scene: dict, style_info: dict, has_refs: bool, n_item_refs: int = 0,
                            ref_roles: list | None = None) -> str:
    """分镜关键帧提示词（批量 generate_storyboard 与 server 单镜接口共用）。片段和写法说明见 storyboard_segments。"""
    return storyboard_segments(scene, style_info, has_refs, n_item_refs, ref_roles).text()


def strip_material_notes(text: str) -> str:
    """定妆和道具描述里给出图用的材质话，视频提示词里去掉：材质和画风首帧已经定了，多人同框时每人重复一份（规则 11f）。"""
    text = re.sub(r"人物材质：[^。]*?不是扁平插画平涂。?", "", text or "")
    return re.sub(r"[，,]?不是扁平插画平涂", "", text)


def video_segments(scene: dict, style_info: dict, characters: list[dict] | None = None, style_name: str = "") -> Segs:
    """图生视频提示词的片段（第三轮任务 1）：build_video_prompt 就是把它拼起来。

    characters：剧本 characters 列表。传入时把本镜出场角色的外观描述写进提示词，
    防止视频中角色转身/大动作后服装发型漂移（视频模型只看首帧，看不到角色卡）。
    v2 剧本：motion（按秒节拍的实时动作）+ lines（os 画外内心独白 / dialogue 开口对白 / shout 喝声）。
    """
    sn = style_name or "画风预设"
    # 视频可以有自己的一套质量词：出图用的「claymation」会让视频学定格动画「一拍二」，每个姿势停两帧
    q_key = "video_quality" if style_info.get("video_quality") else "quality"
    quality_tags = style_info.get("video_quality") or style_info.get("quality", "cinematic quality")
    v2 = bool(scene.get("motion"))
    act_field = "motion" if scene.get("motion") else "action"
    action = scene.get("motion") or scene.get("action", "")
    visual = scene.get('visual', '')
    blocking = scene.get('blocking', '')
    camera = scene.get('camera', '')
    mood = scene.get('mood', '')
    location = scene.get('location', '')
    by_id = {c.get("id"): c for c in (characters or [])}
    appearance = Segs()
    # 画面里的人：圣经角色 characters + 系列剧的临时人物 extras（没有角色卡，只靠文字）
    on_screen = list(scene.get("characters", [])) + list(scene.get("extras") or [])
    if by_id:
        shot_text = f"{scene.get('keyframe', '')}{action}{scene.get('expression', '')}"
        descs = [Segs().glue(f"{by_id[cid].get('name', cid)}：")
                 .add(R.look_for_shot(by_id[cid].get('visual', ''), shot_text), "char", f"{cid}·定妆")
                 for cid in on_screen if cid in by_id]
        if descs:
            appearance.glue("角色外观全程保持不变——").join(descs, "；").glue("，")

    # 台词写进视频提示词：Agnes Video 2.5 会生成口型同步的人声（实测 S04 嘴型完全对上）。
    # 角色 voice 字段（若有）在每个镜头都带上，尽量保持同一角色跨镜头音色一致。
    speech_parts = []
    voiced = set()  # 声音描述只在角色本镜第一次出声时写一次

    def mouth_hint(ch: dict) -> str:
        # 定妆描述里写了牙齿（卡通角色「上下各一排连续的牙」），挪到开口说话旁边再说一遍：
        # 埋在大段外貌描述中间时视频模型看不到，《兜兜大王》张嘴还是一颗颗分开的牙
        m = re.search(r"[^。；]*牙齿[^。；]*", ch.get("visual") or "")
        return f"（{name}张嘴时：{m.group(0).strip('，, ')}）" if m else ""

    for i, ln in enumerate(R._scene_lines(scene)):
        text = ln["text"].strip()
        cid = ln.get("character", "")
        if cid == "N":  # 旁白不是画面内人物，不驱动口型
            continue
        ch = by_id.get(cid, {})
        name = ch.get("name", cid)
        voice = (ch.get("voice") or "").strip()
        voice_hint = seg(f"（{voice}）", "char", f"{cid}·音色") if (voice and cid not in voiced) else Segs()
        voiced.add(cid)
        kind = ln.get("type", "dialogue")
        said = Segs().glue("：「").add(text, "field", f"lines[{i}]").glue("」")
        if kind == "os":
            if cid in on_screen:
                sp = seg(f"{name}没有开口、嘴唇紧闭，画外传来{name}本人的内心独白", "model", "画外音写法（OS 闭嘴）")
            else:  # 说 OS 的人不在画面里：只写画外音，避免模型把他画进来
                sp = seg(f"画外传来{name}的内心独白（{name}不在画面中）", "model", "画外音写法（不在画面）")
            speech_parts.append(sp.extend(voice_hint).extend(said))
        elif cid not in on_screen:
            # 说话的人不在画面里（如隔着门、院外喊人）：只写画外音，否则模型会把他画进来，或让画面里的人对口型
            how = "短促的一声" if kind == "shout" else "说话声"
            speech_parts.append(seg(f"画外传来{name}的{how}（{name}不在画面中，画面里的人不张嘴）", "model", "画外音写法（不在画面）")
                                .extend(voice_hint).extend(said))
        elif kind == "shout":
            speech_parts.append(Segs().glue(f"{name}短促地发出一声").extend(said))
        else:
            speech_parts.append(Segs().glue(f"{name}开口").extend(voice_hint).glue("用中文说").extend(said)
                                .add("，嘴唇随说话自然开合", "model", "口型").add(mouth_hint(ch), "model", f"牙齿（{cid}定妆）"))
    # 画面里的角色不说话也会笑：定妆里写了牙齿的，整镜再提醒一次（不只是开口说话那句）
    teeth = []
    for cid in on_screen:
        ch = by_id.get(cid, {})
        m = re.search(r"[^。；]*牙齿[^。；]*", ch.get("visual") or "")
        if m:
            teeth.append(seg(f"{ch.get('name', cid)}笑或张嘴时：{m.group(0).strip('，, ')}", "model", f"牙齿（{cid}定妆）"))
    speech = Segs()
    if speech_parts:
        speech.join(speech_parts, "；").glue("。")
        if len(speech_parts) > 1:
            speech.add("以上台词按顺序依次出现，一句接一句，节奏紧凑。", "model", "台词顺序")
    # 背景音乐交给剪辑器统一铺整轨，避免每个镜头各自生成不同的音乐
    sound_hint = "音频只包含人声与画面中的环境音效，不要背景音乐，"
    # v2：实时速度、去掉"顺滑/电影感"等会把动作拖慢的措辞
    # 剧本里写了要慢动作的镜头（子弹时间）不再加「不要慢动作」，否则两句打架；「没有慢动作」这类否定写法不算
    slow = any(re.search(r"慢动作|子弹时间", c) and not re.search(r"没有|不要|不是|无|no", c)
               for c in re.split(r"[，,；;。]", action))
    motion_hint = ("cinematic bullet-time, extreme slow motion，" if slow else
                   "real-time speed, quick decisive movements, no slow motion，"
                   if v2 else "smooth fluid motion，natural character movement，")
    if motion_hint.rstrip("，") in action:  # 剧集转换已经把这句接在 motion 末尾，不写第二遍
        motion_hint = ""

    head = [speech, _field_with_tails(action, act_field)]
    if (scene.get("expression") or "").strip():
        head.insert(0, Segs().glue("整个镜头里的表情始终是：").add(scene['expression'].strip(), "field", "expression"))
    if visual:
        head.append(_visual_split(scene, visual))
    if blocking:
        head.append(Segs().glue("人物站位与构图：").add(blocking, "field", "blocking"))
    head.append(seg(camera, "field", "camera"))
    if teeth:  # 放在外貌描述后面单独说，模型才看得到
        head.append(Segs().join(teeth, "；"))
    # 露脸镜头提醒视频模型稳住脸（规则 11h）
    out = Segs().join(head, "，").glue("，").extend(appearance)
    out.add(motion_hint, "model", "real-time speed" if not slow else "慢动作")
    if scene.get("faces") and style_info.get("video_face"):
        out.add(f"{style_info['video_face']}，", "model", f"稳脸（{sn}·video_face）")
    out.add("hair and clothing dynamics，", "model", "固定写法·发丝衣摆")
    out.add("keep the character's appearance strictly identical to the reference frame: "
            "same hairstyle, outfit, and facial features,", "model", "固定写法·外观和首帧一致")
    out.add(mood, "field", "mood").glue("氛围，").add(location, "field", "location").glue("，")
    out.add(sound_hint, "model", "无配乐")
    out.add('professional quality' if v2 else 'cinematic animation，professional quality', "model", "质量词").glue("，")
    out.add(quality_tags, "style", f"{sn}·{q_key}").glue("，")
    # 镜头中途才出现的东西（从桶里掏出的布丁）首帧里没有，视频模型会自己给包装印上字，
    # 《兜兜大王》第3集布丁杯上印出了「兜兜大王」「小兜兜」；分镜提示词早就有这句，视频这里补上
    out.add("画面中不要出现任何文字，包装和物品上也没有字", "model", "无字幕")
    return out.map(strip_material_notes)


def build_video_prompt(scene: dict, style_info: dict,
                       characters: list[dict] | None = None) -> str:
    """图生视频提示词（批量 generate_videos 与 server 单镜接口共用）。片段和写法说明见 video_segments。"""
    return video_segments(scene, style_info, characters).text()


def reference_segments(names: list) -> Segs:
    """reference 模式提示词开头：<Picture 1> 是第一帧，<Audio k> 是谁的嗓音。
    只写「以 <Picture 1> 作为第一帧」时，第4集 S03 开头还是从别的姿势开始，所以把第 0 秒写死、再说一遍不要从别处开始。"""
    out = seg("<Picture 1> 就是这个视频的第一帧：第 0 秒的画面和 <Picture 1> 完全相同，人物的站位、姿势、朝向、表情，"
              "构图、机位、景别、背景都一模一样，视频从这一帧开始往下动，不要从别的姿势、别的站位开始。", "model", "<Picture 1> 首帧")
    if names:
        out.glue("声音：").join([seg(f"{n}说话的嗓音、音色、音高和腔调完全照 <Audio {k + 1}>", "model", f"<Audio {k + 1}> 参考音")
                                for k, n in enumerate(names)], "；")
        out.add("。参考音频只用来确定嗓音，不要把参考音频里的台词、音效和背景声放进视频。", "model", "参考音用途")
    return out


def reference_prompt_prefix(names: list) -> str:
    return reference_segments(names).text()


def video_request(project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict,
                  frame_info: dict, voice_refs: dict | None = None, preview: bool = False,
                  segments: bool = False, style_name: str | None = None) -> tuple[dict, str]:
    """组装一镜视频请求（批量、单镜接口和网页提示词预览共用）：返回 (generate_video_full 的参数, 日志说明)。
    preview：不转码参考音、不把图片编码成 base64，audios/images 里放文件名，给网页看。
    segments：请求里另带 segments（带来源的片段，第三轮任务 1），只给网页和出片记录用，不发给接口。"""
    if voice_refs is None:
        voice_refs = R.project_voice_refs(project_dir)
    mode, speakers = R.resolve_video_mode(scene, voice_refs)
    image = frame_info.get("url") or frame_info.get("path")
    sname = R.style_key(style_name or R.project_style(project_dir)) if segments else ""
    vsegs = video_segments(scene, style_info, script.get("characters"), sname)
    prompt = vsegs.text()
    if mode == "keyframe":
        if image and not str(image).startswith(("http://", "https://")) and not preview:
            image = R._frame_data_uri(image)  # 没有 url（清晰化处理过的图）→ base64
        kw = {"prompt": prompt, "first_frame": image}
        if segments:
            kw["segments"] = checked(prompt, vsegs, "视频提示词")
        return kw, "首尾帧"
    names = {c["id"]: c.get("name", c["id"]) for c in script.get("characters", [])}
    if not frame_info.get("url") and image and not preview:
        image = R._image_data_uri(image)
    try:
        meta = json.loads((project_dir / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    rsegs = reference_segments([names.get(c, c) for c in speakers])
    kw = {"prompt": rsegs.text() + prompt,
          "mode": "reference", "images": [image] if image else [],
          "audios": ([pathlib.Path(voice_refs[c]).name for c in speakers] if preview else
                     R._voice_ref_data([voice_refs[c] for c in speakers], project_dir / "videos" / ".voice_refs")),
          "aspect_ratio": "16:9" if meta.get("aspect") == "landscape" else "9:16"}
    if segments:
        kw["segments"] = checked(kw["prompt"], Segs(rsegs.items + vsegs.items), "视频提示词")
    label = "reference" + (f"，参考音：{'、'.join(names.get(c, c) for c in speakers)}" if speakers else "，没有参考音")
    return kw, label


class AgnesCompiler:
    name = "agnes"
    seconds_range = (4, 12)  # Agnes Video 2.5 接口："4"–"12" 秒字符串

    def storyboard_prompt(self, scene, style_info, has_refs, n_item_refs=0, ref_roles=None):
        return build_storyboard_prompt(scene, style_info, has_refs, n_item_refs, ref_roles)

    def storyboard_segments(self, scene, style_info, has_refs, n_item_refs=0, ref_roles=None, style_name=""):
        return storyboard_segments(scene, style_info, has_refs, n_item_refs, ref_roles, style_name)

    def video_prompt(self, scene, style_info, characters=None):
        return build_video_prompt(scene, style_info, characters)

    def video_request(self, project_dir, scene, script, style_info, frame_info, voice_refs=None, preview=False,
                      style_name=None, segments=False):  # style_name：Agnes 提示词用 style_info 里的英文画风词，名字只进片段的来源说明
        return video_request(project_dir, scene, script, style_info, frame_info, voice_refs, preview, segments, style_name)
