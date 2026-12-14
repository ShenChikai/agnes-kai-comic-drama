# -*- coding: utf-8 -*-
"""Agnes 出图（agnes-image-2.1-flash）的编译器（第四轮任务 1，2026-12-11）。

出图模型和视频模型分开选（scripts/compilers/registry.py 的 IMAGE_MODELS）。这里收 Agnes 出图专属的东西：
- 分镜提示词（storyboard_segments / build_storyboard_prompt，从 compilers/agnes.py 原样搬来，函数源码一字不改——
  deps.template_version 按源码算模板版本，改了会让所有分镜报「模板措辞改了」）；
- 参考图上限（4 张，原 run.MAX_STORYBOARD_REFS）和挂图顺序（角色 > 上一镜 > 构图格子 > 场景卡 > 道具卡，规则 9c）；
- 提示词里怎么称呼参考图：agnes-image 用「参考图依次是…」「第 n 张参考图」这样的序数写法，没有编号标记
  （<Picture n> 是 Agnes 视频 reference 模式的写法，留在 compilers/agnes.py）；
- 画幅 → 出图尺寸。
compilers/agnes.py 里同名函数保留（从这里导入），老代码照常调用。
"""
from __future__ import annotations

import pathlib

import run as R

from . import registry
from .segments import Segs, seg

REF_ROLE_HINTS = {  # 画面推演 / 构图预览挂的参考图（scripts/continuity.py，任务阶段 4）
    "上一镜": "是上一镜的画面，只用来保持场景、光线、人物服装和站位的连续；机位、景别和动作按本镜文字来，"
             "不要照搬它的构图（动作接上一镜时机位或景别要明显换，至少 30 度）",
    "构图": "是这一镜的构图草稿，只参考机位、景别、构图、人物站位和朝向，不参考它的画质、细节和画风",
}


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


class AgnesImageCompiler:
    """出图编译器：分镜提示词、参考图名额、出图尺寸、出图调用。以后接别的出图模型照这个接口写一个类，在注册表加一项。"""
    kind = "image"

    def __init__(self, key: str = registry.DEFAULT_IMAGE):
        self.key = key
        self.spec = registry.IMAGE_MODELS[key]
        self.max_refs = int(self.spec["max_refs"])
        self.label = self.spec["label"]

    def model_id(self) -> str:
        return self.spec["model_id"]

    # ---- 提示词 ----
    def storyboard_prompt(self, scene, style_info, has_refs, n_item_refs=0, ref_roles=None):
        return build_storyboard_prompt(scene, style_info, has_refs, n_item_refs, ref_roles)

    def storyboard_segments(self, scene, style_info, has_refs, n_item_refs=0, ref_roles=None, style_name=""):
        return storyboard_segments(scene, style_info, has_refs, n_item_refs, ref_roles, style_name)

    # ---- 参考图 ----
    def collect_refs(self, scene, char_manifest, item_manifest=None, scene_manifest=None):
        """本镜参考图（角色 > 场景卡 > 道具卡，合计不超过 max_refs）。见 run.collect_storyboard_refs。"""
        return R.collect_storyboard_refs(scene, char_manifest, item_manifest, scene_manifest, max_refs=self.max_refs)

    # ---- 尺寸 ----
    def size_for(self, aspect: str | None) -> str:
        sizes = self.spec["sizes"]
        return sizes["landscape"] if aspect == "landscape" else sizes["portrait"]

    # ---- 出图 ----
    def generate(self, client, prompt: str, size: str, reference_images=None, response_format: str = "url") -> str:
        """出一张图，返回 url（或 b64）。client 是 AgnesClient（get_client_and_rl / series._client 给的那个）。"""
        return client.generate_image(prompt=prompt, size=size, model=self.model_id(),
                                     reference_images=reference_images, response_format=response_format)

    def generate_to_file(self, client, prompt: str, out_path, size: str, reference_images=None,
                         response_format: str = "url"):
        return client.generate_image_to_file(prompt=prompt, out_path=out_path, size=size, model=self.model_id(),
                                             reference_images=reference_images, response_format=response_format)
