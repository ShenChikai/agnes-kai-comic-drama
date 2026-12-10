# -*- coding: utf-8 -*-
"""HappyWan（阿里云百炼，万相 4.0）视频客户端（第四轮任务 2，2026-12-11）：提交任务 → 轮询 → 下载。

只接官方百炼接口，不接第三方中转站。接口依据（2026-12-11 读，中文版为准，原文要点见 docs/给ClaudeCode的优化任务_第四轮.md 进度记录）：
- 地址：https://{WorkspaceId}.{region}.maas.aliyuncs.com（业务空间专属域名；**不支持 dashscope.aliyuncs.com**）。
  地域：cn-beijing（北京，默认）、ap-southeast-1（新加坡）、ap-northeast-1（东京）、eu-central-1（法兰克福）、
  us-east-1（弗吉尼亚）、cn-hongkong（香港）。模型、地址、API Key 必须同一个地域，跨地域会失败。
- 创建任务：POST /api/v1/services/aigc/video-generation/video-synthesis；请求头 Content-Type: application/json、
  Authorization: Bearer <Key>、X-DashScope-Async: enable（必须带，只支持异步；不带报 "does not support synchronous calls"）。
  返回 {output: {task_id, task_status}, request_id}；出错返回 {code, message, request_id}（如 InvalidApiKey）。
- 查询任务：GET /api/v1/tasks/{task_id} → output.task_status：PENDING / RUNNING / SUCCEEDED / FAILED / CANCELED / UNKNOWN
  （UNKNOWN = 任务不存在或过期；task_id 只能查 24 小时）。官方建议 15 秒查一次；查询接口默认 20 RPS。
  成功：output.video_url（24 小时有效，必须马上下载）；usage：duration、output_video_duration、SR、ratio、fps、video_count。
  失败：output.code / output.message（首帧和参考素材混用：InvalidParameter "The two modes are mutually exclusive…"）。
- 限流（RPM / 并发）文档没写，要在百炼控制台模型广场按地域看；这里先按每分钟 10 次提交、同时 2 个任务，可调。

断电续跑和 Seedance 一样（scripts/video_client_base.py）：提交后任务号写进出片暂存文件旁边的 .pending/，
服务重启后接着轮询，不重复提交；请求内容变了就不认旧任务。
"""
from __future__ import annotations

import json
import time

import requests

from video_client_base import AsyncVideoClient, VideoAPIError, VideoAuthError

POLL_INTERVAL = 15          # 秒；官方建议
POLL_TIMEOUT = 40 * 60      # 文档说一般几分钟；最长 45 秒的视频留足余量
SUBMIT_RETRIES = 3          # 429 / 5xx / 网络错误重试次数（指数退避）
DEFAULT_RPM = 10
DEFAULT_CONCURRENCY = 2
REGIONS = ("cn-beijing", "ap-southeast-1", "ap-northeast-1", "eu-central-1", "us-east-1", "cn-hongkong")
CREATE_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
TASK_PATH = "/api/v1/tasks/"


class HappyWanError(VideoAPIError):
    """接口明确报错（4xx 参数错误、任务 FAILED / CANCELED / UNKNOWN）：重试也没用。"""


class HappyWanAuthError(HappyWanError, VideoAuthError):
    """Key 不对、地域对不上或没开通（HTTP 401/403、InvalidApiKey）。"""


def base_url(workspace_id: str, region: str) -> str:
    """业务空间专属域名。不支持 dashscope.aliyuncs.com。"""
    return f"https://{workspace_id}.{region}.maas.aliyuncs.com"


