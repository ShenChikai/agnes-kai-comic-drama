#!/usr/bin/env python3
"""
Agnes 漫剧生成 - 一键运行脚本

用法：
  python scripts/run.py --theme "少年剑仙三年归来" --duration 180 --style 三渲二国风 --genre 仙侠

流程：
  1. 剧本生成（agnes-2.0-flash）
  2. 角色三联卡（agnes-image-2.1-flash）
  3. 分镜关键帧（agnes-image-2.1-flash，图生图，角色卡参考）
  4. 图生视频（agnes-video-v2.0）
  5. 成片拼接（ffmpeg）

可选（需额外 API Key）：
  6. TTS 配音（edge-tts 跨平台 / macOS say 回退）
  7. 音效生成（Agnes 文本描述 + 免费音效库）
  8. 对口型（KLING_API_KEY）
  9. BGM（Suno / Agnes 生成 M3U）
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import requests

# 将 scripts 目录加入 path
sys.path.insert(0, str(pathlib.Path(__file__).parent))

from agnes_client import AgnesClient, download_image


# ===================== 配置 =====================

STYLE_PRESETS = {
    # 一部仙侠剧换画风重做时改的（用户 2026-12-06 第二次调整）：中文描述性提示词在这个后端上很容易被模型
    # 自己的默认画法盖过（漂到写实照片或扁平插画），改用英文 CG 技术术语当主锚点——这类词是模型训练语料里
    # 很具体的技术标签（Unreal Engine 5、PBR、subsurface scattering、strand-based hair），比松散的中文描述句管用。
    # 四组参考词分别覆盖角色/场景/动作/写实四个方向，合并进 prefix/quality/lighting，不再单独分字段。
    # prefix/lighting/palette 每张分镜都会加，只能写全剧通用的东西（2026-12-06 画风不稳排查）：
    # 「character render / 人物设计」会让没有人的空镜也画出人；「studio lighting」「god rays through mist」
    # 和镜头自己的光（雨夜台灯、墓里火折子）打架；「青绿山水」是国画术语，把画面往绘画拉；「金色装饰」到处加金边。
    # 棚拍光只在卡片提示词里单独写。
    "三渲二国风": {
        "prefix": "Chinese style 3D CG render, Unreal Engine 5 quality, next-gen 3D game cinematic CG rendering, 中国风仙侠",
        "lighting": "cinematic lighting, soft bright key light on faces, clear rim light, depth of field, 电影级打光，人脸有明确的主光、受光均匀清楚、五官和皮肤纹理看得清",
        "palette": "冷暖色调对比，整体低饱和，背景环境偏暗、人物脸部明亮，朱砂红只作少量点缀",
        "quality": "masterpiece, best quality, detailed skin texture, subsurface scattering, realistic fabric wrinkles, strand-based hair rendering, dynamic hair strands, physically based rendering (PBR), realistic material, hyper-detailed texture, ultra detailed, 8K",
        "negative": "low quality, blurry, deformed, ugly, bad anatomy, watermark, text, flat amateur snapshot photo, dull flat lighting, painterly brush strokes, impasto, flat 2D illustration, mobile gacha game cute moe style, exaggerated caricature expression, sneaky smirking face, oily greasy expression, chibi proportions, overly rosy cheeks",
        "video_face": "露脸人物的脸始终受光清楚，头部动作小而稳，五官保持清晰不变形",
        "sb_quality": "detailed realistic PBR materials, ultra detailed",
        "sb_negative": "text, watermark, painterly brush strokes, flat 2D illustration, chibi, deformed, bad anatomy",
        "sb_ref_hint": "参考图只定长相、服装、场景布局和道具样子；表情、姿势、构图、光线按文字画，道具按文字里的位置摆放",
    },
    "水墨": {
        "prefix": "中国水墨画风格，留白意境，泼墨技法，传统国画美学",
        "lighting": "墨色浓淡层次，宣纸质感，光影留白",
        "palette": "黑白灰为主，偶尔赭石与花青点缀",
        "quality": "masterpiece, ink wash painting, traditional Chinese art, fine brushwork, high resolution",
        "negative": "low quality, blurry, modern elements, neon colors",
    },
    "赛博朋克": {
        "prefix": "赛博朋克动画风格，霓虹灯光，未来科技，暗黑都市",
        "lighting": "霓虹灯光，雨夜地面反光，全息投影光效",
        "palette": "紫蓝配色，霓虹粉点缀，深色背景",
        "quality": "masterpiece, cyberpunk art, neon glow, ultra detailed, cinematic lighting, 8K",
        "negative": "low quality, blurry, bright daylight, nature scenery",
    },
    "日系动漫": {
        "prefix": "日系动画风格，精致线条，明亮色彩，新海诚级画质",
        "lighting": "柔光晴天，丁达尔效应，镜头光晕",
        "palette": "明亮动漫配色，天空蓝与樱花粉",
        "quality": "masterpiece, anime style, Makoto Shinkai quality, vibrant colors, detailed background",
        "negative": "low quality, blurry, realistic style, dark atmosphere",
    },
    "古风权谋写实": {
        "prefix": "古风权谋仙侠动画风格，写实厚重，江湖肃杀感，工笔与写实结合的角色设计，乱世烟火气，非唯美飘逸",
        "lighting": "电影级低照度光影，强光手电的硬质冷光，地宫体积尘雾，青铜与石壁的高光反射，明暗对比强烈",
        "palette": "青灰与玄黑为主，古铜、赭石为辅，暗红点缀（仅用于少量局部强调），整体低饱和、去霓虹、去仙气",
        "quality": "masterpiece, cinematic, ultra detailed, realistic material texture, film grain, sharp focus, professional animation, 8K",
        "negative": "low quality, blurry, deformed, ugly, bad anatomy, watermark, text, overexposed, neon glow, magical light pollution, excessive particles, floating aura, chibi, cartoonish, ethereal fairyland, over-the-top VFX, lens flare spam",
    },
    # 2026-12-01：国风厚涂画风；底层土工、市井与修士墓穴，写实厚重、低饱和
    "国风厚涂": {
        "prefix": "国风厚涂动画风格，厚涂笔触，写实厚重的人物与材质质感，中国古代底层市井与墓穴的粗粝烟火气，非唯美飘逸",
        "lighting": "电影级光影，光源方向明确，明暗对比强烈，暗部浓重，体积光与浮尘",
        # 只写全剧通用的色调。场景专属的光（修士墓内苔藓符纹的幽绿微光）写进镜头 visual：
        # 第一版把墓内绿光写在这里，结果家里、土坑里的分镜墙上全冒出发绿光的字（2026-12-01）
        "palette": "土褐、灰青、墨黑为主，低饱和",
        "quality": "masterpiece, thick impasto painting, cinematic, ultra detailed, realistic material texture, sharp focus, professional animation",
        "negative": "low quality, blurry, deformed, ugly, bad anatomy, watermark, text, readable chinese characters, calligraphy, overexposed, neon glow, excessive particles, floating aura, chibi, cartoonish, ethereal fairyland, glossy skin, idol face",
    },
    # 2026-12-12：国风厚涂的近现代版。国风厚涂的前缀写死了「古代市井与墓穴」，每张分镜都会带上，
    # 拿去画民国城市、现代基地会往古墓味上拉。这里只换掉年代那半句，其余和国风厚涂一样。
    # 不写死「民国」：同一部剧里可能还有现代的段落，年代交给镜头自己的画面描述
    "民国厚涂": {
        "prefix": "国风厚涂动画风格，厚涂笔触，写实厚重的人物与材质质感，近现代中国城市与乡野的粗粝烟火气，非唯美飘逸",
        "lighting": "电影级光影，光源方向明确，明暗对比强烈，暗部浓重，体积光与浮尘",
        # 出卡不带「烟火气」和「体积光浮尘」：2026-12-13 首批角色卡里，穿军装的立绘背后画出了着火的村子，
        # 另一张全身立绘画进了屋里，三视图拼进分镜参考会把背景一起带过去
        "card_prefix": "国风厚涂动画风格，厚涂笔触，写实厚重的人物与材质质感，非唯美飘逸",
        "card_lighting": "电影级光影，光源方向明确，明暗对比清楚",
        "palette": "土褐、灰青、墨黑为主，低饱和",
        "quality": "masterpiece, thick impasto painting, cinematic, ultra detailed, realistic material texture, sharp focus, professional animation",
        "negative": "low quality, blurry, deformed, ugly, bad anatomy, watermark, text, readable chinese characters, calligraphy, overexposed, neon glow, excessive particles, floating aura, chibi, cartoonish, ethereal fairyland, glossy skin, idol face",
    },
    # 2026-12-02：单元剧用，3D 粘土毛绒质感的 Q版软萌治愈系
    "3D粘土毛绒": {
        "prefix": "Q版3D粘土毛绒动画风格，软萌治愈系，3D粘土与毛绒质感，Q版大头圆润比例，头身比约1:1，造型圆滚滚无尖角，魔性夸张的五官表情，原创卡通角色，非写实动物",
        # 不写「棚拍光」：lighting 会进每一张分镜，写了会让家里、夜里的场景都像影棚（角色卡的提示词自己会加棚拍光）
        "lighting": "柔和明亮的暖光，暖色主光配柔和补光，柔和环境光遮蔽，毛绒边缘有细腻的轮廓光，阴影浅而柔和",
        # 只写全剧通用的色调，场景专属的颜色写进镜头 visual
        "palette": "高饱和暖色调，奶油、蜜桃、焦糖、暖黄为主，干净明快，色块简洁",
        "quality": "masterpiece, best quality, 3D render, claymation style, plush felt texture, soft subsurface scattering, cute chibi proportions, clean composition, sharp focus, 8K",
        # 视频不写 claymation / stop-motion：某部 3D 粘土剧第 1 集 S02 被生成成定格动画的「一拍二」，相邻两帧几乎一样，
        # 实际只有 12 帧/秒的动作，看着一顿一顿的（2026-12-02）。材质交给首帧，视频只要流畅的 3D CG 动画
        # 只写正面描述：写进提示词的否定词模型照样会看到，「not stop-motion」反而会把定格动画提出来
        "video_quality": "masterpiece, smooth fluid 3D CG animation like a modern animated feature film, continuous motion on every frame, natural motion blur, soft plush fur, simple cartoon mouth showing only a dark mouth interior and a small pink tongue, teeth hidden behind the lips",
        # negative 是以「avoid: …」拼进正文提示词的，写进去的词模型照样会看到：只留必要的。
        # 不写 panda eyes（角色是动物造型，可能反把熊猫特征引进来）、dark atmosphere / low saturation（夜景会被压成白天）、
        # horror / creepy（本来不会往那画，写了反而提了这个词）
        "negative": "low quality, blurry, deformed, bad anatomy, watermark, text, readable chinese characters, realistic animal, photorealistic fur, real photo, 2D flat illustration, anime style, thin lineart, sharp edges",
    },
    # 2026-12-11：真人实拍质感。photoreal=True 时道具卡、场景卡不再追加「不是写实照片」
    "3D仿真人": {
        "prefix": "电影/电视剧实拍质感，真实演员，非CG非摆拍，表情松弛自然，像剧集里的一个生活化瞬间，人物在环境里而不是贴在背景前",
        "lighting": "single directional key light 来自画面内的真实光源（窗户/台灯/天光），侧光或侧逆光，光线有明确方向，阴影自然过渡，environment falling into shadow，no flat front lighting",
        "palette": "自然肤色，低饱和电影调色，阴影带环境反射色而非纯黑，轻微胶片颗粒",
        "quality": "cinematic realism, shot on ARRI Alexa, 50mm lens, shallow depth of field, visible pores, fine vellus hair, subsurface scattering, natural skin texture, matte not oily, micro-asymmetry in features, unretouched, photoreal human, 8K",
        "negative": "plastic skin, wax figure, airbrushed, doll-like, cartoon, anime, CGI render, porcelain skin, beauty filter, flat front lighting, studio beauty light, over-smoothed, waxy highlights, symmetrical AI face, glossy sheen, HDR glow",
        "photoreal": True,
        # 卡片（角色卡、道具卡、场景卡）专用，没写 card_* 的画风照旧用上面几项。
        # 上面的 prefix/lighting 是给分镜写的：「非摆拍、生活化瞬间、人物在环境里、侧光或侧逆光」拿去出角色卡，
        # 主角全身立绘出成了剧照式的侧脸（2026-12-12）；「人物在环境里」放进空镜场景卡、道具卡也会招来人。
        "card_prefix": "电影/电视剧实拍质感，真实拍摄，非CG",
        "card_lighting": "柔和的棚拍主光从镜头左前方约三十度打来，脸的两边都受光、五官清楚，阴影自然过渡",
        # 去掉 shallow depth of field：全身卡要从头到鞋都清楚
        "card_quality": "cinematic realism, shot on ARRI Alexa, 50mm lens, visible pores, fine vellus hair, subsurface scattering, natural skin texture, matte not oily, micro-asymmetry in features, unretouched, photoreal human, 8K",
        # 去掉 flat front lighting / studio beauty light：卡片本来就要正面受光、棚拍光
        "card_negative": "plastic skin, wax figure, airbrushed, doll-like, cartoon, anime, CGI render, porcelain skin, beauty filter, over-smoothed, waxy highlights, symmetrical AI face, glossy sheen, HDR glow",
    },
}

def card_style(style: str) -> dict:
    """出卡（角色卡、道具卡、场景卡）用的画风：画风里写了 card_prefix / card_lighting / card_quality / card_negative
    的用卡片专用的那几项，没写的和分镜一样。3D仿真人 写了（它的分镜前缀拿去出卡会出侧脸、招来人），
    民国厚涂 写了（分镜前缀里的「烟火气」会给角色卡画上火场背景）。"""
    si = dict(STYLE_PRESETS.get(style, STYLE_PRESETS["三渲二国风"]))
    for k in ("prefix", "lighting", "quality", "negative"):
        if si.get(f"card_{k}"):
            si[k] = si[f"card_{k}"]
    return si


GENRE_PRESETS = {
    "仙侠": "门派纷争 / 修仙问道 / 御剑飞行 / 法宝秘术",
    "宫斗": "宫廷权谋 / 妃嫔博弈 / 皇家礼仪 / 雕梁画栋",
    "江湖": "快意恩仇 / 武林纷争 / 客栈酒肆 / 刀光剑影",
    "都市": "现代都市 / 商战 / 情感纠葛 / 职场风云",
}

# 竖屏尺寸映射（Agnes Image 支持）
IMAGE_SIZES = {
    "portrait": "768x1344",   # 接近 9:16
    "landscape": "1344x768",  # 16:9
    "square": "1024x1024",    # 1:1
}


DEFAULT_TRANSITION = 0.1  # 镜头间交叉淡化默认时长（秒）；项目 meta.transition 可覆盖。
# 原为 0.8：台词按固定语速铺满整镜，交叠 0.8s 会吃掉前一镜最后、后一镜最前的字；用户试看后认为 0.5 也偏长，定 0.3（2026-11-30）


def image_size_for(aspect: str | None) -> str:
    """项目画幅 → 生图尺寸。默认竖屏 9:16；meta.aspect == "landscape" 时横屏。
    视频(keyframe 模式)画幅跟随首帧图片，所以这里决定了成片画幅。"""
    return IMAGE_SIZES["landscape"] if aspect == "landscape" else IMAGE_SIZES["portrait"]

# 视频时长 → num_frames 映射（必须满足 8n+1 且 ≤441）
# frame_rate = 24
SCENE_DURATION_MAP = {
    5: 121,    # 5s → 121 frames (5.04s)
    10: 241,   # 10s → 241 frames (10.04s)
    15: 361,   # 15s → 361 frames (15.04s)
}

DEFAULTS = {
    "duration_total": 180,
    "scene_duration": 5,
    "style": "三渲二国风",
    "genre": "仙侠",
    "size": "portrait",
    "enable_tts": True,
    "enable_sfx": True,
    "enable_bgm": False,
}

# 音效提示词模板（用于描述场景音效）
SFX_TEMPLATES = {
    "剑气": "sword slash, metallic whoosh, sharp blade cutting air",
    "法术": "magical energy burst, mystical sparkle, ethereal power",
    "爆炸": "explosion, impact, debris scattering, low rumble",
    "风声": "wind howling, gusty breeze, air rushing",
    "水声": "water flowing, stream bubbling, gentle splash",
    "脚步声": "footsteps on stone, echoing in corridor",
    "心跳": "heartbeat, rhythmic thumping, tense atmosphere",
    "雷鸣": "thunder rumble, storm approaching, dramatic",
    "鸟鸣": "birds chirping, peaceful nature, morning ambience",
    "战斗": "clashing weapons, combat, intense action",
}

# 场景背景音合成配方：根据 location/mood/action 关键词本地合成（ffmpeg，免费）
# 每个配方：noise 颜色 + 滤波链（已含音量）。部分"史诗/肃杀"类额外叠加低频 drone。
AMBIENT_RECIPES = {
    "water":  ("pink",  "bandpass=f=1400:w=1.5,volume=0.55"),
    "fire":   ("brown", "lowpass=f=900,highpass=f=90,volume=0.6"),
    "wind":   ("brown", "lowpass=f=520,volume=0.55"),
    "battle": ("brown", "lowpass=f=700,volume=0.5"),
    "calm":   ("pink",  "lowpass=f=1300,volume=0.3"),
    "tense":  ("brown", "lowpass=f=300,volume=0.5"),
    "epic":   ("brown", "lowpass=f=800,volume=0.5"),
    "magic":  ("pink",  "highpass=f=2200,volume=0.32"),
    "neutral":("brown", "lowpass=f=850,volume=0.42"),
}
# 关键词 → 配方名（按优先级匹配）
AMBIENT_KEYWORD_MAP = [
    (("水", "河", "海", "雨", "溪", "波", "潮", "浪", "潭", "湖"), "water"),
    (("火", "焰", "熔", "炎", "焚", "灼"), "fire"),
    (("风", "云", "崖", "空", "天", "夜", "月", "雪", "雾"), "wind"),
    (("战", "斗", "杀", "剑", "兵", "击", "爆", "碎", "爪", "刃"), "battle"),
    (("庙", "宫", "殿", "禅", "山", "林", "幽", "静", "竹", "谷"), "calm"),
    (("法", "术", "灵", "阵", "符", "光", "网", "数", "幻", "晶"), "magic"),
]
# 这些氛围额外叠加一层 56Hz 低频 drone（压迫感 / 史诗感）
AMBIENT_DRONE_MOODS = {"肃杀", "紧张", "危急", "暴怒", "恐怖", "悲壮", "惨烈",
                       "震撼", "壮阔", "磅礴", "诡谲", "神秘", "压抑", "混乱"}


# ===================== Checkpoint =====================

class Checkpoint:
    def __init__(self, project_dir: pathlib.Path):
        self.path = project_dir / ".checkpoint.json"
        self.data = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text())
            except Exception:
                self.data = {}

    def is_done(self, step: str) -> bool:
        return self.data.get(step) == "done"

    def mark_done(self, step: str):
        self.data[step] = "done"
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2))

    def mark_running(self, step: str):
        self.data[step] = "running"
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2))


# ===================== RPM 限流 =====================

class RateLimiter:
    """简单的 RPM 限流器，确保每分钟不超过 20 次请求。"""

    def __init__(self, rpm: int = 18):  # 留 2 个余量
        self.rpm = rpm
        self.timestamps: list[float] = []

    def wait(self):
        now = time.time()
        # 清理 60s 前的记录
        self.timestamps = [t for t in self.timestamps if now - t < 60]
        if len(self.timestamps) >= self.rpm:
            oldest = self.timestamps[0]
            sleep_time = 60 - (now - oldest) + 0.5
            if sleep_time > 0:
                print(f"  ⏳ RPM 限流，等待 {sleep_time:.1f}s...")
                time.sleep(sleep_time)
        self.timestamps.append(time.time())


# ===================== 步骤 1：剧本生成 =====================

def generate_script(client: AgnesClient, theme: str, style: str, genre: str,
                    n_scenes: int, scene_duration: int, rate_limiter: RateLimiter,
                    out_path: pathlib.Path, cp: Checkpoint,
                    mode: str = "dialogue", monologue: bool = False) -> dict:
    """用 agnes-2.0-flash 生成剧本 JSON。"""

    if cp.is_done("script"):
        print("✅ 剧本已存在，跳过")
        return json.loads(out_path.read_text())

    print(f"\n📝 步骤 1/5：生成剧本（{n_scenes} 个镜头）...")
    cp.mark_running("script")

    style_info = STYLE_PRESETS.get(style, STYLE_PRESETS["三渲二国风"])
    genre_info = GENRE_PRESETS.get(genre, genre)

    # 解说 / 独白模式：强制单一旁白声轨串成连贯故事线
    if mode == "narration":
        _voice = "主角第一人称独白" if monologue else "第三人称解说"
        narration_block = f"""
## 本片采用「{_voice}」形式（解说漫剧 / 独白漫剧）
- 每个镜头额外输出 `narration` 字段（字符串，12-24字），由单一旁白声讲述
- 全部镜头的 narration 必须串成一条有因果、连贯的故事线：逐镜推进情节（建制→发展→高潮→收尾），前后句环环相扣，听完即知发生了什么、为何发生
- dialogue 字段必须为空数组 []（不出角色对白）
- 这条 narration 是整支短片唯一的"讲故事"声轨，禁止孤立、与上下文无关的碎句
"""
    else:
        narration_block = ""

    prompt = f"""你是一位专业的漫剧编剧兼分镜师，擅长写出有因果、有潜台词、画面感极强的剧本。请根据以下信息生成分幕剧本，输出严格 JSON。

主题：{theme}
风格：{style}
类型：{genre_info}
{narration_block}总镜头数：{n_scenes}
每镜头时长：{scene_duration}秒

## 叙事结构
- 开头（1-3镜）：建立世界观与主角困境，交代动机
- 发展：冲突升级，角色目标清晰，靠对白与动作推进因果
- 高潮（倒数2-3镜）：最激烈对抗 / 反转 / 抉择
- 结尾（最后1镜）：情感落点，留余韵

## 对白规范（重中之重，旧版对白太空洞）
- 每句对白必须"推动剧情或揭示性格"，禁止无意义的单字感叹（如"格！""破阵！""罢了…"）
- 对白要像真实人物会说的话：有意图、有潜台词、有情绪层次，可多镜串成一段对话
- 每句 10-25 字；对白对象的 intent 字段写明"这句台词想达成什么"（推进关系/设套/劝降/点破真相/掩饰恐惧…）
- 不是每个镜头都要对白，但凡有对白必须有意义、能被观众记住

## 人物站位 / 构图（blocking，必填）
- 每个镜头用 blocking 写明：每个出场角色在画面中的位置（左/右/中、前景/后景、高低）、彼此间距、与镜头的关系
- 例："林策立于画面左下三分线，渊魇悬右上方俯压，二人成对角线对峙；墨锋在远景中景中线，形成三角制衡"

## 画面描述规范（action + visual，单镜头描述至少 120 字，比旧版翻倍）
- action：连续具体的视觉动作（人物动作、表情变化、衣袂/发丝动态、环境变化），像描述一段影像
- visual：补充环境质感 / 光影 / 关键道具 / 色彩氛围（80-120 字）
- 好例："凌寒闭目凝神，残剑骤然迸发刺目金芒，剑气瞬间冻结漫天飞石，碎石悬停如星"
- 差例："凌寒使用绝招打败了对手"

## 镜头语言
交替 远景/中景/近景/特写/推/摇/俯/仰；远景建环境，特写给情绪

输出 JSON（严格）：
{{
  "title": "剧名（四或五字，有诗意）",
  "characters": [
    {{"id": "C1", "name": "角色名", "visual": "详细外观（服装/发色/体型/标志性配饰武器）≥40字", "personality": "性格2-3词", "age": "年龄", "voice": "声音特质（音色/年龄感/语气，如：低沉醇厚、从容带笑的中年男声）"}}
  ],
  "scenes": [
    {{
      "id": "S01",
      "location": "场景地点（含环境细节）",
      "time": "时间",
      "characters": ["C1"],
      "action": "连续视觉动作描述（≥120字，画面感强）",
      "visual": "光影/质感/道具/色彩补充（80-120字）",
      "blocking": "人物站位与构图（谁在画面何处、彼此关系、与镜头关系）",
      "dialogue": [{{"character": "C1", "text": "有叙事意义的台词（10-25字）", "intent": "这句台词背后的意图"}}],
      "narration": "解说/独白词（narration 模式必填，dialogue 模式填空字符串）",
      "camera": "镜头运动",
      "mood": "氛围词"
    }}
  ]
}}

