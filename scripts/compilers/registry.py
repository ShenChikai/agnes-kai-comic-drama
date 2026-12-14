# -*- coding: utf-8 -*-
"""模型注册表（视频：第二轮任务 2.4，2026-12-09；出图：第四轮任务 1，2026-12-11）：网页下拉框、秒数检查、写稿规则、
出片和估价都从这里读，前端不写死。每项有 kind：video（MODELS）/ image（IMAGE_MODELS）。

以后加一个模型（比如 MiniMax H3）：在 MODELS 里加一项、写一个 compiler（scripts/compilers/<compiler>.py，
提供 video_request / video_prompt），要出片再写一个客户端并在 PROVIDERS 里声明 Key 存在哪。

每项字段：
- label：下拉框里显示的名字；family：规则族（提示词谱里〔模型:agnes〕〔模型:seedance〕按它取，lint 按它降级）；
- compiler：用哪个编译器；provider：出片走哪个客户端（限速按 provider 分开）；
- model_id：国内火山方舟的模型 ID（默认）；model_id_intl：国际版 BytePlus 的模型 ID（接口地址填国际版时用）；
- seconds：单镜秒数范围（lint 和出片都按它收）；unit_seconds：生成单元（多镜合成一个请求）的秒数上限；
- voice_ref：支不支持参考音；max_images / max_audios / max_audio_seconds：一次请求的参考素材上限（全模态参考模式）；
- ref_prefix：提示词里引用素材的写法前缀（2.5 写「@图片1」，2.0 写「图片1」，各自中文文档的提示词规则）；
- integrated：代码接没接好（没接好的只能预览提示词）；
- price：估价用。按 token 计费的写 {"cny_per_mtok": {分辨率: 元/百万 token}, "resolution": 默认分辨率}，
  按秒计费的写 {"cny_per_sec": {分辨率: 元/秒}, "resolution": 默认分辨率}；None = 不估价。
- ref_cap：一镜最多挂几张参考图（防指令过载，不写 = compilers/seedance.py 的 MAX_REFS 9 张）；
  ref_image_word / ref_audio_word：提示词里怎么叫素材（Seedance「图片1」「音频1」，HappyWan 中文文档「图1」「音频1」）。

HappyWan（阿里云百炼，第四轮任务 2，2026-12-11 读官方模型页 help.aliyun.com/zh/model-studio/happywan、happywan-prime）：
- 按输出视频秒数计费，单价按输出分辨率；有参考视频时输入视频另按秒计费（我们不传参考视频）；请求失败不收费。
- 北京（cn-beijing）原价，元/秒：happywan 480P 0.3、720P 0.6、1080P 1.2；happywan-prime 0.45、0.9、1.8
  （东京、法兰克福、弗吉尼亚、香港同价；新加坡贵一些：happywan 0.37471 / 0.74942 / 1.49884）。控制台可能有活动价，以账单为准。

价格（2026-12-09 读火山方舟「模型价格」文档 docs.volcengine.com/docs/82379/1544106，在线推理、输入不含视频）：
- 单价（元/百万 token）：2.5：480p/720p 70、1080p 77；2.5 Flash：46；2.0：480p/720p 46、1080p 51；2.0 fast：37；2.0 mini：23。
- token 用量 =（输入视频时长 + 输出视频时长）× 输出宽 × 输出高 × 帧率（24）÷ 1024（官方估算公式，我们不传参考视频，输入视频时长为 0）；
  准确用量以接口返回的 usage.completion_tokens 为准（出片记录里有）。
- 官方示例（16:9、5 秒）：2.5 480p 3.36 元、720p 7.56 元；2.0 480p 2.31 元、720p 4.97 元——下面的公式算出来一致。
- 只对成功生成的视频计费，审核等原因失败的不收费。
"""
from __future__ import annotations

import re

USD_CNY = 7.2  # 只用来把人民币价折成美元显示（国际版参考）

_S25 = {"kind": "video", "family": "seedance", "compiler": "seedance", "provider": "seedance", "voice_ref": True, "integrated": True,
        "seconds": (4, 15), "unit_seconds": 15, "max_audio_seconds": 30, "ref_prefix": "@"}
