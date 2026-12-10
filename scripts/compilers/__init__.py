# -*- coding: utf-8 -*-
"""模型编译层（任务阶段 5）：镜头稿 / script.json 的镜头是统一的中间表示，每个视频模型一个 compiler。

    compilers.get("agnes" | "seedance" | "seedance-flash")  → compiler 实例（模型列表见 registry.py）
    compilers.for_scene(project_dir, scene)       → 这一镜用的 compiler：scene["video_model"] > 项目 meta.video_model > agnes
    compiler.video_request(...)                   → (请求参数, 日志说明)；preview=True 时只组装不编码，给网页看和算指纹

出图模型和视频模型分开选（第四轮任务 1，2026-12-11）：
    compilers.image_get("agnes-image")              → 出图编译器（分镜提示词、参考图名额、出图尺寸、出图调用）
    compilers.image_for_scene(project_dir, scene)   → 这一镜用的出图编译器：scene["image_model"] > 项目 meta.image_model > agnes-image
    compilers.card_image_model(project_dir)         → 角色卡、道具卡、场景卡用的出图模型（系列剧 = 圣经「出图模型」，不跟每镜走）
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
    if comp == "happywan":  # 阿里云百炼 HappyWan（第四轮任务 2）
        from .happywan import HappyWanCompiler
        return HappyWanCompiler(key)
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


# ---------------- 出图模型（第四轮任务 1） ----------------

def image_get(model: str | None = None):
    key = registry.image_normalize(model) or registry.DEFAULT_IMAGE
    comp = registry.IMAGE_MODELS[key]["compiler"]
    if comp == "agnes-image":
        from .agnes_image import AgnesImageCompiler
        return AgnesImageCompiler(key)
    raise ValueError(f"出图模型 {key} 没有编译器：{comp}")


def _meta(project_dir) -> dict:
    try:
        return json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def project_image_model(project_dir: pathlib.Path) -> str:
    """项目级出图模型：meta.image_model（网页下拉框或圣经「出图模型」写入）> agnes-image。"""
    return registry.image_normalize(_meta(project_dir).get("image_model")) or registry.DEFAULT_IMAGE


def image_model_of(project_dir: pathlib.Path, scene: dict) -> str:
    """这一镜用的出图模型：镜头级 > 项目级 > agnes-image。"""
    return registry.image_normalize(scene.get("image_model")) or project_image_model(project_dir)


def image_for_scene(project_dir: pathlib.Path, scene: dict):
    return image_get(image_model_of(project_dir, scene))


def card_image_model(project_dir: pathlib.Path | None = None, series_cfg: dict | None = None) -> str:
    """角色卡、道具卡、场景卡用的出图模型：系列剧按圣经「出图模型」（series_cfg 或项目所属系列的圣经），
    不是系列剧的项目按项目级出图模型。"""
    if series_cfg is not None:
        return registry.image_normalize(series_cfg.get("image_model")) or registry.DEFAULT_IMAGE
    meta = _meta(project_dir) if project_dir else {}
    src = meta.get("source")
    if meta.get("series") and src and pathlib.Path(src).parent.parent.is_dir():
        try:
            import series as series_mod
            cfg, _ = series_mod.load_series(pathlib.Path(src).parent.parent)
            return registry.image_normalize(cfg.get("image_model")) or registry.DEFAULT_IMAGE
        except (Exception, SystemExit):
            pass
    return project_image_model(project_dir) if project_dir else registry.DEFAULT_IMAGE
