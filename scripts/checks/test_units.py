# -*- coding: utf-8 -*-
"""小函数的测试用例（第二轮任务，2026-12-09 起）。不用 pytest，直接跑：

    .venv\\Scripts\\python.exe -X utf8 scripts\\checks\\test_units.py

全部通过打印「全部通过」，有失败的列出来并以退出码 1 结束。
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

FAILS: list[str] = []
CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


def eq(name, got, want):
    if got != want:
        FAILS.append(f"{name}\n    得到：{got!r}\n    应为：{want!r}")


# ---------------- 任务 1.1：Seedance 一镜一种运镜 ----------------
@case
def t_one_camera():
    from compilers.seedance import one_camera
    for cam, want, extra in [
        ("中景，镜头缓慢推近后转为摇镜，焦点在周拾脸上", "中景，镜头缓慢推近，焦点在周拾脸上", ["摇镜"]),
        ("镜头缓慢推近后转为摇镜", "镜头缓慢推近", ["摇镜"]),
        ("近景，推近后摇向门口", "近景，推近", ["摇向"]),
        ("固定机位，周拾转身", "固定机位，周拾转身", []),              # 没有多余运镜：「转身」一字不动
        ("镜头推近后转为特写", "镜头推近后转为特写", []),            # 特写不是运镜
        ("镜头推近，周拾转身后摇镜跟随", "镜头推近", ["摇镜", "跟随"]),  # 只讲多余运镜的分句整句去掉
        ("跟拍周拾转身，然后横摇到门口，最后推近", "跟拍周拾转身", ["横摇", "推近"]),
        ("镜头跟拍周拾，转身时摇向门口", "镜头跟拍周拾", ["摇向"]),
        ("近景，镜头推近同时环绕，周拾转身", "近景，镜头推近，周拾转身", ["环绕"]),
        ("", "", []),
    ]:
        got, ex = one_camera(cam)
        eq(f"one_camera({cam})", (got, ex), (want, extra))


# ---------------- 任务 1.2 / 1.3：圣经裁剪 ----------------
BIBLE = """# 《测试》设定圣经

## 0. 制作参数

| 参数 | 值 |
|---|---|
| 剧名 | 测试 |

## 2. 世界观

### 2.1 基本

天下分九州。

### 2.8 主线：玉佩

- **表面**：主角得到一块玉佩，想靠它救娘。
- **真相（第20集）**：玉佩是师父留下的。
- **对手**：首徒出师后自立门户，第3卷和主角结仇，最后在第90集了断。

### 2.8a 暗线：身世

主角是大能之后。

### 2.9 人物暗线速查

不该被悄悄排除的内容。

### 3.5 分卷表