_S20 = {"kind": "video", "family": "seedance", "compiler": "seedance", "provider": "seedance", "voice_ref": True, "integrated": True,
        "seconds": (4, 15), "unit_seconds": 15, "max_images": 9, "max_audios": 3, "max_audio_seconds": 15,
        "ref_prefix": ""}

MODELS: dict[str, dict] = {
    "agnes": {
        "kind": "video", "label": "Agnes", "family": "agnes", "compiler": "agnes", "provider": "agnes", "model_id": "agnes-video-2.5",
        # 上限见 scripts/agnes_client.py generate_video_full：reference 模式参考图最多 5 张、参考音最多 3 段合计 12 秒
        "seconds": (4, 12), "unit_seconds": 12, "voice_ref": True, "max_images": 5, "max_audios": 3,
        "max_audio_seconds": 12, "integrated": True, "price": None,
        "note": "现有流程，按 Agnes 套餐，不单独估价",
    },
    # ---- Seedance 2.5 系列：单次最长 30 秒（我们单镜限 15）、参考素材多 ----
    "seedance": {
        **_S25, "label": "Seedance 2.5",
        "model_id": "doubao-seedance-2-5-260628", "model_id_intl": "dreamina-seedance-2-5-260628",
        "max_images": 30, "max_audios": 10,
        "price": {"cny_per_mtok": {"480p": 70.0, "720p": 70.0, "1080p": 77.0}, "resolution": "720p"},
        "resolutions": ("480p", "720p", "1080p"),
        "note": "画质最好；720p 约 1.51 元/秒",
    },
    "seedance-flash": {
        **_S25, "label": "Seedance 2.5 Flash",
        "model_id": "doubao-seedance-2-5-flash-261115", "model_id_intl": "dreamina-seedance-2-5-flash-261115",
        "max_images": 10, "max_audios": 5,
        "price": {"cny_per_mtok": {"480p": 46.0, "720p": 46.0}, "resolution": "720p"},
        "resolutions": ("480p", "720p"),
        "note": "只出 480p/720p，适合草稿；720p 约 0.99 元/秒",
    },
    # ---- Seedance 2.0 系列：单次 4–15 秒；参考图 9 张、参考音 3 段合计 ≤15 秒；不能只给音频（我们总带分镜图，不受影响） ----
    "seedance2": {
        **_S20, "label": "Seedance 2.0",
        "model_id": "doubao-seedance-2-0-260128", "model_id_intl": "dreamina-seedance-2-0-260128",
        "price": {"cny_per_mtok": {"480p": 46.0, "720p": 46.0, "1080p": 51.0}, "resolution": "720p"},
        "resolutions": ("480p", "720p", "1080p"),
        "note": "720p 约 0.99 元/秒",
    },
    "seedance2-fast": {
        **_S20, "label": "Seedance 2.0 Fast",
        "model_id": "doubao-seedance-2-0-fast-260128", "model_id_intl": "dreamina-seedance-2-0-fast-260128",
        "price": {"cny_per_mtok": {"480p": 37.0, "720p": 37.0}, "resolution": "720p"},
        "resolutions": ("480p", "720p"),
        "note": "兼顾成本和速度；720p 约 0.80 元/秒",
    },
    "seedance2-mini": {
        **_S20, "label": "Seedance 2.0 Mini",
        "model_id": "doubao-seedance-2-0-mini-260615", "model_id_intl": "dreamina-seedance-2-0-mini-260615",
        "price": {"cny_per_mtok": {"480p": 23.0, "720p": 23.0}, "resolution": "720p"},
        "resolutions": ("480p", "720p"),
        "note": "最便宜；720p 约 0.50 元/秒",
    },
}

