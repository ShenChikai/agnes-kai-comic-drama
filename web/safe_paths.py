# -*- coding: utf-8 -*-
"""拼进文件路径的参数统一校验（第二轮任务 1.5，2026-12-09）。

README 里有部署到服务器、监听 0.0.0.0 的写法，局域网/公网上的人能直接调接口，所以镜号、项目 ID、文件名这些
会拼进路径的参数都要校验，不能让「..」「C:\\」「/etc/…」溜进去：

- URL 里的参数（Flask view_args）在 before_request 里统一查：<sid> 只能是 S + 数字，<project_id>/<pid>/<job_id>
  只能是字母数字下划线连字符（不能有点和斜杠），<cid>/<xid> 只能是 C/X + 数字；不合格直接 400，不进视图函数。
- 请求体里的镜号用 valid_sid() 查；文件名用 safe_name() 只取最后一段；拼好的路径用 inside() 确认还在预期目录里
  （不用 str.startswith：「/a/proj」会把「/a/proj2」也当成自己里面的）。
"""
from __future__ import annotations

import pathlib
import re

from flask import jsonify, request

SID_RE = re.compile(r"S\d{1,4}")
ID_RE = re.compile(r"[\w\-]{1,120}")  # 项目 ID：pojin_ep01、project_1795890535、doudou_ep01；任务 ID 是 项目ID_类型_随机串
CID_RE = re.compile(r"[CX]\d{1,4}")

VIEW_ARG_RULES = {
    "sid": (SID_RE, "镜号格式不对（只能是 S01 这样）"),
    "project_id": (ID_RE, "项目 ID 格式不对"),
    "pid": (ID_RE, "项目 ID 格式不对"),
    "job_id": (ID_RE, "任务 ID 格式不对"),
    "cid": (CID_RE, "角色 ID 格式不对"),
    "xid": (CID_RE, "群演 ID 格式不对"),
    "tid": (ID_RE, "视频版本 ID 格式不对"),  # 第三轮任务 2：videos/_takes/<镜号>/<版本>.mp4
}


def valid_sid(x) -> bool:
    return isinstance(x, str) and bool(SID_RE.fullmatch(x))


def valid_id(x) -> bool:
    return isinstance(x, str) and bool(ID_RE.fullmatch(x)) and x not in (".", "..")


def safe_name(name) -> str | None:
    """文件名只取最后一段；空、「.」「..」返回 None。"""
    if not isinstance(name, str) or not name:
        return None
    n = pathlib.PurePath(name.replace("\\", "/")).name
    return n if n and n not in (".", "..") else None


def inside(base: pathlib.Path, path: pathlib.Path) -> bool:
    """path 解析后是否在 base 目录里面（含 base 本身）。"""
    try:
        pathlib.Path(path).resolve().relative_to(pathlib.Path(base).resolve())
        return True
    except ValueError:
        return False


def install(app) -> None:
    @app.before_request
    def _check_view_args():
        va = request.view_args or {}
        for k, v in va.items():
            rule = VIEW_ARG_RULES.get(k)
            if rule and not (isinstance(v, str) and rule[0].fullmatch(v) and v not in (".", "..")):
                return jsonify({"error": rule[1]}), 400
        return None
