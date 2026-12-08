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
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import threading
import time
import uuid

import requests

from agnes_client import _digest, load_pending, pending_path, save_pending

POLL_INTERVAL = 15          # 秒；官方示例 30 秒一查，查询接口 20 QPS，15 秒足够宽松
POLL_TIMEOUT = 40 * 60      # 30 秒视频官方示例给 30 分钟，留点余量
SUBMIT_RETRIES = 3          # 429 / 5xx / 网络错误重试次数（指数退避）
DEFAULT_CONCURRENCY = 2     # 个人账号同时最多 3 个任务在跑，留一个给手动试


class SeedanceError(RuntimeError):
    """接口明确报错（4xx 参数错误、任务 failed/expired）：重试也没用。"""


class SeedanceAuthError(SeedanceError):
    """Key 不对或没开通模型（HTTP 401/403）。"""


class _RPM:
    """每分钟请求数限制（只管提交任务）。"""

    def __init__(self, rpm: int):
        self.gap = 60.0 / max(1, rpm)
        self.last = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.time()
            if now - self.last < self.gap:
                time.sleep(self.gap - (now - self.last))
            self.last = time.time()


class SeedanceClient:
    provider = "seedance"

    def __init__(self, api_key: str, base_url: str, model_ids: dict | None = None, rpm: int = 30,
                 concurrency: int = DEFAULT_CONCURRENCY, session=None, poll_interval: float = POLL_INTERVAL,
                 poll_timeout: float = POLL_TIMEOUT, log=print):
        if not api_key:
            raise SeedanceAuthError("还没配 Seedance 的 API Key（设置页填写）")
        self.api_key = api_key
        self.base = base_url.rstrip("/")
        self.model_ids = model_ids or {}
        self.rpm = _RPM(rpm)
        self.slots = threading.Semaphore(concurrency)
        self.http = session or requests.Session()
        self.poll_interval, self.poll_timeout = poll_interval, poll_timeout
        self.log = log
        self.key_digest = _digest(api_key)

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

    def poll(self, task_id: str) -> dict:
        t0 = time.time()
        last = None
        while time.time() - t0 < self.poll_timeout:
            res = self.get(task_id)
            st = res.get("status")
            if st == "succeeded":
                return res
            if st in ("failed", "expired", "cancelled"):
                err = res.get("error") or {}
                raise SeedanceError(f"Seedance 任务 {st}：{err.get('code', '')} {err.get('message', '')}".strip())
            if st != last:
                self.log(f"  ⏳ Seedance 任务 {task_id}：{st}")
                last = st
            time.sleep(self.poll_interval)
        raise TimeoutError(f"Seedance 任务 {task_id} 等了 {self.poll_timeout // 60} 分钟还没出来")

    def download(self, url: str, out_path: pathlib.Path) -> pathlib.Path:
        """临时文件 → ffprobe 能读出时长 → 原子替换（和 Agnes 一样：文件存在 = 完整成功）。"""
        out_path = pathlib.Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        last = None
        for _ in range(3):
            tmp = out_path.with_name(f".{out_path.stem}.{uuid.uuid4().hex[:8]}.part.mp4")
            try:
                with self.http.get(url, stream=True, timeout=300) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                if probe_duration(tmp) is None:
                    raise RuntimeError("下载的视频读不出时长（文件不完整）")
                tmp.replace(out_path)
                return out_path
            except Exception as ex:  # noqa: BLE001
                last = ex
                tmp.unlink(missing_ok=True)
                time.sleep(3)
        raise RuntimeError(f"视频下载失败：{last}")

    # ---------------- 一站式 ----------------
    def generate_video_full(self, out_path, body: dict, seconds=None, **_ignored) -> dict:
        """提交 → 轮询 → 下载。body 是 SeedanceCompiler.video_request 组装好的接口请求体（不含 preview 用的字段）。
        返回 {path, task_id, duration, tokens, model_id}，调用方写进出片记录。"""
        out_path = pathlib.Path(out_path)
        request = _digest(json.dumps(body, ensure_ascii=False, sort_keys=True))
        rec = load_pending(out_path, request)
        with self.slots:  # 同时在跑的任务数（个人账号上限 3）
            if rec:
                task_id = rec["video_id"]
                self.log(f"♻️ 接着等上次提交的 Seedance 任务（{out_path.stem}，"
                         f"{(time.time() - rec['submitted_at']) / 60:.0f} 分钟前提交，task={task_id}）")
            else:
                self.log(f"📹 提交 Seedance 任务（{body.get('model')}，{body.get('duration')} 秒，"
                         f"ratio={body.get('ratio')}，素材 {len(body.get('content', [])) - 1} 份）")
                task_id = self.submit(body)
                save_pending(out_path, task_id, task_id, self.key_digest, request)
                self.log(f"  task={task_id}")
            try:
                res = self.poll(task_id)
            except (SeedanceError, TimeoutError):
                pending_path(out_path).unlink(missing_ok=True)  # 任务失败 / 超时：下次重新提交
                raise
        url = (res.get("content") or {}).get("video_url")
        if not url:
            pending_path(out_path).unlink(missing_ok=True)
            raise SeedanceError(f"任务成功但没返回视频地址：{res}")
        self.download(url, out_path)  # 下载失败时任务号留着，下次只重新下载（24 小时内）
        pending_path(out_path).unlink(missing_ok=True)
        usage = res.get("usage") or {}
        return {"path": str(out_path), "task_id": task_id, "duration": res.get("duration"),
                "tokens": usage.get("completion_tokens"), "model_id": res.get("model") or body.get("model"),
                "resolution": res.get("resolution"), "ratio": res.get("ratio")}


def _err_text(r) -> str:
    try:
        e = r.json().get("error") or {}
        return f"{e.get('code', '')} {e.get('message', '')}".strip() or r.text[:300]
    except Exception:
        return r.text[:300]


def probe_duration(path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        return round(float(out), 2) if out else None
    except Exception:
        return None