# 出片客户端：Key 存在 web/config.json 的哪个字段（和 Agnes Key 一样只存本地）
PROVIDERS: dict[str, dict] = {
    "agnes": {"label": "Agnes", "key_field": "AGNES_API_KEY"},
    "seedance": {"label": "Seedance（火山方舟）", "key_field": "SEEDANCE_API_KEY", "base_field": "SEEDANCE_BASE_URL",
                 # 设置页可以逐个改模型 ID（存在 SEEDANCE_MODEL_IDS 里）；没改的按接口地址取国内或国际版默认 ID
                 "models_field": "SEEDANCE_MODEL_IDS",
                 "default_base": "https://ark.cn-beijing.volces.com/api/v3",  # 国内火山方舟（默认）
                 "intl_base": "https://ark.ap-southeast.bytepluses.com/api/v3"},  # 国际版 BytePlus
    # 阿里云百炼（第四轮任务 2）：地址 = https://{Workspace ID}.{地域}.maas.aliyuncs.com；Key 也认环境变量 DASHSCOPE_API_KEY
    "happywan": {"label": "HappyWan（阿里云百炼）", "key_field": "HAPPYWAN_API_KEY", "workspace_field": "HAPPYWAN_WORKSPACE_ID",
                 "region_field": "HAPPYWAN_REGION", "models_field": "HAPPYWAN_MODEL_IDS", "default_region": "cn-beijing",
                 "regions": {"cn-beijing": "北京", "ap-southeast-1": "新加坡", "ap-northeast-1": "日本东京",
                             "eu-central-1": "德国法兰克福", "us-east-1": "美国弗吉尼亚", "cn-hongkong": "中国香港"},
                 "env_keys": ("HAPPYWAN_API_KEY", "DASHSCOPE_API_KEY")},
}

# ---- HappyWan（阿里云百炼，第四轮任务 2）：单次 2–45 秒（我们单镜先按 4–15 收，和 Seedance 一致）；
#      参考图 50 张（先挂 9 张防指令过载，ref_cap 可调）、参考音 10 段合计 ≤45 秒；首帧和参考素材互斥 ----
_HW = {"kind": "video", "family": "seedance", "compiler": "happywan", "provider": "happywan", "voice_ref": True,
       "integrated": True, "seconds": (4, 15), "unit_seconds": 15, "max_images": 50, "max_audios": 10,
       "max_audio_seconds": 45, "ref_cap": 9, "ref_prefix": "", "ref_image_word": "图", "ref_audio_word": "音频",
       "resolutions": ("480p", "720p", "1080p")}
MODELS["happywan"] = {**_HW, "label": "HappyWan（万相 4.0）", "model_id": "happywan",
                      "price": {"cny_per_sec": {"480p": 0.3, "720p": 0.6, "1080p": 1.2}, "resolution": "720p"},
                      "note": "阿里云百炼；720p 0.6 元/秒，480p 0.3 元/秒"}
MODELS["happywan-prime"] = {**_HW, "label": "HappyWan Prime（优速）", "model_id": "happywan-prime",
                            "price": {"cny_per_sec": {"480p": 0.45, "720p": 0.9, "1080p": 1.8}, "resolution": "720p"},
                            "note": "阿里云百炼；更快、能力相同；720p 0.9 元/秒"}

DEFAULT = "agnes"

# ---------------- 出图模型（第四轮任务 1） ----------------
# 出图模型管分镜图、构图预览（宫格）、画面推演、顺推重出、分镜清晰化的重画；角色卡、道具卡、场景卡用系列默认的出图模型。
# 每项字段：kind；label；compiler（compilers/<compiler>.py 里的出图编译器）；provider（出图走哪个客户端，Key 见 PROVIDERS）；
# model_id；max_refs：一次最多挂几张参考图（分镜按「角色 > 上一镜 > 构图格子 > 场景卡 > 道具卡」取前 max_refs 张）；
# aspects / sizes：支持的画幅和对应出图尺寸；integrated；price：单价（None = 不估价）。
IMAGE_MODELS: dict[str, dict] = {
    # 2026-12-14 起默认：接口、参数、尺寸、价格和 2.1 一样，能力更强（wiki.agnes-ai.cn agnes-image-25-flash）
    "agnes-image-25": {
        "kind": "image", "label": "Agnes Image 2.5 Flash", "compiler": "agnes-image", "provider": "agnes",
        "model_id": "agnes-image-2.5-flash",
        "max_refs": 4, "aspects": ("portrait", "landscape"),
        "sizes": {"portrait": "768x1344", "landscape": "1344x768", "square": "1024x1024"},
        "integrated": True, "price": None, "note": "默认；和 2.1 同接口同价，按 Agnes 套餐，不单独估价",
    },
    # 键名沿用「agnes-image」：12-14 之前出的分镜图、卡片记录里写的都是它
    "agnes-image": {
        "kind": "image", "label": "Agnes Image 2.1 Flash", "compiler": "agnes-image", "provider": "agnes",
        "model_id": "agnes-image-2.1-flash",
        # 上限见 scripts/agnes_client.py generate_image：reference_images 最多 4 张
        "max_refs": 4, "aspects": ("portrait", "landscape"),
        "sizes": {"portrait": "768x1344", "landscape": "1344x768", "square": "1024x1024"},
        "integrated": True, "price": None, "note": "12-14 之前的默认，按 Agnes 套餐，不单独估价",
    },
}
DEFAULT_IMAGE = "agnes-image-25"
LEGACY_IMAGE = "agnes-image"  # 旧记录没写出图模型 = 它出的（第四轮任务 1 之前只有 2.1）
IMAGE_ALIASES = {"agnes": DEFAULT_IMAGE, "agnesimage": DEFAULT_IMAGE, "agnes image": DEFAULT_IMAGE,
                 "agnes-image-2.5-flash": "agnes-image-25", "agnes-image-2.5": "agnes-image-25",
                 "agnes image 2.5": "agnes-image-25", "agnes image 2.5 flash": "agnes-image-25",
                 "agnesimage2.5flash": "agnes-image-25", "agnes-image-2-5": "agnes-image-25",
                 "agnes-image-2.1-flash": "agnes-image", "agnes-image-2.1": "agnes-image",
                 "agnes image 2.1": "agnes-image", "agnes image 2.1 flash": "agnes-image",
                 "agnesimage2.1flash": "agnes-image", "agnes-image-21": "agnes-image"}

