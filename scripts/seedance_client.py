# -*- coding: utf-8 -*-
"""Seedance 2.5 视频客户端（第二轮任务 3，2026-12-09）：提交任务 → 轮询 → 下载，和 agnes_client.AgnesClient.generate_video_full 同一个用法。

接口依据 BytePlus ModelArk 文档（2026-12-09 读）：
- 提交：POST {base}/contents/generations/tasks，Authorization: Bearer <Key>，body 见 compilers/seedance.py video_request；
- 查询：GET {base}/contents/generations/tasks/{id} → status: queued / running / succeeded / failed / expired / cancelled；
  成功时 content.video_url（24 小时有效、最多下载 100 次）、duration（整秒，向下取整）、usage.completion_tokens（计费 token）；
  失败时 error.code / error.message（首帧模式 ratio 不是 adaptive 之类的约束错误是异步报的：InvalidParameter.TaskTypeConstraint）。
- 限流：个人账号非 4K 每分钟最多 180 个任务、同时最多 3 个在跑（超了排队）；查询接口 20 QPS。
- base 地址：国际版 https://ark.ap-southeast.bytepluses.com/api/v3；国内火山方舟默认 https://ark.cn-beijing.volces.com/api/v3
  （TODO 核实：国内 2.5 的模型 ID 和国际版是否相同，设置页可以改）。

断电续跑：提交后把任务号写进 videos/.pending/<镜号>.json（和 Agnes 共用 agnes_client 的 save_pending / load_pending），
服务重启后接着轮询，不重复提交、不重复花钱；请求内容（提示词、素材）变了就不认旧任务。
公共部分（限速、下载校验、断电续跑、提交→轮询→下载）第四轮任务 2 起在 scripts/video_client_base.py，行为不变。
"""
from __future__ import annotations

import json
import time

import requests

from video_client_base import AsyncVideoClient, VideoAPIError, VideoAuthError, _RPM, probe_duration  # noqa: F401

POLL_INTERVAL = 15          # 秒；官方示例 30 秒一查，查询接口 20 QPS，15 秒足够宽松
POLL_TIMEOUT = 40 * 60      # 30 秒视频官方示例给 30 分钟，留点余量
SUBMIT_RETRIES = 3          # 429 / 5xx / 网络错误重试次数（指数退避）
DEFAULT_CONCURRENCY = 2     # 个人账号同时最多 3 个任务在跑，留一个给手动试


class SeedanceError(VideoAPIError):
    """接口明确报错（4xx 参数错误、任务 failed/expired）：重试也没用。"""


class SeedanceAuthError(SeedanceError, VideoAuthError):
    """Key 不对或没开通模型（HTTP 401/403）。"""


class SeedanceClient(AsyncVideoClient):
    provider = "seedance"
    label = "Seedance"
    Error = SeedanceError
    AuthError = SeedanceAuthError

    def __init__(self, api_key: str, base_url: str, model_ids: dict | None = None, rpm: int = 30,
                 concurrency: int = DEFAULT_CONCURRENCY, session=None, poll_interval: float = POLL_INTERVAL,
                 poll_timeout: float = POLL_TIMEOUT, log=print):
        if not api_key:
            raise SeedanceAuthError("还没配 Seedance 的 API Key（设置页填写）")
        super().__init__(api_key, rpm, concurrency, session, poll_interval, poll_timeout, log)
        self.base = base_url.rstrip("/")
        self.model_ids = model_ids or {}

    # ---------------- HTTP ----------------
    def _headers(self):
        return {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}

    def _call(self, method: str, url: str, body: dict | None = None) -> dict:
        last = None
        for attempt in range(SUBMIT_RETRIES + 1):
            try:
                r = self.http.request(method, url, headers=self._headers(),
                                      data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                                      timeout=120)
            except requests.RequestException as ex:
                last = ex
            else:
                if r.status_code in (401, 403):
                    raise SeedanceAuthError(f"HTTP {r.status_code}：Key 不对或没开通这个模型：{r.text[:300]}")
                if r.status_code == 429 or r.status_code >= 500:
                    last = RuntimeError(f"HTTP {r.status_code}：{r.text[:300]}")
                elif r.status_code >= 400:
                    raise SeedanceError(f"HTTP {r.status_code}：{_err_text(r)}")
                else:
                    return r.json()
            if attempt < SUBMIT_RETRIES:
                time.sleep(min(60, 5 * 2 ** attempt))
        raise RuntimeError(f"Seedance 接口重试 {SUBMIT_RETRIES} 次仍失败：{last}")

    def submit(self, body: dict) -> str:
        self.rpm.wait()
        res = self._call("POST", f"{self.base}/contents/generations/tasks", body)
        if not res.get("id"):
            raise SeedanceError(f"提交成功但没返回任务号：{res}")
        return res["id"]

    def get(self, task_id: str) -> dict:
        return self._call("GET", f"{self.base}/contents/generations/tasks/{task_id}")

    def parse(self, res: dict) -> tuple:
        err = res.get("error") or {}
        return res.get("status"), (res.get("content") or {}).get("video_url"), f"{err.get('code', '')} {err.get('message', '')}"

    def submit_note(self, body: dict) -> str:
        return (f"{body.get('model')}，{body.get('duration')} 秒，"
                f"ratio={body.get('ratio')}，素材 {len(body.get('content', [])) - 1} 份")

    def result_info(self, res: dict, body: dict, task_id: str) -> dict:
        usage = res.get("usage") or {}
        return {"task_id": task_id, "duration": res.get("duration"),
                "tokens": usage.get("completion_tokens"), "model_id": res.get("model") or body.get("model"),
                "resolution": res.get("resolution"), "ratio": res.get("ratio")}


def _err_text(r) -> str:
    try:
        e = r.json().get("error") or {}
        return f"{e.get('code', '')} {e.get('message', '')}".strip() or r.text[:300]
    except Exception:
        return r.text[:300]