要求：
1. 角色 2-4 个，外观可辨识（颜色对比、标志性配饰）
2. 对白必须有 intent 且推动叙事，禁止空洞感叹
3. 每个镜头含 action + visual + blocking 三字段，描述量翻倍
4. 首镜必为远景建环境，末镜有情感冲击
5. 只输出 JSON，不要其他文字"""

    last_err = None
    script = None
    for attempt in range(3):
        rate_limiter.wait()
        try:
            result = client.chat(
                messages=[{"role": "user", "content": prompt}],
                model="agnes-3.0-flash",  # agnes-2.0-flash 已下线
                temperature=0.85,
                max_tokens=32000,
            )
        except Exception as e:
            last_err = e
            print(f"  ⚠️ 剧本生成请求失败（{attempt+1}/3）：{e}，重试...")
            continue

        # 提取 JSON — 更健壮的解析逻辑
        json_str = result.strip()
        # 1) 去除 markdown 代码块包装
        if "```json" in json_str:
            json_str = json_str.split("```json", 1)[1]
            # 取第一个 ``` 之前的内容
            if "```" in json_str:
                json_str = json_str.split("```", 1)[0]
        elif "```" in json_str:
            parts = json_str.split("```")
            if len(parts) >= 3:
                json_str = parts[1]
        # 2) 定位第一个 { 和最后一个 }，截取纯 JSON
        first_brace = json_str.find("{")
        last_brace = json_str.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            json_str = json_str[first_brace:last_brace + 1]
        # 3) 去除可能存在的尾部逗号（trailing comma）
        json_str = re.sub(r',\s*([}\]])', r'\1', json_str)
        # 4) 解析，失败时保存原始响应用于调试
        try:
            script = json.loads(json_str.strip())
            break
        except json.JSONDecodeError as e:
            last_err = e
            debug_path = out_path.parent / "_script_debug.txt"
            debug_path.write_text(f"=== JSON PARSE ERROR ===\n{e}\n\n=== RAW RESPONSE ===\n{result}\n\n=== CLEANED JSON ===\n{json_str}\n")
            print(f"  ⚠️ JSON 解析失败（{attempt+1}/3）：{e}，重试生成...")
            # 强化提示后重试
            prompt = prompt + "\n\n⚠️ 上一次输出不是合法 JSON，请严格只输出一个完整 JSON 对象，不要任何多余文字、不要省略任何逗号、不要截断。"
            continue
    if script is None:
        raise RuntimeError(f"剧本生成 3 次均失败: {last_err}")

    # 确保每个场景都有 mood 字段
    for scene in script.get("scenes", []):
        if "mood" not in scene:
            scene["mood"] = "紧张"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(script, ensure_ascii=False, indent=2))
    cp.mark_done("script")
    print(f"  ✅ 剧本已保存：{out_path}")
    return script


def _extract_json_array(text: str) -> list | None:
    """从模型输出中尽力解析出一个 JSON 数组（容错：去代码围栏/截断/尾逗号）。"""
    t = (text or "").strip()
    if "```json" in t:
        t = t.split("```json", 1)[1]
        if "```" in t:
            t = t.split("```", 1)[0]
    elif "```" in t:
        parts = t.split("```")
        if len(parts) >= 3:
            t = parts[1]
    first = t.find("[")
    last = t.rfind("]")
    if first != -1 and last != -1 and last > first:
        t = t[first:last + 1]
    t = re.sub(r',\s*([}\]])', r'\1', t)
    try:
        obj = json.loads(t.strip())
        if isinstance(obj, list):
            return obj
    except json.JSONDecodeError:
        pass
    return None


def _improve_chunk(client: AgnesClient, rate_limiter: RateLimiter,
                   chunk_scenes: list, chunk_idx: int, chunk_total: int) -> list | None:
    """升级一小批镜头（分块以降低超长 JSON 出错概率）。失败返回 None。"""
    prompt = f"""你是一位资深漫剧编剧。下面是一批（{len(chunk_scenes)} 个）已生成剧本的镜头 JSON 数组。请在不改变每个镜头的 id / location / time / camera / mood / characters 字段的前提下，对这批镜头做"质量升级"，只输出升级后的 JSON 数组（以 [ 开头、] 结尾），不要其他任何文字：

1. 对白升级：对白保持为数组，每条对象含 "character"（角色 id，如 "C1"）、"text"（改写后的台词，10-25字，能推动剧情或揭示性格、有潜台词、像真人会说的话）、"intent"（这句台词背后的意图，如"劝降/点破真相/掩饰恐惧"）。把空洞单字感叹扩写成有信息量的短句。
2. 站位升级：为每个镜头补一个 "blocking" 字段，说明每个出场角色在画面中的位置（左/右/中、前景/后景、高低）、彼此间距、与镜头的关系（≥30字）。
3. 描述翻倍：把每个镜头的 "action" 扩写到 ≥120 字（连续具体视觉动作：人物动作、表情、衣袂发丝动态、环境变化），并补一个 "visual" 字段（80-120字：光影/质感/道具/色彩氛围）。保留原有情节要点，只是写得更具体。