# 圣经「视频模型」、镜头稿 model: 里的写法 → 注册表的键（键里不能有点：项目 ID、变体文件名只允许字母数字下划线连字符）
ALIASES = {
    "agnes": "agnes", "agnes-video": "agnes",
    "seedance2.5": "seedance", "seedance-2.5": "seedance", "seedance 2.5": "seedance",
    "seedance_flash": "seedance-flash", "seedance2.5flash": "seedance-flash", "seedance-2.5-flash": "seedance-flash",
    "seedance 2.5 flash": "seedance-flash", "flash": "seedance-flash",
    "seedance2.0": "seedance2", "seedance-2.0": "seedance2", "seedance 2.0": "seedance2", "seedance-2": "seedance2",
    "seedance2.0-fast": "seedance2-fast", "seedance-2.0-fast": "seedance2-fast", "seedance 2.0 fast": "seedance2-fast",
    "seedance2.0-mini": "seedance2-mini", "seedance-2.0-mini": "seedance2-mini", "seedance 2.0 mini": "seedance2-mini",
    "happy-wan": "happywan", "happywan-standard": "happywan", "wan4": "happywan", "wan-4.0": "happywan", "万相4.0": "happywan",
    "happywanprime": "happywan-prime", "happy-wan-prime": "happywan-prime", "happywan prime": "happywan-prime",
}

# 镜头稿 model: 字段、圣经「视频模型」能写的值（lint 报错时提示用）
WRITABLE = tuple(MODELS)
IMAGE_WRITABLE = tuple(IMAGE_MODELS)  # 圣经「出图模型」能写的值


def normalize(m) -> str | None:
    """各种写法 → 注册表的键；认不出返回 None。也认变体名（「seedance2-fast-rw」→ seedance2-fast）。"""
    if not m:
        return None
    s = str(m).strip().lower()
    if s in MODELS:
        return s
    if s in ALIASES:
        return ALIASES[s]
    s2 = s.replace(" ", "").replace("_", "-")
    if s2 in MODELS:
        return s2
    if s2 in ALIASES:
        return ALIASES[s2]
    if "seedance" not in s2:
        return None
    if re.search(r"2[.-]?5", s2):
        v20 = False
    else:
        v20 = bool(re.search(r"seedance-?2(?:[.-]?0)?(?![.\d])", s2))
    if v20:
        return "seedance2-fast" if "fast" in s2 else "seedance2-mini" if "mini" in s2 else "seedance2"
    return "seedance-flash" if "flash" in s2 else "seedance"


def get(m) -> dict:
    return MODELS[normalize(m) or DEFAULT]


def family(m) -> str:
    return get(m)["family"]


def label(m) -> str:
    return get(m)["label"]


def seconds_range(m) -> tuple[int, int]:
    return tuple(get(m)["seconds"])


