# -*- coding: utf-8 -*-
"""HappyWan（阿里云百炼，万相 4.0）视频提示词编译器（第四轮任务 2，2026-12-11）。

结构和 Seedance 几乎一样，直接继承 SeedanceCompiler：两种模式（首帧 / 全能参考）、Base64 素材、精简写法、片段带来源、
编译提醒都沿用（提示词写法见 compilers/seedance.py 开头的依据）。只替换差异（依据：百炼 HappyWan API 参考中文版，2026-12-11 读）：
- 素材引用写法：中文文档「可用“图1”“视频1”“音频1”等指代 media 数组中对应顺序的媒体素材」，按类型各自计数，
  不带 @（英文文档写 "Image 1" / "Audio 1"，以中文为准）。注册表 ref_image_word = 「图」、ref_audio_word = 「音频」、ref_prefix 空。
- 请求体：{model, input: {prompt, media: [{type, url}]}, parameters: {resolution, ratio, duration, audio, watermark,
  reference_task_type}}。media 的 type：first_frame / last_frame / reference_image / reference_video / reference_audio。
- **首尾帧和 reference_* 不能混用**（混用任务 FAILED："The two modes are mutually exclusive"）：
  · 首帧模式：media 只有一张 first_frame；图生视频 reference_task_type 必须 auto；ratio 用 adaptive（跟首帧比例走）；
  · 全能参考模式：分镜图当「图1」并写明作为首帧，再挂角色卡、场景卡、道具卡（reference_image）和参考音（reference_audio），
    reference_task_type = reference，ratio 按项目画幅（9:16 / 16:9）。
  判断和 Agnes、Seedance 一样（run.resolve_video_mode），项目页「视频模式」下拉照样管用。
- 分辨率：1080P（接口默认）/ 720P / 480P，**大写 P**；我们按项目「出片分辨率」（meta.seedance_resolution，默认 720p）转成大写。
- 秒数：接口 2–45 秒或 -1（智能时长）；单镜先按 4–15 收（注册表 seconds），和 Seedance 一致。
- 参考上限：图片 50 张（先挂 9 张防指令过载，注册表 ref_cap 可调）、音频 10 段合计 ≤45 秒、单段 2–45 秒、wav/mp3、≤15MB。
- 图片：每边 240–8000 像素、宽高比 ≤8:1、≤30MB；Base64 写 data:{MIME};base64,…；视频只能 URL（我们不传参考视频）。
- 提示词最多 25 000 字（超出截断），不像 Seedance 有 500 字建议，所以不报「太长」。
- audio 默认 true（开关声音价格相同），watermark 默认 false；没有 seed 参数。
"""
from __future__ import annotations

import json
import pathlib

import run as R

from .seedance import SeedanceCompiler, VOICE_TOTAL, media_uri, voice_uris
from .segments import checked

PROMPT_LIMIT = 25000
IMG_RATIO = (1 / 8, 8.0)        # 宽高比 ≤8:1
IMG_MIN_SIDE = 240              # 每边 ≥240 像素
IMG_MAX_BYTES = 20 * 1024 * 1024  # 单张 ≤30MB；Base64 会胀三分之一，原图超过 20MB 就转 JPEG


def resolution_of(meta: dict, spec: dict) -> str:
    """项目「出片分辨率」（480p / 720p / 1080p，小写，和 Seedance 共用一个设置）→ HappyWan 的写法（大写 P）。"""
    r = meta.get("seedance_resolution")
    r = r if r in spec.get("resolutions", ()) else spec["price"]["resolution"]
    return r.upper()


class HappyWanCompiler(SeedanceCompiler):
    """HappyWan / HappyWan Prime 共用；区别（模型 ID、单价）从注册表读。"""
    name = "happywan"

    def __init__(self, model: str = "happywan"):
        from . import registry
        self.model = registry.normalize(model) or "happywan"
        self.spec = registry.MODELS[self.model]
        self.seconds_range = tuple(self.spec["seconds"])

    def video_request(self, project_dir, scene, script, style_info, frame_info, voice_refs=None, preview=False,
                      style_name=None, segments=False):
        """→ (请求, 日志说明)。请求里：prompt、body（发给接口的请求体；preview 时素材写文件名，不编码）、model（模型 ID）、
        mode、duration、ratio、resolution、audios（参考音文件名）、preview_refs、warnings；segments=True 时另带 segments。
        出片：HappyWanClient.generate_video_full(out_path, **请求) 只用 body。"""
        from .seedance import _MODEL_ID_OVERRIDE
        if voice_refs is None:
            voice_refs = R.project_voice_refs(project_dir)
        mode, speakers = R.resolve_video_mode(scene, voice_refs)
        a = self.assets(project_dir, scene, script, frame_info, voice_refs, mode, speakers)
        style_name = R.style_key(style_name or R.project_style(project_dir))
        segs, warn = self.video_segments(scene, style_info, a["names"], a["audio_of"], a["notes"], style_name)
        prompt = segs.text()
        if len(prompt) > PROMPT_LIMIT:
            warn.append(f"提示词 {len(prompt)} 字，HappyWan 最多 {PROMPT_LIMIT} 字，超出部分会被截掉")
        lo, hi = self.seconds_range
        sec = min(hi, max(lo, int(scene.get("seconds") or 5)))
        try:
            meta = json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        model_id = _MODEL_ID_OVERRIDE.get(self.model) or self.spec["model_id"]
        res = resolution_of(meta, self.spec)
        if not a["images"]:
            warn.insert(0, "这一镜还没有分镜图，出视频会失败")

        def img(path):
            return path if preview else media_uri(path, "image", IMG_RATIO, IMG_MIN_SIDE, IMG_MAX_BYTES)
        media = []
        if mode == "keyframe":
            ratio, task = "adaptive", "auto"  # 图生视频：reference_task_type 必须 auto；比例跟首帧走
            for _, path in a["images"][:1]:
                media.append({"type": "first_frame", "url": img(path)})
        else:
            ratio, task = ("16:9" if meta.get("aspect") == "landscape" else "9:16"), "reference"
            for _, path in a["images"]:
                media.append({"type": "reference_image", "url": img(path)})
            if a["audios"]:
                urls = ([str(x) for x in a["audios"]] if preview else
                        voice_uris(a["audios"], pathlib.Path(project_dir) / "videos" / ".voice_refs_happywan",
                                   float(self.spec.get("max_audio_seconds") or VOICE_TOTAL)))
                for u in urls:
                    media.append({"type": "reference_audio", "url": u})
        body = {"model": model_id, "input": {"prompt": prompt, "media": media},
                "parameters": {"resolution": res, "ratio": ratio, "duration": sec, "audio": True, "watermark": False,
                               "reference_task_type": task}}
        label = (f"{self.spec['label']}·{'首帧' if mode == 'keyframe' else '全能参考'}"
                 + (f"，参考音：{'、'.join(a['names'].get(c, c) for c in a['audio_of'])}" if a["audio_of"] else "")
                 + f"，{len(a['images'])} 张图，{sec} 秒，{res}")
        IW = self.spec.get("ref_image_word", "图")
        req = {"prompt": prompt, "body": body, "model": model_id, "mode": mode, "duration": sec, "ratio": ratio,
               "resolution": res, "audios": [pathlib.Path(x).name for x in a["audios"]],
               "preview_refs": [{"label": f"{IW}{i}·{r}", "path": str(pth)} for i, (r, pth) in enumerate(a["images"], 1)],
               "warnings": warn}
        if segments:
            req["segments"] = checked(prompt, segs, "视频提示词")
        return req, label + (f"；⚠️ {'；'.join(warn)}" if warn else "")