class HappyWanClient(AsyncVideoClient):
    provider = "happywan"
    label = "HappyWan"
    Error = HappyWanError
    AuthError = HappyWanAuthError
    SUCCEEDED = "SUCCEEDED"
    FAILED = ("FAILED", "CANCELED", "UNKNOWN")

    def __init__(self, api_key: str, workspace_id: str, region: str = "cn-beijing", rpm: int = DEFAULT_RPM,
                 concurrency: int = DEFAULT_CONCURRENCY, session=None, poll_interval: float = POLL_INTERVAL,
                 poll_timeout: float = POLL_TIMEOUT, log=print):
        if not api_key:
            raise HappyWanAuthError("还没配 HappyWan（阿里云百炼）的 API Key（设置页填写）")
        if not workspace_id:
            raise HappyWanAuthError("还没配 HappyWan 的 Workspace ID（设置页填写，百炼控制台「业务空间」里能看到）")
        if region not in REGIONS:
            raise HappyWanAuthError(f"不认识的地域 {region}，只能是 {' / '.join(REGIONS)}")
        super().__init__(api_key, rpm, concurrency, session, poll_interval, poll_timeout, log)
        self.workspace_id, self.region = workspace_id, region
        self.base = base_url(workspace_id, region)

    # ---------------- HTTP ----------------
    def _headers(self, submit: bool) -> dict:
        h = {"Authorization": f"Bearer {self.api_key}"}
        if submit:
            h.update({"Content-Type": "application/json", "X-DashScope-Async": "enable"})
        return h

    def _call(self, method: str, url: str, body: dict | None = None) -> dict:
        last = None
        for attempt in range(SUBMIT_RETRIES + 1):
            try:
                r = self.http.request(method, url, headers=self._headers(body is not None),
                                      data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                                      timeout=120)
            except requests.RequestException as ex:
                last = ex
            else:
                if r.status_code in (401, 403) or _err_code(r) in ("InvalidApiKey", "AccessDenied"):
                    raise HappyWanAuthError(f"HTTP {r.status_code}：Key 不对、地域对不上或没开通这个模型：{_err_text(r)}")
                if r.status_code == 429 or r.status_code >= 500:
                    last = RuntimeError(f"HTTP {r.status_code}：{_err_text(r)}")
                elif r.status_code >= 400:
                    raise HappyWanError(f"HTTP {r.status_code}：{_err_text(r)}")
                else:
                    return r.json()
            if attempt < SUBMIT_RETRIES:
                time.sleep(min(60, 5 * 2 ** attempt))
        raise RuntimeError(f"HappyWan 接口重试 {SUBMIT_RETRIES} 次仍失败：{last}")

    def submit(self, body: dict) -> str:
        self.rpm.wait()
        res = self._call("POST", self.base + CREATE_PATH, body)
        tid = (res.get("output") or {}).get("task_id")
        if not tid:
            raise HappyWanError(f"提交成功但没返回任务号：{res}")
        return tid

    def get(self, task_id: str) -> dict:
        return self._call("GET", self.base + TASK_PATH + task_id)

    def parse(self, res: dict) -> tuple:
        out = res.get("output") or {}
        st = out.get("task_status")
        err = f"{out.get('code', '')} {out.get('message', '')}"
        if st == "UNKNOWN" and not out.get("code"):
            err = "任务不存在或已过期（任务号只能查 24 小时）"
        return st, out.get("video_url"), err

    def submit_note(self, body: dict) -> str:
        p = body.get("parameters") or {}
        kinds = [m.get("type") for m in (body.get("input") or {}).get("media") or []]
        return (f"{body.get('model')}，{p.get('duration')} 秒，{p.get('resolution')}，ratio={p.get('ratio')}，"
                f"素材 {len(kinds)} 份")

    def result_info(self, res: dict, body: dict, task_id: str) -> dict:
        usage = res.get("usage") or {}
        p = body.get("parameters") or {}
        sr = usage.get("SR")
        return {"task_id": task_id, "duration": usage.get("output_video_duration") or usage.get("duration"),
                "billed_seconds": usage.get("duration"),  # 计费秒数（有参考视频时是输入 + 输出；我们不传参考视频）
                "model_id": body.get("model"),
                "resolution": f"{sr}P" if sr else p.get("resolution"), "ratio": usage.get("ratio") or p.get("ratio"),
                "region": self.region}


def _err_code(r) -> str:
    try:
        return (r.json() or {}).get("code") or ""
    except Exception:
        return ""


def _err_text(r) -> str:
    try:
        e = r.json() or {}
        return f"{e.get('code', '')} {e.get('message', '')}".strip() or r.text[:300]
    except Exception:
        return r.text[:300]
