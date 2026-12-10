#!/usr/bin/env python3
"""
Agnes AI API 客户端
支持：文本生成、图像生成（文生图/图生图）、视频生成（文生视频/图生视频/关键帧动画）

兼容 OpenAI 格式的 Agnes API：
  - Chat: POST /v1/chat/completions
  - Image: POST /v1/images/generations
  - Video: POST /v1/videos, GET /agnesapi?video_id=<ID>

环境变量：AGNES_API_KEY
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import time
import requests


BASE_URL = "https://apihub.agnes-ai.com/v1"
TIMEOUT_CHAT = 600  # 剧本生成等长输出需要更长超时（18 镜精细剧本约 1 万+ 字 JSON，非流式需等整段生成完）
TIMEOUT_IMAGE = 180  # 图像生成可能较慢
TIMEOUT_VIDEO_SUBMIT = 180
TIMEOUT_VIDEO_POLL = 20
POLL_INTERVAL = 10  # 秒（免费 20 RPM，串行轮询每分钟 6 次）
POLL_TIMEOUT = 1800  # 30 分钟（实测免费队列排队可超过 5 分钟）
DEFAULT_VIDEO_MODEL = "agnes-video-2.5-flash"  # agnes-video-v2.0 已下线；2.5-flash 限时免费，仅支持 720P
VIDEO_SUBMIT_RETRY_WINDOW = 1800  # 提交遇到队列满(503)/限流(429)时最多重试 30 分钟
# 提交被拒（503 video_queue_full）时的重试频率（次/分钟），可用环境变量 AGNES_VIDEO_SUBMIT_RPM 覆盖。
# 实测（2026-11-29）：被拒的提交不触发限流（~50 次/分无 429、无限流响应头），重试越勤越容易抢到空位；
# 状态查询另有独立限流（"too many video status queries"，Retry-After 2s），不受此参数影响。
VIDEO_SUBMIT_RPM = max(1.0, float(os.environ.get("AGNES_VIDEO_SUBMIT_RPM", "6")))
VIDEO_SUBMIT_RETRY_WAIT = round(60 / VIDEO_SUBMIT_RPM, 1)


def _verify_image(path: pathlib.Path) -> None:
    """校验图片文件可完整解码；损坏则抛异常。无 Pillow 时只做最基本的非空检查。"""
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError(f"图片文件为空：{path}")
    try:
        from PIL import Image
    except ImportError:
        return
    with Image.open(path) as im:
        im.load()


def download_image(url: str, out_path: str | pathlib.Path, retries: int = 3) -> pathlib.Path:
    """下载图片：先写到唯一的临时文件 → 校验可解码 → 原子替换为目标文件。

    避免两个任务同时写同一文件导致内容交错损坏（曾导致 C1_full.png 损坏、
    所有含该角色的分镜退化为无参考图生成）。校验失败自动重下。
    """
    import uuid
    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    last_err = None
    for attempt in range(retries):
        tmp = out.with_name(f".{out.stem}.{uuid.uuid4().hex[:8]}.part")
        try:
            r = requests.get(url, stream=True, timeout=120)
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(8192):
                    f.write(chunk)
            _verify_image(tmp)
            os.replace(tmp, out)
            return out
        except Exception as e:
            last_err = e
            tmp.unlink(missing_ok=True)
            if attempt < retries - 1:
                print(f"  ⚠️ 图片下载/校验失败（{attempt+1}/{retries}）：{e}，重试...")
                time.sleep(3)
    raise RuntimeError(f"图片下载 {retries} 次均失败：{last_err}")


# ---------- 断点续跑：视频任务号落盘 ----------
# 提交成功后把 video_id 写到 <成片目录>/.pending/<镜号>.json，下载成功才删。server 重启、断电、崩溃后
# 再出同一镜时接着轮询原任务，不重新排队。
PENDING_MAX_AGE = 6 * 3600  # 超过这个时间的任务号不再认（实测 Agnes 服务端任务记录约 6~9h 后即 404，12h 太宽）


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def pending_path(out_path: str | pathlib.Path) -> pathlib.Path:
    out = pathlib.Path(out_path)
    return out.parent / ".pending" / f"{out.stem}.json"


def save_pending(out_path, video_id: str, task_id: str, key: str, request: str | None) -> None:
    """key 是提交用的 Key 的摘要（不是 Key 本身）：查任务要用同一个 Key。
    request 是请求内容摘要，剧本、分镜、参考音改过就不认旧任务；None 表示不校验。"""
    f = pending_path(out_path)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"video_id": video_id, "task_id": task_id, "key": key,
                               "request": request, "submitted_at": time.time()}), encoding="utf-8")
    os.replace(tmp, f)


def load_pending(out_path, request: str) -> dict | None:
    f = pending_path(out_path)
    try:
        rec = json.loads(f.read_text(encoding="utf-8"))
        fresh = time.time() - float(rec["submitted_at"]) < PENDING_MAX_AGE
        if rec["video_id"] and fresh and rec.get("request") in (None, request):
            return rec
    except (OSError, ValueError, KeyError, TypeError):
        return None
    f.unlink(missing_ok=True)  # 过期，或请求内容变了
    return None


class AgnesClient:
    _by_key: dict = {}  # Key 摘要 → 客户端，续跑时找回提交任务用的那个 Key

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("AGNES_API_KEY", "")
        if not self.api_key:
            raise RuntimeError(
                "缺少 AGNES_API_KEY 环境变量。\n"
                "请设置：export AGNES_API_KEY='your_key_here'\n"
                "或在 OpenClaw config 中配置 skills.entries.agnes-comic-drama.env.AGNES_API_KEY"
            )
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        self.base_url = BASE_URL
        self.key_digest = _digest(self.api_key)
        AgnesClient._by_key[self.key_digest] = self

    # ===================== Chat =====================

    def chat(
        self,
        messages: list[dict],
        model: str = "agnes-3.0-flash",  # agnes-2.0-flash 已下线
        temperature: float = 0.8,
        max_tokens: int = 8192,
        enable_thinking: bool | None = None,
        retries: int = 3,
    ) -> str:
        """调用 agnes-2.0-flash 生成文本，返回 content 字符串。含重试逻辑。

        enable_thinking:
          - None（默认）：不传 chat_template_kwargs，沿用模型默认行为；
          - True / False：显式开启 / 关闭思考模式。
        """
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if enable_thinking is not None:
            body["chat_template_kwargs"] = {"enable_thinking": enable_thinking}

        last_err = None
        for attempt in range(retries):
            try:
                resp = requests.post(
                    f"{self.base_url}/chat/completions",
                    headers=self.headers,
                    json=body,
                    timeout=TIMEOUT_CHAT,
                )
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]
            except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError) as e:
                last_err = e
                wait = 10 * (attempt + 1)
                print(f"  ⚠️ Chat 请求超时/连接失败，{wait}s 后重试（{attempt+1}/{retries}）...")
                time.sleep(wait)
        raise RuntimeError(f"Chat 请求 {retries} 次均失败: {last_err}")

    # ===================== Image =====================

    def generate_image(
        self,
        prompt: str,
        size: str = "1024x1792",
        model: str = "agnes-image-2.1-flash",
        reference_images: list[str] | None = None,
        response_format: str = "url",  # "url" or "b64_json"
        retries: int = 3,
    ) -> str:
        """
        文生图 / 图生图。返回图片 URL 或 Base64 字符串。

        reference_images: 图片 URL 列表（最多 4 张）
            ⚠️ 必须放在 extra_body.image 中，不能放顶层！
        response_format: "url" | "b64_json"
            ⚠️ 必须放在 extra_body 中，放根级会 400！
        """
        # 构建请求体
        body: dict = {
            "model": model,
            "prompt": prompt,
            "size": size,
        }

        # 图生图：image 必须放在 extra_body 中
        extra_body: dict = {}
        if reference_images:
            # 支持本地文件路径 → data URI 自动转换，并自动压缩到上限内（保留角色一致性）
            # 限制总大小：单张 ≤ 800KB，总计 ≤ 1.5MB（避免 413/400）；多张参考图时按张数分摊压缩目标，
            # 保证每个出场角色的参考图都能放进去。
            MAX_SINGLE = 800 * 1024
            MAX_TOTAL = 1500 * 1024
            per_ref = min(750 * 1024, (MAX_TOTAL - 50 * 1024) // len(reference_images))
            # 下面的上限按 base64 payload 算，比原始字节大 4/3，所以压缩目标取 3/4
            # （以前直接按 per_ref 压原始字节，压完 700KB 的图 base64 后 930KB，超过 MAX_SINGLE 直接失败）
            urls = [self._fit_reference_image(self._to_data_uri_or_url(img), max_bytes=per_ref * 3 // 4)
                    for img in reference_images]
            filtered = []
            total = 0
            for img, u in zip(reference_images, urls):
                # 计算 data URI 中 payload 的实际字节数（兼容 png/jpeg 前缀）
                prefix_len = u.find(",") + 1 if u.startswith("data:") else 0
                size = len(u) - prefix_len
                # 参考图放不进去时直接失败，不再静默退化为文生图（否则会生成出错误的角色）
                if size > MAX_SINGLE or total + size > MAX_TOTAL:
                    raise RuntimeError(
                        f"参考图压缩后仍超上限（{size // 1024}KB，累计 {(total + size) // 1024}KB）：{str(img)[:120]}。"
                        "为避免生成错误的角色，已中止本次生图。")
                filtered.append(u)
                total += size
            extra_body["image"] = filtered

        # response_format 必须放在 extra_body 中
        if response_format == "b64_json":
            body["return_base64"] = True  # 文生图 Base64 用这个
        else:
            extra_body["response_format"] = "url"

        if extra_body:
            body["extra_body"] = extra_body

        last_err = None
        for attempt in range(retries):
            try:
                resp = requests.post(
                    f"{self.base_url}/images/generations",
                    headers=self.headers,
                    json=body,
                    timeout=TIMEOUT_IMAGE,
                )
                if resp.status_code == 413:
                    # 请求体过大，减少参考图后重试
                    if extra_body.get("image") and len(extra_body["image"]) > 1:
                        extra_body["image"] = [extra_body["image"][0]]
                        print(f"  ⚠️ 请求过大，仅保留第一张参考图重试...")
                        continue
                if resp.status_code in (400, 429, 500, 502, 503):
                    err_body = resp.text[:300]
                    last_err = RuntimeError(f"HTTP {resp.status_code}: {err_body}")
                    if attempt < retries - 1:
                        wait = 10 * (attempt + 1)
                        print(f"  ⚠️ Image API {resp.status_code}，{wait}s 后重试（{attempt+1}/{retries}）...")
                        time.sleep(wait)
                        continue
                    raise last_err
                resp.raise_for_status()
                break
            except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError) as e:
                last_err = e
                if attempt < retries - 1:
                    print(f"  ⚠️ Image 请求超时，10s 后重试（{attempt+1}/{retries}）...")
                    time.sleep(10)
                else:
                    raise RuntimeError(f"Image 请求 {retries} 次均失败: {last_err}")
        data = resp.json()

        # 解析响应
        if response_format == "url":
            url = data.get("data", [{}])[0].get("url", "")
            if not url:
                raise RuntimeError(f"图像生成未返回 URL：{data}")
            return url
        else:
            b64 = data.get("data", [{}])[0].get("b64_json", "")
            if not b64:
                raise RuntimeError(f"图像生成未返回 Base64：{data}")
            return b64

    def generate_image_to_file(
        self,
        prompt: str,
        out_path: str | pathlib.Path,
        size: str = "1024x1792",
        reference_images: list[str] | None = None,
        response_format: str = "url",
        model: str = "agnes-image-2.1-flash",
    ) -> pathlib.Path:
        """生成图片并保存到本地文件。model：出图模型 ID（第四轮任务 1 起由出图编译器传，默认值不变）。"""
        out = pathlib.Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        result = self.generate_image(
            prompt=prompt,
            size=size,
            model=model,
            reference_images=reference_images,
            response_format=response_format,
        )

        if response_format == "url":
            # 下载图片（临时文件 + 校验 + 原子替换）
            download_image(result, out)
        else:
            # Base64 解码保存
            img_data = base64.b64decode(result)
            out.write_bytes(img_data)

        return out

    # ===================== Video =====================

    def submit_video(
        self,
        prompt: str,
        model: str = DEFAULT_VIDEO_MODEL,
        first_frame: str | None = None,      # 首帧图片：公网 URL 或 data:image/...;base64（不支持本地路径）
        last_frame: str | None = None,       # 尾帧图片 URL（可选）
        mode: str = "keyframe",              # 2.5 版：text / keyframe / reference
        seconds: str | int = "5",            # "4"–"12"
        size: str = "720P",                  # 2.5-flash 仅支持 720P；画幅跟随首帧图片（keyframe 模式不可设 aspect_ratio）
        seed: int | None = None,
        retry_window_s: int = VIDEO_SUBMIT_RETRY_WINDOW,
        images: list[str] | None = None,     # reference 模式：参考图（提示词里叫 <Picture N>），Flash 最多 5 张
        audios: list[str] | None = None,     # reference 模式：参考音频（<Audio N>），最多 3 段、合计 2–12s；URL 或 data URI 都行
        aspect_ratio: str | None = None,     # reference 模式：16:9 / 9:16 等（keyframe 模式画幅跟首帧走，不能传）
    ) -> tuple[str, str]:
        """
        提交视频生成任务（Agnes Video 2.5 接口格式）。
        返回 (task_id, video_id)。
        ⚠️ 查询时请用 video_id，不要用 task_id！
        队列满(503)/限流(429)/5xx 时等待后自动重试；400 等参数错误直接抛出（带服务端原文）。
        """
        if mode == "reference" and not (images or audios):
            raise RuntimeError("reference 模式至少需要一张参考图或一段参考音频")
        for name, url in (("first_frame", first_frame), ("last_frame", last_frame)):
            # data:image/ 的 base64 也收：服务器接受（2026-12-07 实测，首帧和传入的图一致），分镜清晰化后的本地合成图靠它
            if url and not url.startswith(("http://", "https://", "data:image/")):
                raise RuntimeError(
                    f"{name} 必须是公网可访问的图片 URL 或 data:image base64，收到的是本地路径：{url[:120]}。"
                    "请检查 storyboard/manifest.json 中该镜头是否有 url 字段（可单镜重画分镜以重新获得 URL）。"
                )
        if mode == "keyframe" and not (first_frame or last_frame):
            raise RuntimeError("keyframe 模式至少需要 first_frame 或 last_frame")

        body: dict = {
            "model": model,
            "prompt": prompt,
            "mode": mode,
            "seconds": str(seconds),
            "size": size,
        }
        if first_frame:
            body["first_frame"] = first_frame
        if last_frame:
            body["last_frame"] = last_frame
        if mode == "reference":
            if images:
                body["images"] = images
            if audios:
                body["audios"] = audios
            if aspect_ratio:
                body["aspect_ratio"] = aspect_ratio
        if seed is not None:
            body["seed"] = seed

        start = time.time()
        while True:
            try:
                resp = requests.post(
                    f"{self.base_url}/videos",
                    headers=self.headers,
                    json=body,
                    timeout=TIMEOUT_VIDEO_SUBMIT,
                )
            except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError) as e:
                if time.time() - start > retry_window_s:
                    raise RuntimeError(f"视频提交连接失败且超过重试窗口：{e}")
                print(f"  ⚠️ 视频提交连接失败：{e}，{VIDEO_SUBMIT_RETRY_WAIT}s 后重试...")
                time.sleep(VIDEO_SUBMIT_RETRY_WAIT)
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                if time.time() - start > retry_window_s:
                    raise RuntimeError(f"视频提交持续失败（HTTP {resp.status_code}）：{resp.text[:300]}")
                print(f"  ⏳ 视频队列繁忙（HTTP {resp.status_code}），{VIDEO_SUBMIT_RETRY_WAIT}s 后重试...")
                time.sleep(VIDEO_SUBMIT_RETRY_WAIT)
                continue
            if resp.status_code != 200:
                raise RuntimeError(f"视频提交失败 HTTP {resp.status_code}：{resp.text[:500]}")
            break

        data = resp.json()
        task_id = data.get("task_id") or data.get("id", "")
        video_id = data.get("video_id", "")
        if not video_id:
            raise RuntimeError(f"视频提交响应缺少 video_id：{data}")
        return task_id, video_id

    def poll_video(
        self,
        video_id: str,
        model: str = DEFAULT_VIDEO_MODEL,
        timeout_s: int = POLL_TIMEOUT,
        interval_s: int = POLL_INTERVAL,
        max_rejects: int | None = None,
    ) -> dict:
        """
        用 video_id 轮询视频任务状态。
        max_rejects：连续这么多次查询被拒（4xx，429 除外）就放弃，续跑时认不出旧任务号不用干等到超时。
        ⚠️ 必须用 video_id，不要用 task_id！
        ⚠️ 2.5 版除 text 模式外必须带 model_name，否则查不到。
        返回完整响应 dict（视频地址在 url 字段）。
        """
        deadline = time.time() + timeout_s
        rejects = 0
        while time.time() < deadline:
            time.sleep(interval_s)
            try:
                resp = requests.get(
                    f"{BASE_URL.replace('/v1', '')}/agnesapi",
                    params={"video_id": video_id, "model_name": model},
                    headers=self.headers,
                    timeout=TIMEOUT_VIDEO_POLL,
                )
                resp.raise_for_status()
                data = resp.json()
                rejects = 0
            except Exception as e:
                code = getattr(getattr(e, "response", None), "status_code", None)
                if max_rejects and code and 400 <= code < 500 and code != 429:
                    rejects += 1
                    if rejects >= max_rejects:
                        raise RuntimeError(f"视频任务查不到（连续 {rejects} 次 HTTP {code}），video_id={video_id}")
                print(f"  轮询请求失败：{e}，重试中...")
                continue

            status = data.get("status", "")
            progress = data.get("progress", 0)
            # 只在状态/进度变化时打印；无变化时每 60s 打一次心跳，避免日志刷屏
            now = time.time()
            if (status, progress) != getattr(self, "_last_poll_state", None) or \
                    now - getattr(self, "_last_poll_print", 0) >= 60:
                print(f"  视频任务状态：{status}，进度：{progress}%")
                self._last_poll_state = (status, progress)
                self._last_poll_print = now

            if status == "completed":
                return data
            if status == "failed":
                error = data.get("error") or "未知错误"
                if isinstance(error, dict):
                    error = error.get("message", error)
                raise RuntimeError(f"视频任务失败：{error}，video_id={video_id}")

        raise TimeoutError(f"视频任务 {video_id} 超时（{timeout_s}s）")

    def download_video(self, url: str, out_path: pathlib.Path, retries: int = 3) -> pathlib.Path:
        """下载视频到本地：临时文件 → ffprobe 校验可读出时长 → 原子替换。

        "目标文件存在" 因此等价于 "视频完整生成成功"，批量生成可据此安全跳过已完成镜头；
        下载中断不会留下半截 mp4，重下失败时旧文件（若有）保持不变。
        """
        import subprocess
        import uuid
        out_path = pathlib.Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"  下载视频：{url[:80]}...")
        last_err = None
        for attempt in range(retries):
            tmp = out_path.with_name(f".{out_path.stem}.{uuid.uuid4().hex[:8]}.part.mp4")
            try:
                r = requests.get(url, stream=True, timeout=600)
                r.raise_for_status()
                written = 0
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(8192):
                        f.write(chunk)
                        written += len(chunk)
                # 校验 1：字节数与 Content-Length 一致（防下载中断）
                expected = int(r.headers.get("Content-Length") or 0)
                if expected and written != expected:
                    raise RuntimeError(f"视频下载不完整：{written}/{expected} 字节")
                # 校验 2：能读出时长，且能真正解码到结尾（mp4 的 moov 在文件头，截断文件也读得出时长）
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "csv=p=0", str(tmp)],
                    capture_output=True, text=True, timeout=60)
                dur = float(probe.stdout.strip() or 0) if probe.returncode == 0 else 0
                if dur <= 0:
                    raise RuntimeError(f"视频文件无法解析：{probe.stderr[-200:]}")
                tail = subprocess.run(
                    ["ffmpeg", "-v", "error", "-xerror", "-ss", f"{max(0.0, dur - 0.5):.3f}",
                     "-i", str(tmp), "-f", "null", "-"],
                    capture_output=True, text=True, timeout=120)
                if tail.returncode != 0:
                    raise RuntimeError(f"视频结尾无法解码（文件可能被截断）：{tail.stderr[-200:]}")
                os.replace(tmp, out_path)
                print(f"  视频已保存：{out_path}")
                return out_path
            except Exception as e:
                last_err = e
                tmp.unlink(missing_ok=True)
                if attempt < retries - 1:
                    print(f"  ⚠️ 视频下载/校验失败（{attempt+1}/{retries}）：{e}，重试...")
                    time.sleep(5)
        raise RuntimeError(f"视频下载 {retries} 次均失败：{last_err}")

    def generate_video_full(
        self,
        prompt: str,
        out_path: str | pathlib.Path,
        first_frame: str | None = None,
        last_frame: str | None = None,
        model: str = DEFAULT_VIDEO_MODEL,
        seconds: str | int = "5",
        size: str = "720P",
        seed: int | None = None,
        mode: str = "keyframe",
        images: list[str] | None = None,
        audios: list[str] | None = None,
        aspect_ratio: str | None = None,
    ) -> pathlib.Path:
        """
        一站式：提交视频任务 → 轮询 → 下载。返回本地视频路径。
        mode="keyframe"：首帧（和可选尾帧）图生视频；mode="reference"：images 参考图 + audios 参考音频（固定音色）。
        """
        out_path = pathlib.Path(out_path)
        params = dict(prompt=prompt, model=model, first_frame=first_frame, last_frame=last_frame, mode=mode,
                      seconds=str(seconds), size=size, seed=seed, images=images, audios=audios,
                      aspect_ratio=aspect_ratio)
        request = _digest(json.dumps(params, ensure_ascii=False, sort_keys=True))
        rec = load_pending(out_path, request)
        if rec:
            poller = AgnesClient._by_key.get(rec.get("key"), self)
            video_id = rec["video_id"]
            print(f"♻️ 接着等上次提交的视频任务（{out_path.stem}，{(time.time() - rec['submitted_at']) / 60:.0f} 分钟前提交，"
                  f"video_id={video_id}）")
        else:
            poller = self
            print(f"📹 提交视频任务（{model}，{mode}，{seconds}s，{size}）...")
            print(f"  Prompt: {prompt[:80]}...")
            if first_frame:
                print(f"  首帧: {first_frame[:80]}...")
            if mode == "reference":
                print(f"  参考图 {len(images or [])} 张，参考音频 {len(audios or [])} 段")
            task_id, video_id = self.submit_video(**params)
            save_pending(out_path, video_id, task_id, self.key_digest, request)
            print(f"  task_id={task_id}, video_id={video_id}")
        print(f"⏳ 轮询视频结果（video_id={video_id}）...")

        try:
            result = poller.poll_video(video_id, model=model, max_rejects=12 if rec else None)
        except (RuntimeError, TimeoutError):
            pending_path(out_path).unlink(missing_ok=True)  # 任务失败/超时/查不到：下次重新提交
            raise
        # Agnes 返回的精确时间戳（秒）：created_at 提交 → started_at 开始生成 → completed_at 完成
        try:
            c, s, e = (int(result.get(k) or 0) for k in ("created_at", "started_at", "completed_at"))
            if c and s and e:
                print(f"  ⏱ Agnes 计时：内部排队 {s - c}s，生成 {e - s}s（video_id={video_id}）")
        except (TypeError, ValueError):
            pass
        video_url = (
            result.get("url")
            or result.get("video_url")
            or result.get("remixed_from_video_id")
            or ""
        )
        if not video_url:
            pending_path(out_path).unlink(missing_ok=True)
            raise RuntimeError(f"视频完成但未返回 URL：{result}")

        print(f"✅ 视频生成完成：{video_url[:80]}...")
        saved = self.download_video(video_url, out_path)  # 下载失败时任务号留着，下次只需重新下载
        pending_path(out_path).unlink(missing_ok=True)
        return saved

    # ===================== 工具 =====================

    @staticmethod
    def _to_data_uri_or_url(path_or_url: str) -> str:
        """如果是 URL 直接返回；如果是本地文件转 data URI。"""
        if path_or_url.startswith(("http://", "https://", "data:")):
            return path_or_url
        p = pathlib.Path(path_or_url)
        if not p.exists():
            # 可能是 URL 但没加协议头
            if "agnes" in path_or_url or "storage.googleapis" in path_or_url:
                return "https://" + path_or_url.lstrip("/")
            raise FileNotFoundError(f"图片文件不存在：{path_or_url}")
        ext = p.suffix.lower().lstrip(".") or "png"
        if ext == "jpg":
            ext = "jpeg"
        b64 = base64.b64encode(p.read_bytes()).decode()
        return f"data:image/{ext};base64,{b64}"

    @staticmethod
    def _fit_reference_image(data_uri: str, max_bytes: int = 750 * 1024) -> str:
        """将过大的参考图压缩为 JPEG data URI，使其 payload ≤ max_bytes。

        这样既能满足 API 的大小限制，又不会丢弃参考图（保留角色一致性）。
        压缩失败或本来就够小则原样返回。
        """
        if not data_uri.startswith("data:image"):
            return data_uri
        from io import BytesIO
        import base64 as _b64
        try:
            from PIL import Image
        except ImportError:
            return data_uri  # 无 Pillow：无法校验/压缩，交由上层大小校验

        _, b64 = data_uri.split(",", 1)
        raw = _b64.b64decode(b64)
        # 先完整解码校验：损坏的参考图直接报错（以前会被静默跳过，导致角色画错）
        try:
            img = Image.open(BytesIO(raw))
            img.load()
        except Exception as e:
            raise RuntimeError(f"参考图已损坏、无法读取（请重新生成该角色卡）：{e}")
        if len(raw) <= max_bytes:
            return data_uri

        try:
            if img.mode in ("RGBA", "P", "LA"):
                img = img.convert("RGB")

            scale = 1.0
            quality = 82
            while scale >= 0.2:
                w = max(1, int(img.width * scale))
                h = max(1, int(img.height * scale))
                buf = BytesIO()
                img.resize((w, h)).save(buf, format="JPEG", quality=quality)
                if buf.tell() <= max_bytes:
                    return f"data:image/jpeg;base64,{_b64.b64encode(buf.getvalue()).decode()}"
                # 先降质量，再降分辨率
                if quality > 60:
                    quality -= 12
                else:
                    scale -= 0.15
            # 兜底：最低缩放 + 最低质量
            buf = BytesIO()
            img.resize((max(1, int(img.width * 0.2)), max(1, int(img.height * 0.2)))) \
                .save(buf, format="JPEG", quality=55)
            return f"data:image/jpeg;base64,{_b64.b64encode(buf.getvalue()).decode()}"
        except Exception:
            # 压缩失败则退回原图，交由上层大小校验决定是否跳过
            return data_uri


# ===================== CLI 入口 =====================

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Agnes AI API 客户端")
    subparsers = parser.add_subparsers(dest="command")

    # chat
    p_chat = subparsers.add_parser("chat", help="文本生成")
    p_chat.add_argument("--prompt", required=True)
    p_chat.add_argument("--model", default="agnes-2.0-flash")
    p_chat.add_argument("--temperature", type=float, default=0.8)
    p_chat.add_argument("--max-tokens", type=int, default=8192)

    # image
    p_img = subparsers.add_parser("image", help="图像生成")
    p_img.add_argument("--prompt", required=True)
    p_img.add_argument("--out", required=True, help="输出文件路径")
    p_img.add_argument("--size", default="1024x1792")
    p_img.add_argument("--model", default="agnes-image-2.1-flash")
    p_img.add_argument("--reference", nargs="*", default=[], help="参考图片 URL/路径")
    p_img.add_argument("--format", default="url", choices=["url", "b64_json"])

    # video
    p_vid = subparsers.add_parser("video", help="视频生成")
    p_vid.add_argument("--prompt", required=True)
    p_vid.add_argument("--out", required=True, help="输出视频路径")
    p_vid.add_argument("--image", required=True, help="首帧图片 URL（图生视频，必须公网可访问）")
    p_vid.add_argument("--model", default=DEFAULT_VIDEO_MODEL)
    p_vid.add_argument("--seconds", default="5", help='"4"–"12"')

    args = parser.parse_args()

    client = AgnesClient()

    if args.command == "chat":
        messages = [{"role": "user", "content": args.prompt}]
        result = client.chat(messages, model=args.model, temperature=args.temperature, max_tokens=args.max_tokens)
        print(result)

    elif args.command == "image":
        out = client.generate_image_to_file(
            prompt=args.prompt,
            out_path=args.out,
            size=args.size,
            reference_images=args.reference or None,
            response_format=args.format,
        )
        print(f"✅ 图片已保存：{out}")

    elif args.command == "video":
        out = client.generate_video_full(
            prompt=args.prompt,
            out_path=args.out,
            first_frame=args.image,
            model=args.model,
            seconds=args.seconds,
        )
        print(f"✅ 视频已保存：{out}")

    else:
        parser.print_help()
