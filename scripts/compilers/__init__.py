# -*- coding: utf-8 -*-
"""模型编译层（任务阶段 5）：镜头稿 / script.json 的镜头是统一的中间表示，每个视频模型一个 compiler。

    compilers.get("agnes" | "seedance" | "seedance-flash")  → compiler 实例（模型列表见 registry.py）
    compilers.for_scene(project_dir, scene)       → 这一镜用的 compiler：scene["video_model"] > 项目 meta.video_model > agnes
    compiler.video_request(...)                   → (请求参数, 日志说明)；preview=True 时只组装不编码，给网页看和算指纹

分镜图一律由 agnes-image 出（compilers.agnes.build_storyboard_prompt），视频按镜头选模型。
「镜头」（叙事单位）和「生成单元」（一次请求）分开：见 compilers/units.py，默认一镜一单元。
第二轮任务 2（2026-12-09）：模型列表改成注册表（registry.py），这里不再写死模型名。
"""
from __future__ import annotations

import json
import pathlib

from . import registry

MODELS = tuple(registry.MODELS)


def get(model: str):
    key = registry.normalize(model) or registry.DEFAULT
    comp = registry.MODELS[key]["compiler"]
    if comp == "seedance":
        from .seedance import SeedanceCompiler
        return SeedanceCompiler(key)
    from .agnes import AgnesCompiler
    return AgnesCompiler()


def project_model(project_dir: pathlib.Path) -> str:
    """项目级视频模型：meta.video_model（网页下拉框或圣经「视频模型」写入）> agnes。"""
    try:
        m = json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8")).get("video_model")
    except Exception:
        m = None
    return registry.normalize(m) or registry.DEFAULT


def model_of(project_dir: pathlib.Path, scene: dict) -> str:
    """这一镜用的模型（注册表的键）：镜头级 > 项目级 > agnes。"""
    return registry.normalize(scene.get("video_model")) or project_model(project_dir)


def for_scene(project_dir: pathlib.Path, scene: dict):
    return get(model_of(project_dir, scene))
