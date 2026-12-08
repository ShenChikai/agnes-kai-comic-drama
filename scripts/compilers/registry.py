# -*- coding: utf-8 -*-
"""视频模型注册表（第二轮任务 2.4，2026-12-09）：网页下拉框、秒数检查、写稿规则、出片和估价都从这里读，前端不写死。

以后加一个模型（比如 MiniMax H3）：在 MODELS 里加一项、写一个 compiler（scripts/compilers/<compiler>.py，
提供 video_request / video_prompt），要出片再写一个客户端并在 PROVIDERS 里声明 Key 存在哪。

每项字段：
- label：下拉框里显示的名字；family：规则族（提示词谱里〔模型:agnes〕〔模型:seedance〕按它取，lint 按它降级）；
- compiler：用哪个编译器；provider：出片走哪个客户端（限速按 provider 分开）；model_id：发给接口的模型 ID；
- seconds：单镜秒数范围（lint 和出片都按它收）；unit_seconds：生成单元（多镜合成一个请求）的秒数上限；
- voice_ref：支不支持参考音；max_images / max_audios / max_audio_seconds：一次请求的参考素材上限；
- integrated：代码接没接好（没接好的只能预览提示词）；
- price：估价用。{"usd_per_mtok": 每百万 token 美元, "resolution": 默认分辨率}；token = 宽×高×24×秒÷1024（见下）。None = 不估价。

价格和 token 公式（都标「待核实」，以控制台账单为准）：
- BytePlus 文档没写 token 换算公式和单价。第三方汇总（CometAPI、aireiter 等，2026-11）给的 2.5 是 $10.7/百万 token（无视频输入，480p/720p），
  Flash 是 $7/百万 token；CometAPI 的示例「5 秒 16:9 720p = $1.156、480p = $0.514」正好等于 宽×高×24×秒÷1024 个 token × 单价，
  所以先按这个公式估。接口返回的 usage.completion_tokens 是实际用量，出片记录里会记下来，跑过几条再校准。
- 国内火山方舟的人民币价没查到：估价按美元 × USD_CNY 折算。
"""
from __future__ import annotations

USD_CNY = 7.2  # 估价用汇率（待核实，只影响显示）

MODELS: dict[str, dict] = {
    "agnes": {
        "label": "Agnes", "family": "agnes", "compiler": "agnes", "provider": "agnes", "model_id": "agnes-video-2.5",
        # 上限见 scripts/agnes_client.py generate_video_full：reference 模式参考图最多 5 张、参考音最多 3 段合计 12 秒
        "seconds": (4, 12), "unit_seconds": 12, "voice_ref": True, "max_images": 5, "max_audios": 3,
        "max_audio_seconds": 12, "integrated": True, "price": None,
        "note": "现有流程，按 Agnes 套餐，不单独估价",
    },
    "seedance": {
        "label": "Seedance 2.5", "family": "seedance", "compiler": "seedance", "provider": "seedance",
        "model_id": "dreamina-seedance-2-5-260628",
        # 接口支持 4–30 秒；用户定：单镜限 4–15（超过 15 秒一般该拆镜），生成单元另配（units.py）
        "seconds": (4, 15), "unit_seconds": 15, "voice_ref": True, "max_images": 30, "max_audios": 10,
        "max_audio_seconds": 30, "integrated": True,
        "price": {"usd_per_mtok": 10.7, "resolution": "720p"},
        "resolutions": ("480p", "720p", "1080p"),
        "note": "BytePlus 文档 2026-12-09 版；单价为第三方汇总，待核实",
    },
    "seedance-flash": {
        "label": "Seedance 2.5 Flash", "family": "seedance", "compiler": "seedance", "provider": "seedance",
        "model_id": "dreamina-seedance-2-5-flash-261115",
        "seconds": (4, 15), "unit_seconds": 15, "voice_ref": True, "max_images": 10, "max_audios": 5,
        "max_audio_seconds": 30, "integrated": True,
        "price": {"usd_per_mtok": 7.0, "resolution": "720p"},
        "resolutions": ("480p", "720p"),
        "note": "只出 480p/720p，便宜，适合草稿；单价为第三方汇总，待核实",
    },
}