原镜头数组：
{json.dumps(chunk_scenes, ensure_ascii=False, indent=2)}
"""
    last_err = None
    for attempt in range(3):
        rate_limiter.wait()
        try:
            result = client.chat(
                messages=[{"role": "user", "content": prompt}],
                model="agnes-3.0-flash",  # agnes-2.0-flash 已下线
                temperature=0.7,
                max_tokens=8000,
            )
        except Exception as e:
            last_err = e
            print(f"  ⚠️ 第{chunk_idx+1}/{chunk_total}批优化请求失败（{attempt+1}/3）：{e}，重试...")
            continue
        arr = _extract_json_array(result)
        if arr is not None:
            return arr
        last_err = "JSON 解析失败"
        print(f"  ⚠️ 第{chunk_idx+1}/{chunk_total}批 JSON 解析失败（{attempt+1}/3），重试...")
    print(f"  ⚠️ 第{chunk_idx+1}/{chunk_total}批 3 次均失败，沿用原镜头")
    return None


def improve_existing_script(client: AgnesClient, script: dict, rate_limiter: RateLimiter,
                              out_path: pathlib.Path) -> dict:
    """在保留剧情主线 / 角色 / 标题的前提下，升级现有剧本：

    - 把空洞对白改写为有叙事意义、带潜台词、含 intent 的台词
    - 为每个镜头补上 blocking（人物站位 / 构图）
    - 把 action / visual 描述量翻倍（画面更具体）

    用于"优化剧本"而不丢失已生成视频对应的剧情。
    """
    print(f"\n✨ 优化现有剧本（对白 / 站位 / 描述翻倍，分块升级）...")

    orig_scenes = script.get("scenes", [])
    merged = [dict(s) for s in orig_scenes]  # 占位，按 id 回写
    chunk_size = 4
    chunks = [orig_scenes[i:i + chunk_size] for i in range(0, len(orig_scenes), chunk_size)]
    total = len(chunks)

    for ci, ch in enumerate(chunks):
        arr = _improve_chunk(client, rate_limiter, ch, ci, total)
        if not arr:
            continue
        amap = {s.get("id"): s for s in arr if isinstance(s, dict) and s.get("id")}
        for s in ch:
            up = amap.get(s["id"])
            if not up:
                continue
            new_s = dict(s)  # 继承原字段（id/location/time/camera/mood/characters）
            for fld in ("dialogue", "blocking", "action", "visual"):
                if up.get(fld) not in (None, "", []):
                    new_s[fld] = up[fld]
            new_s.setdefault("blocking", s.get("blocking", ""))
            new_s.setdefault("visual", s.get("visual", ""))
            new_s.setdefault("action", s.get("action", ""))
            new_s.setdefault("dialogue", s.get("dialogue", []))
            idx = next((k for k, o in enumerate(orig_scenes) if o["id"] == s["id"]), None)
            if idx is not None:
                merged[idx] = new_s

    improved = {**script, "scenes": merged}
    improved.setdefault("title", script.get("title", ""))
    improved.setdefault("characters", script.get("characters", []))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(improved, ensure_ascii=False, indent=2))
    print(f"  ✅ 剧本已优化：{out_path}（{len(merged)} 镜）")
    return improved


# ===================== 步骤 2：角色三联卡 =====================

def compose_char_sheet(char_dir: pathlib.Path, cid: str) -> pathlib.Path | None:
    """把 {cid}_full.png（正面，画质最高）和 {cid}_sideback.png（侧面 + 背面）横向拼成 {cid}_sheet.png。

    两张缩放到同样高，正面贴在最左边。sheet 已存在且比两张原图都新就不重拼。
    缺任一张原图返回已有的 sheet（旧项目的模型直出三视图照常用）或 None。"""
    from PIL import Image
    full, sb, out = (char_dir / f"{cid}_{k}.png" for k in ("full", "sideback", "sheet"))
    if not (full.exists() and sb.exists()):
        return out if out.exists() else None
    if out.exists() and out.stat().st_mtime >= max(full.stat().st_mtime, sb.stat().st_mtime):
        return out
    with Image.open(full) as f, Image.open(sb) as s:
        f, s = f.convert("RGB"), s.convert("RGB")
        # 横屏项目的全身立绘是横幅（人居中、两边大片空白，如某个横屏项目的 X01）：居中裁成竖幅再拼
        if f.width > f.height * 0.6:
            cw = int(f.height * 0.6)
            x0 = (f.width - cw) // 2
            f = f.crop((x0, 0, x0 + cw, f.height))
        # 按两张里高的那张对齐（通常是正面 1312）：正面不缩，保住脸部细节；侧背图放大一点
        h = max(f.height, s.height)
        f = f.resize((round(f.width * h / f.height), h), Image.LANCZOS) if f.height != h else f
        s = s.resize((round(s.width * h / s.height), h), Image.LANCZOS) if s.height != h else s
        canvas = Image.new("RGB", (f.width + s.width, h), s.getpixel((2, 2)))
        canvas.paste(f, (0, 0))
        canvas.paste(s, (f.width, 0))
        tmp = out.with_suffix(".tmp.png")
        canvas.save(tmp)
        tmp.replace(out)
    print(f"    ✅ sheet（正面立绘 + 侧背拼成三视图）")
    return out


def character_card_prompts(char: dict, style: str) -> dict:
    """角色卡各张图的出图提示词：{"full", "close", "sideback", 主角再加 "expr"}。出卡和审片页（按当前圣经重拼）共用。
    char 要有 visual，可选 personality、tier、ref_image（用户提供的参考图，有它全身立绘就照着画）。"""
    style_info = card_style(style)
    style_prefix = style_info["prefix"]
    quality_tags = style_info.get("quality", "masterpiece, best quality, ultra detailed")
    negative_tags = style_info.get("negative", "")
    avoid_hint = f"，avoid: {negative_tags}" if negative_tags else ""
    photoreal = bool(style_info.get("photoreal"))
    # 性格整句（含口头禅、方言、能力这些非外观信息）直接塞进出图提示词会画歪：
    # 钱五「笑里藏刀，口头禅「账要留尾」」整句喂进去，模型按字面画出一脸讨好的猥琐侧脸偷笑；
    # 苏蘅「爱笑，难过时反而不哭，低头干活。懂草药……」整句喂进去，把人画成了手游萌系甜妹（用户 2026-12-06 反馈）。
    # 只取第一个逗号/分号/句号前的短语当「气质」，别把整段性格、台词、技能都塞进画面提示词
    pers_raw = (char.get("personality") or "").strip()
    pers = re.split(r"[，,；;。]", pers_raw)[0].strip() if pers_raw else ""
    # 用户自己提供的参考图（系列剧「角色与道具」页上传，比如在网页 AI 上反复试出来的正面图）：
    # full 以它为参考图生成，其余几张同时参考 full 和它
    user_ref = char.get("ref_image")
    # 四足动物（定妆描述里写了「四足」，比如宠物狗）：模板里的「站姿」会让模型把它画成用后腿站起来的人形
    quadruped = "四足" in char["visual"]
    pose = "四条腿着地的自然姿态（四足动物，不用后腿站起来）" if quadruped else "自然站姿"
    # 无五官的角色（傀儡、假人这类，定妆里写了「没有五官」）：侧面模板里「一只眼睛、一只耳朵」会逼模型给它画脸（2026-12-07 傀儡侧视图长出人脸）
    faceless = "没有五官" in char["visual"]
    side_face = ("头部在侧面看也和正面一样：没有眼睛、鼻子、嘴、耳朵，只有头部本身的轮廓和表面材质，侧面看不到任何脸部凹凸"
                 if faceless else "只看得见一只眼睛、一只耳朵和侧脸轮廓")
    follow_ref = ("严格按参考图里的角色来画：外形、体型、配色、五官、发型、服装都和参考图一致，"
                  f"只把姿势改成{pose}、背景换成纯净渐变背景，") if user_ref else ""
    # 全身立绘要写死正面：模板原来没写朝向，3D仿真人出成了侧脸（2026-12-12）。三视图的正面直接用这张，
    # 侧面、背面另出。四足动物身体是横的，不写正面
    front = "" if quadruped else "正面朝向镜头，脸和身体都朝前，双眼平视镜头，"
    front_tag = "" if quadruped else "full body front view, facing the camera，"
    front_avoid = "" if quadruped else ", profile, side view, three-quarter view, looking away, head turned"
    prompts = {
        "full": (
            f"{style_prefix}，{'演员全身定妆照' if photoreal else '角色全身立绘设定图'}，{front}{follow_ref}{char['visual']}，"
            f"{pers + '气质，' if pers else ''}{pose}，居中构图，纯净渐变背景，"
            f"全身可见，手脚完整，精致服装纹理，studio lighting with soft shadows，{style_info['lighting']}，"
            f"{'' if photoreal else '角色设定画，concept art，'}{front_tag}{quality_tags}"
            f"{(avoid_hint + front_avoid) if avoid_hint else (('，avoid: ' + front_avoid[2:]) if front_avoid else '')}"
        ),
        # 构图要求放在外观描述前面、末尾再说一次：参考图是全身立绘，外观描述又从头写到鞋，
        # 2026-12-06 重出时 13 张里 8 张照搬成了全身像，脸只有指甲盖大，起不到「看清五官」的作用
        "close": (
            f"{style_prefix}，角色头肩特写肖像，画框只到胸口：画面下沿切在胸口，看不到腰、手、腿和鞋，"
            f"脸占画面高度的一半左右，正面平视；参考图只用来确定长相、发型和上衣，不要照搬参考图的全身构图；"
            f"人物：{char['visual']}；{pers + '神情，' if pers else ''}细腻面部表情，"
            f"眼神光，精致五官，头发丝缕分明，studio lighting with soft shadows，{style_info['lighting']}，"
            f"close-up head and shoulders portrait, face fills the frame，{quality_tags}{avoid_hint}, full body, legs, feet"
        ),
        # 三视图拆开出：模型只画侧面 + 背面两个全身，正面直接复用高清全身立绘，出完拼成 {cid}_sheet.png。
        # 以前一张图里画正/侧/背三个人，每人只分到 1/3 画幅，正面脸糊，分镜照着画出来像厚涂儿童画（用户 2026-12-06）
        "sideback": (
            # 只写「左侧面全身」时模型照抄参考图的正面（2026-12-06 首试 3 张全是正面），要把侧面的样子写死
            f"{style_prefix}，角色设定图，同一个人物的两个视角，参考图是正面，这张图不画正面：左边是 90 度正侧面全身（profile view），"
            f"{'身体和头都转向画面左侧' if faceless else '身体和脸都转向画面左侧，鼻尖朝左'}，{side_face}；右边是背面全身（back view），完全看不到脸，"
            f"{'两个四条腿着地的姿态并排（四足动物，不用后腿站起来；侧面视角能看到四条腿都踩在地上，身体是横向的）' if quadruped else '两个站姿并排，人物占满画面高度'}，"
            f"纯浅灰色背景，没有任何场景、地面纹理和光效，均匀柔和的棚拍光，{style_info['lighting']}；人物：{char['visual']}；"
            f"两个视角的发型、服装、配色、随身物品和参考图完全一致，精致服装纹理，背面能清楚看到后脑勺和后背的服装细节；"
            f"{quality_tags}，画面中不要出现任何文字，avoid: {negative_tags + ', ' if negative_tags else ''}front view, facing camera, three-quarter view"
        ),
    }
    if char.get("tier") == "main":
        prompts["expr"] = (
            f"{style_prefix}，角色表情设定图，同一个人物的六个头肩像排成两行三列，依次是：平静、笑、愤怒、惊讶、害怕、悲伤；"
            f"每一格只画头和肩膀，画框下沿切在锁骨，看不到腰、腿和鞋；参考图只用来确定长相和发型，不要照搬参考图的全身构图；"
            f"纯浅灰色背景，均匀柔和的棚拍光；人物：{char['visual']}；六格的发型、服装、五官完全一致，只有表情不同；"
            f"close-up head and shoulders, 2x3 grid of faces，{quality_tags}，画面中不要出现任何文字{avoid_hint}, full body, legs, feet"
        )
    return prompts


def generate_characters(client: AgnesClient, script: dict, style: str,
                        char_dir: pathlib.Path, cp: Checkpoint,
                        rate_limiter: RateLimiter, aspect: str = "portrait",
                        image_model: str | None = None) -> dict:
    """用 agnes-image-2.1-flash 为每个角色出图：全身立绘、半身特写、侧面+背面（再和全身立绘拼成三视图）；tier == "main" 的角色再出一张表情图。

    三视图（{cid}_sheet.png）是分镜的首选参考图（pick_storyboard_ref）：全身立绘被当参考图时，分镜会照搬
    正面站桩和背景（规则 7c）。原来的 Q 版头像从来没被流水线用到，2026-12-01 起不再生成。
    aspect: portrait(默认)/landscape，只影响全身和半身。
    image_model：出图模型（第四轮任务 1）。角色卡不跟每镜走：不给时系列剧用圣经「出图模型」、其他项目用项目的出图模型。"""
    import compilers
    ic = compilers.image_get(image_model or compilers.card_image_model(char_dir.parent))

    if cp.is_done("characters"):
        print("✅ 角色卡已存在，跳过")
        manifest_path = char_dir / "manifest.json"
        if manifest_path.exists():
            return json.loads(manifest_path.read_text())
        return {}

    print(f"\n🎨 步骤 2/5：生成角色三联卡（{len(script['characters'])} 个角色）...")
    cp.mark_running("characters")

    manifest = {}
    # 出图时用的提示词记进 manifest（"prompts": {图类: 原文}），审片页拿来展示；没重出的图沿用上次记下的
    try:
        old_manifest = json.loads((char_dir / "manifest.json").read_text(encoding="utf-8"))
    except Exception:
        old_manifest = {}

    for char in script["characters"]:
        cid = char["id"]
        if char.get("no_card"):  # 系列剧里只出现一镜的临时人物：不出卡，长相只靠 keyframe 文字
            continue
        print(f"  生成角色 {char['name']}（{cid}）...")

        # 每种图一张——全身 / 半身特写 / 三视图（/ 表情）
        # 关键：先生成 full 立绘（文生图），再以 full 为参考图生图生成其余几张，
        # 保证同一角色的各张图外观严格一致（发型/服饰/五官锁定），提升跨片段一致性。
        prompts = character_card_prompts(char, style)
        user_ref = char.get("ref_image")
        quadruped = "四足" in char["visual"]
        # 侧+背：两个站着的人用方图，每人约 512×1024，和全身立绘一样高；四足动物身体是横的，用横幅。表情图是 2×3 宫格，用横幅
        sizes = {"sideback": "1792x1024" if quadruped else "1024x1024", "expr": "1792x1024"}

        char_images = []
        used_prompts = dict((old_manifest.get(cid) or {}).get("prompts") or {})
        full_path = None
        # 若 full 已存在，加载为后续 close/chibi 的参考基准（支持断点续跑）
        existing_full = char_dir / f"{cid}_full.png"
        if existing_full.exists():
            full_path = existing_full

        for img_type, prompt in prompts.items():
            out_path = char_dir / f"{cid}_{img_type}.png"
            if out_path.exists():
                print(f"    {img_type} 已存在，跳过")
                char_images.append(str(out_path))
                if img_type == "full":
                    full_path = out_path
                continue

            # 其余几张以 full 立绘作为参考图（图生图），锁定同一角色外观
            ref = None
            if img_type != "full" and full_path is not None and full_path.exists():
                ref = [str(full_path)]
            if user_ref:
                ref = (ref or []) + [str(user_ref)]

            rate_limiter.wait()
            try:
                ic.generate_to_file(client, prompt=prompt, out_path=out_path,
                                    size=sizes.get(img_type) or ic.size_for(aspect), reference_images=ref)
                char_images.append(str(out_path))
                used_prompts[img_type] = prompt
                if img_type == "full":
                    full_path = out_path
                print(f"    ✅ {img_type}")
            except Exception as e:
                print(f"    ❌ {img_type} 失败：{e}")

        # 拼三视图：正面（全身立绘）+ 侧面和背面。sideback 是中间产物，不进 manifest；sheet 进 manifest（分镜首选参考图）
        sheet = compose_char_sheet(char_dir, cid)
        char_images = [p for p in char_images if not p.endswith("_sideback.png")]
        if sheet and str(sheet) not in char_images:
            char_images.insert(0, str(sheet))

        manifest[cid] = {
            "name": char["name"],
            "images": char_images,
            **({"prompts": used_prompts} if used_prompts else {}),
        }

    manifest_path = char_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    cp.mark_done("characters")
    print(f"  ✅ 角色卡已保存：{char_dir}")
    return manifest


# ===================== 步骤 3：分镜关键帧 =====================

def scene_seconds(scene: dict, default: int = 5) -> str:
    """本镜视频时长（Agnes 2.5 接受 "4"–"12" 秒字符串）：v2 剧本按台词量逐镜设定 seconds，否则用项目默认。"""
    try:
        sec = int(round(float(scene.get("seconds") or default)))
    except (TypeError, ValueError):
        sec = int(default)
    return str(min(12, max(4, sec)))


def _scene_lines(scene: dict) -> list:
    """统一取本镜台词：v2 剧本用 lines（含 type: os/dialogue/shout），旧剧本用 dialogue（视为对白）。"""
    if scene.get("lines"):
        return [l for l in scene["lines"] if (l.get("text") or "").strip()]
    return [{"type": "dialogue", "character": d.get("character", ""), "text": d.get("text", "")}
            for d in (scene.get("dialogue") or []) if (d.get("text") or "").strip()]


def pick_storyboard_ref(images: list[str]) -> str | None:
    """分镜参考图：优先角色三视图（{cid}_sheet.png，正面是全身立绘、侧/背是模型出的，见 compose_char_sheet），没有再用全身立绘。

    全身立绘是正面站姿、带场景背景，图生图时会被当成构图模板——分镜几乎都画成正面站桩、连背景一起照搬
    （docs/漫剧剧本规则.md 第 7c 条，2026-11-30 对比实验）。三视图没有场景，也给了背面，模型只取长相和服装。
    """
    existing = [img for img in images if pathlib.Path(img).exists()]
    return (next((img for img in existing if "_sheet" in pathlib.Path(img).name), None)
            or next((img for img in existing if "full" in pathlib.Path(img).name), None))


# agnes-image 参考图上限（第四轮任务 1 起在出图注册表 registry.IMAGE_MODELS 的 max_refs，这里留个名字给老代码）
MAX_STORYBOARD_REFS = 4


def project_style(project_dir: pathlib.Path, meta: dict | None = None) -> str:
    """项目画风名。系列剧的项目每次都从圣经「画风」读：meta.json 里的只是转换那一刻抄的，圣经换了画风、
    没重新转换的集会继续用旧画风出图（2026-12-06：第3集换画风后还是国风厚涂）。
    原在 web/server.py，第二轮任务 1.4 挪到这里，给 Seedance 编译器按名字取画风（不再按对象身份反查）。"""
    p = pathlib.Path(project_dir)
    if meta is None:
        try:
            meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    src = meta.get("source")
    if meta.get("series") and src and pathlib.Path(src).parent.parent.is_dir():
        try:
            import series as series_mod
            cfg, _ = series_mod.load_series(pathlib.Path(src).parent.parent)
            if cfg.get("style"):
                return cfg["style"]
        except (Exception, SystemExit) as e:  # 找不到圣经时 series.py 是 raise SystemExit
            print(f"⚠️ {p.name} 读圣经画风失败，用 meta.json 里的：{e}")
    return meta.get("style", "三渲二国风")


def style_key(style: str) -> str:
    """画风名 → STYLE_PRESETS 里实际用的那个键（不认识的画风按三渲二国风出，和 STYLE_PRESETS.get 的回退一致）。"""
    return style if style in STYLE_PRESETS else "三渲二国风"


def load_item_manifest(project_dir: pathlib.Path) -> dict:
    """道具卡 manifest（项目 items/manifest.json，系列剧由 scripts/series.py convert 复制进来）。"""
    mp = project_dir / "items" / "manifest.json"
    if mp.exists():
        try:
            return json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def load_scene_manifest(project_dir: pathlib.Path) -> dict:
    """场景卡 manifest（项目 scenes/manifest.json，系列剧的固定场景由 scripts/series.py convert 复制进来）。"""
    mp = project_dir / "scenes" / "manifest.json"
    if mp.exists():
        try:
            return json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def collect_storyboard_refs(scene: dict, char_manifest: dict, item_manifest: dict | None = None,
                            scene_manifest: dict | None = None,
                            max_refs: int | None = None) -> tuple[list[str], list[str], int, list[str]]:
    """本镜分镜参考图（批量与单镜接口共用）：先放出场角色（优先三视图），再放场景卡（scene["scene_ref"]），
    最后放本镜道具卡（scene["items"]），合计不超过 MAX_STORYBOARD_REFS 张，角色优先。

    返回 (参考图, 缺参考图的角色 ID, 其中道具卡张数, 超出上限被丢掉的 ID)。缺角色参考图时调用方应让本镜失败；
    缺道具卡不算失败（道具形制和辨认标记已写进 keyframe 文字）。
    max_refs：出图模型的参考图上限（第四轮任务 1，出图编译器传进来）；不给 = MAX_STORYBOARD_REFS（agnes-image 的 4 张）。
    """
    limit = max_refs or MAX_STORYBOARD_REFS
    char_refs, missing, dropped = [], [], []
    # ref_chars：系列剧转换器算好的「要挂角色卡的人」= 露脸的人（faces）；背对、远处、看不清脸的人只靠文字（2026-12-14 用户定：
    # 某剧一个四人镜头都不露脸，挂了四张三视图，场景卡被挤掉，还多画出一个站着的主角）。旧剧本没有就用 characters
    for cid in (scene["ref_chars"] if "ref_chars" in scene else scene.get("characters", [])):
        img = pick_storyboard_ref((char_manifest.get(cid) or {}).get("images", []))
        if not img:
            missing.append(cid)
        elif len(char_refs) < limit:
            char_refs.append(img)
        else:
            dropped.append(cid)
    # 场景卡：固定场景（家、店）的空镜设定图，让布局、陈设和灯每镜一样
    sid = scene.get("scene_ref")
    if sid:
        imgs = [i for i in ((scene_manifest or {}).get(sid) or {}).get("images", []) if pathlib.Path(i).exists()]
        if imgs and len(char_refs) < limit:
            char_refs.append(imgs[0])
        elif imgs:
            dropped.append("场景")  # 角色已占满名额：以前悄悄不挂，现在也报出来
    item_refs = []
    # ref_items：系列剧转换器算好的「要挂卡的道具」（去掉了角色定妆里自带的随身物）；旧剧本没有就用 items
    for iid in (scene["ref_items"] if "ref_items" in scene else scene.get("items")) or []:
        imgs = [i for i in ((item_manifest or {}).get(iid) or {}).get("images", []) if pathlib.Path(i).exists()]
        if not imgs:
            continue
        if len(char_refs) + len(item_refs) < limit:
            item_refs.append(imgs[0])
        else:
            dropped.append(iid)
    return char_refs + item_refs, missing, len(item_refs), dropped


# 定妆文字里描述神态的小句：每一镜都追加会把本镜要的表情冲掉（周易定妆里的「目光沉静锐利」让中枪镜头一脸平静，2026-12-05）
_LOOK_EXPRESSION = re.compile(r"目光|眼神|神情|神色|表情|总挂着笑|不怒自威|不苟言笑")
# 本镜里道具被打坏时，定妆文字里那件完好的道具要拿掉，否则两句打架
_BROKEN_ITEMS = (("玉佩", re.compile(r"弹坑|打坏|玉佩[^。]{0,60}(裂|碎)|(裂|碎)[^。]{0,20}玉佩")),)


def look_for_shot(desc: str, shot_text: str) -> str:
    """定妆文字 → 本镜可用的外观描述：去掉神态小句，去掉本镜里已经打坏的道具。"""
    # 道具收起来或拿到手上时，定妆里「默认拿法」那一大段会和本镜打架
    if "罗盘揣" in (shot_text or ""):
        desc = re.sub(r"左手托一只.*?不是西式烟斗；", "", desc or "", flags=re.S)
    if re.search(r"右手[^。；]{0,12}(握|抽|抡|攥)[^。；]{0,10}锤|(握|抡)[^。；]{0,8}土工锤", shot_text or ""):
        desc = re.sub(r"后腰布带右侧别着一把短柄铁锤.*?露出一截；", "", desc or "", flags=re.S)
    broken = [name for name, pat in _BROKEN_ITEMS if pat.search(shot_text or "")]
    parts = re.split(r"([，；。])", desc or "")
    out = []
    for clause, sep in zip(parts[0::2], parts[1::2] + [""]):
        if _LOOK_EXPRESSION.search(clause) or any(n in clause for n in broken) or (broken and clause == "露在衣襟外"):
            if sep == "。" and out:
                out[-1] = out[-1].rstrip("，；") + "。"
            continue
        out.append(clause + sep)
    return "".join(out).rstrip("，；")


def output_sig(prompt: str, refs: list) -> str:
    """产物指纹：提示词 + 参考图（本地文件按名字/大小/修改时间，远程按 URL）。
    分镜和视频生成时记下来，之后和「现在会发出去的」比，不一样就是上游改过、产物过期了（2026-12-06：
    换画风后剧本里残留「国风厚涂」，已出的图没人发现过期）。"""
    import hashlib
    parts = [prompt]
    for r in refs or []:
        r = str(r)
        f = pathlib.Path(r)
        if not r.startswith(("http", "data:")) and f.exists():
            st = f.stat()
            parts.append(f"{f.name}:{st.st_size}:{int(st.st_mtime)}")
        else:
            parts.append(r[:200])
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def storyboard_sig(project_dir: pathlib.Path, scene: dict, style_info: dict) -> str:
    """这一镜现在出分镜会用的指纹（和 generate_storyboard / 单镜接口拼法一致，都走 continuity.storyboard_request）。"""
    import continuity
    return continuity.storyboard_request(project_dir, scene, style_info)["sig"]


def load_char_manifest_from(project_dir: pathlib.Path) -> dict:
    mp = project_dir / "characters" / "manifest.json"
    try:
        return json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    except Exception:
        return {}


def video_sig(project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict,
              frame_info: dict, voice_refs: dict | None = None) -> tuple[str, str]:
    """视频指纹：视频提示词 + 参考音文件名 + 它用的那张分镜图的指纹（分镜重出了，视频跟着过期）。
    用 preview 形态的请求算，出片时（参考音是 base64）和事后比对（文件名）才算得一样。返回 (指纹, 提示词)。"""
    req, _ = video_request(project_dir, scene, script, style_info, frame_info, voice_refs, preview=True)
    frame = frame_info.get("sig") or frame_info.get("path") or ""
    rf = frame_info.get("refine") or {}
    if rf.get("passes"):  # 分镜图做过清晰化：图变了，之前出的视频用的是旧图
        frame += f"|refined:{','.join(rf['passes'])}:{rf.get('at', '')}"
    return output_sig(req["prompt"], [frame] + list(req.get("audios") or [])), req["prompt"]


def video_sig_record(project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict,
                     frame_info: dict, voice_refs: dict | None = None, extra: dict | None = None) -> dict:
    """视频指纹记录（写进 videos/.sigs/<镜号>.json 的内容）：总指纹、当时的提示词和分项指纹（parts，任务阶段 7：过期时报出具体是哪一项变了）。
    第二轮任务 2/3：另记用的哪个模型（video_model、model_id），extra 里放实际时长、任务 ID、token 用量等出片信息。
    旧记录没有 video_model 的，一律当作 Agnes 出的（2026-12-09 之前只有 Agnes 能出片）。
    第三轮任务 2：每个视频版本都存一份（scripts/takes.py），设为当前时原样写回 .sigs。"""
    import compilers
    import deps
    from compilers import registry
    sig, prompt = video_sig(project_dir, scene, script, style_info, frame_info, voice_refs)
    req, label = video_request(project_dir, scene, script, style_info, frame_info, voice_refs, preview=True)
    m = compilers.model_of(project_dir, scene)
    return {"sig": sig, "prompt": prompt, "parts": deps.video_parts(project_dir, scene, script, style_info, req, label),
            "video_model": m, "model_id": registry.MODELS[m]["model_id"], "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            **(extra or {})}


def record_video_sig(project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict,
                     frame_info: dict, voice_refs: dict | None = None, extra: dict | None = None) -> None:
    """把视频指纹记录（video_sig_record）写进 videos/.sigs/<镜号>.json。"""
    d = project_dir / "videos" / ".sigs"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{scene['id']}.json").write_text(json.dumps(
        video_sig_record(project_dir, scene, script, style_info, frame_info, voice_refs, extra),
        ensure_ascii=False, indent=2), encoding="utf-8")


def recorded_video_model(project_dir: pathlib.Path, sid: str) -> str | None:
    """已出视频是哪个模型出的（视频指纹记录里的 video_model；旧记录没写 = agnes）；没有视频返回 None。"""
    if not (project_dir / "videos" / f"{sid}.mp4").exists():
        return None
    sp = project_dir / "videos" / ".sigs" / f"{sid}.json"
    try:
        rec = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    except Exception:
        rec = {}
    return rec.get("video_model") or "agnes"


def recorded_image_model(info: dict) -> tuple[str, str]:
    """已出分镜图是哪个出图模型出的：(注册表的键, 模型 ID)。旧记录没写 = agnes-image（2.1 Flash，第四轮任务 1 之前只有它）。"""
    from compilers import registry
    key = registry.image_normalize((info or {}).get("image_model")) or registry.LEGACY_IMAGE
    return key, (info or {}).get("image_model_id") or registry.IMAGE_MODELS[key]["model_id"]


def image_switch_reason(project_dir: pathlib.Path, scene: dict, info: dict) -> str | None:
    """这一镜的分镜图是不是别的出图模型（或别的模型 ID）出的；是就返回给人看的说明，否则 None。"""
    import compilers
    from compilers import registry
    used, used_id = recorded_image_model(info)
    now = compilers.image_model_of(project_dir, scene)
    now_id = registry.IMAGE_MODELS[now]["model_id"]
    if used == now and used_id == now_id:
        return None
    if used == now:
        return f"出图模型 ID 变了：现有分镜图是 {used_id} 出的，现在是 {now_id}"
    return f"出图模型已切换：现有分镜图是 {registry.image_label(used)} 出的，现在选的是 {registry.image_label(now)}"


def voice_refs_except_own(project_dir: pathlib.Path, sid: str, voice_refs: dict) -> dict:
    """去掉从这一镜「当前采用的版本」自动截出来的参考音（这一镜是那个角色的探路镜）。
    探路镜出片时角色还没有参考音，出完才从它身上截；拿现在的参考音去比会报「新挂了参考音」，
    但它的声音就是参考音本身，不算过期（用户 2026-12-14）。"""
    import takes as T
    cur = None
    out = {}
    for cid, f in voice_refs.items():
        src = voice_auto_source(pathlib.Path(f))
        if src and src.get("project") == pathlib.Path(project_dir).name and src.get("sid") == sid:
            if cur is None:
                cur = T.current_take(project_dir, sid) or ""
            if src.get("take") and src["take"] == cur:
                continue
        out[cid] = f
    return out


def stale_report(project_dir: pathlib.Path, script: dict, style_info: dict) -> dict:
    """哪些已出的分镜/视频和现在会发出去的对不上（上游改过），并说出是哪一项变了（任务阶段 7，scripts/deps.py）。
    返回 {"storyboard": {sid: 原因}, "video": {sid: 原因}, "soft": {"storyboard": {…}, "video": {…}}, "locked": [sid],
          "switched": {sid: 原因}, "image_switched": {sid: 原因}}
    （switched：切了视频模型、现有视频是别的模型出的，不算过期，第二轮任务 2.6；
      image_switched：切了出图模型、现有分镜图是别的出图模型出的，同样不算过期，第四轮任务 1）：
    storyboard/video 是硬过期（内容变了，要重出）；soft 是软过期（只是上一镜画面变了、刚开画面推演、
    或只是提示词模板措辞变了，默认不催重出）；locked 是人接受了当前画面、忽略上游变化的镜头。没出的不算。"""
    import continuity
    import deps
    sb_man = {}
    mp = project_dir / "storyboard" / "manifest.json"
    if mp.exists():
        try:
            sb_man = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            pass
    voice_refs = project_voice_refs(project_dir)
    import compilers
    from compilers import registry
    out = {"storyboard": {}, "video": {}, "soft": {"storyboard": {}, "video": {}}, "locked": [], "switched": {},
           "image_switched": {}}
    for scene in script.get("scenes", []):
        sid = scene["id"]
        info = sb_man.get(sid) or {}
        if (project_dir / "storyboard" / f"{sid}.png").exists():
            img_sw = None if info.get("locked") else image_switch_reason(project_dir, scene, info)
            if info.get("locked"):
                out["locked"].append(sid)
            elif img_sw:
                # 切了出图模型：现有分镜图本身没坏，不算过期（和切视频模型一样），镜头板上标出来，由人决定要不要重出
                out["image_switched"][sid] = img_sw
            elif info.get("parts"):  # 新记录：逐项比
                req = continuity.storyboard_request(project_dir, scene, style_info, script)
                hard, soft = deps.diff(info["parts"], deps.sb_parts(scene, style_info, req), deps.SB_CONTENT)
                if hard:
                    out["storyboard"][sid] = "；".join(hard)
                elif soft:
                    out["soft"]["storyboard"][sid] = "；".join(soft)
            elif info.get("sig"):  # 旧记录：按总指纹比，尽量猜原因
                req = continuity.storyboard_request(project_dir, scene, style_info, script)
                if info["sig"] != req["sig"]:
                    old_prev, new_prev = (info.get("prev") or {}), (req.get("prev") or {})
                    if info.get("sig_base") and info["sig_base"] == req["sig_base"] and old_prev.get("hash") != new_prev.get("hash"):
                        out["soft"]["storyboard"][sid] = f"衔接过期：上一镜 {new_prev.get('sid') or old_prev.get('sid')} 的画面变了"
                    elif info["sig"] == req.get("sig_plain"):  # 图本身没变，只是新开了画面推演 / 新选了构图格子
                        out["soft"]["storyboard"][sid] = ("还没按上一镜画面重出（开了画面推演）" if req.get("prev")
                                                          else "还没按选中的构图格子重出")
                    else:
                        out["storyboard"][sid] = deps.legacy_reason(info.get("prompt", ""), req["prompt"], scene, style_info)
            else:
                out["storyboard"][sid] = "出图时没记指纹（旧图），对不上现在的提示词"
        if (project_dir / "videos" / f"{sid}.mp4").exists():
            sp = project_dir / "videos" / ".sigs" / f"{sid}.json"
            rec = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
            used, now = rec.get("video_model") or "agnes", compilers.model_of(project_dir, scene)
            if used != now:
                # 切了模型：现有视频本身没坏，不算过期（第二轮任务 2.6），镜头板上标出来，由人决定要不要重出
                out["switched"][sid] = f"模型已切换：现有视频是 {registry.label(used)} 出的，现在选的是 {registry.label(now)}"
                continue
            if sid in out["storyboard"]:
                out["video"][sid] = "分镜过期了"
            elif not rec:
                out["video"][sid] = "出片时没记指纹（旧视频）"
            elif rec.get("parts"):
                req, label = video_request(project_dir, scene, script, style_info, info,
                                           voice_refs_except_own(project_dir, sid, voice_refs), preview=True)
                hard, soft = deps.diff(rec["parts"], deps.video_parts(project_dir, scene, script, style_info, req, label),
                                       deps.VID_CONTENT)
                if hard:
                    out["video"][sid] = "；".join(hard)
                elif soft:
                    out["soft"]["video"][sid] = "；".join(soft)
            else:
                sig, prompt = video_sig(project_dir, scene, script, style_info, info,
                                        voice_refs_except_own(project_dir, sid, voice_refs))
                if rec.get("sig") != sig:
                    out["video"][sid] = ("分镜图变了（重出或清晰化过）" if rec.get("prompt") == prompt else
                                         "视频提示词变了（旧记录没有分项指纹，说不出具体是哪一项）")
    return out


def adopt_parts(project_dir: pathlib.Path, script: dict, style_info: dict, sids: list | None = None,
                accept: bool = False) -> dict:
    """给旧记录补分项指纹（不重出）：只补「现在没过期」的；accept=True 时连软过期的也按现在的输入接受下来（批量忽略软过期）。
    调用方要拿着项目的生图锁（会写 storyboard/manifest.json 和 videos/.sigs/）。返回 {"storyboard": [sid], "video": [sid]}。"""
    import continuity
    import deps
    rep = stale_report(project_dir, script, style_info)
    soft_sb, soft_vid = rep["soft"]["storyboard"], rep["soft"]["video"]
    mp = project_dir / "storyboard" / "manifest.json"
    man = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    done = {"storyboard": [], "video": []}
    for scene in script.get("scenes", []):
        sid = scene["id"]
        if sids and sid not in sids:
            continue
        info = man.get(sid) or {}
        # 切了出图模型的（image_switched）不补：补了就会记成现在的出图模型，「现有分镜图是哪个模型出的」就丢了
        sb_ok = sid not in rep["storyboard"] and sid not in rep["image_switched"] and (sid not in soft_sb or accept)
        if (project_dir / "storyboard" / f"{sid}.png").exists() and info.get("sig") and sb_ok and \
                (not info.get("parts") or (accept and sid in soft_sb)):
            req = continuity.storyboard_request(project_dir, scene, style_info, script)
            info.update(sig=req["sig"], parts=deps.sb_parts(scene, style_info, req), **continuity.manifest_extra(req))
            man[sid] = info
            done["storyboard"].append(sid)
        sp = project_dir / "videos" / ".sigs" / f"{sid}.json"
        # 切了模型的（switched）不补：补了就会记成现在的模型，「现有视频是哪个模型出的」就丢了
        if sp.exists() and sid not in rep["video"] and sid not in rep["switched"] and (sid not in soft_vid or accept):
            rec = json.loads(sp.read_text(encoding="utf-8"))
            if not rec.get("parts") or (accept and sid in soft_vid):
                keep = {k: v for k, v in rec.items() if k not in ("sig", "prompt", "parts")}  # 出片信息（时长、任务 ID…）留着
                record_video_sig(project_dir, scene, script, style_info, info, extra=keep)
                done["video"].append(sid)
    if done["storyboard"]:
        mp.write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
    return done


def drop_repeated(text: str, already: str) -> str:
    """去掉 text 里 already 已经原样写过的分句。剧集转换把道具卡、场景卡文字同时写进 keyframe（给分镜）
    和 visual（给视频），分镜提示词两个字段都用，同一段七百多字会出现两遍（2026-12-06）。"""
    kept = [c for c in re.split(r"[；。]", text or "") if c.strip() and not (len(c.strip()) >= 6 and c.strip() in already)]
    return "；".join(c.strip() for c in kept)




def build_storyboard_prompt(scene: dict, style_info: dict, has_refs: bool, n_item_refs: int = 0,
                            ref_roles: list | None = None) -> str:
    """分镜关键帧提示词（批量 generate_storyboard 与 server 单镜接口共用）。实现在 scripts/compilers/agnes.py（任务阶段 5）。"""
    from compilers import agnes
    return agnes.build_storyboard_prompt(scene, style_info, has_refs, n_item_refs, ref_roles)


def detect_on_twos(path: pathlib.Path) -> bool:
    """视频是不是定格动画式的「一拍二」：每个姿势停两帧，相邻帧差值一小一大交替（文件 24 帧，实际动作 12 帧）。"""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-vf",
                        "tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YAVG",
                        "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    v = [float(x) for x in re.findall(r"YAVG=([0-9.]+)", r.stderr)]
    if len(v) < 24:
        return False
    even, odd = v[0::2], v[1::2]
    e, o = sum(even) / len(even), sum(odd) / len(odd)
    near_dup = sum(1 for x in v if x < 0.3)
    return near_dup > len(v) * 0.3 and max(e, o) > 3 * max(0.01, min(e, o))


def fix_on_twos(path: pathlib.Path) -> bool:
    """检测到一拍二就隔一帧取一帧、再用运动补偿插回 24 帧，音轨不动；原片留成 <镜号>.raw.mp4。
    3D 粘土画风的视频偶尔会被生成成定格动画的动法，看着一顿一顿的（2026-12-02）。"""
    if not detect_on_twos(path):
        return False
    raw = path.with_name(path.stem + ".raw.mp4")
    tmp = path.with_name(path.stem + ".interp.mp4")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf",
                        r"select='not(mod(n\,2))',minterpolate=fps=24:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
                        "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-c:a", "copy", str(tmp)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode or not tmp.exists():
        tmp.unlink(missing_ok=True)
        print(f"  ⚠️ {path.name} 是一拍二，插帧失败，保留原片：{r.stderr[-200:]}")
        return False
    path.replace(raw)
    tmp.replace(path)
    print(f"  🎞️ {path.name} 是一拍二（一顿一顿的），已插帧补成流畅的 24 帧，原片留在 {raw.name}")
    return True


# ===================== 视频模式：首尾帧 / reference（参考音频固定音色） =====================
# Agnes 2.5 视频的人声每镜随机，接口没有音色参数；reference 模式能挂参考音频（<Audio N>），
# 实测（2026-12-03，某部单元剧第3集 S02、第4集 S03）音色跟着参考走、两人同框也不串。
# 代价：分镜图只是参考图（<Picture 1>），第一帧不保证锁死（第4集 S03 开头一个角色跑到了中间）。
# 所以按镜头选：有人说话、且这个角色有参考音的镜头用 reference，其余用首尾帧。
VIDEO_MODES = ("auto", "keyframe", "reference")
VOICE_REF_EXTS = (".mp3", ".wav", ".m4a")
VOICE_REF_TOTAL = 12.0  # reference 模式参考音频合计上限（秒），最多 3 段
REPO_DIR = pathlib.Path(__file__).resolve().parent.parent


def voice_ref_dirs(project_dir: pathlib.Path) -> list[pathlib.Path]:
    """角色参考音所在目录，靠前的优先：系列剧用剧目录的 characters/voices/（全剧共用、换了马上生效），再是项目自己的。"""
    dirs = []
    try:
        meta = json.loads((project_dir / "meta.json").read_text(encoding="utf-8"))
        if meta.get("series"):
            dirs.append(REPO_DIR / "output" / meta["series"] / "characters" / "voices")
    except Exception:
        pass
    dirs.append(project_dir / "characters" / "voices")
    return dirs


def project_voice_refs(project_dir: pathlib.Path) -> dict:
    """角色参考音 {角色ID: 文件路径}，文件名就是角色 ID（C01.mp3）。"""
    refs = {}
    for d in reversed(voice_ref_dirs(project_dir)):  # 后读的覆盖先读的：剧目录优先
        if d.is_dir():
            for f in d.iterdir():
                if f.suffix.lower() in VOICE_REF_EXTS and re.fullmatch(r"[A-Z]\d{2,3}", f.stem):
                    refs[f.stem] = f
    return refs


def scene_speakers(scene: dict) -> list:
    """本镜开口说话的角色（含 OS、短促出声），按第一次出声的顺序。"""
    out = []
    for ln in _scene_lines(scene):
        c = ln.get("character")
        if c and c not in out:
            out.append(c)
    return out


def resolve_video_mode(scene: dict, voice_refs: dict) -> tuple[str, list]:
    """本镜实际用的视频模式和要挂参考音的角色。
    scene["video_mode"]：auto（默认）/ keyframe / reference。auto = 有说话的角色带参考音就用 reference，否则首尾帧。"""
    mode = scene.get("video_mode") or "auto"
    speakers = [c for c in scene_speakers(scene) if c in voice_refs][:3]
    if mode == "keyframe":
        return "keyframe", []
    if mode == "reference":
        return "reference", speakers
    return ("reference", speakers) if speakers else ("keyframe", [])


# 参考音自动填补（用户 2026-12-13）：角色还没有参考音时，他第一次「单独说话」的镜头出完视频，
# 就把这条视频的声音截下来当他的参考音（和「从镜头截取参考音」存到同一处，之后说话的镜头自动走 reference 固定音色）。
# 只认这一镜只有他一个人有台词（旁白不算，剪辑时才叠）：台词没有精确到秒，多人说话的镜头分不出哪段是谁。
# 已有参考音的一律不动；截得不好在剧集页「角色与道具」删掉或重截。来源记在同目录 _auto.json，页面上标出来。
AUTO_VOICE_REF = True  # 检查脚本在临时副本上出假视频时关掉（剧目录不在副本里，会写进真剧）
VOICE_AUTO_FILE = "_auto.json"
VOICE_AUTO_MIN = 2.0  # Agnes 参考音频最短 2 秒
_voice_auto_lock = __import__("threading").Lock()


def voice_speakers(scene: dict) -> set:
    """本镜画面里开口的角色（旁白剪辑时才叠，不算），只要能挂参考音的 C / X 角色。"""
    return {c for c in (l.get("character") for l in _scene_lines(scene) if l.get("type") != "narration")
            if c and re.fullmatch(r"[CX]\d{2,3}", c)}


def solo_speaker(scene: dict) -> str | None:
    """本镜只有一个角色说话时返回他，否则 None（多人说话分不出哪段声音是谁的）。"""
    sp = voice_speakers(scene)
    return next(iter(sp)) if len(sp) == 1 else None


def auto_voice_ref(project_dir: pathlib.Path, scene: dict, video: pathlib.Path, take_id: str = "",
                   voice_refs: dict | None = None, log=print) -> str | None:
    """出完一镜视频后调用：本镜只有一个角色说话、且他还没有参考音，就截这条视频的声音（最多 12 秒）存成他的参考音。
    主要角色（C）存剧目录（全剧共用），群演（X）和单集项目存项目目录。voice_refs 传进来的话就地补上，
    批量出片后面才开始的镜头马上能用。返回存下的角色 ID，没存返回 None。"""
    if not AUTO_VOICE_REF:
        return None
    cid = solo_speaker(scene)
    if not cid:
        return None
    dirs = voice_ref_dirs(project_dir)
    out_dir = dirs[0] if cid.startswith("C") and len(dirs) > 1 else dirs[-1]
    with _voice_auto_lock:  # 批量出片几个线程同时出完同一角色的镜头时，只存第一个
        if cid in project_voice_refs(project_dir):
            return None
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out_dir / f"_tmp_{cid}_auto.mp3"
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-t", f"{VOICE_REF_TOTAL:.2f}", "-i", str(video),
                            "-vn", "-ac", "1", "-ar", "44100", "-b:a", "128k", str(tmp)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode or not tmp.exists():  # 没有音轨（有的模型不出声）
            tmp.unlink(missing_ok=True)
            return None
        from video_client_base import probe_duration
        sec = probe_duration(tmp) or 0
        if sec < VOICE_AUTO_MIN:
            tmp.unlink(missing_ok=True)
            return None
        dst = out_dir / f"{cid}.mp3"
        tmp.replace(dst)
        side = out_dir / VOICE_AUTO_FILE
        try:
            auto = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            auto = {}
        auto[cid] = {"project": pathlib.Path(project_dir).name, "sid": scene.get("id"), "take": take_id,
                     "seconds": round(sec, 1), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        side.write_text(json.dumps(auto, ensure_ascii=False, indent=2), encoding="utf-8")
    if voice_refs is not None:
        voice_refs[cid] = dst
    log(f"  🎙 {cid} 还没有参考音：从 {scene.get('id')} 截了 {sec:.1f} 秒存成参考音，之后他说话的镜头固定这个音色")
    return cid


def voice_auto_source(voice_file: pathlib.Path) -> dict | None:
    """参考音是不是自动截的：返回 _auto.json 里的来源 {project, sid, ...}，手动上传 / 截取的返回 None。"""
    try:
        rec = json.loads((voice_file.parent / VOICE_AUTO_FILE).read_text(encoding="utf-8")).get(voice_file.stem)
    except Exception:
        return None
    return rec if rec and int(voice_file.stat().st_mtime) <= int(time.mktime(time.strptime(rec["at"], "%Y-%m-%d %H:%M:%S"))) + 5 else None


def _voice_ref_data(paths: list, cache_dir: pathlib.Path) -> list:
    """参考音频截到合计不超过 12 秒（每段平分），转成 data URI（Agnes 收 base64，不用放公网）。"""
    import base64
    cap = VOICE_REF_TOTAL / max(1, len(paths)) - 0.05
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for p in paths:
        p = pathlib.Path(p)
        dst = cache_dir / f"{p.stem}_{int(p.stat().st_mtime)}_{cap:.1f}s.mp3"
        if not dst.exists():
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-t", f"{cap:.2f}", "-i", str(p),
                                "-vn", "-ac", "1", "-ar", "44100", "-b:a", "96k", str(dst)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode or not dst.exists():
                raise RuntimeError(f"参考音 {p.name} 转码失败：{r.stderr[-200:]}")
        out.append("data:audio/mpeg;base64," + base64.b64encode(dst.read_bytes()).decode())
    return out


def _image_data_uri(path: str) -> str:
    import base64
    p = pathlib.Path(path)
    mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode()


def _frame_data_uri(path: str) -> str:
    """keyframe 模式的本地首帧：转 JPEG 的 base64（Agnes 视频接口收 data URI，2026-12-07 用清晰化后的 S09 实测，首帧和原图一致）。
    分镜清晰化（scripts/sb_refine.py）处理过的图没有 Agnes 的 url，就走这条。"""
    import base64
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.open(path).convert("RGB").save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def reference_prompt_prefix(names: list) -> str:
    from compilers import agnes
    return agnes.reference_prompt_prefix(names)


def video_request(project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict,
                  frame_info: dict, voice_refs: dict | None = None, preview: bool = False,
                  style_name: str | None = None, segments: bool = False) -> tuple[dict, str]:
    """组装一镜视频请求（批量、单镜接口和网页提示词预览共用）：按这一镜的视频模型选 compiler（scripts/compilers/，任务阶段 5）。
    style_name：画风名（Seedance 提示词里写中文画风名用）；不传就按项目配置读（project_style），不靠 style_info 反查。
    segments：请求里另带 segments（带来源的片段，第三轮任务 1），只给网页和出片记录，不发给接口、不进指纹。
    返回 (请求参数, 日志说明)。"""
    import compilers
    return compilers.for_scene(project_dir, scene).video_request(project_dir, scene, script, style_info, frame_info,
                                                                  voice_refs, preview, style_name=style_name,
                                                                  segments=segments)


def strip_material_notes(text: str) -> str:
    from compilers import agnes
    return agnes.strip_material_notes(text)


def build_video_prompt(scene: dict, style_info: dict, characters: list[dict] | None = None) -> str:
    """图生视频提示词（Agnes）。实现在 scripts/compilers/agnes.py（任务阶段 5）。"""
    from compilers import agnes
    return agnes.build_video_prompt(scene, style_info, characters)


def auto_refine(client, rate_limiter, sb_dir: pathlib.Path, scene: dict, script: dict) -> dict | None:
    """分镜出完（或本来就有、还没检查过）后自动清晰化：脸太小的镜头，裁出来用角色设定图重画再贴回（scripts/sb_refine.py）。
    项目 meta.json 里 auto_refine 设为 false 可关掉。任何失败都只打印，不影响分镜生成。返回更新后的 manifest 条目。"""
    try:
        meta_path = sb_dir.parent / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        if meta.get("auto_refine") is False:
            return None
        import sb_refine
        return sb_refine.refine_scene(client, rate_limiter, sb_dir, scene, script.get("characters", []),
                                      load_char_manifest_from(sb_dir.parent), mode="auto")
    except Exception as e:
        print(f"  ⚠️ {scene.get('id')} 清晰化跳过：{e}")
        return None


def generate_storyboard(client: AgnesClient, script: dict, style: str,
                        char_manifest: dict, sb_dir: pathlib.Path,
                        cp: Checkpoint, rate_limiter: RateLimiter,
                        aspect: str = "portrait") -> dict:
    """图生图生成分镜关键帧。aspect: portrait(默认)/landscape。
    出图模型按镜头选（第四轮任务 1）：continuity.storyboard_request 里带着这一镜的出图模型，出图走它的编译器。"""

    if cp.is_done("storyboard"):
        print("✅ 分镜关键帧已存在，跳过")
        manifest_path = sb_dir / "manifest.json"
        if manifest_path.exists():
            return json.loads(manifest_path.read_text())
        return {}

    print(f"\n🖼️ 步骤 3/5：生成分镜关键帧（{len(script['scenes'])} 个镜头）...")
    cp.mark_running("storyboard")

    style_info = STYLE_PRESETS.get(style, STYLE_PRESETS["三渲二国风"])
    item_manifest = load_item_manifest(sb_dir.parent)
    manifest = {}
    # 已有的 manifest：跳过已存在的分镜时沿用其记录（含 Agnes 图片 url，视频首帧必须用它）
    old_manifest = {}
    old_manifest_path = sb_dir / "manifest.json"
    if old_manifest_path.exists():
        try:
            old_manifest = json.loads(old_manifest_path.read_text())
        except Exception:
            old_manifest = {}

    for scene in script["scenes"]:
        sid = scene["id"]
        out_path = sb_dir / f"{sid}.png"

        if out_path.exists():
            print(f"  {sid} 已存在，跳过")
            manifest[sid] = old_manifest.get(sid) or {"path": str(out_path), "prompt": ""}
            ent = auto_refine(client, rate_limiter, sb_dir, scene, script)  # 已有的图没检查过就检查一次
            if ent:
                manifest[sid] = ent
            continue

        # 收集该镜出场角色（优先三视图，其次全身立绘）和道具卡的参考图，用于锁定外观一致性；
        # 开了画面推演时再挂上一镜画面、选过构图格子时挂格子（scripts/continuity.py，和单镜接口同一套）
        import continuity
        req = continuity.storyboard_request(sb_dir.parent, scene, style_info, script, char_manifest)
        ref_images, missing, dropped, prompt = req["refs"], req["missing"], req["dropped"], req["prompt"]
        import compilers
        ic = compilers.image_get(req["image_model"])
        if not ic.spec.get("integrated"):  # 没接好的出图模型只能预览提示词（第四轮任务 1）
            print(f"  ❌ {sid} 失败：出图模型 {ic.label} 还没接入，只能预览提示词")
            manifest[sid] = {"path": "", "prompt": req["prompt"], "error": f"出图模型 {ic.label} 还没接入"}
            continue
        if dropped:
            print(f"  ⚠️ {sid} 参考图超过 {ic.max_refs} 张（{ic.label}），没挂上：{dropped}")
        if req["prev"]:
            print(f"  🔗 {sid} 挂上一镜 {req['prev']['sid']} 的画面（{req['prev']['source']}）")
        if missing:
            # 缺参考图时本镜失败，不静默退化为文生图（否则会画出错误的角色）
            print(f"  ❌ {sid} 失败：出场角色 {missing} 缺少全身立绘参考图")
            manifest[sid] = {"path": "", "prompt": prompt, "error": f"missing reference for {missing}"}
            continue

        rate_limiter.wait()
        try:
            # 先获取图片 URL，再下载到本地
            img_url = ic.generate(client, prompt, ic.size_for(aspect), ref_images if ref_images else None)
            # 下载到本地
            out_path.parent.mkdir(parents=True, exist_ok=True)
            download_image(img_url, out_path)  # 临时文件 + 校验 + 原子替换
            import deps  # 分项指纹（任务阶段 7）：过期时说得出是哪一项变了
            manifest[sid] = {"path": str(out_path), "url": img_url, "prompt": prompt,
                             "sig": req["sig"], **continuity.manifest_extra(req),
                             "parts": deps.sb_parts(scene, style_info, req)}
            corr = continuity.layout_check(sb_dir.parent, sid, req)
            if corr is not None:
                manifest[sid]["layout_corr"] = corr
                if corr < continuity.GRID_LAYOUT_MIN_CORR:
                    print(f"  ⚠️ {sid} 正式图和选中的构图格子对不上（相似度 {corr}），可能被参考图拽成了正面站桩")
            print(f"  ✅ {sid}")
        except Exception as e:
            print(f"  ❌ {sid} 失败：{e}")
            manifest[sid] = {"path": "", "prompt": prompt, "error": str(e)}

        # 每出一镜就写清单：整批结束才写的话，出图途中页面查不到指纹，会把刚出的图全报成过期；
        # 中途停掉还会丢掉已出图的记录和 url（2026-12-06）
        (sb_dir / "manifest.json").write_text(
            json.dumps({**old_manifest, **manifest}, ensure_ascii=False, indent=2), encoding="utf-8")

        if manifest[sid].get("path"):  # 出成了：脸太小的自动清晰化（会改写 manifest 里这一镜的条目）
            ent = auto_refine(client, rate_limiter, sb_dir, scene, script)
            if ent:
                manifest[sid] = ent
                (sb_dir / "manifest.json").write_text(
                    json.dumps({**old_manifest, **manifest}, ensure_ascii=False, indent=2), encoding="utf-8")

        # 镜头级 checkpoint
        cp.data[f"storyboard.{sid}"] = "done"
        cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))

    manifest_path = sb_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    cp.mark_done("storyboard")
    print(f"  ✅ 分镜关键帧已保存：{sb_dir}")
    return manifest


# ===================== 步骤 4：图生视频 =====================

VIDEO_RETRY_ROUNDS = 2  # 某镜失败（多为 30 分钟没排进队列）后放回队尾重试的次数


def generate_videos(client: AgnesClient | list, script: dict, sb_manifest: dict,
                    vid_dir: pathlib.Path, cp: Checkpoint,
                    rate_limiter: RateLimiter,
                    scene_duration: int = 5,
                    style: str = "三渲二国风",
                    thread_init=None) -> dict:
    """图生视频。client 可以是一个客户端，也可以是多个（每个 API Key 一个）。

    多个客户端时每个 Key 开一个工作线程，从同一个待做镜头队列里取活：免费视频队列经常
    503 拒收，单 Key 的提交频率又有上限，多一路就多一路在抢空位。
    失败的镜头放回队尾，最多重试 VIDEO_RETRY_ROUNDS 次；Key 失效（HTTP 401/403）的线程退出，
    镜头留给其他 Key。thread_init：工作线程启动时调用，server 用来把线程日志
    绑定到任务上并加「[Key#n]」前缀。thread_init(序号, Key 总数)。
    """
    clients = client if isinstance(client, list) else [client]

    if cp.is_done("videos"):
        print("✅ 视频已存在，跳过")
        # 从磁盘重建 manifest
        manifest = {}
        for scene in script["scenes"]:
            sid = scene["id"]
            vid_path = vid_dir / f"{sid}.mp4"
            if vid_path.exists():
                manifest[sid] = str(vid_path)
        return manifest

    # 单 Key 也走工作线程（一个线程 = 原来的串行），这样同样有「失败放回队尾重试」
    return _generate_videos_workers(clients, script, sb_manifest, vid_dir, cp, rate_limiter,
                                    scene_duration, style, thread_init)


# ===================== 按视频模型选出片客户端（第二轮任务 3） =====================
# provider（注册表 compilers/registry.py 里每个模型的 provider）→ 造客户端的函数。Agnes 照旧由调用方传进来（多 Key 轮流）；
# 其他 provider 由 web/server.py 启动时注册（Key 在设置页填、只存本地 config.json），测试时换成假客户端。
PROVIDER_FACTORIES: dict = {}
_PROVIDER_CLIENTS: dict = {}
_PROVIDER_LOCK = __import__("threading").Lock()


class ProviderUnavailable(RuntimeError):
    """这一镜选的模型不能出片（没接入、没配 Key、Key 失效）：重试没用，直接报给人。"""


def reset_provider_clients() -> None:
    """设置页改了 Key / 地址后调用：下次出片重新建客户端。"""
    with _PROVIDER_LOCK:
        _PROVIDER_CLIENTS.clear()


def provider_client(provider: str):
    with _PROVIDER_LOCK:
        if provider not in _PROVIDER_CLIENTS:
            fac = PROVIDER_FACTORIES.get(provider)
            if not fac:
                raise ProviderUnavailable(f"{provider} 还没接入，只能预览提示词")
            try:
                _PROVIDER_CLIENTS[provider] = fac()
            except Exception as ex:  # 没配 Key 之类
                raise ProviderUnavailable(str(ex)) from ex
        return _PROVIDER_CLIENTS[provider]


def scene_provider(project_dir: pathlib.Path, scene: dict) -> str:
    import compilers
    from compilers import registry
    return registry.MODELS[compilers.model_of(project_dir, scene)]["provider"]


def generate_scene_video(agnes_client, project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict,
                         frame_info: dict, out_path: pathlib.Path, scene_duration: int = 5,
                         voice_refs: dict | None = None, style_name: str | None = None, log=print,
                         adopt: bool = False) -> dict:
    """出一镜视频（单镜接口和批量共用）：按这一镜的模型编译请求、选客户端、出片、插帧补一拍二、记指纹和出片信息。
    Agnes：agnes_client.generate_video_full（和改动前完全一样）；其他模型：provider_client(...)。返回出片信息。

    第三轮任务 2：每次出片都另存一个版本（videos/_takes/<镜号>/，scripts/takes.py），客户端先写 videos/.incoming/<镜号>.mp4；
    out_path（videos/<镜号>.mp4）是当前采用的版本，只有这一镜还没有视频、或 adopt=True（出完直接采用）时才替换它。"""
    import compilers
    import takes as T
    from compilers import registry
    from video_client_base import probe_duration
    sid = scene["id"]
    key = compilers.model_of(project_dir, scene)
    prov = registry.MODELS[key]["provider"]
    req, label = video_request(project_dir, scene, script, style_info, frame_info, voice_refs, style_name=style_name)
    log(f"🎬 {registry.label(key)}：{label}")
    T.adopt_old_pending(project_dir, sid)  # 升级前提交、没取回的任务号：接着等，不重新提交
    stage = T.stage_path(project_dir, sid)
    stage.parent.mkdir(parents=True, exist_ok=True)
    marker = T.adopt_marker(project_dir, sid)
    if adopt:
        marker.write_text("1", encoding="utf-8")
    adopt = adopt or marker.exists()  # 断电续跑：沿用上次出片时的选择
    info: dict = {}
    if prov == "agnes":
        agnes_client.generate_video_full(out_path=stage, seconds=scene_seconds(scene, scene_duration), **req)
    else:
        res = provider_client(prov).generate_video_full(out_path=stage, **req)
        info = {k: v for k, v in (res or {}).items() if k != "path" and v is not None}
    try:
        fix_on_twos(stage)
    except Exception as ex:  # 插帧只是补救，出错不影响这一镜
        log(f"  ⚠️ {sid} 一拍二检测失败：{ex}")
    info["actual_seconds"] = probe_duration(stage)
    info["requested_seconds"] = req.get("duration") or scene_seconds(scene, scene_duration)
    info["model_id"] = info.get("model_id") or req.get("model") or registry.MODELS[key]["model_id"]
    sig_rec = video_sig_record(project_dir, scene, script, style_info, frame_info, voice_refs, extra=info)
    take = T.add_take(project_dir, sid, stage,
                      take_record(project_dir, scene, script, style_info, frame_info, voice_refs, style_name, key, info, sig_rec))
    first = not pathlib.Path(out_path).exists()
    if first or adopt:
        T.set_current(project_dir, sid, take["id"])
        log(f"  📼 新版本 {take['id']}，{'这一镜原来没有视频，' if first else ''}已设为当前版本")
    else:
        log(f"  📼 新版本 {take['id']} 已另存，当前版本没换（在项目页或追溯视图里可以设为当前）")
    marker.unlink(missing_ok=True)
    try:  # 参考音自动填补：截不了不影响这一镜
        auto_voice_ref(project_dir, scene, pathlib.Path(project_dir) / take["file"], take["id"], voice_refs, log)
    except Exception as ex:
        log(f"  ⚠️ {sid} 自动截参考音失败：{ex}")
    return {"model": key, "take": take["id"], "adopted": bool(first or adopt), **info}


def take_record(project_dir: pathlib.Path, scene: dict, script: dict, style_info: dict, frame_info: dict,
                voice_refs: dict | None, style_name: str | None, key: str, info: dict, sig_rec: dict) -> dict:
    """一个视频版本的出片记录（scripts/takes.py 存）：模型、模式、分辨率、请求时的提示词和片段、参考图和参考音清单、写法。"""
    from compilers import registry
    vr = voice_refs if voice_refs is not None else project_voice_refs(project_dir)
    mode, _ = resolve_video_mode(scene, vr)
    preq, label = video_request(project_dir, scene, script, style_info, frame_info, vr, preview=True,
                                style_name=style_name, segments=True)

    def rel(x):
        try:
            return pathlib.Path(x).resolve().relative_to(pathlib.Path(project_dir).resolve()).as_posix()
        except Exception:
            return str(x)
    if preq.get("preview_refs"):
        refs = [{"label": r["label"], "path": rel(r["path"])} for r in preq["preview_refs"]]
    elif preq.get("first_frame"):
        refs = [{"label": "首帧（分镜图）", "path": rel(preq["first_frame"])}]
    else:
        refs = [{"label": f"<Picture {i}>（分镜图）", "path": rel(x)} for i, x in enumerate(preq.get("images") or [], 1)]
    body = preq.get("body") or {}
    name = pathlib.Path(project_dir).name
    variant = name.split("_v-", 1)[1] if "_v-" in name else None
    fim, fim_id = recorded_image_model(frame_info)  # 首帧 / 参考的分镜图是哪个出图模型出的（第四轮任务 1）
    return {"model": key, "model_label": registry.label(key), "model_id": info.get("model_id"), "mode": mode,
            "frame_image_model": fim, "frame_image_model_label": registry.image_label(fim), "frame_image_model_id": fim_id,
            "mode_label": label, "resolution": body.get("resolution") or info.get("resolution"),
            "ratio": body.get("ratio") or info.get("ratio") or preq.get("aspect_ratio"),
            "actual_seconds": info.get("actual_seconds"), "requested_seconds": info.get("requested_seconds"),
            "tokens": info.get("tokens"), "task_id": info.get("task_id"),
            "writing": "重写稿" if (variant or "").endswith("-rw") else "原稿", "variant": variant,
            "prompt": preq["prompt"], "segments": preq.get("segments"), "refs": refs,
            "audios": [pathlib.Path(a).name for a in (preq.get("audios") or [])],
            "storyboard_sig": frame_info.get("sig"), "sig_record": sig_rec}


def _generate_videos_workers(clients: list, script: dict, sb_manifest: dict,
                              vid_dir: pathlib.Path, cp: Checkpoint, rate_limiter: RateLimiter,
                              scene_duration: int, style: str, thread_init) -> dict:
    """每个客户端一个工作线程，共享一个镜头队列。

    已有视频即跳过：下载是原子写入，文件存在 = 完整生成成功。中断或部分失败后再点批量只补缺失镜头；
    想重做某镜请用单镜「视频」按钮，或先把该文件移走。
    首帧优先用远程 URL：2.5 接口只接受公网 URL，无 URL 时传本地路径会被 submit_video 明确拒绝。
    """
    import collections
    import threading

    style_info = STYLE_PRESETS.get(style, STYLE_PRESETS["三渲二国风"])
    print(f"\n📹 步骤 4/5：图生视频（{len(script['scenes'])} 个镜头，{len(clients)} 个 API Key）...")
    cp.mark_running("videos")
    project_dir = vid_dir.parent
    voice_refs = project_voice_refs(project_dir)
    if voice_refs:
        print(f"  🎙 角色参考音：{'、'.join(sorted(voice_refs))}（有人说话的镜头默认用 reference 模式固定音色）")

    manifest = {}
    todo = collections.deque()
    for scene in script["scenes"]:
        sid = scene["id"]
        out_path = vid_dir / f"{sid}.mp4"
        if out_path.exists():
            print(f"  {sid} 已存在，跳过")
            manifest[sid] = str(out_path)
            cp.data[f"videos.{sid}"] = "done"
            continue
        frame_info = sb_manifest.get(sid, {})
        if not frame_info.get("url") and not (frame_info.get("path") and pathlib.Path(frame_info["path"]).exists()):
            print(f"  ⚠️ {sid} 关键帧不存在，跳过视频生成")
            continue
        todo.append((scene, 0))  # (镜头, 已失败次数)
    # 上次中断时已经提交过的镜头排到最前面，先把它们接回来
    import takes as T
    pend = set(T.pending_sids(project_dir))  # 新旧两个任务号位置（第三轮任务 2）
    todo = collections.deque(sorted(todo, key=lambda x: x[0]["id"] not in pend))

    # 参考音排队（用户 2026-12-13）：还没有参考音的角色，先出他第一个单独说话的镜头（探路镜），出完自动截参考音；
    # 他说话的其余镜头等探路镜出完再提交，这样一批里的声音都一样。参考音定下来以后就不用再等。
    waiting: dict = {}  # 角色 → 探路镜镜号
    if AUTO_VOICE_REF:
        for scene in script["scenes"]:  # 已经出过视频、但角色还没参考音（功能上线前出的）：先从现有视频里补截
            v = vid_dir / f"{scene['id']}.mp4"
            c = solo_speaker(scene)
            if c and c not in voice_refs and v.exists():
                try:
                    auto_voice_ref(project_dir, scene, v, "", voice_refs, print)
                except Exception as ex:
                    print(f"  ⚠️ {scene['id']} 补截参考音失败：{ex}")
        for scene, _ in todo:
            c = solo_speaker(scene)
            if c and c not in voice_refs and c not in waiting:
                waiting[c] = scene["id"]
        if waiting:
            probes = set(waiting.values())
            todo = collections.deque(sorted(todo, key=lambda x: (x[0]["id"] not in pend, x[0]["id"] not in probes)))
            print(f"  🎙 先出探路镜截参考音：{'、'.join(f'{c}←{s}' for c, s in waiting.items())}；他们说话的其余镜头等这几镜出完")

    lock = threading.Lock()  # 保护 todo / manifest / checkpoint 文件
    cond = threading.Condition(lock)
    inflight = [0]

    def blocked(scene) -> bool:
        return any(c in waiting and waiting[c] != scene["id"] for c in voice_speakers(scene))

    def take_next():
        """（持锁调用）取下一个能出的镜头；全被参考音排队挡住时等探路镜，没有在出的就放行（防死等）。"""
        while todo:
            for i, item in enumerate(todo):
                if not blocked(item[0]):
                    del todo[i]
                    inflight[0] += 1
                    return item
            if not inflight[0]:
                waiting.clear()
                continue
            cond.wait(timeout=10)
        return None

    def probe_done(scene):
        """（持锁调用）一镜出完（成功、放弃或者没截到声音）：它是探路镜的话，角色有参考音了就放行，
        没截到就换他下一个单独说话的镜头探路，没有了也放行。"""
        inflight[0] -= 1
        for c, s in list(waiting.items()):
            if s != scene["id"] or any(x[0]["id"] == s for x in todo):  # 放回队尾重试的，探路镜不变
                continue
            nxt = None if c in voice_refs else next((x[0]["id"] for x in todo if solo_speaker(x[0]) == c), None)
            if nxt:
                waiting[c] = nxt
            else:
                del waiting[c]
        cond.notify_all()

    def worker(idx: int, client: AgnesClient):
        if thread_init:
            thread_init(idx, len(clients))
        rl = rate_limiter if idx == 0 else RateLimiter(rate_limiter.rpm)  # 限流按 Key 各算各的
        while True:
            with lock:
                item = take_next()
                if not item:
                    break
                scene, fails = item
            try:
                if not one(client, rl, scene, fails):
                    break
            finally:
                with lock:
                    probe_done(scene)
        print(f"  ■ 线程结束")

    def one(client, rl, scene, fails) -> bool:
        """出一镜；返回 False 表示这个 Key 不能用了、线程该退出。"""
        sid = scene["id"]
        out_path = vid_dir / f"{sid}.mp4"
        # 取到镜头时再查一次：批量启动后，这一镜可能已经被单镜接口做出来了，不能重做覆盖
        if out_path.exists():
            print(f"  {sid} 已存在（批量启动后才出片），跳过")
            with lock:
                manifest[sid] = str(out_path)
            return True
        frame_info = sb_manifest.get(sid, {})
        prov = scene_provider(project_dir, scene)
        if prov == "agnes":
            rl.wait()  # Agnes 按 Key 限流；别的模型的限流和并发在它自己的客户端里（按 provider 分开）
        try:
            print(f"  ▶ {sid} 开始（剩余 {len(todo)} 镜排队）")
            generate_scene_video(client, project_dir, scene, script, style_info, frame_info, out_path,
                                 scene_duration, voice_refs, style_key(style), log=print)
            with lock:
                manifest[sid] = str(out_path)
                cp.data[f"videos.{sid}"] = "done"
                cp.path.write_text(json.dumps(cp.data, ensure_ascii=False, indent=2))
            print(f"  ✅ {sid}")
        except ProviderUnavailable as e:  # 这一镜的模型不能出片（没接入 / 没配 Key）：不重试，留给人处理
            print(f"  ❌ {sid} 不能出片：{e}")
            return True
        except Exception as e:
            msg = str(e)
            from video_client_base import VideoAPIError as SeedanceError  # Seedance、HappyWan 的接口错误都是它的子类
            if prov != "agnes" and (re.search(r"HTTP 40[13]", msg) or isinstance(e, SeedanceError)):
                # 别的模型：Key 失效不影响 Agnes 线程；接口明确报错（参数不对、任务 failed）重试也没用
                print(f"  ❌ {sid}：{msg[:300]}")
                return True
            if re.search(r"HTTP 40[13]", msg):  # Key 失效：本线程退出，镜头留给其他 Key
                with lock:
                    todo.appendleft((scene, fails))
                print(f"  ⛔ 这个 Key 鉴权失败，停止使用：{msg[:200]}")
                return False
            with lock:
                if fails < VIDEO_RETRY_ROUNDS:
                    todo.append((scene, fails + 1))
                    print(f"  ↩ {sid} 失败，放回队尾重试（第 {fails + 1}/{VIDEO_RETRY_ROUNDS} 次）：{msg[:200]}")
                else:
                    print(f"  ❌ {sid} 失败（已重试 {VIDEO_RETRY_ROUNDS} 次）：{msg[:300]}")
        return True

    threads = [threading.Thread(target=worker, args=(i, c), daemon=True) for i, c in enumerate(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    if todo:
        print(f"  ⚠️ 所有 Key 都已不可用，还有 {len(todo)} 镜没做：{', '.join(s['id'] for s, _ in todo)}")
    cp.mark_done("videos")
    print(f"  ✅ 视频已保存：{vid_dir}（完成 {len(manifest)}/{len(script['scenes'])} 镜）")
    return manifest


# ===================== 步骤 5：成片拼接 =====================

def _has_audio(path: pathlib.Path) -> bool:
    """视频文件是否含音轨。"""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                            "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=30)
        return bool(r.stdout.strip())
    except Exception:
        return False


def _clip_loudness(path: pathlib.Path) -> float | None:
    """测量片段整体响度（LUFS，EBU R128）。静音/失败返回 None。"""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-vn",
                            "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=120)
        m = re.search(r'"input_i"\s*:\s*"(-?[0-9.]+)"', r.stderr)
        return float(m.group(1)) if m else None
    except Exception:
        return None


def _loudness_gains(paths: list, target: float = -20.0, strength: float = 0.7,
                    limit: float = 12.0) -> list:
    """逐镜响度预均衡的增益（dB）：每镜朝 target 拉近 strength 比例的差距。

    Agnes 各镜原声响度差异很大（实测 -7.6 ~ -36 dB），只做整片标准化会忽大忽小；
    完全拉平又会失去"巨石落地比甬道响"的自然强弱。按比例收拢差距，兼顾两者。
    """
    gains = []
    for p in paths:
        lufs = _clip_loudness(p)
        if lufs is None or lufs < -60:
            gains.append(0.0)
        else:
            gains.append(max(-limit, min(limit, (target - lufs) * strength)))
    return gains


def _audio_xfade_filter(durations: list, transition: float, gains_db: list | None = None) -> str:
    """生成与视频 xfade 链等长对齐的音频 acrossfade 链，末尾做响度标准化，输出 [aout]。

    每段音频先裁到对应视频时长（Agnes 音轨比画面略长约 0.02s，不裁会逐镜累积错位），
    按 gains_db 做逐镜响度预均衡，再与下一段交叉淡化 transition 秒——与 xfade 每次重叠 transition 秒一致。
    """
    gains_db = gains_db or [0.0] * len(durations)
    parts = [f"[{i}:a]apad,atrim=0:{d:.4f},asetpts=PTS-STARTPTS,aresample=48000,"
             f"volume={gains_db[i]:.2f}dB[a{i}]"
             for i, d in enumerate(durations)]
    prev = "[a0]"
    for i in range(1, len(durations)):
        out = f"[ax{i}]"
        parts.append(f"{prev}[a{i}]acrossfade=d={transition}:c1=tri:c2=tri{out}")
        prev = out
    # loudnorm 内部升采样到 192kHz，必须降回 48kHz：否则 AAC 按 96kHz 编，160k 码率摊到整个频带，音质明显变差
    parts.append(f"{prev}loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]")
    return ";".join(parts)


def edit_final(project_dir: pathlib.Path, script: dict, vid_manifest: dict,
               cp: Checkpoint, scene_duration: int = 5,
               keep_audio: bool = False,
               transition: float = DEFAULT_TRANSITION) -> pathlib.Path | None:
    """用 ffmpeg 拼接视频 + 转场 + 烧字幕。

    keep_audio=True（原声模式）：保留每个镜头 Agnes 生成的人声/音效，音频随转场交叉淡化并做响度标准化。
    """

    if cp.is_done("edit"):
        final = project_dir / "final.mp4"
        if final.exists():
            print(f"✅ 成片已存在：{final}")
            return final

    print(f"\n🎬 步骤 5/5：成片拼接...")

    vid_dir = project_dir / "videos"
    final = project_dir / "final.mp4"

    # 收集按顺序排列的视频文件
    video_files = []
    captions = []  # 镜头字幕（剧本 caption 字段，规则 20h）
    intros = []    # 人物出场竖排字幕（剧本 intro 字段 → 圣经 4.4，用户 2026-12-05）
    used_scenes = []
    for scene in script["scenes"]:
        sid = scene["id"]
        vid_path = vid_dir / f"{sid}.mp4"
        if vid_path.exists():
            video_files.append(vid_path)
            captions.append(scene.get("caption") or None)
            intros.append(intros_with_positions(project_dir, sid, scene.get("intros")))
            used_scenes.append(scene)
        else:
            print(f"  ⚠️ {sid}.mp4 不存在，跳过")

    if not video_files:
        print("  ❌ 没有可用的视频文件")
        return None

    # 多镜头时：加 xfade 转场拼接
    if len(video_files) == 1:
        # 单镜头，直接复制
        import shutil
        shutil.copy2(video_files[0], final)
    else:
        # 构建 xfade 滤镜链
        transition_duration = transition  # 转场时长（默认 0.1s，可由项目 meta.transition 调整）
        n = len(video_files)

        # 输入
        inputs = []
        for vf in video_files:
            inputs += ["-i", str(vf)]

        # 构建 xfade 滤镜链
        # 获取每个视频的实际时长
        durations = []
        for vf in video_files:
            dur = clip_duration(vf)
            durations.append(dur)

        # xfade 链：[0][1]xfade=transition=fade:duration=T:offset=O[v01]; [v01][2]xfade=...
        # 各段先统一尺寸和帧率（Agnes 视频尺寸跟首帧图走，一集里常有两三种）
        filter_parts, vin = _uniform_video_inputs(video_files, captions, intros)
        if any(captions):
            print(f"  镜头字幕：" + "；".join(c for c in captions if c))
        if any(intros):
            print(f"  人物出场字幕：" + "；".join(f"{sc['id']} {it['name']}" for sc, its in zip(used_scenes, intros) for it in its))
        offset = durations[0] - transition_duration
        for i in range(n - 1):
            if i == 0:
                in_a = vin[i]
                in_b = vin[i + 1]
            else:
                in_a = f"[v{i-1}{i}]"
                in_b = vin[i + 1]

            out_label = f"[v{i}{i+1}]" if i < n - 2 else "[vout]"

            trans_type = "fade"  # 可扩展：fade/slideleft/dissolve/wipeleft 等
            filter_parts.append(f"{in_a}{in_b}xfade=transition={trans_type}:duration={transition_duration}:offset={offset}{out_label}")

            if i < n - 2:
                offset += durations[i + 1] - transition_duration

        vfilter = ";".join(filter_parts)

        audio_args = ["-an"]
        if keep_audio:
            if all(_has_audio(vf) for vf in video_files):
                gains = _loudness_gains(video_files)
                print(f"  逐镜响度预均衡（dB）：" + " ".join(f"{g:+.1f}" for g in gains))
                af = _audio_xfade_filter(durations, transition_duration, gains)
                narr = _narration_clips(project_dir, used_scenes, durations, transition_duration)
                if narr:
                    nset = load_narration(project_dir, used_scenes)[0]
                    af = af[:-len("[aout]")] + "[amain]" + ";" + _narration_mix_filter(narr, len(video_files), nset["volume"])
                    for clip, _ in narr:
                        inputs += ["-i", str(clip)]
                    print(f"  旁白 {len(narr)} 句（{nset['voice']} {nset['rate']} {nset['pitch']}，叠在原声上，旁白说话时原声压低）")
                vfilter += ";" + af
                audio_args = ["-map", "[aout]", "-c:a", "aac", "-b:a", "256k"]
                print(f"  保留视频原声（交叉淡化 + 响度标准化）")
            else:
                print(f"  ⚠️ 部分镜头没有音轨，无法保留原声，输出无声成片")

        cmd = ["ffmpeg", "-y"] + inputs + ["-filter_complex", vfilter, "-map", "[vout]",
               "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
               ] + audio_args + [str(final)]

        print(f"  拼接 {n} 个镜头，转场：fade（{transition_duration}s）...")
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if result.returncode != 0:
                print(f"  ⚠️ xfade 拼接失败：{result.stderr[:300]}")
                print(f"  回退到简单拼接...")
                _simple_concat(video_files, project_dir, final)
        except (FileNotFoundError, subprocess.TimeoutExpired) as e:
            print(f"  ⚠️ xfade 拼接出错：{e}，回退简单拼接...")
            _simple_concat(video_files, project_dir, final)

    # 生成 SRT（字幕烧录统一在 main 末尾对所有最终成片执行，避免重复烧录）
    srt_path = project_dir / "subtitle.srt"
    if keep_audio:
        segments, at = [], 0.0
        for sc, vf in zip(used_scenes, video_files):
            segments.append((sc["id"], at, 0.0, 1.0))
            at += clip_duration(vf) - transition
        write_srt_from_items(load_subtitles(project_dir, script), segments, at + transition, srt_path)
    else:
        generate_srt(script, srt_path, scene_duration=scene_duration, vid_manifest=vid_manifest,
                     transition=transition)

    if not final.exists():
        return None

    cp.mark_done("edit")
    print(f"  ✅ 成片已保存：{final}")
    return final


def _simple_concat(video_files: list, project_dir: pathlib.Path, final: pathlib.Path):
    """简单拼接（无转场）作为 fallback。"""
    concat_file = project_dir / "concat.txt"
    with open(concat_file, "w") as f:
        for vf in video_files:
            f.write(f"file '{vf}'\n")
    cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
           "-i", str(concat_file),
           "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "256k", str(final)]
    subprocess.run(cmd, capture_output=True, text=True, timeout=300)


def _get_video_size(path: pathlib.Path) -> tuple[int, int]:
    """返回视频 (宽, 高)，失败返回 (0, 0)。"""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=30)
        w, h = r.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return 0, 0


# ---------- 人物出场竖排字幕（楷体）与旁白（用户 2026-12-05） ----------
SERIES_NARRATOR_VOICE = "zh-CN-YunjianNeural"   # 用户选的（2026-12-05）：edge-playback --voice zh-CN-YunjianNeural --rate=+5% --pitch=-0Hz
SERIES_NARRATOR_RATE, SERIES_NARRATOR_PITCH = "+5%", "-0Hz"


def _kaiti_font() -> str | None:
    windir = os.environ.get("WINDIR", "C:/Windows")
    for f in ("simkai.ttf", "STKAITI.TTF"):
        fp = os.path.join(windir, "Fonts", f)
        if os.path.exists(fp):
            return fp
    return _detect_cjk_font()


# 人物竖排字幕的位置默认按剧本的 @左/@右 排；剪辑器预览里拖过的记在项目的 intros.json：
# {"S04#阿荞": {"x": 字幕块左边缘占画面宽度的比例, "y": 上边缘占画面高度的比例}}
INTRO_FILE = "intros.json"


def _read_intro_positions(project_dir: pathlib.Path) -> dict:
    try:
        d = json.loads((project_dir / INTRO_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def intros_with_positions(project_dir: pathlib.Path, sid: str, intros: list | None) -> list:
    pos = _read_intro_positions(project_dir)
    return [{**it, **(pos.get(f"{sid}#{it['name']}") or {})} for it in intros or []]


def save_intro_position(project_dir: pathlib.Path, sid: str, name: str, x: float | None, y: float | None) -> None:
    """x 为 None 表示恢复默认排版。"""
    pos = _read_intro_positions(project_dir)
    key = f"{sid}#{name}"
    if x is None:
        pos.pop(key, None)
    else:
        pos[key] = {"x": round(min(0.97, max(0.0, float(x))), 4), "y": round(min(0.95, max(0.0, float(y))), 4)}
    (project_dir / INTRO_FILE).write_text(json.dumps(pos, ensure_ascii=False, indent=2), encoding="utf-8")


def _intro_filter(intros: list, duration: float, idx: int) -> str:
    """人物第一次出场：在他身旁竖排几列楷体字，第一列大字是名字，后面小字是年龄、身份、擅长（圣经 4.4）。
    竖排从右往左读：名字在最右，信息列依次往左。side=right 叠在画面右侧，left 叠在左侧。
    返回以逗号开头的 drawtext 片段；没有字体或没有 intro 时返回空串。"""
    font = _kaiti_font()
    if not intros or not font:
        return ""
    ff = lambda p: str(p).replace("\\", "/").replace(":", "\\:")  # noqa: E731
    d = max(duration, 2.5)
    hold = min(d - 0.6, 3.8)
    alpha = f"if(lt(t,0.3),0,if(lt(t,0.8),(t-0.3)/0.5,if(lt(t,{hold:.2f}),1,max(0,({hold + 0.5:.2f}-t)/0.5))))"
    out = []
    for j, it in enumerate(intros):
        cols = []
        for c in it.get("cols", []):  # 一格里有逗号的拆成几列；直角引号竖排不好看，去掉
            cols += [x for x in re.split(r"[，,、]", re.sub(r"[「」『』“”]", "", c)) if x.strip()]
        name_fs, info_fs = "h/11", "h/26"
        col_w = "(h/26*1.45)"  # 列间距要大于字间距（否则会被横着读），又不能太宽挡住人物（用户 2026-12-05 嫌 2.1 倍太远）
        # 名字列总在最靠画面边缘的位置，信息列往画面里排：右侧从右往左，左侧从左往右（不压到人物）
        left = it.get("side") == "left"
        name_x = "(w*0.035)" if left else "(w*0.965-h/11)"
        top = "h*0.10"
        info_top = "h*0.13"
        placed = it.get("x") is not None and it.get("y") is not None
        if placed:  # 拖过的：x/y 是整块的左上角
            block_left = f"w*{float(it['x']):.4f}"
            name_x = f"({block_left})" if left else f"({block_left}+h/80+{len(cols)}*{col_w})"
            top, info_top = f"h*{float(it['y']):.4f}", f"h*{float(it['y']) + 0.03:.4f}"
        texts = [(it["name"], name_fs, name_x, top)]
        for k, c in enumerate(cols):
            x = (f"({name_x}+h/11+h/80+{k}*{col_w})" if left
                 else f"({name_x}-h/80-{k + 1}*{col_w})")
            texts.append((c, info_fs, x, info_top))
        for k, (txt, fs, x, y) in enumerate(texts):
            tf = pathlib.Path(tempfile.gettempdir()) / f"agnes_intro_{os.getpid()}_{idx}_{j}_{k}.txt"
            # 按字节写：Windows 文本模式会写成 CRLF，drawtext 当成两次换行，上下两个字隔开一个字
            tf.write_bytes("\n".join(ch for ch in txt.strip() if not ch.isspace()).encode("utf-8"))
            out.append(f",drawtext=fontfile='{ff(font)}':textfile='{ff(tf)}':fontcolor=white:fontsize={fs}:"
                       f"line_spacing={4 if k == 0 else 2}:x={x}:y={y}:borderw=2:bordercolor=black@0.55:"
                       f"shadowcolor=black@0.6:shadowx=2:shadowy=2:alpha='{alpha}'")
    return "".join(out)


# 旁白设置和逐句覆盖存在项目的 narration.json（剪辑器「旁白」轨写入，「拼接成片」和剪辑器导出共用）：
# {"settings": {voice, rate, pitch, volume}, "items": {"S02#0": {sid, offset, text, script_text, enabled}}}
NARRATION_FILE = "narration.json"
_NARRATION_PATTERNS = {"voice": r"[a-z]{2,3}-[A-Z]{2}(-[A-Za-z]+)*-[A-Za-z]+Neural",
                       "rate": r"[+-]\d{1,3}%", "pitch": r"[+-]\d{1,3}Hz"}


def _read_narration_file(project_dir: pathlib.Path) -> dict:
    try:
        d = json.loads((project_dir / NARRATION_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def narration_settings(raw: dict | None = None) -> dict:
    """默认值叠上用户改过的值；格式不对的值丢掉用默认。volume 是倍数，1 = 默认响度。"""
    out = {"voice": SERIES_NARRATOR_VOICE, "rate": SERIES_NARRATOR_RATE,
           "pitch": SERIES_NARRATOR_PITCH, "volume": 1.0}
    raw = raw or {}
    for k, pat in _NARRATION_PATTERNS.items():
        if isinstance(raw.get(k), str) and re.fullmatch(pat, raw[k]):
            out[k] = raw[k]
    try:
        out["volume"] = min(2.0, max(0.0, float(raw.get("volume", 1.0))))
    except (TypeError, ValueError):
        pass
    return out


def load_narration(project_dir: pathlib.Path, scenes: list) -> tuple[dict, list]:
    """(设置, 旁白句列表)。句子以剧本里 type=narration 的台词为准；narration.json 只覆盖
    挂在哪一镜、第几秒开始、启停，以及改过的文字。剧本那句后来改了，改过的文字作废、用剧本新文字。
    offset=None 表示自动：镜头开头 0.3 秒处（全片第一镜 0.15），同一镜多句依次接上。"""
    data = _read_narration_file(project_dir)
    overrides = data.get("items") or {}
    sids = {sc["id"] for sc in scenes}
    items = []
    for sc in scenes:
        n = 0
        for ln in sc.get("lines") or []:
            text = (ln.get("text") or "").strip()
            if ln.get("type") != "narration" or not text:
                continue
            key = f"{sc['id']}#{n}"
            n += 1
            o = overrides.get(key) or {}
            edited = (o.get("text") or "").strip() if o.get("script_text") == text else ""
            items.append({"key": key, "sid": o.get("sid") if o.get("sid") in sids else sc["id"],
                          "text": edited or text, "script_text": text,
                          "offset": o.get("offset"), "enabled": o.get("enabled", True) is not False})
    return narration_settings(data.get("settings")), items


def save_narration(project_dir: pathlib.Path, scenes: list, settings: dict, items: list) -> None:
    """只存和默认不同的部分。"""
    script = {i["key"]: i for i in load_narration(project_dir, scenes)[1]}
    sids = {sc["id"] for sc in scenes}
    overrides = {}
    for it in items or []:
        base = script.get(it.get("key"))
        if not base:
            continue
        o = {}
        if it.get("sid") in sids and it["sid"] != base["key"].split("#")[0]:
            o["sid"] = it["sid"]
        if it.get("offset") is not None:
            o["offset"] = round(max(0.0, float(it["offset"])), 2)
        text = (it.get("text") or "").strip()
        if text and text != base["script_text"]:
            o["text"], o["script_text"] = text, base["script_text"]
        if it.get("enabled") is False:
            o["enabled"] = False
        if o:
            overrides[base["key"]] = o
    (project_dir / NARRATION_FILE).write_text(
        json.dumps({"settings": narration_settings(settings), "items": overrides}, ensure_ascii=False, indent=2),
        encoding="utf-8")


def narration_audio(project_dir: pathlib.Path, text: str, settings: dict) -> pathlib.Path | None:
    """按文字和声音设置配一句旁白（edge-tts），同样的内容直接用缓存。失败返回 None。"""
    import hashlib
    voice, rate, pitch = settings["voice"], settings["rate"], settings["pitch"]
    h = hashlib.md5(f"{voice}{rate}{pitch}{text}".encode("utf-8")).hexdigest()[:10]
    nd = project_dir / "narration"
    nd.mkdir(exist_ok=True)
    mp3 = nd / f"nar_{h}.mp3"
    if mp3.exists() and mp3.stat().st_size > 0:
        return mp3
    try:
        import asyncio
        import edge_tts
        tmp = nd / f"nar_{h}.part"

        async def _go():
            await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save(str(tmp))
        asyncio.run(_go())
        if tmp.stat().st_size > 0:
            tmp.replace(mp3)
            return mp3
    except Exception as e:
        print(f"  ⚠️ 旁白配音失败：{e}")
    return None


def _place_narration(project_dir: pathlib.Path, segments: list, settings: dict, items: list) -> list:
    """segments: [(sid, 在成片里的开始秒, 入点秒, 倍速)] → [(mp3 路径, 开始毫秒)]。
    offset 记的是原镜头里的第几秒，裁剪、变速、调换顺序后旁白跟着镜头走；镜头被删掉，它的旁白也不出现。"""
    out = []
    for i, (sid, start, cut_in, speed) in enumerate(segments):
        auto = 0.3 if i else 0.15
        for it in items:
            if it["sid"] != sid or not it["enabled"]:
                continue
            mp3 = narration_audio(project_dir, it["text"], settings)
            if not mp3:
                continue
            at = auto if it["offset"] is None else max(0.0, float(it["offset"]) - cut_in) / speed
            out.append((mp3, int((start + at) * 1000)))
            auto = max(auto, at + get_audio_duration(mp3) + 0.2)
    return out


def _narration_clips(project_dir: pathlib.Path, scenes: list, durations: list, transition: float) -> list:
    """「拼接成片」用的旁白时间表。"""
    settings, items = load_narration(project_dir, scenes)
    segments, start = [], 0.0
    for sc, dur in zip(scenes, durations):
        segments.append((sc["id"], start, 0.0, 1.0))
        start += dur - transition
    return _place_narration(project_dir, segments, settings, items)


def _narration_mix_filter(narr: list, first_input: int, volume: float = 1.0) -> str:
    """把旁白叠到主音轨 [amain] 上：旁白说话时用 sidechaincompress 把原声压低，输出 [aout]。"""
    parts = ["[amain]aformat=sample_fmts=fltp:channel_layouts=stereo[am]"]
    for k, (_, ms) in enumerate(narr):
        parts.append(f"[{first_input + k}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                     f"volume={1.3 * volume:.3f},adelay={ms}|{ms}[n{k}]")
    labels = "".join(f"[n{k}]" for k in range(len(narr)))
    parts.append(f"{labels}amix=inputs={len(narr)}:normalize=0:duration=longest[nar]" if len(narr) > 1
                 else "[n0]anull[nar]")
    # apad：sidechaincompress 在任一输入结束时就收尾，旁白说完整条原声会被截掉（第2集成片 12 秒后没声，2026-12-05）
    parts.append("[nar]apad,asplit=2[nk][nm]")
    parts.append("[am][nk]sidechaincompress=threshold=0.02:ratio=8:attack=10:release=350[duck]")
    parts.append("[duck][nm]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[aout]")
    return ";".join(parts)


def _caption_filter(text: str, duration: float, idx: int) -> str:
    """镜头字幕（剧本 caption 字段，规则 20h）：画面中下方一行白字带阴影，淡入淡出。
    返回以逗号开头的 drawtext 滤镜片段，接在该段预处理滤镜后面；没有字体时返回空串（不叠字）。"""
    font = _detect_cjk_font()
    if not text or not font:
        return ""
    tf = pathlib.Path(tempfile.gettempdir()) / f"agnes_caption_{os.getpid()}_{idx}.txt"
    tf.write_text(text, encoding="utf-8")
    ff = lambda p: str(p).replace("\\", "/").replace(":", "\\:")  # noqa: E731  ffmpeg 滤镜参数里的路径转义
    d = max(duration, 2.0)
    alpha = f"if(lt(t,0.4),0,if(lt(t,1.0),(t-0.4)/0.6,if(lt(t,{d - 0.9:.2f}),1,max(0,({d - 0.2:.2f}-t)/0.7))))"
    return (f",drawtext=fontfile='{ff(font)}':textfile='{ff(tf)}':fontcolor=white:fontsize=h/16:"
            f"x=(w-text_w)/2:y=h*0.72:shadowcolor=black@0.7:shadowx=3:shadowy=3:alpha='{alpha}'")


def _uniform_video_inputs(paths: list, captions: list | None = None,
                          intros: list | None = None) -> tuple[list[str], list[str]]:
    """xfade 要求各段尺寸、帧率、时间基完全一致，否则整条拼接直接失败。Agnes 视频的尺寸跟着首帧图走，
    同一集里 1282×720 和 1260×720 混在一起（2026-12-03）。统一缩放裁切到第一段的尺寸（取偶数）、24 帧。
    captions：与 paths 等长，有字的段叠一行镜头字幕（规则 20h，如「同一时刻 · 另一方天地」）。
    返回 (每段的预处理滤镜, 对应的输出标签)，标签代替 [i:v] 接进 xfade 链。"""
    caps = [(_caption_filter(c, get_video_duration(p), i) if c else "")
            for i, (p, c) in enumerate(zip(paths, captions or [None] * len(paths)))]
    caps = [c + (_intro_filter(it, get_video_duration(p), i) if it else "")
            for i, (p, c, it) in enumerate(zip(paths, caps, intros or [[]] * len(paths)))]
    w, h = _get_video_size(paths[0])
    if not w or not h:
        parts = [f"[{i}:v]null{caps[i]}[u{i}]" for i in range(len(paths))]
        return parts, [f"[u{i}]" for i in range(len(paths))]
    W, H = w // 2 * 2, h // 2 * 2
    parts = [f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
             f"setsar=1,fps=24,tpad=stop_mode=clone:stop_duration=1,trim=duration={clip_duration(paths[i]):.4f},"
             f"setpts=PTS-STARTPTS,format=yuv420p{caps[i]}[u{i}]" for i in range(len(paths))]
    return parts, [f"[u{i}]" for i in range(len(paths))]


def clip_duration(path: pathlib.Path) -> float:
    """拼接用的片段时长：画面轨时长对齐到 24 帧。Agnes 视频的文件时长（跟音轨走）常比画面长 0.02–0.1 秒，
    拿它算 xfade 偏移，转场调到 0.1 秒时余量不够，后面的画面整段丢掉（2026-12-05）。"""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=30)
        d = float(r.stdout.strip().strip(","))
        if d > 0:
            return round(d * 24) / 24
    except Exception:
        pass
    return get_video_duration(path)


def get_video_duration(path: pathlib.Path) -> float:
    """用 ffprobe 获取视频时长。"""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", str(path)],
            capture_output=True, text=True, timeout=10,
        )
        data = json.loads(result.stdout)
        return float(data["format"]["duration"])
    except Exception:
        return 5.0  # fallback


def get_audio_duration(path: pathlib.Path) -> float:
    """用 ffprobe 获取音频时长。"""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", str(path)],
            capture_output=True, text=True, timeout=10,
        )
        data = json.loads(result.stdout)
        return float(data["format"]["duration"])
    except Exception:
        return 2.0  # fallback


def _ffmpeg_has_filter(name: str) -> bool:
    """检测当前 ffmpeg 是否支持指定滤镜（如 subtitles 需要 libass）。"""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                           capture_output=True, text=True, timeout=10)
        return re.search(rf"\b{re.escape(name)}\b", r.stdout) is not None
    except Exception:
        return False


def _detect_cjk_font() -> str | None:
    """检测系统中可用于字幕烧录的中文字体。

    优先返回 TTF/OTF（libass 的 FontFile 对 .ttc 支持不稳定）；
    找不到时返回 None，由调用方决定是否回退到 fontconfig 字体名。
    """
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", "C:/Windows")
        candidates = [os.path.join(windir, "Fonts", f) for f in
                      ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "simsun.ttc")]
    elif sys.platform == "darwin":
        candidates = [
            "/Library/Fonts/Arial Unicode.ttf",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/PingFang.ttc",
        ]
    else:  # Linux / 其他
        candidates = [
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def burn_subtitles(project_dir: pathlib.Path, srt_path: pathlib.Path,
                   video_path: pathlib.Path) -> pathlib.Path:
    """将 SRT 字幕烧录到视频。返回烧录后的视频路径（失败则原样返回）。"""
    if not srt_path.exists() or srt_path.stat().st_size == 0:
        return video_path
    if not _ffmpeg_has_filter("subtitles"):
        print("  ⚠️ 当前 ffmpeg 不含 libass（subtitles 滤镜），无法烧录字幕。")
        print("     请安装完整版：brew install ffmpeg-full")
        return video_path

    def _ff_path(p) -> str:
        # ffmpeg 滤镜参数里 '\' 是转义符、':' 是选项分隔符：Windows 路径先转正斜杠再转义冒号
        return str(p).replace("\\", "/").replace(":", "\\:")

    font_path = _detect_cjk_font()
    fontsdir_opt = ""
    if font_path and sys.platform == "win32":
        # libass 通过 fontsdir + 字体族名查找字体（FontFile 不是合法的 ASS 样式字段）
        win_names = {"msyh.ttc": "Microsoft YaHei", "msyhbd.ttc": "Microsoft YaHei",
                     "simhei.ttf": "SimHei", "simsun.ttc": "SimSun"}
        font_arg = f"FontName={win_names.get(os.path.basename(font_path).lower(), 'Microsoft YaHei')}"
        fontsdir_opt = f":fontsdir='{_ff_path(os.path.dirname(font_path))}'"
    elif font_path:
        font_arg = f"FontFile={font_path}"
    else:
        font_arg = "FontName=WenQuanYi Micro Hei"
        print("  ⚠️ 未检测到中文字体，回退到 WenQuanYi（可能无效果）")

    # 字号按画面尺寸计算（libass 以 288 行高为基准缩放）：横屏约等于原来的 22，竖屏自动缩小，
    # 保证一行约 18 个汉字放得下；竖屏底边距加大，避开短视频平台底部的按钮/文案区。
    vw, vh = _get_video_size(video_path)
    if vw and vh:
        font_px = min(vw / 18.0, vh * 0.075)
        font_size = max(8, round(font_px * 288 / vh))
        margin_v = 40 if vh > vw else 18
    else:
        font_size, margin_v = 22, 18

    out = video_path.with_name(video_path.stem + "_sub.mp4")
    # 必须显式 yuv420p：subtitles 滤镜之后 x264 会自动选 yuv444p（High 4:4:4），Windows 播放器、手机、浏览器和短视频平台都放不了
    vf = (f"subtitles=filename='{_ff_path(srt_path)}'{fontsdir_opt}"
          f":force_style='{font_arg},FontSize={font_size},MarginV={margin_v},"
          f"PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
          f"Outline=2,Shadow=1'")
    cmd = ["ffmpeg", "-y", "-i", str(video_path),
           "-vf", vf,
           "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
           "-c:a", "copy", str(out)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode == 0 and out.exists():
            video_path.unlink()
            out.rename(video_path)
            print(f"  ✅ 字幕已烧录：{video_path.name}")
            return video_path
        print(f"  ⚠️ 字幕烧录失败：{r.stderr[-300:]}")
        out.unlink(missing_ok=True)
    except Exception as e:
        print(f"  ⚠️ 字幕烧录出错：{e}")
        out.unlink(missing_ok=True)
    return video_path


def _speech_segments(path: pathlib.Path, win: float = 0.05) -> list:
    """在视频原声的人声频段（300–3400Hz）里检测说话区间，返回 [(start, end), ...]（相对片段开头，秒）。

    以片段内最安静的 20% 能量为底噪、95% 分位为峰值，高于 底噪+max(6dB, 45%动态范围) 视为人声；
    间隔 ≤0.3s 的合并，短于 0.2s 的（脚步/金属碰撞等瞬时声响）丢弃。
    """
    sr = 16000
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(path), "-vn", "-ac", "1",
             "-af", f"aresample={sr},highpass=f=300,lowpass=f=3400,"
                    f"asetnsamples=n={int(sr * win)}:p=0,astats=metadata=1:reset=1,"
                    "ametadata=print:key=lavfi.astats.Overall.RMS_level",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
    except Exception:
        return []
    vals = [(-120.0 if v == "-inf" else float(v))
            for v in re.findall(r"RMS_level=(-?[0-9.]+|-inf)", r.stderr)]
    if len(vals) < 5:
        return []
    srt_vals = sorted(vals)
    floor, peak = srt_vals[int(len(vals) * 0.2)], srt_vals[int(len(vals) * 0.95)]
    if peak - floor < 6:
        return []
    thr = floor + max(6.0, (peak - floor) * 0.45)
    segs = []
    for i, v in enumerate(vals):
        if v <= thr:
            continue
        st, en = i * win, (i + 1) * win
        if segs and st - segs[-1][1] <= 0.3:
            segs[-1][1] = en
        else:
            segs.append([st, en])
    return [(a, b) for a, b in segs if b - a >= 0.2]


def _speech_subtitle_windows(clip_path: pathlib.Path, dialogues: list) -> list | None:
    """原声模式下按人声检测为每句台词估算字幕区间（相对片段开头）。检测不到人声返回 None。

    起点 = 第一段持续人声；终点 = 起点 + 字数×0.23s（落在人声段内则延到该段结束）+ 0.3s 余量；
    多句台词依次排在后续人声段上。
    """
    segs = _speech_segments(clip_path)
    if not segs:
        return None
    clip_dur = get_video_duration(clip_path) or segs[-1][1]
    t = segs[0][0]
    wins = []
    for d in dialogues:
        n_chars = len(re.findall(r"[一-鿿A-Za-z0-9]", d.get("text", "")))
        end = t + max(0.8, n_chars * 0.23)
        for st, en in segs:
            if st <= end <= en:
                end = en
                break
        end = min(clip_dur, end + 0.3)
        wins.append((t, end))
        nxt = [st for st, en in segs if st >= end - 0.3]
        t = nxt[0] if nxt else end
    return wins


def _align_subtitle_windows(sid, dialogues, tts_manifest, scene_start, scene_dur,
                            speech_rel: list | None = None, clip_origin: float | None = None):
    """计算每段对白字幕的 [start, end]，优先对齐真实 TTS 音频时长。

    有 TTS 清单时，用每句配音真实的 start / tts_duration，使字幕与声音同步；
    原声模式下有人声检测结果（speech_rel，相对片段开头；clip_origin 为片段在成片中的起点）时按人声对齐；
    否则回退到按场景时长平均切分。同时避免同场景内相邻字幕重叠、且不超出场景结尾。
    """
    n = len(dialogues)
    if not n:
        return []
    per = scene_dur / n
    wins = []
    for i in range(n):
        key = f"{sid}_{i}"
        info = (tts_manifest or {}).get(key)
        if info and info.get("tts_duration"):
            st = float(info.get("start", scene_start + i * per))
            en = st + float(info["tts_duration"])
        elif speech_rel and i < len(speech_rel) and clip_origin is not None:
            # 不早于本镜可见起点（转场重叠期间上一镜字幕可能仍在显示）
            st = max(scene_start, clip_origin + speech_rel[i][0])
            en = max(st + 0.5, clip_origin + speech_rel[i][1])
        else:
            st = scene_start + i * per
            en = st + per
        wins.append([st, en])
    # 防止相邻字幕重叠：后一条起点不早于前一条终点
    for i in range(1, n):
        if wins[i][0] < wins[i - 1][1]:
            wins[i][0] = wins[i - 1][1]
            if wins[i][1] < wins[i][0]:
                wins[i][1] = wins[i][0]
    scene_end = scene_start + scene_dur
    for i in range(n):
        if wins[i][1] > scene_end:
            wins[i][1] = scene_end
        if wins[i][0] > wins[i][1]:
            wins[i][0] = wins[i][1]
    return [(w[0], w[1]) for w in wins]


def generate_srt(script: dict, out_path: pathlib.Path, scene_duration: int = 5,
                 vid_manifest: dict | None = None, transition: float = DEFAULT_TRANSITION,
                 tts_manifest: dict | None = None, speech_clips: dict | None = None):
    """从剧本生成 SRT 字幕。

    speech_clips：{sid: 视频路径}。原声模式下传入，按各镜原声的人声检测对齐字幕。

    时间轴与 TTS 配音严格一致：基于成片真实时间轴（xfade 拼接），
    避免字幕与声音错位。
    """
    lines = []
    idx = 1

    # 统一时间轴：优先用真实视频拼接时间线
    if vid_manifest:
        tl = _composition_timeline(script, vid_manifest, scene_duration, transition)
    else:
        tl = {}
        t = 0.0
        for scene in script["scenes"]:
            tl[scene["id"]] = {"start": t, "duration": float(scene_duration)}
            t += scene_duration

    for scene in script["scenes"]:
        sid = scene["id"]
        dialogues = scene.get("dialogue", [])
        if not dialogues:
            continue

        seg = tl.get(sid, {"start": 0.0, "duration": float(scene_duration)})
        # 原声模式：按片段原声的人声区间对齐（片段在成片中的起点 = 可见起点 - 转场重叠）
        speech_rel, clip_origin = None, None
        if speech_clips and speech_clips.get(sid) and not tts_manifest:
            speech_rel = _speech_subtitle_windows(pathlib.Path(speech_clips[sid]), dialogues)
            clip_origin = seg["start"] - transition if seg["start"] > 0 else 0.0
        # 字幕计时优先对齐真实 TTS 音频时长（声音-文字同步）
        wins = _align_subtitle_windows(sid, dialogues, tts_manifest,
                                       seg["start"], seg["duration"],
                                       speech_rel=speech_rel, clip_origin=clip_origin)

        for d_idx, d in enumerate(dialogues):
            text = d.get("text", "")
            st, en = wins[d_idx] if d_idx < len(wins) else (seg["start"], seg["start"] + seg["duration"])

            start_srt = format_srt_time(st)
            end_srt = format_srt_time(en)

            lines.append(f"{idx}")
            lines.append(f"{start_srt} --> {end_srt}")
            # 字幕只显示台词本身，不带角色名与冒号
            lines.append(f"{text}")
            lines.append("")

            idx += 1

    out_path.write_text("\n".join(lines), encoding="utf-8")


def format_srt_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ===================== TTS 配音 =====================

# edge-tts 语音映射 — 每个角色分配不同语音
EDGE_TTS_VOICES = {
    "male": [
        "zh-CN-YunjianNeural",    # 沉稳男声（首选：青年到中年，小说演播，有张力）
        "zh-CN-YunyangNeural",    # 新闻男声（专业平直，适合冷面寡言角色）
        "zh-CN-YunxiNeural",      # 阳光男声
        "zh-HK-WanLungNeural",    # 港式男声
        "zh-TW-YunJheNeural",     # 台式男声
    ],
    "female": [
        "zh-CN-XiaoxiaoNeural",   # 温柔女声（首选）
        "zh-CN-XiaoyiNeural",     # 甜美女声
        "zh-CN-XiaohanNeural",    # 知性女声
        "zh-HK-HiuGaNeural",      # 港式女声
        "zh-TW-HsiaoChenNeural",  # 台式女声
    ],
}

# 旁白/独白声（解说漫剧模式使用单一声轨，从根上避免人声重叠）
NARRATOR_VOICE = "zh-CN-XiaoyiNeural"         # 第三人称解说（女，温暖自然，类似豆包）
NARRATOR_VOICE_MONO = "zh-CN-XiaoxiaoNeural"  # 主角第一人称独白（女，知性）
# TTS 相邻句之间的最小停顿（秒）：顺序排布时留出气口，进一步杜绝重叠
TTS_GAP = 0.3
# 解说模式相邻句之间的呼吸间隙（秒）：解说应连续不断，仅留极小气口
NARRATION_GAP = 0.15

# 角色语音缓存：确保同一角色始终用同一语音
_character_voice_map: dict[str, str] = {}


def _run_edge_tts(text: str, voice: str, out_path: pathlib.Path) -> bool:
    """用 edge-tts Python API 生成 TTS（跨平台，无需系统依赖）。"""
    import asyncio
    try:
        import edge_tts
    except ImportError:
        return False

    async def _generate():
        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(str(out_path))

    try:
        # 检测是否有运行中的事件循环
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # 在已有事件循环中，用 nest_asyncio 或新建线程
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                future = pool.submit(asyncio.run, _generate())
                future.result(timeout=60)
        else:
            asyncio.run(_generate())
        return out_path.exists()
    except Exception as e:
        print(f"    edge-tts 错误：{e}")
        return False


def _run_say_tts(text: str, voice: str, out_path: pathlib.Path) -> bool:
    """用 macOS say 生成 TTS（仅 macOS 可用，作为回退）。"""
    try:
        aiff_path = out_path.with_suffix(".aiff")
        subprocess.run(["say", "-v", voice, "-o", str(aiff_path), text],
                       capture_output=True, timeout=30)
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(aiff_path),
             "-ar", "24000", "-b:a", "64k", str(out_path)],
            capture_output=True, timeout=30)
        aiff_path.unlink(missing_ok=True)
        return out_path.exists()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    except Exception as e:
        print(f"    macOS say 错误：{e}")
        return False


def _get_voice_for_character(char_id: str, char_gender: str) -> str:
    """为角色分配唯一语音（同性别角色用不同声音）。"""
    global _character_voice_map
    if char_id in _character_voice_map:
        return _character_voice_map[char_id]

    voices = EDGE_TTS_VOICES.get(char_gender, EDGE_TTS_VOICES["male"])
    # 已用同性别语音数量 → 选下一个
    used = sum(1 for v in _character_voice_map.values() if v in voices)
    voice = voices[used % len(voices)]
    _character_voice_map[char_id] = voice
    return voice


def _compute_scene_offsets(script: dict, vid_manifest: dict,
                           scene_duration: int = 5) -> dict[str, float]:
    """根据实际存在的视频，计算每个场景在最终成片中的起始秒数。
    
    vid_manifest: {"S01": "path/to/S01.mp4", ...}  只包含成功生成的场景
    """
    offsets = {}
    t = 0.0
    for scene in script["scenes"]:
        sid = scene["id"]
        if sid in vid_manifest:
            offsets[sid] = t
            # 用 ffprobe 取实际时长
            vid_path = pathlib.Path(vid_manifest[sid]) if vid_manifest[sid] else None
            if vid_path and vid_path.exists():
                dur = get_video_duration(vid_path)
            else:
                dur = float(scene_duration)
            t += dur
        # 如果场景视频不存在，不计入时间轴
    return offsets


def _composition_timeline(script: dict, vid_manifest: dict,
                          scene_duration: int = 5, transition: float = DEFAULT_TRANSITION) -> dict:
    """计算每个场景在最终成片（xfade 转场拼接）中的真实起始秒数与可见时长。

    与 edit_final 的 xfade 拼接严格对齐：
      成片总时长 = Σ vid_dur - transition*(n-1)
    字幕(SRT)与配音(TTS)共用此时间轴，避免声音/文字错位。
    返回 {sid: {"start": float, "duration": float}}
    """
    tl: dict[str, dict[str, float]] = {}
    cursor = 0.0
    first = True
    for scene in script["scenes"]:
        sid = scene["id"]
        if sid not in vid_manifest:
            continue
        vp = pathlib.Path(vid_manifest[sid]) if vid_manifest[sid] else None
        dur = get_video_duration(vp) if (vp and vp.exists()) else float(scene_duration)
        if first:
            start = 0.0
            vis = dur
            first = False
        else:
            vis = dur - transition
            start = cursor
        tl[sid] = {"start": start, "duration": max(vis, 0.2)}
        cursor = start + vis
    return tl


def generate_tts(script: dict, audio_dir: pathlib.Path, cp: Checkpoint,
                 scene_duration: int = 5,
                 vid_manifest: dict | None = None,
                 checkpoint_key: str = "tts",
                 mode: str = "dialogue", monologue: bool = False,
                 transition: float = DEFAULT_TRANSITION) -> dict:
    """为剧本对白生成 TTS 音频。优先 edge-tts（跨平台），回退到 macOS say。

    vid_manifest: 实际存在的视频清单，用于精确对齐 TTS 时间戳。
    checkpoint_key: 缓存标记键，编辑器重渲染时用不同键避免复用原片 TTS。
    """

    if cp.is_done(checkpoint_key):
        print("✅ TTS 已存在，跳过")
        manifest_path = audio_dir / "tts_manifest.json"
        if manifest_path.exists():
            return json.loads(manifest_path.read_text())
        return {}

    print(f"\n🎙️ 步骤 6：生成 TTS 配音...")
    cp.mark_running(checkpoint_key)
    audio_dir.mkdir(parents=True, exist_ok=True)

    # 检测 TTS 引擎优先级：edge-tts > macOS say
    tts_engine = None
    try:
        import edge_tts  # noqa: F401
        tts_engine = "edge-tts"
        print("  使用 edge-tts 引擎（跨平台）")
    except ImportError:
        if sys.platform == "darwin":
            try:
                subprocess.run(["say", "-v", "?"], capture_output=True, timeout=5)
                tts_engine = "say"
                print("  使用 macOS say 引擎（回退）")
            except FileNotFoundError:
                pass
        if not tts_engine:
            print("  ⚠️ 未找到 TTS 引擎，尝试自动安装 edge-tts...")
            try:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "edge-tts", "-q"],
                    capture_output=True, timeout=60)
                import edge_tts  # noqa: F401
                tts_engine = "edge-tts"
                print("  ✅ edge-tts 自动安装成功")
            except Exception:
                print("  ❌ 无法安装 edge-tts，跳过配音")
                cp.mark_done(checkpoint_key)
                return {}

    # 计算实际场景偏移（基于成片真实时间轴，与字幕一致）
    if vid_manifest:
        _tl = _composition_timeline(script, vid_manifest, scene_duration, transition)
        scene_offsets = {sid: info["start"] for sid, info in _tl.items()}
        scene_durations = {sid: info["duration"] for sid, info in _tl.items()}
        print(f"  场景偏移：{scene_offsets}")
    else:
        scene_offsets = {}
        scene_durations = {}
        t = 0.0
        for scene in script["scenes"]:
            scene_offsets[scene["id"]] = t
            scene_durations[scene["id"]] = float(scene_duration)
            t += scene_duration

    valid_sids = set(scene_offsets.keys())

    # 收集所有场景的对白，缺失视频的对白追加到前一个有视频的场景
    scene_dialogues: dict[str, list] = {}  # sid -> [{character, text, orig_sid}]
    last_valid_sid = None
    for scene in script["scenes"]:
        sid = scene["id"]
        ds = scene.get("dialogue", [])
        if sid in valid_sids:
            scene_dialogues[sid] = [{**d, "orig_sid": sid} for d in ds]
            last_valid_sid = sid
        elif ds and last_valid_sid:
            # 缺失视频的对白追加到前一个有视频的场景
            scene_dialogues[last_valid_sid].extend(
                [{**d, "orig_sid": sid} for d in ds]
            )
            print(f"  📎 {sid} 对白合并到 {last_valid_sid}")
        elif ds:
            print(f"  ⚠️ {sid} 对白无法合并（无前置视频场景）")

    manifest = {}
    idx = 0

    # 全局顺序累计游标：跨场景连续排布，从根上杜绝相邻人声重叠。
    # 每句旁白起始 = max(本场景起始, 上一句结束+停顿)，既贴合画面又不重叠。
    cursor = 0.0

    for sid, dialogues in scene_dialogues.items():
        if not dialogues:
            continue

        scene_start = scene_offsets[sid]
        # 获取该场景实际视频时长
        if sid in scene_durations:
            actual_duration = scene_durations[sid]
        else:
            actual_duration = float(scene_duration)

        for d_idx, d in enumerate(dialogues):
            char_id = d.get("character", "")
            text = d.get("text", "")
            orig_sid = d.get("orig_sid", sid)
            if not text:
                continue

            # 角色信息 / 旁白声
            char_name = char_id
            char_gender = "male"
            if char_id == "N":
                # 解说 / 独白声轨：单一声线，从根上避免多角色人声打架
                char_name = "独白" if monologue else "解说"
                char_gender = "female"
            else:
                for c in script.get("characters", []):
                    if c["id"] == char_id:
                        char_name = c["name"]
                        visual = c.get("visual", "").lower()
                        if any(w in visual for w in ["女", "娘", "姑", "妃", "姬", "婉", "柔"]):
                            char_gender = "female"
                        break

            out_path = audio_dir / f"tts_{orig_sid}_{d_idx:02d}.mp3"

            # 时间戳
            if mode == "narration":
                # 解说模式：连续不断，上一句结束后仅留极小呼吸间隙即接下一句，
                # 从 0 秒一直铺到结尾，不等待场景开始、不在句中留长空白
                start_time = cursor
            else:
                # 对白模式：max(本场景起始, 上一句结束+停顿)，贴画面且跨场景不重叠
                start_time = max(scene_start, cursor)

            # 选择语音
            if tts_engine == "edge-tts":
                if char_id == "N":
                    voice = NARRATOR_VOICE_MONO if monologue else NARRATOR_VOICE
                else:
                    voice = _get_voice_for_character(char_id, char_gender)
                success = _run_edge_tts(text, voice, out_path)
            elif tts_engine == "say":
                voice = "Ting-Ting" if char_gender == "female" else "Li-Mu"
                success = _run_say_tts(text, voice, out_path)
            else:
                success = False

            # edge-tts 失败时尝试 say 回退
            if not success and tts_engine == "edge-tts" and sys.platform == "darwin":
                voice = "Ting-Ting" if char_gender == "female" else "Li-Mu"
                success = _run_say_tts(text, voice, out_path)
                if success:
                    print(f"    （回退到 macOS say）")

            if success and out_path.exists():
                # 获取 TTS 实际时长
                tts_duration = get_audio_duration(out_path)
                # 推进 cursor，确保下一句在"本句结束 + 停顿"之后，绝不重叠
                gap = NARRATION_GAP if mode == "narration" else TTS_GAP
                cursor = start_time + tts_duration + gap
                manifest[f"{sid}_{d_idx}"] = {
                    "path": str(out_path),
                    "character": char_name,
                    "character_id": char_id,
                    "gender": char_gender,
                    "voice": voice if tts_engine == "edge-tts" else ("Ting-Ting" if char_gender == "female" else "Li-Mu"),
                    "text": text,
                    "start": round(start_time, 3),
                    "tts_duration": round(tts_duration, 3),
                    "scene_duration": round(tts_duration + TTS_GAP, 3),
                }
                print(f"  ✅ {char_name}({voice.split('_')[-1].replace('Neural','')}): {text[:20]}... [{start_time:.1f}s]")
                idx += 1
            else:
                print(f"  ❌ TTS 失败 {char_name}: {text[:20]}...")

    manifest_path = audio_dir / "tts_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    cp.mark_done(checkpoint_key)
    print(f"  ✅ TTS 已保存：{audio_dir}（共 {idx} 条）")
    return manifest


# ===================== 口型同步 =====================

def _extract_volume_envelope(audio_path: pathlib.Path) -> list[tuple[float, float]]:
    """提取音频音量包络，返回 [(time, rms_normalized), ...]。"""
    import re
    try:
        result = subprocess.run(
            ["ffmpeg", "-i", str(audio_path), "-af",
             "astat=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=30,
        )
        times = []
        for line in result.stderr.split("\n"):
            m = re.search(r"pts_time:([\d.]+).*frame:.*?(\S+)", line)
            if not m:
                m = re.search(r"atime=([\d.]+).*level=([-\d.]+)", line)
            if m:
                t = float(m.group(1))
                rms_str = m.group(2)
                try:
                    rms = float(rms_str)
                    norm = max(0.0, min(1.0, (rms + 60) / 60))  # -60~0 dB → 0~1
                    times.append((t, norm))
                except ValueError:
                    pass
        return times if times else [(0.0, 0.5), (1.0, 0.5)]
    except Exception:
        return [(0.0, 0.3), (0.5, 0.8), (1.0, 0.3)]


def _make_lipsync_video(vid_path: pathlib.Path, tts_path: pathlib.Path,
                        out_path: pathlib.Path,
                        scene_offset: float, tts_start_in_scene: float,
                        tts_dur: float) -> bool:
    """为场景生成口型同步版视频。

    为避免与最终 mix 阶段重复叠加 TTS 导致“双重配音”，这里只输出
    与原视频视觉一致、去除音轨的版本；真正的配音对齐统一由 mix_audio
    基于成片时间轴完成（与字幕 SRT 同源，保证声画同步）。
    """
    try:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(vid_path),
            "-an", "-c:v", "copy",
            str(out_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            print(f"    ffmpeg stderr: {result.stderr[:200]}")
            return False
        return out_path.exists()
    except Exception as e:
        print(f"    口型视频出错：{e}")
        return False


def generate_lipsync(project_dir: pathlib.Path, script: dict,
                      tts_manifest: dict, vid_manifest: dict,
                      cp: Checkpoint, scene_duration: int = 5) -> dict:
    """口型同步：将 TTS 音频对齐到视频，在说话时段产生微妙的画面微动。"""

    if cp.is_done("lipsync"):
        print("✅ 口型同步已存在，跳过")
        ls_path = project_dir / "lipsync_manifest.json"
        if ls_path.exists():
            return json.loads(ls_path.read_text())
        return {}

    print(f"\n👄 步骤 6.5：口型同步...")
    cp.mark_running("lipsync")

    if not tts_manifest:
        print("  ⚠️ 无 TTS 数据，跳过")
        cp.mark_done("lipsync")
        return {}

    lipsync_dir = project_dir / "lipsync"
    lipsync_dir.mkdir(parents=True, exist_ok=True)

    scene_offsets = {sid: info["start"]
                     for sid, info in _composition_timeline(script, vid_manifest, scene_duration, transition).items()}
    vid_dir = project_dir / "videos"

    manifest = {}
    success_count = 0

    for key, tts_info in tts_manifest.items():
        sid = key.rsplit("_", 1)[0]
        char_name = tts_info.get("character", "?")
        tts_path = pathlib.Path(tts_info["path"])
        start_time = tts_info["start"]
        tts_dur = tts_info.get("tts_duration", 2.0)

        if not tts_path.exists():
            continue

        vid_path = vid_dir / f"{sid}.mp4"
        if not vid_path.exists():
            continue

        out_vid = lipsync_dir / f"{sid}_lipsync.mp4"
        scene_start = scene_offsets.get(sid, 0.0)
        relative_start = start_time - scene_start

        # 获取视频实际时长
        vid_dur = get_video_duration(vid_path)

        print(f"  {char_name}({sid})：TTS at {relative_start:.1f}s (scene starts {scene_start:.1f}s)")

        ok = _make_lipsync_video(
            vid_path, tts_path, out_vid,
            scene_offset=scene_start,
            tts_start_in_scene=relative_start,
            tts_dur=tts_dur,
        )

        if ok:
            manifest[sid] = str(out_vid)
            success_count += 1
            print(f"  ✅ {sid} 口型同步完成")
        else:
            print(f"  ⚠️ {sid} 口型同步失败，跳过")

    # 保存 manifest
    manifest_path = project_dir / "lipsync_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    cp.mark_done("lipsync")
    print(f"  ✅ 口型同步完成（{success_count}/{len(tts_manifest)} 节）")
    return manifest


# ===================== 音效生成 =====================

def _ambient_recipe_for(location: str, mood: str, action: str) -> str:
    """根据场景文本挑选背景音配方名。"""
    text = f"{location} {mood} {action}"
    for keys, name in AMBIENT_KEYWORD_MAP:
        if any(k in text for k in keys):
            return name
    return "neutral"


def _synth_ambient_clip(out_path: pathlib.Path, dur: float, color: str,
                        filt: str, add_drone: bool) -> bool:
    """用 ffmpeg 本地合成一段与视频等长的场景环境音。"""
    try:
        out_path = pathlib.Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        dur = max(1.0, float(dur))
        base = f"anoisesrc=color={color}:duration={dur}:amplitude=0.9"
        fade = f"afade=t=in:st=0:d=0.6,afade=t=out:st={max(0.0, dur - 0.6):.2f}:d=0.6"
        noise_filt = f"{filt},{fade}"
        if add_drone:
            cmd = [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", base,
                "-f", "lavfi", "-i", f"sine=frequency=56:duration={dur}",
                "-filter_complex",
                f"[0:a]{noise_filt}[n];[1:a]volume=0.22[d];"
                f"[n][d]amix=inputs=2:duration=longest[a]",
                "-map", "[a]", "-c:a", "libmp3lame", "-q:a", "4", str(out_path),
            ]
        else:
            cmd = [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", base,
                "-af", noise_filt,
                "-c:a", "libmp3lame", "-q:a", "4", str(out_path),
            ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.returncode == 0 and out_path.exists()
    except Exception as e:
        print(f"    ⚠️ 背景音合成失败 {out_path}: {e}")
        return False


def build_ambient_master(project_dir: pathlib.Path,
                         segments: list[tuple], total_duration: float) -> pathlib.Path | None:
    """把各场景环境音按成片时间轴拼成一条统一背景音轨。

    segments: 有序列表 [(amb_path_or_None, start_sec, dur_sec)]，
    顺序需与成片（xfade 拼接）一致。每个片段延迟到其起始秒数后混音。
    返回 ambient_master.wav 路径，无有效片段返回 None。
    """
    inputs = []
    parts = []
    idx = 0
    for amb, start, dur in segments:
        if amb and pathlib.Path(amb).exists():
            inputs += ["-i", str(amb)]
        else:
            inputs += ["-f", "lavfi", "-i",
                       f"anullsrc=channel_layout=stereo:sample_rate=44100:duration={dur}"]
        start_ms = int(start * 1000)
        parts.append(f"[{idx}:a]adelay={start_ms}|{start_ms}[d{idx}]")
        idx += 1
    if idx == 0:
        return None
    amix = "".join(f"[d{i}]" for i in range(idx)) + f"amix=inputs={idx}:duration=longest[aamb]"
    filt = ";".join(parts) + f";{amix};[aamb]volume=0.32,lowpass=f=9500[aout]"
    out = project_dir / "ambient_master.wav"
    cmd = ["ffmpeg", "-y"] + inputs + ["-filter_complex", filt, "-map", "[aout]",
           "-t", str(total_duration), "-c:a", "pcm_s16le", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode == 0 and out.exists():
        return out
    print(f"  ⚠️ 背景音主控合成失败：{r.stderr[-200:]}")
    return None


def generate_sfx(client: AgnesClient, script: dict, sfx_dir: pathlib.Path,
                 cp: Checkpoint, rate_limiter: RateLimiter,
                 vid_manifest: dict | None = None,
                 scene_duration: int = 5,
                 transition: float = DEFAULT_TRANSITION) -> dict:
    """为场景生成本地合成的环境背景音（ffmpeg，免费），写入 sfx_manifest。

    不再只是"描述文本"，而是真实可混的音轨：按 location/mood 关键词选择
    合成配方（风/水/火/战/静/法术…），每个场景一段与视频等长的环境音。
    """

    if cp.is_done("sfx"):
        print("✅ 背景音已存在，跳过")
        manifest_path = sfx_dir / "sfx_manifest.json"
        if manifest_path.exists():
            return json.loads(manifest_path.read_text())
        return {}

    print(f"\n🔊 步骤 7：合成场景背景音（本地 ffmpeg）...")
    cp.mark_running("sfx")
    sfx_dir.mkdir(parents=True, exist_ok=True)

    manifest = {}
    for scene in script["scenes"]:
        sid = scene["id"]
        location = scene.get("location", "")
        mood = scene.get("mood", "")
        action = scene.get("action", "")
        recipe_name = _ambient_recipe_for(location, mood, action)
        color, filt = AMBIENT_RECIPES[recipe_name]
        add_drone = mood in AMBIENT_DRONE_MOODS

        # 该场景的真实时长（与视频一致，保证对齐）
        dur = float(scene_duration)
        if vid_manifest and vid_manifest.get(sid):
            vp = pathlib.Path(vid_manifest[sid])
            if vp.exists():
                dur = get_video_duration(vp)

        out_path = sfx_dir / f"{sid}_amb.mp3"
        ok = _synth_ambient_clip(out_path, dur, color, filt, add_drone)
        manifest[sid] = {
            "path": str(out_path) if ok else "",
            "recipe": recipe_name,
            "mood": mood,
            "location": location,
            "duration": round(dur, 3),
        }
        print(f"  {'✅' if ok else '⚠️'} {sid}: {recipe_name} 背景音 ({dur:.1f}s)")

    manifest_path = sfx_dir / "sfx_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    cp.mark_done("sfx")
    print(f"  ✅ 背景音已合成：{sfx_dir}")
    return manifest


# ===================== 音频混音 =====================

def _build_vid_manifest(project_dir: pathlib.Path, script: dict) -> dict:
    """从 videos 目录重建视频清单（仅含已存在文件）。"""
    vd = project_dir / "videos"
    vm = {}
    for s in script.get("scenes", []):
        p = vd / f"{s['id']}.mp4"
        if p.exists():
            vm[s["id"]] = str(p)
    return vm


def _build_tts_track(tts_manifest: dict, out_path: pathlib.Path) -> pathlib.Path | None:
    """把 TTS manifest 中每条配音按 start 延迟对齐，混合成一条音轨。

    供主流程 mix_audio 与编辑器 edit_render 共用，保证配音时间轴与字幕一致。
    """
    if not tts_manifest:
        return None
    tts_items = sorted(tts_manifest.items(), key=lambda x: x[1]["start"])
    filter_parts = []
    inputs = []
    input_idx = 0
    for key, info in tts_items:
        tts_path = pathlib.Path(info["path"])
        if not tts_path.exists():
            continue
        start = info["start"]
        inputs += ["-i", str(tts_path)]
        delay_ms = int(start * 1000)
        filter_parts.append(f"[{input_idx}:a]adelay={delay_ms}|{delay_ms}[a{input_idx}]")
        input_idx += 1
    if not filter_parts:
        return None
    n = input_idx
    amix_inputs = "".join([f"[a{i}]" for i in range(n)])
    filter_complex = ";".join(filter_parts) + f";{amix_inputs}amix=inputs={n}:duration=longest[aout]"
    out_path = pathlib.Path(out_path)
    cmd = ["ffmpeg", "-y"] + inputs + ["-filter_complex", filter_complex, "-map", "[aout]",
           "-c:a", "aac", "-b:a", "128k", str(out_path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and out_path.exists():
            return out_path
        print(f"  ⚠️ TTS 轨道合成失败：{r.stderr[:200]}")
    except Exception as e:
        print(f"  ⚠️ TTS 轨道合成出错：{e}")
    return None



def mix_audio(project_dir: pathlib.Path, script: dict,
              tts_manifest: dict, sfx_manifest: dict,
              cp: Checkpoint, scene_duration: int = 5,
              vid_manifest: dict | None = None,
              transition: float = DEFAULT_TRANSITION) -> pathlib.Path | None:
    """混合视频 + TTS 配音 + 场景背景音（真实音轨）。"""

    if cp.is_done("mix"):
        final = project_dir / "final_with_audio.mp4"
        if final.exists():
            print(f"✅ 混音成片已存在：{final}")
            return final

    print(f"\n🎚️ 步骤 8：音频混音...")
    cp.mark_running("mix")

    # 优先使用 xfade 拼接的纯净视频（无内置音轨），配音由下方统一叠加，
    # 避免与 lipsync 视频内已混音的 TTS 重复导致“双重配音”。
    video_path = project_dir / "final.mp4"
    if not video_path.exists():
        video_path = project_dir / "final_lipsync.mp4"
    if not video_path.exists():
        print("  ❌ 视频文件不存在")
        return None
    print(f"  使用视频：{video_path.name}")

    if vid_manifest is None:
        vid_manifest = _build_vid_manifest(project_dir, script)

    # 构建音频轨道
    audio_tracks = []

    # 1. TTS 轨道（按时间对齐）
    if tts_manifest:
        print(f"  合成 {len(tts_manifest)} 条 TTS...")
        tts_mixed = _build_tts_track(tts_manifest, project_dir / "tts_mixed.m4a")
        if tts_mixed:
            audio_tracks.append(("tts", tts_mixed))
            print(f"  ✅ TTS 轨道合成完成")

    # 1.5 场景背景音（按成片时间轴拼接成统一环境音轨，置于配音之下）
    if sfx_manifest:
        segs = []
        if vid_manifest:
            tl = _composition_timeline(script, vid_manifest, scene_duration, transition)
            for scene in script["scenes"]:
                sid = scene["id"]
                info = sfx_manifest.get(sid, {})
                if sid in tl and info.get("path"):
                    segs.append((info["path"], tl[sid]["start"], tl[sid]["duration"]))
        if segs:
            total = get_video_duration(video_path)
            print(f"  合成场景背景音轨（{len(segs)} 段，总长 {total:.1f}s）...")
            ambient_master = build_ambient_master(project_dir, segs, total)
            if ambient_master:
                audio_tracks.append(("ambient", ambient_master))
                print(f"  ✅ 背景音轨：{ambient_master.name}")

    # 2. 混合视频 + 音频（配音 + 场景背景音）
    final_audio = project_dir / "final_with_audio.mp4"

    if audio_tracks:
        cmd = ["ffmpeg", "-y", "-i", str(video_path)]
        for _, audio_path in audio_tracks:
            cmd += ["-i", str(audio_path)]

        n_audio = len(audio_tracks)
        amix = "".join([f"[{i+1}:a]" for i in range(n_audio)])
        filter_complex = f"{amix}amix=inputs={n_audio}:duration=longest[aout]"
        cmd += ["-filter_complex", filter_complex, "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-shortest", str(final_audio)]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            if result.returncode == 0 and final_audio.exists():
                print(f"  ✅ 混音完成：{final_audio}")
                cp.mark_done("mix")
                return final_audio
            else:
                print(f"  ⚠️ 混音失败：{result.stderr[:200]}")
        except Exception as e:
            print(f"  ⚠️ 混音出错：{e}")

    print("  ⚠️ 无音频可混合，返回原视频")
    return video_path


# ===================== 编辑器：剪辑输出 =====================

def _xfade_concat(clip_paths: list, out_path: pathlib.Path, transition: float = DEFAULT_TRANSITION,
                  keep_audio: bool = False, captions: list | None = None, intros: list | None = None):
    """把多个视频片段用 xfade 转场拼接成一个文件（与 edit_final 同逻辑）。
    keep_audio=True 时保留片段原声（交叉淡化 + 响度标准化）。captions 与 clip_paths 等长（规则 20h）。"""
    out_path = pathlib.Path(out_path)
    if len(clip_paths) == 1:
        import shutil
        shutil.copy2(clip_paths[0], out_path)
        return out_path

    n = len(clip_paths)
    inputs = []
    for cp_ in clip_paths:
        inputs += ["-i", str(cp_)]

    durations = [clip_duration(p) for p in clip_paths]
    filter_parts, vin = _uniform_video_inputs(clip_paths, captions, intros)  # 各段统一尺寸和帧率，否则 xfade 直接失败
    offset = durations[0] - transition
    for i in range(n - 1):
        in_a = vin[0] if i == 0 else f"[v{i-1}{i}]"
        in_b = vin[i + 1]
        out_label = f"[v{i}{i+1}]" if i < n - 2 else "[vout]"
        filter_parts.append(
            f"{in_a}{in_b}xfade=transition=fade:duration={transition}:offset={offset}{out_label}")
        if i < n - 2:
            offset += durations[i + 1] - transition

    vfilter = ";".join(filter_parts)
    audio_args = ["-an"]
    if keep_audio and all(_has_audio(p) for p in clip_paths):
        vfilter += ";" + _audio_xfade_filter(durations, transition, _loudness_gains(clip_paths))
        audio_args = ["-map", "[aout]", "-c:a", "aac", "-b:a", "256k"]
    cmd = ["ffmpeg", "-y"] + inputs + ["-filter_complex", vfilter, "-map", "[vout]",
           "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
           ] + audio_args + [str(out_path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        print(f"  ⚠️ 剪辑拼接失败：{r.stderr[-200:]}")
        return None
    return out_path


# ---------- 逐条字幕时间（剪辑器可拖动调整） ----------
# 时间都记成「挂在哪一镜、原片第几秒到第几秒」，裁剪、变速、调换顺序后字幕跟着镜头走；结束时间可以越过本镜。
# 手动改过的存在项目的 subtitles.json：{"items": {"S04#0": {sid, start, end, script_text}}}
SUBTITLE_FILE = "subtitles.json"


def load_subtitles(project_dir: pathlib.Path, script: dict) -> list:
    """每句字幕一项：{key, origin, sid, text, start, end, auto, narration}。
    自动时间：对白按原片人声检测（检测不到按字数分）；旁白跟着旁白轨走（挂哪一镜、几秒开始、念多久）。"""
    scenes = script.get("scenes", [])
    try:
        overrides = json.loads((project_dir / SUBTITLE_FILE).read_text(encoding="utf-8")).get("items") or {}
    except (OSError, ValueError, AttributeError):
        overrides = {}
    nset, nitems = load_narration(project_dir, scenes)
    nar_at, auto_next = {}, {}
    order = {sc["id"]: i for i, sc in enumerate(scenes)}
    for it in nitems:  # 和 _place_narration 同一套自动排位
        auto = auto_next.get(it["sid"], 0.3 if order[it["sid"]] else 0.15)
        mp3 = narration_audio(project_dir, it["text"], nset)
        dur = get_audio_duration(mp3) if mp3 else max(1.0, len(it["text"]) / 3.5)
        at = auto if it["offset"] is None else float(it["offset"])
        if it["enabled"]:
            auto_next[it["sid"]] = max(auto, at + dur + 0.2)
        nar_at[(it["key"].split("#")[0], it["script_text"])] = (it, at, dur)

    out, sids = [], set(order)
    for sc in scenes:
        sid = sc["id"]
        rows = [(i, (d.get("text") or "").strip()) for i, d in enumerate(sc.get("dialogue") or [])]
        rows = [(i, t) for i, t in rows if t]
        if not rows:
            continue
        spoken = [(i, t) for i, t in rows if (sid, t) not in nar_at]
        wins = {}
        if spoken:
            clip = project_dir / "videos" / f"{sid}.mp4"
            length = get_video_duration(clip) if clip.exists() else float(sc.get("seconds") or 5)
            det = _speech_subtitle_windows(clip, [{"text": t} for _, t in spoken]) if clip.exists() else None
            if not det:
                per = length / len(spoken)
                det = [(k * per, (k + 1) * per) for k in range(len(spoken))]
            prev = 0.0
            for (i, t), (st, en) in zip(spoken, det):
                # 人声检测偶尔把后一句挤到片尾只剩零长度：保底按字数给时间，往前挪
                need = max(0.8, len(t) * 0.18)
                st = max(prev, min(st, length - need))
                en = min(length, max(en, st + need))
                wins[i] = (round(max(0.0, st), 2), round(en, 2))
                prev = en
        for i, text in rows:
            key = f"{sid}#{i}"
            item = {"key": key, "origin": sid, "sid": sid, "text": text, "auto": True, "narration": False, "hidden": False}
            if i in wins:
                item["start"], item["end"] = wins[i]
            else:
                it, at, dur = nar_at[(sid, text)]
                item.update(sid=it["sid"], text=it["text"], start=round(at, 2), end=round(at + dur, 2),
                            narration=True, hidden=not it["enabled"])
            o = overrides.get(key)
            if o and o.get("script_text") == text and o.get("sid") in sids:
                item.update(sid=o["sid"], start=float(o["start"]), end=float(o["end"]), auto=False)
            out.append(item)
    return out


def save_subtitles(project_dir: pathlib.Path, script: dict, items: list) -> None:
    """只存手动调过时间的（auto=False）。"""
    scenes = {s["id"]: s for s in script.get("scenes", [])}
    out = {}
    for it in items or []:
        if it.get("auto", True):
            continue
        origin, _, idx = str(it.get("key") or "").partition("#")
        dlg = (scenes.get(origin) or {}).get("dialogue") or []
        if not idx.isdigit() or int(idx) >= len(dlg) or it.get("sid") not in scenes:
            continue
        start = float(it["start"])
        out[it["key"]] = {"sid": it["sid"], "start": round(start, 2), "end": round(max(start + 0.2, float(it["end"])), 2),
                          "script_text": (dlg[int(idx)].get("text") or "").strip()}
    (project_dir / SUBTITLE_FILE).write_text(json.dumps({"items": out}, ensure_ascii=False, indent=2), encoding="utf-8")


def write_srt_from_items(items: list, segments: list, total: float, out_path: pathlib.Path, disabled=None) -> None:
    """segments: [(sid, 在成片里的开始秒, 入点秒, 倍速)]。disabled 是整镜关掉字幕的镜号。"""
    where = {sid: (start, cut_in, speed) for sid, start, cut_in, speed in segments}
    disabled = set(disabled or [])
    cues = []
    for it in items:
        if it["hidden"] or it["origin"] in disabled or it["sid"] not in where:
            continue
        start, cut_in, speed = where[it["sid"]]
        a = max(0.0, start + (it["start"] - cut_in) / speed)
        b = min(total, start + (it["end"] - cut_in) / speed)
        if b - a >= 0.1:
            cues.append((a, b, it["text"]))
    lines = []
    for n, (a, b, text) in enumerate(sorted(cues), 1):
        lines += [str(n), f"{format_srt_time(a)} --> {format_srt_time(b)}", text, ""]
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _edit_segments(project_dir: pathlib.Path, edits: list, transition: float) -> list:
    """按剪辑器的裁剪/变速/启停，算出每个保留镜头 (sid, 成片开始秒, 入点, 倍速)，规则同 _edit_render_tracks。"""
    kept = []
    for e in edits:
        src = project_dir / "videos" / f"{e['sid']}.mp4"
        if not e.get("enabled", True) or not src.exists():
            continue
        d = clip_duration(src)
        in_s = max(0.0, float(e.get("in", 0.0) or 0.0))
        out_s = min(d, float(e.get("out", d) or d))
        if out_s - in_s < 0.2:
            continue
        try:
            speed = min(4.0, max(0.5, float(e.get("speed", 1.0) or 1.0)))
        except (TypeError, ValueError):
            speed = 1.0
        kept.append((e["sid"], in_s, speed, (out_s - in_s) / speed))
    if not kept:
        return []
    transition = max(0.1, min(float(transition), min(k[3] for k in kept) / 2))
    segments, start = [], 0.0
    for sid, in_s, speed, dur in kept:
        segments.append((sid, start, in_s, speed))
        start += dur - transition
    return segments


def _generate_srt_for_timeline(script: dict, tl: list, out_path: pathlib.Path, disabled=None,
                                tts_manifest: dict | None = None, speech_clips: dict | None = None,
                                transition: float = DEFAULT_TRANSITION):
    """根据显式时间轴 tl=[(sid, start, dur), ...] 生成 SRT（与 generate_srt 同源）。

    disabled: 需要关闭字幕的 sid 集合（编辑器逐镜/全局开关）。
    tts_manifest: 真实配音清单，用于让字幕与声音精确对齐。
    """
    disabled = set(disabled or [])
    lines = []
    idx = 1
    tl_map = {sid: (start, dur) for sid, start, dur in tl}
    for scene in script["scenes"]:
        sid = scene["id"]
        if sid not in tl_map:
            continue
        if sid in disabled:
            continue
        start, dur = tl_map[sid]
        dialogues = scene.get("dialogue", [])
        if not dialogues:
            continue
        # 原声模式：按剪辑后片段原声的人声区间对齐
        speech_rel, clip_origin = None, None
        if speech_clips and speech_clips.get(sid) and not tts_manifest:
            speech_rel = _speech_subtitle_windows(pathlib.Path(speech_clips[sid]), dialogues)
            clip_origin = start - transition if start > 0 else 0.0
        # 字幕计时优先对齐真实 TTS 音频时长（声音-文字同步）
        wins = _align_subtitle_windows(sid, dialogues, tts_manifest, start, dur,
                                       speech_rel=speech_rel, clip_origin=clip_origin)
        for d_idx, d in enumerate(dialogues):
            text = d.get("text", "")
            st, en = wins[d_idx] if d_idx < len(wins) else (start, start + dur)
            lines.append(str(idx))
            lines.append(f"{format_srt_time(st)} --> {format_srt_time(en)}")
            # 字幕只显示台词本身，不带角色名与冒号
            lines.append(f"{text}")
            lines.append("")
            idx += 1
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _load_sfx_m(project_dir: pathlib.Path) -> dict:
    """读取 sfx_manifest.json，缺省返回空。"""
    sp = project_dir / "sfx" / "sfx_manifest.json"
    if sp.exists():
        try:
            return json.loads(sp.read_text())
        except Exception:
            return {}
    return {}


def _build_scene_voice(sid: str, tts_m_full: dict, out_dir: pathlib.Path):
    """把某镜头所有对白 TTS 按场景内偏移聚合成一条镜头配音片段。

    返回临时片段路径；无有效对白返回 None。
    """
    if not tts_m_full:
        return None
    entries = [(k, v) for k, v in tts_m_full.items() if k.startswith(f"{sid}_")]
    if not entries:
        return None
    entries.sort(key=lambda kv: int(kv[0].split("_")[-1]))
    per = float(entries[0][1].get("scene_duration", 1.0))
    inputs = []
    parts = []
    for k, (kk, info) in enumerate(entries):
        p = pathlib.Path(info["path"])
        if not p.exists():
            continue
        inputs += ["-i", str(p)]
        d = int(k * per * 1000)
        parts.append(f"[{k}:a]adelay={d}|{d}[v{k}]")
    if not parts:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"voice_{sid}.m4a"
    n = len(parts)
    amix = "".join(f"[v{i}]" for i in range(n))
    filt = ";".join(parts) + f";{amix}amix=inputs={n}:duration=longest[vo]"
    r = subprocess.run(["ffmpeg", "-y"] + inputs + ["-filter_complex", filt,
                       "-map", "[vo]", "-c:a", "aac", "-b:a", "128k", str(out)],
                      capture_output=True, text=True, timeout=60)
    if r.returncode == 0 and out.exists():
        return out
    return None


def _music_fade_filter(total: float, fade: float = 2.0) -> str:
    """配乐淡入淡出：开头 fade 秒淡入，在成片结束前 fade 秒开始淡出（音乐会被 -shortest 截到成片长度）。"""
    if not total or total <= fade * 2:
        return ""
    return f",afade=t=in:st=0:d={fade},afade=t=out:st={total - fade:.3f}:d={fade}"


def _overlay_narration(project_dir: pathlib.Path, script: dict, video: pathlib.Path, edits: list,
                       transition: float, volume: float | None) -> pathlib.Path:
    """把旁白叠到剪辑好的成片上（画面直接拷贝）。成片没有声音时垫一条静音轨。返回最终文件路径。"""
    scenes = script.get("scenes", [])
    settings, items = load_narration(project_dir, scenes)
    if volume is not None:
        settings["volume"] = min(2.0, max(0.0, float(volume)))
    segments = _edit_segments(project_dir, edits, transition)
    if not segments:
        return video
    narr = _place_narration(project_dir, segments, settings, items)
    if not narr:
        return video
    total = get_video_duration(video)
    inputs = ["-i", str(video)]
    for mp3, _ in narr:
        inputs += ["-i", str(mp3)]
    base = ("[0:a]anull[amain]" if _has_audio(video)
            else f"anullsrc=r=48000:cl=stereo,atrim=0:{total:.3f}[amain]")
    filt = base + ";" + _narration_mix_filter(narr, 1, settings["volume"])
    out = project_dir / "edited_final_with_audio.mp4"
    tmp = project_dir / "edited_narration_tmp.mp4"
    r = subprocess.run(["ffmpeg", "-y"] + inputs + ["-filter_complex", filt, "-map", "0:v", "-map", "[aout]",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-t", f"{total:.3f}", str(tmp)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if r.returncode or not tmp.exists():
        raise RuntimeError(f"旁白混音失败：{r.stderr[-300:]}")
    tmp.replace(out)
    print(f"  旁白 {len(narr)} 句（{settings['voice']} {settings['rate']} {settings['pitch']}）")
    return out


def edit_render(project_dir: pathlib.Path, script: dict, edits: list, cp: Checkpoint, **kwargs):
    """编辑器导出：先做剪辑和分轨混音，再叠旁白（audio_tracks.narration 控制启停和音量）。参数同 _edit_render_tracks。"""
    out = _edit_render_tracks(project_dir, script, edits, cp, **kwargs)
    cfg = (kwargs.get("audio_tracks") or {}).get("narration") or {}
    if out and kwargs.get("with_audio", True) and cfg.get("enabled", True):
        out = _overlay_narration(project_dir, script, pathlib.Path(out), edits,
                                 kwargs.get("transition", DEFAULT_TRANSITION), cfg.get("volume"))
    return out


def _edit_render_tracks(project_dir: pathlib.Path, script: dict, edits: list,
                cp: Checkpoint, scene_duration: int = 5,
                with_audio: bool = True,
                audio_tracks: dict | None = None,
                audio_clips: dict | None = None,
                subtitle_disabled: list | None = None,
                native_audio: bool = False,
                transition: float = DEFAULT_TRANSITION) -> pathlib.Path | None:
    """编辑器导出：对场景做裁剪(in/out)/变速/启停/重排后重新拼接成片。

    edits: 有序列表，每项 {"sid", "in"(秒), "out"(秒), "enabled"(bool), "speed"(倍速，0.5–4.0，默认 1)}
    变速同时作用于画面（setpts）与原声（atempo，变速不变调）。
    返回 edited_final.mp4（无声）或 edited_final_with_audio.mp4（含配音+背景音）。
    native_audio=True（原声模式）：保留各镜头 Agnes 原声作为主音轨（audio_tracks.orig 可调音量），
    此时 TTS 配音与合成环境音强制关闭，避免双重人声；音乐轨照常叠加。
    """
    if native_audio:
        audio_tracks = dict(audio_tracks or {})
        audio_tracks["tts"] = {"enabled": False}
        audio_tracks["ambient"] = {"enabled": False}
    orig_vol = float(((audio_tracks or {}).get("orig") or {}).get("volume", 1.0))
    print(f"\n✂️ 编辑器导出（{len(edits)} 个片段操作）...")
    vid_dir = project_dir / "videos"
    clip_dir = project_dir / "edit_clips"
    clip_dir.mkdir(parents=True, exist_ok=True)

    clips = []  # (clip_path, sid, dur)
    for e in edits:
        if not e.get("enabled", True):
            continue
        sid = e["sid"]
        src = vid_dir / f"{sid}.mp4"
        if not src.exists():
            print(f"  ⚠️ 片段 {sid} 视频不存在，跳过")
            continue
        d = clip_duration(src)
        in_s = max(0.0, float(e.get("in", 0.0) or 0.0))
        out_s = min(d, float(e.get("out", d) or d))
        if out_s - in_s < 0.2:
            continue
        try:
            speed = min(4.0, max(0.5, float(e.get("speed", 1.0) or 1.0)))
        except (TypeError, ValueError):
            speed = 1.0
        clip = clip_dir / f"{sid}.mp4"
        v_args = ["-filter:v", f"setpts=PTS/{speed:.4f}"] if abs(speed - 1.0) > 1e-3 else []
        if native_audio:
            # atempo 单级兼容范围 0.5–2.0；超过 2× 时串联两级（2.0 × speed/2）
            tempo = (f"atempo=2.0,atempo={speed / 2:.4f}" if speed > 2.0 else f"atempo={speed:.4f}")
            a_args = (["-filter:a", tempo] if v_args else []) + ["-c:a", "aac", "-b:a", "256k"]
        else:
            a_args = ["-an"]
        cmd = ["ffmpeg", "-y", "-ss", f"{in_s:.3f}", "-to", f"{out_s:.3f}",
               "-i", str(src)] + v_args + ["-c:v", "libx264", "-crf", "23", "-preset", "fast", "-pix_fmt", "yuv420p",
               ] + a_args + [str(clip)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and clip.exists():
            clips.append((clip, sid, (out_s - in_s) / speed))
            sp = f"，{speed:g}×" if v_args else ""
            print(f"  ✅ 片段 {sid}: {in_s:.1f}s→{out_s:.1f}s{sp}")
        else:
            print(f"  ⚠️ 片段 {sid} 裁剪失败")

    if not clips:
        print("  ⚠️ 没有可用片段")
        return None

    # 转场不得超过最短片段的一半（裁剪/提速后片段可能很短）
    transition = max(0.1, min(float(transition), min(c[2] for c in clips) / 2))
    edited = project_dir / "edited_final.mp4"
    cap_of = {s["id"]: s.get("caption") for s in script.get("scenes", [])}
    intro_of = {s["id"]: intros_with_positions(project_dir, s["id"], s.get("intros")) for s in script.get("scenes", [])}
    res = _xfade_concat([c[0] for c in clips], edited, transition=transition, keep_audio=native_audio,
                        captions=[cap_of.get(c[1]) for c in clips],
                        intros=[intro_of.get(c[1]) or [] for c in clips])
    if not res or not edited.exists():
        return None
    has_orig = native_audio and _has_audio(edited)

    # 剪辑后时间轴（与 xfade 拼接一致）
    tl = []
    cursor = 0.0
    first = True
    for clip, sid, dur in clips:
        if first:
            tl.append((sid, 0.0, dur))
            first = False
        else:
            tl.append((sid, cursor, dur - transition))
        cursor = tl[-1][1] + tl[-1][2]

    # 字幕（基于剪辑后时间轴）
    srt = project_dir / "edited_subtitle.srt"
    if native_audio:
        write_srt_from_items(load_subtitles(project_dir, script), _edit_segments(project_dir, edits, transition),
                             get_video_duration(edited), srt, disabled=subtitle_disabled)
    else:
        _generate_srt_for_timeline(script, tl, srt, disabled=subtitle_disabled, transition=transition)
    burned = burn_subtitles(project_dir, srt, edited)
    edited = burned if (burned and burned.exists()) else edited

    if not with_audio:
        print(f"  ✅ 无声剪辑成片：{edited}")
        return edited

    # ---------- 音频：分轨混音 ----------
    tts_m = None  # 整条合成分支里生成的配音清单（用于字幕对齐）
    # 向后兼容：未提供逐镜头裁剪时，用整条合成
    if audio_clips is None:
        if audio_tracks is None:
            audio_tracks = (
                {"tts": {"enabled": True, "volume": 1.0},
                 "ambient": {"enabled": True, "volume": 0.32}}
                if with_audio else
                {"tts": {"enabled": False}, "ambient": {"enabled": False}}
            )
        tt_cfg = audio_tracks.get("tts") or {}
        amb_cfg = audio_tracks.get("ambient") or {}
        music_cfg = audio_tracks.get("music") or {}
        order_sids = [sid for _, sid, _ in clips]
        scene_by_id = {s["id"]: s for s in script.get("scenes", [])}
        sub_script = {**script, "scenes": [scene_by_id[s] for s in order_sids if s in scene_by_id]}
        input_tracks = []
        if tt_cfg.get("enabled", False):
            temp_vm = {sid: str(c) for c, sid, _ in clips}
            cp.data.pop("edit_tts", None)
            tts_m = generate_tts(sub_script, project_dir / "edit_audio", cp,
                                 scene_duration=scene_duration, vid_manifest=temp_vm,
                                 checkpoint_key="edit_tts", transition=transition)
            tts_mixed = _build_tts_track(tts_m, project_dir / "edit_audio" / "tts_mixed.m4a")
            if tts_mixed:
                input_tracks.append((tts_mixed, float(tt_cfg.get("volume", 1.0))))
        if amb_cfg.get("enabled", False):
            sfx_m = _load_sfx_m(project_dir)
            segs = [(sfx_m[sid]["path"], st, du) for sid, st, du in tl
                    if sid in sfx_m and sfx_m[sid].get("path")]
            if segs:
                amb = build_ambient_master(project_dir, segs, get_video_duration(edited))
                if amb:
                    input_tracks.append((amb, float(amb_cfg.get("volume", 0.32))))
        if music_cfg.get("enabled", False) and music_cfg.get("path"):
            mp = pathlib.Path(music_cfg["path"])
            if not mp.is_absolute():
                mp = project_dir / mp
            if mp.exists():
                input_tracks.append((mp, float(music_cfg.get("volume", 0.5))))
        final_a = project_dir / "edited_final_with_audio.mp4"
        if not input_tracks:
            print("  ✅ 剪辑成片（无启用音频轨）")
            return edited
        inputs = ["-i", str(edited)]
        vp = []
        music_path = (mp if (music_cfg.get("enabled", False) and music_cfg.get("path")) else None)
        total_dur = get_video_duration(edited)
        music_fade = _music_fade_filter(total_dur)
        for idx, (ap, vol) in enumerate(input_tracks):
            is_music = music_path is not None and ap == music_path
            # 配乐循环铺满全片（内置曲目只有约 25s 的循环片段），再截到成片时长并淡入淡出
            inputs += (["-stream_loop", "-1", "-i", str(ap)] if is_music else ["-i", str(ap)])
            fade = (f",atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS{music_fade}" if is_music else "")
            vp.append(f"[{idx+1}:a]volume={vol:.3f}{fade}[a{idx}]")
        mix = "".join(f"[a{i}]" for i in range(len(input_tracks)))
        n_mix = len(input_tracks)
        if has_orig:  # 原声模式：视频自带的人声/音效作为主音轨参与混音
            vp.append(f"[0:a]volume={orig_vol:.3f}[ao]")
            mix = "[ao]" + mix
            n_mix += 1
        filt = ";".join(vp) + f";{mix}amix=inputs={n_mix}:duration=longest[aout]"
        r = subprocess.run(["ffmpeg", "-y"] + inputs + ["-filter_complex", filt,
                           "-map", "0:v", "-map", "[aout]", "-c:v", "copy",
                           "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-shortest", str(final_a)],
                          capture_output=True, text=True, timeout=180)
        if r.returncode == 0 and final_a.exists():
            # 字幕与配音对齐：用真实 TTS 时长重新烧录字幕到带配音成片
            if tts_m:
                srt_a = project_dir / "edited_subtitle_aligned.srt"
                _generate_srt_for_timeline(script, tl, srt_a,
                                            disabled=subtitle_disabled, tts_manifest=tts_m,
                                            transition=transition)
                burned_a = burn_subtitles(project_dir, srt_a, final_a)
                if burned_a and burned_a.exists():
                    final_a = burned_a
            print(f"  ✅ 剪辑成片（整条合成，{len(input_tracks)} 轨）")
            return final_a
        print(f"  ⚠️ 音频混合失败：{r.stderr[-200:]}")
        return edited

    # ===== 逐镜头裁剪模式（每条轨道的每个镜头片段可独立裁剪）=====
    tt_cfg = audio_tracks.get("tts") or {}
    amb_cfg = audio_tracks.get("ambient") or {}
    music_cfg = audio_tracks.get("music") or {}

    if tt_cfg.get("enabled", False):
        order_sids = [sid for _, sid, _ in clips]
        scene_by_id = {s["id"]: s for s in script.get("scenes", [])}
        sub_script = {**script, "scenes": [scene_by_id[s] for s in order_sids if s in scene_by_id]}
        temp_vm = {sid: str(c) for c, sid, _ in clips}
        cp.data.pop("edit_tts", None)
        tts_m_full = generate_tts(sub_script, project_dir / "edit_audio", cp,
                                  scene_duration=scene_duration, vid_manifest=temp_vm,
                                  checkpoint_key="edit_tts", transition=transition)
    else:
        tts_m_full = {}

    audio_inputs = []
    loop_inputs = set()  # 需要 -stream_loop 循环的输入序号
    def add_clip(path, ss, to, delay_ms):
        if ss is not None and ss <= 0 and (to is None or to >= 9999):
            audio_inputs.append((str(path), None, None, delay_ms))
        else:
            audio_inputs.append((str(path), ss, to, delay_ms))
        return len(audio_inputs)

    parts = []
    track_labels = []

    if tt_cfg.get("enabled", False):
        tts_clips = (audio_clips or {}).get("tts") or {}
        gi_list = []
        for sid, start, dur in tl:
            c = tts_clips.get(sid)
            if c and not c.get("enabled", True):
                continue
            voice = _build_scene_voice(sid, tts_m_full, project_dir / "edit_clips")
            if not voice:
                continue
            cin = float(c["in"]) if (c and c.get("in") is not None) else 0.0
            cout = float(c["out"]) if (c and c.get("out") is not None) else 9999.0
            gi = add_clip(voice, cin, cout, int(start * 1000))
            parts.append(f"[{gi}:a]adelay={int(start*1000)}|{int(start*1000)}[tc{gi}]")
            gi_list.append(gi)
        if gi_list:
            if len(gi_list) == 1:
                parts.append(f"[tc{gi_list[0]}]volume={float(tt_cfg.get('volume',1.0)):.3f}[tl]")
            else:
                ain = "".join(f"[tc{g}]" for g in gi_list)
                parts.append(f"{ain}amix=inputs={len(gi_list)}:duration=longest[tm];[tm]volume={float(tt_cfg.get('volume',1.0)):.3f}[tl]")
            track_labels.append("[tl]")

    if amb_cfg.get("enabled", False):
        sfx_m = _load_sfx_m(project_dir)
        amb_clips = (audio_clips or {}).get("ambient") or {}
        gi_list = []
        for sid, start, dur in tl:
            c = amb_clips.get(sid)
            if c and not c.get("enabled", True):
                continue
            info = sfx_m.get(sid)
            if not info or not info.get("path"):
                continue
            cin = float(c["in"]) if (c and c.get("in") is not None) else 0.0
            cout = float(c["out"]) if (c and c.get("out") is not None) else 9999.0
            gi = add_clip(info["path"], cin, cout, int(start * 1000))
            parts.append(f"[{gi}:a]adelay={int(start*1000)}|{int(start*1000)}[ac{gi}]")
            gi_list.append(gi)
        if gi_list:
            if len(gi_list) == 1:
                parts.append(f"[ac{gi_list[0]}]volume={float(amb_cfg.get('volume',0.32)):.3f}[al]")
            else:
                ain = "".join(f"[ac{g}]" for g in gi_list)
                parts.append(f"{ain}amix=inputs={len(gi_list)}:duration=longest[am];[am]volume={float(amb_cfg.get('volume',0.32)):.3f}[al]")
            track_labels.append("[al]")

    if music_cfg.get("enabled", False) and music_cfg.get("path"):
        mp = pathlib.Path(music_cfg["path"])
        if not mp.is_absolute():
            mp = project_dir / mp
        if mp.exists():
            mc = (audio_clips or {}).get("music") or {}
            cin = float(mc.get("in", 0) or 0)
            cout = float(mc.get("out", 0) or 0)
            gi = add_clip(mp, cin, cout if cout > 0 else 9999, 0)
            total_dur = get_video_duration(edited)
            if cin <= 0 and cout <= 0:
                loop_inputs.add(gi)  # 未裁剪的配乐：循环铺满全片（内置曲目只有约 25s）
            # start：成片第几秒音乐进入（剪辑器「进入时间」）。先截出剩余长度、做淡入淡出，再整体推迟
            mstart = max(0.0, min(float(mc.get("start", 0) or 0), max(0.0, total_dur - 0.5)))
            mlen = total_dur - mstart
            delay = f",adelay={int(mstart * 1000)}|{int(mstart * 1000)}" if mstart > 0 else ""
            parts.append(f"[{gi}:a]volume={float(music_cfg.get('volume',0.5)):.3f},"
                         f"atrim=0:{mlen:.3f},asetpts=PTS-STARTPTS"
                         f"{_music_fade_filter(mlen)}{delay}[ml]")
            track_labels.append("[ml]")

    if has_orig:  # 原声模式：视频自带的人声/音效作为主音轨
        parts.append(f"[0:a]volume={orig_vol:.3f}[ol]")
        track_labels.insert(0, "[ol]")

    final_a = project_dir / "edited_final_with_audio.mp4"
    if not track_labels:
        print("  ✅ 剪辑成片（无启用音频轨）")
        return edited
    inputs = ["-i", str(edited)]
    for i_in, (path, ss, to, dm) in enumerate(audio_inputs, start=1):
        if ss is None:
            inputs += (["-stream_loop", "-1", "-i", path] if i_in in loop_inputs else ["-i", path])
        else:
            inputs += ["-ss", f"{ss:.3f}", "-to", f"{to:.3f}", "-i", path]
    if len(track_labels) == 1:
        filt = ";".join(parts)
        map_a = track_labels[0]
    else:
        parts.append("".join(track_labels) + f"amix=inputs={len(track_labels)}:duration=longest[aout]")
        filt = ";".join(parts)
        map_a = "[aout]"
    r = subprocess.run(["ffmpeg", "-y"] + inputs + ["-filter_complex", filt,
                       "-map", "0:v", "-map", map_a, "-c:v", "copy",
                       "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-shortest", str(final_a)],
                      capture_output=True, text=True, timeout=240)
    if r.returncode == 0 and final_a.exists():
        # 字幕与配音对齐：用真实 TTS 时长重新烧录字幕到带配音成片
        if tts_m_full:
            srt_a = project_dir / "edited_subtitle_aligned.srt"
            _generate_srt_for_timeline(script, tl, srt_a,
                                        disabled=subtitle_disabled, tts_manifest=tts_m_full,
                                        transition=transition)
            burned_a = burn_subtitles(project_dir, srt_a, final_a)
            if burned_a and burned_a.exists():
                final_a = burned_a
        print(f"  ✅ 剪辑成片（逐镜头分轨混音，{len(track_labels)} 轨）")
        return final_a
    print(f"  ⚠️ 音频混合失败：{r.stderr[-200:]}")
    return edited


# ===================== 主流程 =====================

def main():
    parser = argparse.ArgumentParser(description="Agnes 漫剧生成器")
    parser.add_argument("--theme", required=True, help="主题")
    parser.add_argument("--duration", type=int, default=180, help="总时长（秒）")
    parser.add_argument("--style", default="三渲二国风", help="风格")
    parser.add_argument("--genre", default="仙侠", help="类型")
    parser.add_argument("--scene-duration", type=int, default=5, help="单镜头秒数")
    parser.add_argument("--output", default=None, help="输出目录")
    parser.add_argument("--no-tts", action="store_true", help="禁用 TTS 配音")
    parser.add_argument("--no-sfx", action="store_true", help="禁用音效")
    parser.add_argument("--mode", choices=["dialogue", "narration"], default="dialogue",
                        help="dialogue=角色对白模式；narration=单一旁白/独白解说漫剧模式（杜绝人声重叠，强调故事连贯）")
    parser.add_argument("--monologue", action="store_true",
                        help="仅 narraion 模式有效：用主角第一人称独白而非第三人称解说")
    args = parser.parse_args()

    n_scenes = args.duration // args.scene_duration
    slug = re.sub(r"[^\w]", "-", args.theme)[:30]

    if args.output:
        project_dir = pathlib.Path(args.output)
    else:
        project_dir = pathlib.Path(f"output/{slug}")

    project_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print(f"🎭 Agnes 漫剧生成器")
    print(f"  主题：{args.theme}")
    print(f"  风格：{args.style} / 类型：{args.genre}")
    print(f"  时长：{args.duration}s / 镜头：{n_scenes}")
    print(f"  输出：{project_dir}")
    print(f"  💰 全流程免费（Agnes AI）")
    print("=" * 60)

    client = AgnesClient()
    cp = Checkpoint(project_dir)
    rl = RateLimiter(rpm=18)

    # Step 1: 剧本
    script = generate_script(
        client, args.theme, args.style, args.genre,
        n_scenes, args.scene_duration, rl,
        project_dir / "script.json", cp,
        mode=args.mode, monologue=args.monologue,
    )

    # 解说 / 独白模式：把 narration 折叠成单一旁白角色 "N" 的对白，
    # 复用下游 TTS / SRT 流程；角色对白清空，从根上避免多声线重叠。
    if args.mode == "narration":
        for scene in script.get("scenes", []):
            narr = (scene.get("narration") or "").strip()
            if narr:
                scene["dialogue"] = [{"character": "N", "text": narr}]
            else:
                scene["dialogue"] = []
        print(f"  🎙️ 解说漫剧模式：已折叠 {sum(1 for s in script['scenes'] if s.get('dialogue'))} 句旁白声轨")

    # Step 2: 角色卡
    char_manifest = generate_characters(
        client, script, args.style,
        project_dir / "characters", cp, rl,
    )

    # Step 3: 分镜关键帧
    sb_manifest = generate_storyboard(
        client, script, args.style, char_manifest,
        project_dir / "storyboard", cp, rl,
    )

    # Step 4: 图生视频
    vid_manifest = generate_videos(
        client, script, sb_manifest,
        project_dir / "videos", cp, rl,
        scene_duration=args.scene_duration,
        style=args.style,
    )

    # Step 5: 成片拼接（传入 vid_manifest 以便字幕 SRT 使用统一时间轴）
    final = edit_final(project_dir, script, vid_manifest, cp,
                       scene_duration=args.scene_duration)

    # Step 6: TTS 配音（传入实际视频清单，精确对齐时间戳）
    tts_manifest = {}
    if not args.no_tts:
        tts_manifest = generate_tts(
            script, project_dir / "audio", cp,
            scene_duration=args.scene_duration,
            vid_manifest=vid_manifest,
            mode=args.mode, monologue=args.monologue,
        )
    else:
        print("\n🎙️ TTS 配音已禁用")

    # 字幕与配音对齐：TTS 已生成真实时长，重新生成 SRT（在烧录前覆盖），
    # 使每句字幕的起止严格匹配对应配音，实现声音-文字同步。
    if tts_manifest:
        srt_path = project_dir / "subtitle.srt"
        generate_srt(script, srt_path, scene_duration=args.scene_duration,
                     vid_manifest=vid_manifest, tts_manifest=tts_manifest)
        print(f"  🔤 字幕已按配音时长对齐（{len(tts_manifest)} 条）")

    # Step 6.5: 口型同步（解说漫剧为纯旁白声轨，无需对口型，跳过）
    lipsync_manifest = {}
    if not args.no_tts and tts_manifest and args.mode != "narration":
        lipsync_manifest = generate_lipsync(
            project_dir, script, tts_manifest, vid_manifest, cp,
            scene_duration=args.scene_duration,
        )

    # Step 7: 音效（真实场景背景音）
    sfx_manifest = {}
    if not args.no_sfx:
        sfx_manifest = generate_sfx(
            client, script, project_dir / "sfx", cp, rl,
            vid_manifest=vid_manifest, scene_duration=args.scene_duration,
        )
    else:
        print("\n🔊 音效已禁用")

    # Step 8: 音频混音
    # 如果有口型同步视频，用口型版重新拼接
    if lipsync_manifest:
        print("\n🎬 用口型同步视频重新拼接成片...")
        # 替换有口型的视频片段
        merged_vid_manifest = dict(vid_manifest)
        for sid, ls_path in lipsync_manifest.items():
            if pathlib.Path(ls_path).exists():
                merged_vid_manifest[sid] = ls_path
        # 重新拼接
        lipsync_final = project_dir / "final_lipsync.mp4"
        try:
            # 收集视频片段
            video_files = []
            for scene in script["scenes"]:
                sid = scene["id"]
                if sid in merged_vid_manifest:
                    vp = pathlib.Path(merged_vid_manifest[sid])
                    if vp.exists():
                        video_files.append(vp)
            if len(video_files) > 1:
                _simple_concat(video_files, project_dir, lipsync_final)
            elif video_files:
                import shutil
                shutil.copy2(video_files[0], lipsync_final)
            if lipsync_final.exists():
                final = lipsync_final
                print(f"  ✅ 口型成片：{final}")
        except Exception as e:
            print(f"  ⚠️ 口型拼接失败：{e}")

    final_with_audio = None
    if tts_manifest or sfx_manifest:
        final_with_audio = mix_audio(
            project_dir, script, tts_manifest, sfx_manifest, cp,
            scene_duration=args.scene_duration, vid_manifest=vid_manifest,
        )

    # 字幕烧录：确保最终交付的成片都带中文字幕
    # （含配音版、口型版、静音版，避免口型同步后 final 被重定向而漏烧）
    srt_path = project_dir / "subtitle.srt"
    candidates = {
        project_dir / "final.mp4",
        project_dir / "final_lipsync.mp4",
        final_with_audio,
    }
    for vp in candidates:
        if vp and pathlib.Path(vp).exists():
            burn_subtitles(project_dir, srt_path, pathlib.Path(vp))

    if final_with_audio:
        print(f"\n🎉 漫剧生成完成！")
        print(f"  📁 成片（含配音）：{final_with_audio}")
        print(f"  📁 成片（静音）：{final}")
        print(f"  💰 成本：¥0.00（Agnes AI 免费额度）")
    elif final:
        print(f"\n🎉 漫剧生成完成！")
        print(f"  📁 成片：{final}")
        print(f"  💰 成本：¥0.00（Agnes AI 免费额度）")
    else:
        print(f"\n⚠️ 部分步骤未完成，请检查输出目录：{project_dir}")


if __name__ == "__main__":
    main()
