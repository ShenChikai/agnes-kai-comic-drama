# -*- coding: utf-8 -*-
"""模型编译层（任务阶段 5）：镜头稿 / script.json 的镜头是统一的中间表示，每个视频模型一个 compiler。

    compilers.get("agnes" | "seedance")          → compiler 实例
    compilers.for_scene(project_dir, scene)       → 这一镜用的 compiler：scene["video_model"] > 项目 meta.video_model > agnes
    compiler.video_request(...)                   → (请求参数, 日志说明)；preview=True 时只组装不编码，给网页看和算指纹

分镜图一律由 agnes-image 出（compilers.agnes.build_storyboard_prompt），视频按镜头选模型。
「镜头」（叙事单位）和「生成单元」（一次请求）分开：见 compilers/units.py，默认一镜一单元。
"""
from __future__ import annotations

import json
import pathlib

MODELS = ("agnes", "seedance")


def get(model: str):
    model = (model or "agnes").lower()
    if model == "seedance":
        from .seedance import SeedanceCompiler
        return SeedanceCompiler()
    from .agnes import AgnesCompiler
    return AgnesCompiler()


def model_of(project_dir: pathlib.Path, scene: dict) -> str:
    m = scene.get("video_model")
    if not m:
        try:
            m = json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8")).get("video_model")
        except Exception:
            m = None
    m = (m or "agnes").lower()
    return m if m in MODELS else "agnes"


def for_scene(project_dir: pathlib.Path, scene: dict):
    return get(model_of(project_dir, scene))