# 出片客户端：Key 存在 web/config.json 的哪个字段（和 Agnes Key 一样只存本地）
PROVIDERS: dict[str, dict] = {
    "agnes": {"label": "Agnes", "key_field": "AGNES_API_KEY"},
    "seedance": {"label": "Seedance（火山方舟 / BytePlus）", "key_field": "SEEDANCE_API_KEY", "base_field": "SEEDANCE_BASE_URL",
                 "model_fields": {"seedance": "SEEDANCE_MODEL_ID", "seedance-flash": "SEEDANCE_FLASH_MODEL_ID"},
                 # 默认国内火山方舟地址（TODO 核实：国内 2.5 的模型 ID 可能和国际版不同，设置页可以改模型 ID）
                 "default_base": "https://ark.cn-beijing.volces.com/api/v3",
                 "intl_base": "https://ark.ap-southeast.bytepluses.com/api/v3"},
}

DEFAULT = "agnes"

# 圣经「视频模型」、镜头稿 model: 里的写法 → 注册表的键
ALIASES = {
    "agnes": "agnes", "agnes-video": "agnes",
    "seedance": "seedance", "seedance2.5": "seedance", "seedance-2.5": "seedance", "seedance 2.5": "seedance",
    "seedance-flash": "seedance-flash", "seedance_flash": "seedance-flash", "seedance2.5flash": "seedance-flash",
    "seedance-2.5-flash": "seedance-flash", "seedance 2.5 flash": "seedance-flash", "flash": "seedance-flash",
}

# 镜头稿 model: 字段、圣经「视频模型」能写的值（lint 报错时提示用）
WRITABLE = ("agnes", "seedance", "seedance-flash")


def normalize(m) -> str | None:
    """各种写法 → 注册表的键；认不出返回 None。"""
    if not m:
        return None
    s = str(m).strip().lower()
    if s in MODELS:
        return s
    if s in ALIASES:
        return ALIASES[s]
    s2 = s.replace(" ", "").replace("_", "-")
    if s2 in ALIASES:
        return ALIASES[s2]
    if "seedance" in s2:
        return "seedance-flash" if "flash" in s2 else "seedance"
    return None


def get(m) -> dict:
    return MODELS[normalize(m) or DEFAULT]


def family(m) -> str:
    return get(m)["family"]


def label(m) -> str:
    return get(m)["label"]


def seconds_range(m) -> tuple[int, int]:
    return tuple(get(m)["seconds"])


RES_PIXELS = {  # 16:9 的宽高（9:16 对调），来自 BytePlus 2.5 文档的像素表
    "480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080),
}


def estimate(m, seconds: float, resolution: str | None = None) -> dict | None:
    """一条视频的估价：{tokens, usd, cny, resolution}；不估价的模型返回 None。"""
    p = get(m).get("price")
    if not p:
        return None
    res = resolution or p["resolution"]
    w, hgt = RES_PIXELS.get(res, RES_PIXELS["720p"])
    tokens = int(w * hgt * 24 * float(seconds) / 1024)
    usd = tokens / 1e6 * p["usd_per_mtok"]
    return {"tokens": tokens, "usd": round(usd, 3), "cny": round(usd * USD_CNY, 2), "resolution": res}


def public_list(has_key=None) -> list[dict]:
    """给网页下拉框：[{key, label, family, seconds, voice_ref, max_images, integrated, configured, price_per_sec_cny, note}]。
    has_key(provider) → 这个出片客户端的 Key 配没配（服务端判断：config.json 或环境变量）。"""
    out = []
    for k, v in MODELS.items():
        configured = bool(has_key(v["provider"])) if has_key else False
        est = estimate(k, 1)
        out.append({"key": k, "label": v["label"], "family": v["family"], "seconds": list(v["seconds"]),
                    "unit_seconds": v["unit_seconds"], "voice_ref": v["voice_ref"], "max_images": v["max_images"],
                    "max_audios": v["max_audios"], "integrated": v["integrated"], "configured": configured,
                    "provider": v["provider"], "model_id": v["model_id"],
                    "price_per_sec_cny": est["cny"] if est else None, "note": v.get("note", "")})
    return out
