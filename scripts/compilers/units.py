# -*- coding: utf-8 -*-
"""「镜头」（叙事单位）和「生成单元」（一次请求）分开（任务阶段 5，先做数据结构和开关，不接生成）。

默认一镜一个生成单元（和现在一样）。项目 meta.merge_units = true 时，满足下面条件的相邻镜头合成一个多镜头请求：
- 都用 seedance（Agnes 一次只出一个镜头，不合并）；
- 同一地点（place_of），后一镜的 link 是「反应」或「视线」（对话的正反打、看与被看）；
- 合计秒数 ≤ MAX_UNIT_SECONDS，镜头数 ≤ MAX_UNIT_SHOTS。
合并后的提示词由 SeedanceCompiler.unit_prompt 编译（「镜头1（0–5 秒）……切镜到 镜头2……」，2.5 官方的多镜头写法）。
TODO：生成单元出来的一条视频怎么按镜头切回去（剪辑器按秒切）、指纹怎么记，接入 Seedance 时再做。
"""
from __future__ import annotations

import json
import pathlib

from . import model_of, registry

MERGE_LINKS = ("反应", "视线")
MAX_UNIT_SECONDS = 15  # 默认上限：注册表 unit_seconds（15）；项目 meta.unit_max_seconds 可以放到 30（接口上限，第二轮任务 3.5）
UNIT_SECONDS_CAP = 30  # Seedance 2.5 接口：单次 4–30 秒（BytePlus 文档）


def max_unit_seconds(project_dir: pathlib.Path, model: str) -> int:
    """生成单元的秒数上限：meta.unit_max_seconds（4–30）> 注册表里这个模型的 unit_seconds。单镜仍按注册表 seconds（4–15）。"""
    try:
        v = int(json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8")).get("unit_max_seconds") or 0)
    except Exception:
        v = 0
    return max(4, min(UNIT_SECONDS_CAP, v)) if v else registry.MODELS[model]["unit_seconds"]
MAX_UNIT_SHOTS = 4


def _place(s: dict) -> str:
    import continuity
    return continuity.place_of(s)


def plan_units(project_dir: pathlib.Path, script: dict, merge: bool | None = None) -> list[dict]:
    """→ [{id, shots: [镜号], model, seconds, merged: bool}]。merge 为 None 时读 meta.merge_units。"""
    if merge is None:
        try:
            merge = bool(json.loads((pathlib.Path(project_dir) / "meta.json").read_text(encoding="utf-8")).get("merge_units"))
        except Exception:
            merge = False
    units: list[dict] = []
    prev = None
    for s in script.get("scenes", []):
        m = model_of(project_dir, s)
        sec = int(s.get("seconds") or 5)
        link = (s.get("link") or "").split("|")[0].strip()
        if (merge and prev is not None and units and registry.family(m) == "seedance" and units[-1]["model"] == m
                and _place(prev) == _place(s) and link in MERGE_LINKS
                and units[-1]["seconds"] + sec <= max_unit_seconds(project_dir, m) and len(units[-1]["shots"]) < MAX_UNIT_SHOTS):
            units[-1]["shots"].append(s["id"])
            units[-1]["seconds"] += sec
            units[-1]["merged"] = True
        else:
            units.append({"id": f"U{len(units) + 1:02d}", "shots": [s["id"]], "model": m, "seconds": sec, "merged": False})
        prev = s
    return units