def default_model_id(m, base_url: str = "") -> str:
    """没在设置页改过时用的模型 ID：接口地址是国际版（bytepluses）就用国际版 ID，否则国内 ID。"""
    spec = get(m)
    if "bytepluses" in (base_url or "") and spec.get("model_id_intl"):
        return spec["model_id_intl"]
    return spec["model_id"]


# 16:9 的宽高（9:16 对调），来自火山方舟「创建视频生成任务」文档的像素表：2.0 系列的 480p 是 864×496，其余一样
RES_PIXELS = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080)}
RES_PIXELS_20 = {"480p": (864, 496), "720p": (1280, 720), "1080p": (1920, 1080)}


def estimate(m, seconds: float, resolution: str | None = None) -> dict | None:
    """一条视频的估价：{tokens, cny, usd, resolution}；不估价的模型返回 None。按官方公式，不含输入视频。"""
    key = normalize(m) or DEFAULT
    p = MODELS[key].get("price")
    if not p:
        return None
    if "cny_per_sec" in p:  # 按秒计费（HappyWan）：输出秒数 × 分辨率单价
        r = (resolution or "").lower()
        res = r if r in p["cny_per_sec"] else p["resolution"]
        cny = p["cny_per_sec"][res] * float(seconds)
        return {"tokens": None, "cny": round(cny, 2), "usd": round(cny / USD_CNY, 3), "resolution": res}
    res = resolution if resolution in p["cny_per_mtok"] else p["resolution"]
    table = RES_PIXELS_20 if key.startswith("seedance2") else RES_PIXELS
    w, hgt = table.get(res, table["720p"])
    tokens = int(w * hgt * 24 * float(seconds) / 1024)
    cny = tokens / 1e6 * p["cny_per_mtok"][res]
    return {"tokens": tokens, "cny": round(cny, 2), "usd": round(cny / USD_CNY, 3), "resolution": res}


def public_list(has_key=None) -> list[dict]:
    """给网页下拉框：[{key, label, family, seconds, voice_ref, max_images, integrated, configured, price_per_sec_cny, note}]。
    has_key(provider) → 这个出片客户端的 Key 配没配（服务端判断：config.json 或环境变量）。"""
    out = []
    for k, v in MODELS.items():
        configured = bool(has_key(v["provider"])) if has_key else False
        est = estimate(k, 1)
        out.append({"key": k, "kind": "video", "label": v["label"], "family": v["family"], "seconds": list(v["seconds"]),
                    "unit_seconds": v["unit_seconds"], "voice_ref": v["voice_ref"], "max_images": v["max_images"],
                    "max_audios": v["max_audios"], "integrated": v["integrated"], "configured": configured,
                    "provider": v["provider"], "model_id": v["model_id"], "resolutions": list(v.get("resolutions", ())),
                    "price_per_sec_cny": est["cny"] if est else None, "note": v.get("note", "")})
    return out


# ---------------- 出图模型的查询（第四轮任务 1） ----------------

def image_normalize(m) -> str | None:
    """出图模型的各种写法 → IMAGE_MODELS 的键；认不出返回 None。"""
    if not m:
        return None
    s = str(m).strip().lower()
    for cand in (s, s.replace(" ", "").replace("_", "-")):
        if cand in IMAGE_MODELS:
            return cand
        if cand in IMAGE_ALIASES:
            return IMAGE_ALIASES[cand]
    return None


def image_get(m) -> dict:
    return IMAGE_MODELS[image_normalize(m) or DEFAULT_IMAGE]


def image_label(m) -> str:
    return image_get(m)["label"]


def image_public_list(has_key=None) -> list[dict]:
    """给网页「🖼️ 出图模型」下拉框：[{key, label, kind, max_refs, aspects, integrated, configured, provider, model_id, note}]。"""
    out = []
    for k, v in IMAGE_MODELS.items():
        out.append({"key": k, "kind": "image", "label": v["label"], "max_refs": v["max_refs"],
                    "aspects": list(v["aspects"]), "sizes": dict(v["sizes"]), "integrated": v["integrated"],
                    "configured": bool(has_key(v["provider"])) if has_key else False, "provider": v["provider"],
                    "model_id": v["model_id"], "price": v.get("price"), "note": v.get("note", "")})
    return out
