# -*- coding: utf-8 -*-
"""检查脚本的默认测试对象（剧名、项目 ID）放在本机的 scripts/checks/config.json 里，不进仓库。

    {"series": "<剧名>", "project": "<项目ID>", "review_project": "<项目ID>"}

命令行给了参数就用参数；没给又没有这个文件时，提示要传什么。
"""
from __future__ import annotations

import json
import pathlib

CFG = pathlib.Path(__file__).with_name("config.json")


def get(key: str) -> str:
    try:
        v = json.loads(CFG.read_text(encoding="utf-8")).get(key)
    except FileNotFoundError:
        v = None
    if not v:
        raise SystemExit(f"没给参数，{CFG} 里也没有「{key}」：命令行传进来，或者在这个文件里写上默认值")
    return v