| 卷 | 卷名 | 集数 |
|---|---|---|
| 卷一 | 开端 | 1–15 |
| 卷二 | 出山 | 16–30 |
| 卷三 | 入城 | 31–45 |
"""


class _B:
    def __init__(self, text):
        self.text, self.chars, self.items, self.intros, self.terms = text, {}, {}, {}, []

    def char(self, n):
        return None

    def item(self, n):
        return None


@case
def t_mainline():
    import bible_context as BC
    eq("cn_int", [BC.cn_int(x) for x in ("四十五", "一百一十二", "十", "12", "七十三", "甲")], [45, 112, 10, 12, 73, None])
    eq("volume_starts", BC.volume_starts(BIBLE), {1: 1, 2: 16, 3: 31})
    eq("refs", sorted(BC._refs("第65、71卷，第24—25卷，第3集，卷二", {65: 961, 71: 1051, 24: 346, 25: 361, 2: 16})),
       [3, 16, 346, 361, 961, 1051])
    r = {"chars": [], "temps": [], "items": [], "scenes": [], "terms": []}
    for ep, has, lacks in [
        (5, ["主角得到一块玉佩", "**真相（第20集）**", "首徒出师后自立门户", "后面的剧情略"], ["玉佩是师父留下的", "第90集"]),
        (25, ["玉佩是师父留下的"], ["第90集"]),
        (95, ["最后在第90集了断"], ["略"]),
    ]:
        c = BC.Context(_B(BIBLE), {}, ep, r, [])
        txt = c.build()
        sec = txt[txt.find("### 2.8 主线"):]
        sec = sec[:sec.find("\n###", 5)] if "\n###" in sec[5:] else sec
        for h in has:
            if ep == 5 and h == "**真相（第20集）**":
                continue  # 小标题带集数：没到就整条不带
            eq(f"主线 ep{ep} 含「{h}」", h in sec, True)
        for h in lacks:
            eq(f"主线 ep{ep} 不含「{h}」", h in sec, False)
        eq(f"主线 ep{ep} 在常驻层", c.entries.get("主线:主线：玉佩", {}).get("layer"), "resident")
        eq(f"暗线 ep{ep} 照旧排除", "主角是大能之后" in txt, False)
        eq(f"分卷表 ep{ep} 照旧排除", "入城" in txt, False)
        eq(f"非标准标题提醒 ep{ep}", len(c.warnings) == 1 and "2.9 人物暗线速查" in c.warnings[0], True)
    # 勾掉主线
    c = BC.Context(_B(BIBLE), {}, 5, r, [], exclude={"主线:主线：玉佩"})
    eq("主线可以勾掉", "主角得到一块玉佩" in c.build(), False)
    # 标准标题不提醒
    eq("标准标题", [BC.is_standard_excluded(t) for t in ("2.8a 暗线：周拾的身世", "3.5 分卷表（炼气篇）", "7.1b 道具出图补充",
                                                     "4.3 定妆描述（出图用）", "10. 全剧总纲", "2.9 人物暗线速查")],
       [True, True, True, True, True, False])


# ---------------- 第二轮：模型注册表（写法归一、官方价格示例） ----------------
@case
def t_registry():
    from compilers import registry as VR
    for raw, want in [("seedance", "seedance"), ("Seedance 2.5", "seedance"), ("seedance-flash", "seedance-flash"),
                      ("seedance 2.0", "seedance2"), ("seedance-2.0-fast", "seedance2-fast"), ("Seedance 2.0 Mini", "seedance2-mini"),
                      ("seedance2", "seedance2"), ("seedance-rw", "seedance"), ("seedance2-fast-rw", "seedance2-fast"),
                      ("seedance-flash-rw", "seedance-flash"), ("doubao-seedance-2-0-mini-260615", "seedance2-mini"),
                      ("doubao-seedance-2-5-flash-261115", "seedance-flash"), ("agnes", "agnes"), ("minimax", None)]:
        eq(f"normalize({raw})", VR.normalize(raw), want)
    # 火山方舟「模型价格」文档的示例：16:9、5 秒、输入不含视频
    for m, res, cny in [("seedance", "480p", 3.36), ("seedance", "720p", 7.56), ("seedance", "1080p", 18.71),
                        ("seedance-flash", "480p", 2.21), ("seedance-flash", "720p", 4.97),
                        ("seedance2", "480p", 2.31), ("seedance2", "720p", 4.97), ("seedance2", "1080p", 12.39),
                        ("seedance2-fast", "480p", 1.86), ("seedance2-fast", "720p", 4.00),
                        ("seedance2-mini", "480p", 1.16), ("seedance2-mini", "720p", 2.48)]:
        eq(f"estimate({m},{res})", VR.estimate(m, 5, res)["cny"], cny)
    eq("国际版 ID", VR.default_model_id("seedance2", "https://ark.ap-southeast.bytepluses.com/api/v3"), "dreamina-seedance-2-0-260128")
    eq("国内 ID", VR.default_model_id("seedance2", "https://ark.cn-beijing.volces.com/api/v3"), "doubao-seedance-2-0-260128")


# ---------------- 第三轮任务 1：带来源的片段 ----------------
@case
def t_segments():
    import bible_context as BC
    r = {"chars": [], "temps": [], "items": [], "scenes": [], "terms": []}
    c = BC.Context(_B(BIBLE), {}, 25, r, [])
    txt = c.build()
    ps = c.pieces(txt)
    eq("圣经片段拼接", "".join(p["text"] for p in ps), txt)
    main = [p for p in ps if "玉佩是师父留下的" in p["text"]]
    eq("主线片段来源", [(p["ref"], p["layer"]) for p in main], [("主线:主线：玉佩", "常驻")])

    from compilers import agnes
    from compilers.seedance import SeedanceCompiler
    si = {"prefix": "PFX", "lighting": "LIGHT", "palette": "PAL", "quality": "Q", "negative": "NEG", "video_face": "稳脸词"}
    chars = [{"id": "C01", "name": "周拾", "visual": "瘦高少年，人物材质：手绘质感，不是扁平插画平涂。上下各一排连续的牙齿", "voice": "少年音"},
             {"id": "C02", "name": "阿荞", "visual": "短发姑娘"}]
    sc = {"id": "S01", "characters": ["C01", "C02"], "extras": [], "faces": ["C01"], "location": "院子", "time": "夜",
          "keyframe": "周拾蹲在井边；场景——院子：青砖。画面中每个人的外观——周拾：瘦高少年；阿荞：短发姑娘。周拾笑或张嘴时：上下各一排连续的牙齿。参考图依次是：周拾的角色设定图。",
          "motion": "第0–2秒周拾起身；第2–4秒阿荞递水，real-time speed, quick decisive movements, no slow motion",
          "visual": "月光；水桶：木桶", "sb_visual": "月光", "camera": "中景，推近后摇向井口", "mood": "紧张", "seconds": 4,
          "lines": [{"type": "dialogue", "character": "C01", "text": "水呢？"}, {"type": "os", "character": "C02", "text": "急什么"},
                    {"type": "dialogue", "character": "C01", "text": "快点"}]}
    sb = agnes.storyboard_segments(sc, si, True, 1, style_name="测试画风")
    eq("分镜片段拼接", sb.text(), agnes.build_storyboard_prompt(sc, si, True, 1))
    src = {(x["source"], x["ref"]) for x in sb.items}
    for want in [("field", "keyframe"), ("scene", "场景描述（转换时并入 keyframe）"), ("char", "定妆（转换时并入 keyframe，按本镜过滤）"),
                 ("model", "参考图顺序（转换时并入 keyframe）"), ("style", "测试画风·prefix"), ("field", "sb_visual")]:
        eq(f"分镜片段含 {want}", want in src, True)
    v = agnes.video_segments(sc, si, chars, "测试画风")
    eq("视频片段拼接", v.text(), agnes.build_video_prompt(sc, si, chars))
    eq("材质话已去掉", "不是扁平插画平涂" in v.text(), False)
    vsrc = {(x["source"], x["ref"]) for x in v.items}
    for want in [("field", "lines[0]"), ("char", "C01·音色"), ("model", "稳脸（测试画风·video_face）"),
                 ("model", "real-time speed（转换时接在 motion 末尾）"), ("item", "道具、场景描述（转换时并入 visual）")]:
        eq(f"视频片段含 {want}", want in vsrc, True)
    sd = SeedanceCompiler("seedance")
    s2, warn = sd.video_segments(sc, si, {"C01": "周拾", "C02": "阿荞"}, {"C01": 1}, [("@图片1 作为首帧。", "素材说明·@图片1 首帧")], "测试画风")
    cam = [x for x in s2.items if x["ref"] == "camera"]
    eq("运镜提醒挂在 camera 片段", len(cam) == 1 and "只留了第一种" in cam[0]["warnings"][0], True)
    eq("台词超两句提醒挂在台词片段", any("3 句台词" in w for x in s2.items for w in x.get("warnings", [])), True)
    eq("Seedance 提醒仍在整体列表", len(warn), 2)


# ---------------- 导演修稿错误类型 1/3/4/5/8/9/10（series.lint_staging，2026-12-13） ----------------
class _Ep:
    """lint_staging 只用到 layer、warn、speaker_name；人物 id 直接用名字。"""
    layer = "full"

    def __init__(self):
        self.warnings: list[str] = []

    def warn(self, where, msg):
        self.warnings.append(f"{where}：{msg}")

    def speaker_name(self, cid):
        return cid


def _shot(**kw):
    s = {"camera": "近景，固定机位", "keyframe": "近景。", "motion": "第0–4秒没有任何人声和内心独白，只有音效：风声。",
         "visual": "", "characters": ["甲"], "extras": [], "faces": ["甲"], "lines": [], "seconds": 4, "silence": 4.0}
    s.update(kw)
    return s


@case
def t_staging():
    import series as S
    SAY = [{"type": "dialogue", "character": "甲", "text": "你不在后台待着，大半夜跑这儿来干嘛！还不快回去"}]  # 20 字

    def kinds(s):
        e = _Ep()
        S.lint_staging(e, s, "S01")
        return sorted({int(m.rsplit("错误类型 ", 1)[1][0:2].rstrip("）)")) for m in e.warnings})

    eq("camera_side 右前方", S.camera_side(_shot(camera="近景，从甲右前方平拍"), _Ep()), ("甲", "R", "前"))
    eq("camera_side 他左后方", S.camera_side(_shot(camera="近景，从他左后方越肩拍"), _Ep()), ("甲", "L", "后"))
    eq("camera_side 认不出物体", S.camera_side(_shot(camera="中景，从雪坑左侧平拍"), _Ep()), None)
    for name, shot, want in [
        # 1 机位侧和脸朝向
        ("1 报：右前方拍却朝左", _shot(camera="近景，从甲右前方平拍", keyframe="近景。甲身子和脸朝画面左侧。"), [1]),
        ("1 不报：右前方拍朝右", _shot(camera="近景，从甲右前方平拍", keyframe="近景。甲身子和脸朝画面右侧。"), []),
        ("1 不报：映像特写", _shot(camera="映像特写，从甲右侧", keyframe="近景。甲脸朝画面左侧。"), []),
        # 3 看不见那一侧的五官（造的例子：三集里没有）
        ("3 报：右侧机位写左耳垂的痣", _shot(camera="近景，从甲右前方平拍", keyframe="近景。甲脸朝画面右侧，左耳垂下方一颗小黑痣。"), [3]),
        ("3 不报：写明在另一侧", _shot(camera="近景，从甲右前方平拍", keyframe="近景。甲脸朝画面右侧，左手从脸的另一侧按着左耳。"), []),
        ("3 不报：左侧机位写左耳", _shot(camera="近景，从甲左前方平拍", keyframe="近景。甲脸朝画面左侧，左耳垂下方一颗小黑痣。"), []),
        ("3 不报：背后机位", _shot(camera="近景，从甲右后方越肩拍", keyframe="近景。甲的后脑和右肩，左耳上挂着耳麦。"), []),
        # 4 画面文字
        ("4 报：滚动代码", _shot(keyframe="近景。屏幕上一行行代码往上滚。"), [4]),
        ("4 不报：写明没有文字", _shot(keyframe="近景。屏幕上只有模糊的光块，没有任何数字和可读的文字。"), []),
        # 5 画中画
        ("5 报：冰面倒影", _shot(camera="近景，从窗外往里拍", keyframe="近景。冰面上映出甲的脸。"), [5]),
        ("5 不报：映像特写", _shot(camera="映像特写，甲的视线", keyframe="特写。冰面上映出甲的脸。"), []),
        ("5 不报：光照在脸上", _shot(keyframe="近景。屏幕上一片光块往上滚，冷蓝的光在她脸上一闪一闪。"), []),
        # 8 台词挤在一拍
        ("8 报：20 字挤进 2 秒", _shot(seconds=5, silence=1.0, lines=SAY,
                                     motion="第0–1秒没有任何人声和内心独白，只有音效：喘气；第1–3秒甲压低嗓子埋怨；第3–5秒乙抬头看窗。"), [8]),
        ("8 不报：铺满 4 秒", _shot(seconds=5, silence=1.0, lines=SAY,
                                  motion="第0–1秒没有任何人声和内心独白，只有音效：喘气；第1–5秒甲压低嗓子埋怨，乙抬头看窗。"), []),
        # 9 没人声的镜头 silence 写满
        ("9 报：没台词也没 silence", _shot(silence=0.0), [9]),
        ("9 报：只有旁白没写满", _shot(silence=0.0, lines=[{"type": "narration", "character": "旁白", "text": "一九三六年。"}]), [9]),
        ("9 不报：写满了", _shot(), []),
        ("9 不报：哼歌", _shot(silence=0.0, motion="第0–4秒甲闭着嘴用鼻腔哼一段旋律。"), []),
        # 10 景别装不下腿脚
        ("10 报：近景写脚", _shot(keyframe="近景，画框下沿切在胸口。甲趴着。", motion="第0–4秒没有任何人声和内心独白，只有音效：风声；甲蜷了蜷脚指头。"), [10]),
        ("10 不报：鞋本来在画面里", _shot(keyframe="近景，贴着雪面拍。画面右侧是一只黑布棉鞋。", motion="第0–4秒没有任何人声和内心独白，只有音效：风声；那只鞋收回去。"), []),
        ("10 不报：脚步声", _shot(keyframe="近景，画框下沿切在胸口。", motion="第0–4秒没有任何人声和内心独白，只有音效：远去的脚步声。"), []),
        ("10 不报：拍的就是膝盖", _shot(camera="特写，拍他的右膝", keyframe="特写。", motion="第0–4秒没有任何人声和内心独白，只有音效：风声；膝盖往前挪。"), []),
    ]:
        eq(f"lint_staging {name}", kinds(shot), want)


def main():
    for fn in CASES:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            FAILS.append(f"{fn.__name__} 出错：{e}\n{traceback.format_exc()}")
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for f in FAILS:
            print(" -", f)
        sys.exit(1)
    print(f"全部通过（{len(CASES)} 组）")


if __name__ == "__main__":
    main()
