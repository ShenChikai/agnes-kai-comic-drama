# -*- coding: utf-8 -*-
"""异步视频接口客户端的公共部分（第四轮任务 2，2026-12-11；从 seedance_client.py 抽出来，Seedance 的行为不变）。

异步视频接口都是一个套路：提交任务拿任务号 → 隔一会儿查一次 → 成功了拿视频地址 → 下载。这里放共用的：
- _RPM：每分钟提交次数限制；slots：同时在跑的任务数（按 provider 各管各的，一个客户端一套）；
- download：临时文件 → ffprobe 能读出时长 → 原子替换（文件存在 = 完整成功）；
- generate_video_full：断电续跑（任务号写进 out_path 旁边的 .pending/，和 Agnes 共用 agnes_client 的 save_pending /
  load_pending；请求内容变了就不认旧任务）、提交、轮询、下载、清理任务号；
- 错误类：VideoAPIError（接口明确报错，重试没用）/ VideoAuthError（Key 不对、没开通）。

子类只写接口细节：submit(body) → 任务号、get(任务号) → 原始结果、parse(原始结果) → (状态, 视频地址, 错误说明)、
result_info(结果, body, 任务号) → 出片信息、submit_note(body) → 提交日志里的说明。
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


class VideoAPIError(RuntimeError):
    """接口明确报错（4xx 参数错误、任务失败 / 过期 / 取消）：重试也没用。"""


class VideoAuthError(VideoAPIError):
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


def probe_duration(path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        return round(float(out), 2) if out else None
    except Exception:
        return None


class AsyncVideoClient:
    """异步视频接口客户端基类。子类设 provider、label（日志里的名字）、Error / AuthError（各自的错误类），实现接口细节。"""
    provider = ""
    label = "视频接口"
    Error = VideoAPIError
    AuthError = VideoAuthError
    SUCCEEDED = "succeeded"
    FAILED = ("failed", "expired", "cancelled")

    def __init__(self, api_key: str, rpm: int, concurrency: int, session=None, poll_interval: float = 15,
                 poll_timeout: float = 40 * 60, log=print):
        self.api_key = api_key
        self.rpm = _RPM(rpm)
        self.slots = threading.Semaphore(concurrency)
        self.http = session or requests.Session()
        self.poll_interval, self.poll_timeout = poll_interval, poll_timeout
        self.log = log
        self.key_digest = _digest(api_key)

    # ---------------- 子类实现 ----------------
    def submit(self, body: dict) -> str:
        raise NotImplementedError

    def get(self, task_id: str) -> dict:
        raise NotImplementedError

    def parse(self, res: dict) -> tuple[str, str | None, str]:
        """原始查询结果 → (状态, 视频地址, 错误说明)。"""
        raise NotImplementedError

    def result_info(self, res: dict, body: dict, task_id: str) -> dict:
        raise NotImplementedError

    def submit_note(self, body: dict) -> str:
        return ""

    # ---------------- 共用 ----------------
    def poll(self, task_id: str) -> dict:
        t0 = time.time()
        last = None
        while time.time() - t0 < self.poll_timeout:
            res = self.get(task_id)
            st, _, err = self.parse(res)
            if st == self.SUCCEEDED:
                return res
            if st in self.FAILED:
                raise self.Error(f"{self.label} 任务 {st}：{err}".strip())
            if st != last:
                self.log(f"  ⏳ {self.label} 任务 {task_id}：{st}")
                last = st
            time.sleep(self.poll_interval)
        raise TimeoutError(f"{self.label} 任务 {task_id} 等了 {self.poll_timeout // 60} 分钟还没出来")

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

    def generate_video_full(self, out_path, body: dict, seconds=None, **_ignored) -> dict:
        """提交 → 轮询 → 下载。body 是编译器 video_request 组装好的接口请求体（不含 preview 用的字段）。
        返回出片信息（path、task_id、实际时长、模型 ID……），调用方写进出片记录。"""
        out_path = pathlib.Path(out_path)
        request = _digest(json.dumps(body, ensure_ascii=False, sort_keys=True))
        rec = load_pending(out_path, request)
        with self.slots:  # 同时在跑的任务数
            if rec:
                task_id = rec["video_id"]
                self.log(f"♻️ 接着等上次提交的 {self.label} 任务（{out_path.stem}，"
                         f"{(time.time() - rec['submitted_at']) / 60:.0f} 分钟前提交，task={task_id}）")
            else:
                self.log(f"📹 提交 {self.label} 任务（{self.submit_note(body)}）")
                task_id = self.submit(body)
                save_pending(out_path, task_id, task_id, self.key_digest, request)
                self.log(f"  task={task_id}")
            try:
                res = self.poll(task_id)
            except (self.Error, TimeoutError):
                pending_path(out_path).unlink(missing_ok=True)  # 任务失败 / 超时：下次重新提交
                raise
        _, url, _ = self.parse(res)
        if not url:
            pending_path(out_path).unlink(missing_ok=True)
            raise self.Error(f"任务成功但没返回视频地址：{res}")
        self.download(url, out_path)  # 下载失败时任务号留着，下次只重新下载（24 小时内）
        pending_path(out_path).unlink(missing_ok=True)
        return {"path": str(out_path), **self.result_info(res, body, task_id)}
