# -*- coding: utf-8 -*-
"""系列剧流水线：设定圣经 + 镜头展开稿 → 每集一个项目。格式见 docs/镜头展开格式.md。

    python scripts/series.py lint    output/<剧名> 1        # 检查第 1 集（all = 全部，含跨集统计）
    python scripts/series.py convert output/<剧名> 1        # 生成/更新第 1 集项目（lint 有错误时拒绝，--force 跳过）
    python scripts/series.py cards   output/<剧名>          # 出全剧角色卡和道具卡（已有的跳过；--only C01,I03）
    python scripts/series.py check   output/<剧名>          # 圣经体检（必备内容见 docs/设定圣经模板.md）

网页「剧集」页（public/series.html + web/series_routes.py）调用的也是这里的函数。

圣经是角色、音色、道具、专有名词的唯一来源：
  4.3 定妆描述表 → visual（含 ID、别名、级别）；4.1 各角色「性格」→ personality；第 6 节音色卡 → voice；
  7.1 道具表 → 道具 ID（按表格顺序 I01、I02…，该表按规定只追加不改）、形制、辨认标记；
  7.1b 道具出图补充 → 有的话代替形制（防止画成西式、现代的默认物件）；
  第 5 节专有名词表 → 各词最早可以出现的集数。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from compilers import registry as VR  # noqa: E402  视频模型注册表（第二轮任务 2）

WORKSPACE_OUTPUT = pathlib.Path.home() / ".qclaw" / "workspace" / "output"
REPO = pathlib.Path(__file__).resolve().parent.parent
MOTION_TAIL = "real-time speed, quick decisive movements, no slow motion"
# 明写了子弹时间/慢动作的镜头（用户 2026-12-05 要的子弹慢动作）：追加 MOTION_TAIL 会和正文打架
SLOWMO_TAIL = "slow motion, bullet time, smooth continuous movement, no freeze frame"
# 生成提示词里的剪辑指令：模型看不到别的镜头，也不会剪辑（2026-12-06 第1集 S01 写「直接用 S09 的前 3 秒」被当普通镜头出了片）
EDIT_DIRECTIVE = re.compile(r"S\d{2}|切黑|不单独生成|直接用.{0,6}的?前\s*\d")
# 画风只归画风预设（run.STYLE_PRESETS）管，剧本里写了就和预设打架（2026-12-06：ep01 三镜写死「国风厚涂动画插画，
# 笔触和色块清楚」，预设是 3D CG、avoid 里还有 impasto，同一集分镜画风来回跳）
STYLE_WORDS = re.compile(r"厚涂|插画|笔触|色块|水墨画风|水墨风格|动漫风|二次元|实拍|写实照片|写实摄影|3D|CG|Unreal|虚幻引擎|油画|水彩|画风")

BANNED_MOTION = ["缓缓", "顺滑", "慢镜", "愣住", "一动不动", "屏息", "胡乱", "乱晃", "狂乱",
                 "缓慢", "定格", "慢动作余波"]  # 后三个：法术特效模板里的常见词（规则 20d）
CAMERA_MOVES = re.compile(r"推|拉|摇|移|跟|升|降|环绕|转为特写|特写转")
CAMERA_MOVE_WORDS = re.compile(r"推近|推进|推镜|拉远|拉开|横摇|摇镜|摇向|平移|横移|跟拍|跟随|升起|升镜|降下|降镜|环绕|环摇")
BANNED_CAMERA_WORDS = ["TimeRamp", "Time Ramp", "变速", "升格", "3A", "动作游戏"]  # 规则 20f
ONOMATOPOEIA = ["咔嚓", "咔嗒", "咔", "砰", "轰隆", "哗啦", "嗖", "叮当", "咚", "啪", "嘎吱", "吱呀", "噗", "嘭", "哐",
                "呼呼", "沙沙", "滴答"]
LINE_TYPES = ("os", "dialogue", "shout", "narration")  # narration：第三人称旁白（用户 2026-12-05），剪辑时 TTS 叠在原声上
NARRATOR = {"id": "N", "name": "旁白"}  # run.py 约定：说话人 N 不进视频提示词、不驱动口型
# 单元剧各集互相独立：台词和画面里出现跨集指代就提醒
CROSS_EPISODE = re.compile(r"上一集|上集|前情|下一集|下集预告")


def clean_len(text: str) -> int:
    """台词字数：去掉标点和空白（CJK 字符在 \\w 里，标点不在）。"""
    return len(re.sub(r"[\W_]", "", text or ""))


def split_names(s: str) -> list[str]:
    s = (s or "").strip()
    if not s or s in ("无", "-", "—"):
        return []
    return [x.strip() for x in re.split(r"[,，、]", s) if x.strip()]


# ============================================================
# 圣经
# ============================================================

def _md_table(text: str, first_cells: list[str]) -> list[dict]:
    """找表头前几格等于 first_cells 的 Markdown 表，返回每行 {表头: 值}。"""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if ln.strip().startswith("|") and cells[:len(first_cells)] == first_cells:
            head = cells
            rows = []
            for row in lines[i + 2:]:
                if not row.strip().startswith("|"):
                    break
                vals = [c.strip() for c in row.strip().strip("|").split("|")]
                rows.append(dict(zip(head, vals + [""] * (len(head) - len(vals)))))
            return rows
    return []


def _aliases(name: str, extra: str = "") -> list[str]:
    """「孙寡妇符纸（护身符）」→ [原文, 孙寡妇符纸, 护身符]；extra 为顿号分隔的别名。"""
    out = [name]
    m = re.match(r"^(.+?)[（(](.+?)[)）]$", name)
    if m:
        out += [m.group(1).strip()] + split_names(m.group(2))
    out += split_names(extra)
    return list(dict.fromkeys(x for x in out if x))


class Bible:
    def __init__(self, path: pathlib.Path):
        self.path = path
        text = self.text = path.read_text(encoding="utf-8")
        self.chars: dict[str, dict] = {}
        for r in _md_table(text, ["ID", "角色"]):
            cid = r["ID"]
            self.chars[cid] = {"id": cid, "name": r["角色"], "aliases": _aliases(r["角色"], r.get("别名", "")),
                               "tier": "main" if "主要" in r.get("级别", "") else "minor",
                               "tier_raw": r.get("级别", ""),
                               "visual": r.get("定妆描述", ""), "personality": "", "voice": ""}
        # 4.1 性格：**名字（…）** 段落下的「- 性格：」
        for m in re.finditer(r"^\*\*([^*（(]+)(?:[（(][^*]*)?\*\*\s*\n((?:\s*-\s.*\n?)+)", text, re.M):
            c = self.char(m.group(1).strip())
            p = re.search(r"-\s*性格[:：](.*)", m.group(2))
            if c and p:
                c["personality"] = p.group(1).strip().rstrip("。")
        for r in _md_table(text, ["角色", "音色描述"]):
            c = self.char(r["角色"])
            if c:
                c["voice"] = r["音色描述"]
        self.items: dict[str, dict] = {}
        for i, r in enumerate(_md_table(text, ["道具", "形制"]), 1):
            iid = f"I{i:02d}"
            self.items[iid] = {"id": iid, "name": re.sub(r"[（(].*$", "", r["道具"]).strip(),
                               "aliases": _aliases(r["道具"]), "form": r["形制"],
                               "mark": r.get("辨认标记（每镜出现都要写）") or r.get("辨认标记", "")}
        self.terms = {}
        for r in _md_table(text, ["专有名词", "首次出现"]):
            m = re.search(r"第(\d+)集", r["首次出现"])
            if m:
                self.terms[r["专有名词"]] = int(m.group(1))
        # 单元剧「固定场景」表：镜头 location 写到场景名时，把样子补进画面（各集的家长一样）
        # 场景名可以带别名：「活墓外室（外室、墓门内侧）」，location 写到任何一个都算这个场景（和道具一样）。
        # 「场景卡机位」列可选：只用于出场景卡，不补进镜头（如外室要从门口往里拍，门不入画）
        self.scenes, self.scene_aliases, self.scene_card_camera = {}, {}, {}
        for r in _md_table(text, ["场景", "样子"]):
            raw, look = r["场景"].strip(), r["样子"].strip()
            if raw and look:
                name = re.sub(r"[（(].*$", "", raw).strip()
                self.scenes[name] = look
                self.scene_aliases[name] = _aliases(raw)[1:] or [name]
                if r.get("场景卡机位", "").strip():
                    self.scene_card_camera[name] = r["场景卡机位"].strip()
        # 场景卡 ID 按表格顺序 L01、L02……，所以固定场景表和道具表一样只能往后追加
        self.scene_ids = {n: f"L{i + 1:02d}" for i, n in enumerate(self.scenes)}
        # 固定角色卡（2026-12-14）：圣经里写「固定角色卡（不从文字重新出卡）：C03、C07」的角色，卡片是人工定下来的
        # （比如拿旧卡局部改了表情），出卡命令和网页都跳过，不按定妆文字重抽
        m = re.search(r"固定角色卡[^：:\n]*[：:][ \t]*([A-Z0-9、，, ]+)", text)
        self.fixed_cards = set(re.findall(r"[A-Z]\d+", m.group(1))) if m else set()
        # 「场景反打卡」表（可选，2026-12-14）：同一场景朝反方向拍的那张卡，ID 是主卡 ID 加 R（L14R）。
        # 镜头 camera 的朝向和主卡机位相反时挂它；没有反打卡就不挂场景卡（scene_card_for）
        self.scene_reverse = {}
        for r in _md_table(text, ["反打场景", "样子"]):
            name = re.sub(r"[（(].*$", "", r["反打场景"].strip()).strip()
            if name in self.scenes and r["样子"].strip():
                self.scene_reverse[name] = {"id": self.scene_ids[name] + "R", "look": r["样子"].strip(),
                                            "camera": r.get("场景卡机位", "").strip()}
        # 4.4 人物出场字幕：剪辑时在人物身旁叠竖排楷体（名字一列大字，年龄、身份、擅长小字）
        self.intros: dict[str, dict] = {}
        for r in _md_table(text, ["角色", "字幕名字"]):
            c = self.char(r["角色"])
            key = c["id"] if c else r["角色"].strip()
            self.intros[key] = {"name": r["字幕名字"].strip() or r["角色"].strip(),
                                "cols": [x.strip() for x in (r.get("年龄", ""), r.get("身份", ""), r.get("擅长", "")) if x.strip()]}
        # 分镜短描述（角色、道具、场景共用一张表）：有参考图时分镜提示词用它，出卡和视频仍用长描述（规则 11f）
        self.shorts = {r["名称"].strip(): r["分镜短描述"].strip().rstrip("。")
                       for r in _md_table(text, ["名称", "分镜短描述"]) if r["分镜短描述"].strip()}
        # 7.1b 道具出图补充：有的话代替 7.1 的「形制」（出卡和写 keyframe 都用）
        for r in _md_table(text, ["道具", "出图补充"]):
            it = self.item(r["道具"])
            if it and r["出图补充"]:
                it["form"] = r["出图补充"]

    def char(self, name: str) -> dict | None:
        name = (name or "").strip()
        for c in self.chars.values():
            if name == c["id"] or name in c["aliases"]:
                return c
        return None

    def item(self, name: str) -> dict | None:
        name = (name or "").strip()
        for it in self.items.values():
            if name == it["id"] or name in it["aliases"]:
                return it
        return None

    @staticmethod
    def item_mark(it: dict, episode: int | None) -> str:
        """辨认标记里「第N集后/起……」的部分只在第 N 集及以后才写进去（如符纸焦边）。"""
        parts = []
        for p in re.split(r"[；;]", it["mark"]):
            p = p.strip()
            m = re.match(r"第(\d+)集(?:后|起)[，,]?(.*)", p)
            if m:
                if episode is not None and episode >= int(m.group(1)) and m.group(2).strip():
                    parts.append(m.group(2).strip())
            elif p:
                parts.append(p)
        return "，".join(parts)

    def item_text(self, it: dict, episode: int | None) -> str:
        return f"{it['name']}：{it['form']}，{self.item_mark(it, episode)}".rstrip("，")

    def short(self, name: str) -> str:
        return self.shorts.get((name or "").strip(), "")

    def item_shot_text(self, it: dict, episode: int | None) -> str:
        """分镜里的道具文字（有道具图时）。辨认标记随集数变化的（「第N集后……」），短描述后面照样接上当集标记。"""
        s = self.short(it["name"])
        if not s:
            return self.item_text(it, episode)
        varies = re.search(r"第\d+集(?:后|起)", it["mark"])
        return f"{it['name']}：{s}" + (f"，{self.item_mark(it, episode)}" if varies else "")

    def scene_for(self, location: str) -> tuple[str, str] | None:
        """location 里包含哪个固定场景名或别名（长的优先，「小区楼下」先于「楼下」）。"""
        pairs = [(a, n) for n in self.scenes for a in self.scene_aliases.get(n, [n])]
        for alias, name in sorted(pairs, key=lambda x: len(x[0]), reverse=True):
            if alias in (location or ""):
                return name, self.scenes[name]
        return None


# ============================================================
# 系列目录：圣经定位、制作参数、体检（格式见 docs/设定圣经模板.md）
# ============================================================

# 圣经「制作参数」表：中文参数名 → 配置键
PARAM_KEYS = {"剧名": "title", "项目前缀": "project_prefix", "画风": "style", "题材": "genre", "画幅": "aspect",
              "OS角色": "os_only", "粗口词": "profanity", "每卷粗口上限": "profanity_per_volume",
              "每卷集数": "episodes_per_volume", "类型": "kind", "禁用词": "banned_words",
              "视频模型": "video_model", "出图模型": "image_model"}
REQUIRED_PARAMS = ["剧名", "项目前缀", "画风", "OS角色"]
CFG_DEFAULTS = {"genre": "仙侠", "aspect": "portrait", "os_only": [], "profanity": [], "banned_words": [],
                "profanity_per_volume": 3, "episodes_per_volume": 15, "kind": "serial",
                "video_model": "agnes", "image_model": VR.DEFAULT_IMAGE}
KINDS = {"连续剧": "serial", "单元剧": "anthology"}


def is_anthology(cfg: dict) -> bool:
    """单元剧：固定班底、每集 15–60 秒、各集互相独立（docs/设定圣经模板.md「单元剧」）。"""
    return cfg.get("kind") == "anthology"


def find_bible(series_dir: pathlib.Path) -> pathlib.Path:
    """系列目录里唯一的「*设定圣经*.md」（备份文件除外）。"""
    found = [p for p in series_dir.glob("*设定圣经*.md") if ".bak" not in p.name]
    if not found:
        raise SystemExit(f"{series_dir} 里没有设定圣经（文件名要包含「设定圣经」，扩展名 .md）")
    if len(found) > 1:
        raise SystemExit(f"{series_dir} 里有多份设定圣经，只能留一份：{', '.join(p.name for p in found)}")
    return found[0]


def set_param_text(text: str, name: str, value: str) -> str:
    """制作参数表里改一项（「| 视频模型 | seedance |」）；没有这一行就加在表的最后一行后面。返回新文本（第二轮任务 2.3）。
    只认表头是「参数 | 值」的那张表；找不到这张表时抛 ValueError。"""
    lines = text.split("\n")
    start = None
    for i, ln in enumerate(lines):
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.strip().startswith("|") else []
        if cells[:2] == ["参数", "值"]:
            start = i
            break
    if start is None:
        raise ValueError("圣经里找不到「| 参数 | 值 |」制作参数表")
    end = start + 1
    while end < len(lines) and lines[end].strip().startswith("|"):
        end += 1
    for i in range(start + 2, end):
        cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
        if cells and cells[0] == name:
            lines[i] = f"| {name} | {value} |"
            return "\n".join(lines)
    lines.insert(end, f"| {name} | {value} |")
    return "\n".join(lines)


def parse_params(text: str) -> dict:
    """制作参数表 → 配置字典（只含表里写了的项）。"""
    cfg = {}
    for r in _md_table(text, ["参数", "值"]):
        key, val = PARAM_KEYS.get(r["参数"]), r["值"].strip()
        if not key or not val:
            continue
        if key == "os_only":
            cfg[key] = [n for n in split_names(val) if n != "无"]  # 单元剧可以写「无」：全部用对白
        elif key in ("profanity", "banned_words"):
            cfg[key] = split_names(val)
        elif key == "kind":
            cfg[key] = KINDS.get(val, "serial")
        elif key in ("profanity_per_volume", "episodes_per_volume"):
            cfg[key] = int(re.sub(r"\D", "", val) or 0)
        elif key == "video_model":  # 视频模型（规则分级，任务阶段 3）：注册表里的键（scripts/compilers/registry.py）
            cfg[key] = VR.normalize(val) or "agnes"
        elif key == "image_model":  # 出图模型（第四轮任务 1）：registry.IMAGE_MODELS 的键；分镜跟它走，角色卡、道具卡、场景卡也用它
            cfg[key] = VR.image_normalize(val) or VR.DEFAULT_IMAGE
        elif key == "aspect":
            cfg[key] = "landscape" if ("横" in val or "16:9" in val) else "portrait"
        else:
            cfg[key] = val
    return cfg


def load_series(series_dir: pathlib.Path) -> tuple[dict, Bible]:
    """读系列：配置以圣经「制作参数」为准；旧的 series.json 只作兜底。"""
    bible = Bible(find_bible(series_dir))
    cfg = dict(CFG_DEFAULTS)
    legacy = series_dir / "series.json"
    if legacy.exists():
        cfg.update({k: v for k, v in json.loads(legacy.read_text(encoding="utf-8")).items() if k != "bible"})
    cfg.update(parse_params(bible.text))
    return cfg, bible


# 定妆描述完整性：每组至少命中一个词，否则提醒「没写到」（出图模型会自己编，每次编得不一样）
VISUAL_ASPECTS = {
    # 后半段的词给卡通动物角色用（某部单元剧：「成年」「身体小巧敦实」「头顶一小撮呆毛」，2026-12-02）
    "年龄": r"岁|年纪|老人|老头|老年|中年|青年|少年|孩童|妇人|汉子|成年|年轻|幼崽|幼年",
    "体型": r"身形|身材|个子|体型|身板|壮|瘦|胖|高大|矮|人多高|人高|丈高|尺高|身体|敦实|娇小|圆润|小巧|头身比",
    "发型": r"发|髻|光头|秃|头巾|帽|呆毛|头顶毛|头顶的毛|卷毛|刘海",
    "脸": r"脸|面|眉|眼|五官|头部",
    "衣着": r"衣|袍|褂|衫|短打|甲|裙|裤",
    "鞋": r"鞋|靴|赤脚|光脚|赤足|草履",
    "颜色": r"[黑白灰青蓝红黄褐绿紫棕]|色",
}
# 非人角色不要求写鞋、衣着、发型、年龄（卡通动物、宠物也算）
# 外观描述里写身份来历（「某某戴着猪皮面具扮成的技术员」），出图模型会照字面画：猪皮面具 → 猪头套。
# 外观只写画面上看得见的这张脸和这身衣服，来历留给剧情。不拦「伪装」：雪地伪装服是衣服。
DISGUISE_WORDS = r"面具|扮成|假扮|装扮成|易容"


def disguise_hit(visual: str) -> str:
    m = re.search(DISGUISE_WORDS, visual)
    return m.group(0) if m else ""


NON_HUMAN = r"傀儡|残念|残魂|石灵|碑灵|兽|妖|鬼|灵体|半透明|人形|卡通角色|拟人化|宠物|动物|犬|狗|猫"


CROWD_RE = re.compile(r"若干|们$|众|群|一群|几个")  # 「特务若干」这类一群人，不是具体人物


def recurring_temp_people(series_dir: pathlib.Path, bible: "Bible | None" = None) -> dict:
    """出现在两集以上、却还不是圣经角色的临时人物：{名字: [集号…]}。
    来源：分集梗概「**出场角色**」行里标「（临时）」的，和各集镜头稿集头 extras 里的名字。
    用户 2026-12-14：跨集的人要升成系列角色（圣经 4.3 定妆加一条），全剧同一张脸、同一个声音；
    写成每集的 extras，每集各出一张卡，脸对不上。"""
    seen: dict[str, set] = {}
    for f in sorted(p for p in series_dir.glob("*分集梗概*.md") if ".bak" not in p.name):
        ep = None
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"#+\s*第\s*(\d+)\s*集", line)
            if m:
                ep = int(m.group(1))
            elif ep and line.lstrip().startswith("**出场角色**"):
                for n in re.findall(r"([^、，,：:*（(\s]+)\s*[（(]临时[）)]", line):
                    seen.setdefault(n, set()).add(ep)
    for f in (series_dir / "episodes").glob("ep*.md"):
        m = re.fullmatch(r"ep(\d+)(?:\.skeleton|\.v-[\w-]+)?\.md", f.name)
        if not m:
            continue
        h = re.search(r"^extras:[ \t]*\n((?:[ \t]*-.*\n?)+)", f.read_text(encoding="utf-8"), re.M)
        for line in (h.group(1).splitlines() if h else []):
            n = line.strip().lstrip("-").split("|")[0].strip()
            if n:
                seen.setdefault(n, set()).add(int(m.group(1)))
    return {n: sorted(eps) for n, eps in seen.items()
            if len(eps) >= 2 and not CROWD_RE.search(n) and not (bible and bible.char(n))}


def recurring_hint(name: str, eps: list) -> str:
    return (f"「{name}」出现在第 {'、'.join(map(str, eps))} 集，建议升成系列角色：在圣经 4.3 定妆表和音色卡里各加一条，"
            "各集镜头稿的 extras 里删掉这一行、梗概里去掉「（临时）」——不然每集各出一张卡，脸对不上")


def check_bible(series_dir: pathlib.Path) -> dict:
    """圣经体检。errors：必须改，否则不能出卡、转换；warnings：建议改；tips：提醒。"""
    errors, warnings, tips = [], [], []
    try:
        bible = Bible(find_bible(series_dir))
    except SystemExit as ex:
        return {"ok": False, "errors": [str(ex)], "warnings": [], "tips": [], "params": {}, "stats": {}}
    text = bible.text
    params_raw = {r["参数"]: r["值"].strip() for r in _md_table(text, ["参数", "值"])}

    # 1) 必备章节和表
    if not re.search(r"^#+ .*世界观", text, re.M):
        errors.append("缺「世界观」章节（标题里要有「世界观」三个字）")
    if not params_raw:
        errors.append("缺「制作参数」表（表头 | 参数 | 值 |）")
    for k in REQUIRED_PARAMS:
        if params_raw and not params_raw.get(k):
            errors.append(f"制作参数缺「{k}」")
    if not bible.chars:
        errors.append("缺角色「定妆描述」表（表头 | ID | 角色 | 别名 | 级别 | 定妆描述 |）")
    if not _md_table(text, ["角色", "音色描述"]):
        errors.append("缺「音色卡」表（表头 | 角色 | 音色描述 |）")
    if not re.search(r"^\|\s*道具\s*\|\s*形制\s*\|", text, re.M):
        errors.append("缺「道具」表（表头 | 道具 | 形制 | 辨认标记 |；没有道具也要留表头）")
    if not re.search(r"^\|\s*角色[^|]*\|\s*规则\s*\|", text, re.M):
        errors.append("缺「持握规则」表（表头 | 角色 / 情形 | 规则 |）")
    kind_raw = params_raw.get("类型", "")
    if kind_raw and kind_raw not in KINDS:
        errors.append(f"制作参数「类型」只能写「连续剧」或「单元剧」（现在是「{kind_raw}」）")
    anthology = KINDS.get(kind_raw) == "anthology"
    if anthology:
        if not re.search(r"^#+ .*相处模式", text, re.M):
            tips.append("单元剧建议写「相处模式」章节（角色之间稳定的互动规律），AI 写出来的每一集才像同一部剧")
        if not bible.scenes:
            tips.append("单元剧建议写「固定场景」表（表头 | 场景 | 样子 |），各集反复出现的家、店才长得一样")
    elif not _md_table(text, ["专有名词", "首次出现"]):
        tips.append("没有「专有名词首次出现」表：检查器就查不了专有名词有没有提前出现")

    names = [c["name"] for c in bible.chars.values()] + [i["name"] for i in bible.items.values()] + list(bible.scenes)
    unknown = [k for k in bible.shorts if k not in names]
    if unknown:
        errors.append(f"「分镜短描述」表里的名称对不上角色、道具或场景：{'、'.join(unknown)}")
    lacking = [n for n in names if n not in bible.shorts]
    if lacking:
        tips.append(f"{len(lacking)} 个角色/道具/场景没写分镜短描述（分镜会用长描述，提示词偏长）：{'、'.join(lacking[:8])}…")

    # 2) 制作参数取值
    try:
        import run as generator
        styles = list(generator.STYLE_PRESETS)
    except Exception:
        styles = []
    if params_raw.get("画风") and styles and params_raw["画风"] not in styles:
        errors.append(f"画风「{params_raw['画风']}」不在预设里，可选：{'、'.join(styles)}")
    if params_raw.get("项目前缀") and not re.fullmatch(r"[a-z][a-z0-9_]{1,19}", params_raw["项目前缀"]):
        errors.append(f"项目前缀「{params_raw['项目前缀']}」只能用小写字母、数字、下划线，字母开头，2–20 位")
    for n in split_names(params_raw.get("OS角色", "")):
        if n == "无" and anthology:
            continue
        if n == "无":
            errors.append("连续剧要指定 OS角色（只有单元剧可以写「无」）")
        elif not bible.char(n):
            errors.append(f"OS角色「{n}」不在定妆表里")

    # 3) 角色
    seen_alias = {}
    for c in bible.chars.values():
        w = f"{c['id']} {c['name']}"
        if not re.fullmatch(r"C\d{2,3}", c["id"]):
            errors.append(f"{w}：ID 要写成 C01、C02…")
        if c["tier_raw"] not in ("主要", "功能"):
            errors.append(f"{w}：级别只能写「主要」或「功能」（现在是「{c['tier_raw']}」）")
        if not c["visual"]:
            errors.append(f"{w}：定妆描述是空的")
            continue
        for a in c["aliases"]:
            if a in seen_alias and seen_alias[a] != c["id"]:
                errors.append(f"{w}：名字/别名「{a}」和 {seen_alias[a]} 重复，程序分不清是谁")
            seen_alias.setdefault(a, c["id"])
        if hit := disguise_hit(c["visual"]):
            errors.append(f"{w}：定妆描述里有「{hit}」——出图模型会照字面画（猪皮面具画成猪头套）。"
                          "只写画面上看得见的脸和衣服，身份来历写到角色表的「一句话」里")
        non_human = re.search(NON_HUMAN, c["name"] + c["visual"][:30])
        missing = [k for k, pat in VISUAL_ASPECTS.items()
                   if not re.search(pat, c["visual"]) and not (non_human and k in ("鞋", "衣着", "发型", "年龄"))]
        if missing:
            warnings.append(f"{w}：定妆描述没写到 {'、'.join(missing)}——没写的地方出图模型每次会编得不一样")
        # 2026-12-14：「土黄色旧棉袍」「灰色棉袍」没写领子，民国剧的角色卡画成了交领宽袖的古装。
        # 袍、衫、褂这类中式衣服要写明领子和开襟（立领 / 大襟 / 对襟 / 盘扣；道袍就写交领）
        modern = params_raw.get("画风") == "民国厚涂"  # 古装剧的袍子本来就该是古装款，不查
        if modern and re.search(r"袍|长衫|大褂|马褂|短褂", c["visual"]) and not re.search(r"立领|大襟|对襟|盘扣|交领|圆领|翻领", c["visual"]):
            warnings.append(f"{w}：写了袍 / 衫 / 褂，没写领子和开襟（立领、大襟、对襟、盘扣，古装写交领）——"
                            "出图模型会按古装画成交领宽袖")
        # 近现代画风只给笔触不给年代（同一部剧可能有好几个年代），年代全靠定妆自己写
        if modern and not non_human and not re.search(r"\d{4}\s*年|年代|民国", c["visual"]):
            warnings.append(f"{w}：定妆描述没写年代（如「1936 年天津」）——民国厚涂的出卡前缀不带年代，"
                            "没写年代的角色容易画成古装或现代装")
        if not c["voice"]:  # 非人角色（傀儡、残念等）多半不说话，只提示
            (tips if non_human else warnings).append(f"{w}：没有音色卡（不说话的角色可以忽略）")
        if c["tier"] == "main" and not c["personality"]:
            tips.append(f"{w}：主要角色没找到「性格」（格式：**名字（…）** 段落下写「- 性格：…」）")
    for r in _md_table(text, ["角色", "音色描述"]):
        if not bible.char(r["角色"]):
            tips.append(f"音色卡里的「{r['角色']}」还没写定妆描述，出场前要补进定妆表")

    # 4) 道具
    for it in bible.items.values():
        w = f"{it['id']} {it['name']}"
        if not it["form"]:
            errors.append(f"{w}：形制是空的")
        if not it["mark"]:
            errors.append(f"{w}：辨认标记是空的（每镜都要靠它认出是同一件东西）")
        if anthology and re.search(r"第\d+集(?:后|起)", it["mark"]):
            warnings.append(f"{w}：单元剧各集没有先后，辨认标记里的「第N集后……」不会生效，道具永远是常态")
        # 「第N集起」才有的状态又无条件写进了形制/出图补充：道具卡会画成那个状态，之前的集挂卡就被带偏
        # （2026-12-06：八卦玉佩出图补充写了白鱼眼血红，第1集前半要求是白的，卡画成红眼）
        for m in re.finditer(r"第(\d+)集(?:后|起)[，,]?([^；;]*)", it["mark"]):
            later = [p.strip() for p in re.split(r"[，,、]", m.group(2)) if len(p.strip()) >= 4]
            leaked = [p for p in later if any(p[i:i + 4] in it["form"] for i in range(len(p) - 3))]  # 措辞会变，按连续 4 字重合算
            if leaked:
                errors.append(f"{w}：「{'」「'.join(leaked)}」是第{m.group(1)}集起才有的状态，"
                              f"却写进了形制/出图补充，道具卡会画成这个样子，之前的集挂卡会被带偏；从形制/出图补充里删掉")
    hinted = set()
    for r in _md_table(text, ["道具", "出图补充"]):
        it = bible.item(r["道具"])
        if not it:
            errors.append(f"道具出图补充里的「{r['道具']}」不在道具表里")
        else:
            hinted.add(it["id"])
    no_hint = [it["name"] for it in bible.items.values() if it["id"] not in hinted]
    if no_hint:
        tips.append(f"这些道具没有「出图补充」，出图时可能画成西式、现代的物件：{'、'.join(no_hint)}")

    # 4b) 跨集的临时人物：该升成系列角色（2026-12-14）
    for n, eps in recurring_temp_people(series_dir, bible).items():
        warnings.append(recurring_hint(n, eps))

    # 5) 持握规则里提到的角色
    for r in _md_table(text, ["角色 / 情形", "规则"]):
        name = re.sub(r"[（(].*$", "", r["角色 / 情形"]).strip()
        if name and not bible.char(name):
            warnings.append(f"持握规则里的「{name}」不在定妆表里")

    return {"ok": not errors, "errors": errors, "warnings": warnings, "tips": tips,
            "params": parse_params(text),
            "stats": {"characters": len(bible.chars), "items": len(bible.items), "terms": len(bible.terms)}}


def print_check(rep: dict) -> None:
    s = rep.get("stats", {})
    print(f"圣经体检：{s.get('characters', 0)} 个角色，{s.get('items', 0)} 件道具，{s.get('terms', 0)} 个专有名词")
    for m in rep["errors"]:
        print(f"  ❌ {m}")
    for m in rep["warnings"]:
        print(f"  ⚠️ {m}")
    for m in rep["tips"]:
        print(f"  💡 {m}")
    if rep["ok"] and not rep["warnings"]:
        print("  ✅ 必备内容齐全")


# ============================================================
# 镜头展开稿
# ============================================================

HEADER_KEYS = {"episode", "title", "extras", "states"}
SHOT_KEYS = {"seconds", "camera", "location", "time", "characters", "faces", "items", "mood", "silence",
             "keyframe", "motion", "visual", "lines", "caption",  # caption：剪辑时叠的镜头字幕（规则 20h），可选
             "link",  # link：这一镜靠什么接上一镜（规则 28），「类型 | 说明」
             "expression",  # expression：本镜人物表情（可看见的肌肉动作），放在出图和视频提示词最前面
             "intro",  # intro：见下
             "model"}  # model：这一镜用哪个视频模型（agnes / seedance，规则分级，任务阶段 3），不写 = 圣经制作参数「视频模型」
# intro：人物出场竖排字幕，「周易@右；钱五@左」，内容取圣经 4.4（用户 2026-12-05）
LIST_KEYS = {"extras", "states", "lines"}
KEY_RE = re.compile(r"^([a-z_]+)\s*[:：]\s*(.*)$")


SHOT_HEAD_RE = re.compile(r"^(?:#{1,6}\s*)?\**\s*S(\d{1,3})\s*\**\s*[:：]?\s*$")
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•·]\s*)?(.*\|.*)$")


def canonicalize(text: str) -> str:
    """把网页 AI 输出（尤其是从渲染后的页面复制出来的）整理成标准格式，行数保持不变（行号报错才对得上）：
    代码块围栏 → 空行；**加粗字段名** → 字段名；「S01」「**S01**」「#### S01」→「### S01」；
    lines/extras/states 下面丢了「- 」的「os | 周拾 | …」行补上「- 」（复制渲染后的列表会丢掉列表符号）。"""
    out, in_list = [], False
    for ln in text.replace("\r\n", "\n").split("\n"):
        s = ln.strip()
        if s.startswith("```"):
            out.append("")
            continue
        s = re.sub(r"^\*\*([a-z_]+)\*\*\s*([:：])", r"\1\2", s)
        s = re.sub(r"^\*\*([a-z_]+)[:：]\*\*", r"\1:", s)
        m = SHOT_HEAD_RE.match(s)
        if m:
            out.append(f"### S{int(m.group(1)):02d}")
            in_list = False
            continue
        k = KEY_RE.match(s)
        if k:
            in_list = k.group(1) in LIST_KEYS
            out.append(s)
            continue
        if in_list and s and not s.startswith("- "):
            li = LIST_ITEM_RE.match(s)
            if li:
                out.append("- " + li.group(1).strip())
                continue
        out.append(s if s.startswith(("- ", "#", ">")) or not s else ln.rstrip())
    return "\n".join(out)


def parse_episode(path: pathlib.Path) -> tuple[dict, list[dict], list[str]]:
    """返回 (集头, 镜头列表, 解析错误)。读之前先 canonicalize，容忍网页 AI 的常见格式偏差。"""
    header: dict = {}
    shots: list[dict] = []
    errors: list[str] = []
    cur = header
    where = "集头"
    last_key = None
    for n, raw in enumerate(canonicalize(path.read_text(encoding="utf-8")).splitlines(), 1):
        ln = raw.rstrip()
        s = ln.strip()
        m_shot = re.match(r"^###\s+(S\d+)\s*$", s)
        if m_shot:
            cur = {"id": m_shot.group(1), "_line": n}
            shots.append(cur)
            where, last_key = m_shot.group(1), None
            continue
        if not s or s.startswith("#") or s.startswith(">"):
            if not s and last_key not in LIST_KEYS:  # 空行结束续行；列表（lines 等）中间的空行不打断列表
                last_key = None
            continue
        m = KEY_RE.match(s)
        allowed = HEADER_KEYS if cur is header else SHOT_KEYS
        if m and m.group(1) in allowed:
            key, val = m.group(1), m.group(2).strip()
            if key in cur:
                errors.append(f"{where} 第{n}行：字段 {key} 重复")
            cur[key] = [] if key in LIST_KEYS else val
            if key in LIST_KEYS and val:
                errors.append(f"{where} 第{n}行：{key} 的内容要写在下面的「- 」列表里")
            last_key = key
            continue
        if m and m.group(1) not in allowed and re.fullmatch(r"[a-z_]+", m.group(1)):
            errors.append(f"{where} 第{n}行：未知字段 {m.group(1)}（{'集头' if cur is header else '镜头'}只允许 "
                          f"{', '.join(sorted(allowed))}）")
            last_key = None
            continue
        if s.startswith("- ") and last_key in LIST_KEYS:
            cur[last_key].append((n, [x.strip() for x in s[2:].split("|")]))
            continue
        if last_key and last_key not in LIST_KEYS:  # 续行
            cur[last_key] += s
            continue
        errors.append(f"{where} 第{n}行：看不懂这一行：{s[:40]}")
    return header, shots, errors


# ============================================================
# 解析成结构化数据（lint 与 convert 共用）
# ============================================================

# 视频模型（规则分级，任务阶段 3；第二轮任务 2 起从注册表读，scripts/compilers/registry.py）。每镜秒数范围：
# Agnes Video 2.5 接口 4–12；Seedance 2.5 接口 4–30，用户定单镜限 4–15（超过 15 秒一般该拆镜）
VIDEO_MODELS = VR.WRITABLE
SECONDS_RANGE = {k: tuple(v["seconds"]) for k, v in VR.MODELS.items()}
AGNES_NOTE = "〔Agnes 专属规则，{m} 上待验证〕"


def web_model_overrides(cfg: dict, ep: int, variant: str | None = None) -> tuple[str | None, dict]:
    """网页下拉框选的视频模型（第二轮任务 2.7：写稿规则和 lint 跟着同一个设置走）。
    返回 (项目级：meta.video_model_web 为真时的 meta.video_model, 镜头级：{镜号: 模型}（script.json 里 video_model_web 为真的镜头）)。"""
    p = WORKSPACE_OUTPUT / f"{cfg.get('project_prefix', 'series')}_ep{ep:02d}{f'_v-{variant}' if variant else ''}"
    pm, sm = None, {}
    try:
        meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        if meta.get("video_model_web"):
            pm = VR.normalize(meta.get("video_model"))
    except Exception:
        pass
    try:
        for s in json.loads((p / "script.json").read_text(encoding="utf-8")).get("scenes", []):
            if s.get("video_model_web") and VR.normalize(s.get("video_model")):
                sm[s["id"]] = VR.normalize(s["video_model"])
    except Exception:
        pass
    return pm, sm


# 分层写（任务阶段 2）：骨架只写这些字段，keyframe/motion 等画面字段下一步按场景补
SKELETON_FIELDS = ("seconds", "link", "camera", "location", "time", "characters", "faces", "silence", "lines")


class Episode:
    def __init__(self, series_dir: pathlib.Path, ep: int, path: pathlib.Path | None = None, layer: str = "full"):
        """layer：full（完整镜头稿，默认）/ skeleton（骨架，epNN.skeleton.md，不查画面字段）。"""
        self.dir = series_dir
        self.layer = layer
        rep = check_bible(series_dir)
        if not rep["ok"]:
            raise SystemExit("圣经体检没通过，先改圣经：\n" + "\n".join("  ❌ " + m for m in rep["errors"]))
        self.cfg, self.bible = load_series(series_dir)
        self.path = path or (series_dir / "episodes" / (f"ep{ep:02d}.skeleton.md" if layer == "skeleton" else f"ep{ep:02d}.md"))
        # 按另一个视频模型另存的变体稿 epNN.v-<模型>.md（第二轮任务 4，scripts/variants.py）：转换到单独的项目
        vm = re.fullmatch(r"ep\d+\.v-([\w-]+)\.md", self.path.name)
        self.variant = vm.group(1) if vm else None
        if not self.path.exists():
            raise SystemExit(f"找不到镜头展开稿：{self.path}")
        self.ep = ep
        self.anthology = is_anthology(self.cfg)
        # 道具标记「第N集后……」按哪一集取舍：单元剧各集没有先后，一律用常态（None = 不加任何「第N集后」）
        self.mark_ep = None if self.anthology else ep
        self.header, raw_shots, self.errors = parse_episode(self.path)
        self.warnings: list[str] = []
        self.extras: dict[str, dict] = {}
        self.states: dict[str, list[str]] = {}
        self.shots: list[dict] = []
        self._resolve_header()
        for sh in raw_shots:
            self.shots.append(self._resolve_shot(sh))

    # ---- 小工具 ----
    def err(self, where, msg):
        self.errors.append(f"{where}：{msg}")

    def warn(self, where, msg):
        self.warnings.append(f"{where}：{msg}")

    def speaker(self, name: str) -> dict | None:
        return self.bible.char(name) or self.extras.get(name)

    def speaker_name(self, cid: str) -> str:
        if cid in self.bible.chars:
            return self.bible.chars[cid]["name"]
        return next((x["name"] for x in self.extras.values() if x["id"] == cid), cid)

    def _resolve_header(self):
        h = self.header
        try:
            if int(h.get("episode", "")) != self.ep:
                self.err("集头", f"episode 写的是 {h.get('episode')}，文件名是第 {self.ep} 集")
        except ValueError:
            self.err("集头", "episode 必须是整数")
        if not h.get("title"):
            self.err("集头", "缺 title")
        for i, (n, f) in enumerate(h.get("extras") or [], 1):
            if len(f) != 3 or not all(f):
                self.err("集头", f"第{n}行 extras 要写成「名字 | 外观 | 音色」")
                continue
            if self.bible.char(f[0]):
                self.err("集头", f"extras「{f[0]}」是圣经角色，不要写进 extras")
                continue
            if hit := disguise_hit(f[1]):
                self.err("集头", f"extras「{f[0]}」的外观里有「{hit}」——出图模型会照字面画（猪皮面具画成猪头套），"
                         "只写画面上看得见的脸和衣服")
            self.extras[f[0]] = {"id": f"X{i:02d}", "name": f[0], "aliases": [f[0]], "visual": f[1],
                                 "voice": f[2], "personality": "", "tier": "extra"}
        for n, f in h.get("states") or []:
            c = self.bible.char(f[0]) if f else None
            if len(f) != 2 or not c:
                self.err("集头", f"第{n}行 states 要写成「圣经角色 | 变化」，角色写圣经名字")
                continue
            self.states.setdefault(c["id"], []).append(f[1])

    def _resolve_shot(self, sh: dict) -> dict:
        w = sh["id"]
        required = ("seconds", "camera", "location", "time", "characters", "faces")
        if self.layer != "skeleton":
            required += ("keyframe", "motion")
        for k in required:
            if not sh.get(k):
                self.err(w, f"缺字段 {k}")
        if self.layer == "skeleton":
            extra = [k for k in sh if k not in SKELETON_FIELDS and not k.startswith("_") and k != "id"]
            if extra:
                self.warn(w, f"骨架只写 {' / '.join(SKELETON_FIELDS)}，{'、'.join(extra)} 下一步填充时再写（这里写了会被填充结果覆盖）")
        try:
            sec = int(sh.get("seconds") or 0)
        except ValueError:
            sec = 0
            self.err(w, f"seconds 不是整数：{sh.get('seconds')}")
        # 优先级：网页给这一镜选的 > 镜头稿 model: > 网页给项目选的 > 圣经「视频模型」（和出片时 compilers.model_of 一致）
        if not hasattr(self, "_web_models"):
            self._web_models = web_model_overrides(self.cfg, self.ep, getattr(self, "variant", None))
        pm, sm = self._web_models
        raw = (sh.get("model") or "").strip()
        model = sm.get(sh.get("id")) or VR.normalize(raw) or pm or self.cfg.get("video_model") or "agnes"
        if raw and not VR.normalize(raw):
            self.err(w, f"model「{raw}」不认识，只能是 {' / '.join(VIDEO_MODELS)}")
            model = "agnes"
        lo, hi = SECONDS_RANGE[model]
        if sec and not lo <= sec <= hi:
            self.err(w, f"seconds={sec}，必须在 {lo}–{hi}（{model}）")

        def ids(field, lookup, kind):
            out = []
            for nm in split_names(sh.get(field, "")):
                obj = lookup(nm)
                if not obj:
                    self.err(w, f"{field} 里的「{nm}」不是圣经{kind}（写圣经名字或别名）"
                                + ("，也不在集头 extras 里" if kind == "角色" else ""))
                elif obj["id"] not in out:
                    out.append(obj["id"])
            return out

        people = ids("characters", self.speaker, "角色")   # 圣经角色 + 集头 extras
        faces = ids("faces", self.speaker, "角色")
        items = ids("items", self.bible.item, "道具")
        chars = [c for c in people if not c.startswith("X")]    # 有角色卡的
        extras = [c for c in people if c.startswith("X")]       # 临时人物：不出卡，只靠文字
        for f in faces:
            if f not in people:
                self.err(w, f"faces 里的 {self.speaker_name(f)} 不在 characters 里")
        silence = 0.0
        if sh.get("silence"):
            m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[-–~]\s*(\d+(?:\.\d+)?)", sh["silence"])
            if m and float(m.group(2)) > float(m.group(1)):
                silence = float(m.group(2)) - float(m.group(1))
            elif m and float(m.group(2)) == float(m.group(1)) or sh["silence"] in ("无", "-", "0"):
                pass  # 「0-0」「无」：AI 常这样写「没有窗口」，当作没写
            else:
                self.err(w, f"silence 要写成「起-止」秒，如 0-2：{sh['silence']}")
        lines = []
        for n, f in sh.get("lines") or []:
            if len(f) < 4:
                self.err(w, f"第{n}行台词要写成「类型 | 角色 | 情绪 | 台词」")
                continue
            typ, who, emo, text = f[0], f[1], f[2], " | ".join(f[3:])
            if typ not in LINE_TYPES:
                self.err(w, f"第{n}行台词类型「{typ}」不对，只能是 os / dialogue / shout / narration")
                continue
            if typ == "narration" and who.strip() != "旁白":
                self.err(w, f"第{n}行 narration 的角色要写「旁白」")
                continue
            sp = NARRATOR if typ == "narration" else self.speaker(who)
            if not sp:
                self.err(w, f"第{n}行台词的角色「{who}」不在圣经里，也不在集头 extras 里")
                continue
            if typ != "shout" and emo in ("", "-"):
                self.err(w, f"第{n}行 {typ} 缺情绪（OS 要按情绪配音）")
            text = text.strip().strip("「」“”\"")
            if not text:
                self.err(w, f"第{n}行台词是空的")
                continue
            lines.append({"type": typ, "character": sp["id"], "name": sp["name"], "emotion": "" if emo == "-" else emo,
                          "text": text, "_line": n})
        intros = []
        for part in re.split(r"[；;]", sh.get("intro", "")):
            part = part.strip()
            if not part:
                continue
            nm, _, side = part.partition("@")
            c = self.speaker(nm.strip())
            key = c["id"] if c else nm.strip()
            it = self.bible.intros.get(key) or self.bible.intros.get(nm.strip())  # 临时人物（如阿坤）按名字存
            if not it:
                self.err(w, f"intro 里的「{nm.strip()}」在圣经 4.4「人物出场字幕」表里没有，先补一行")
                continue
            side = {"左": "left", "右": "right", "": "right"}.get(side.strip())
            if not side:
                self.err(w, f"intro「{part}」的位置只能写 @左 或 @右")
                continue
            intros.append({**it, "side": side})
        return {"id": w, "seconds": sec, "camera": sh.get("camera", ""), "location": sh.get("location", ""),
                "time": sh.get("time", ""), "characters": chars, "extras": extras, "faces": faces, "items": items,
                "mood": sh.get("mood", ""), "silence": silence, "keyframe": sh.get("keyframe", ""),
                "expression": sh.get("expression", "").strip(),
                "motion": sh.get("motion", ""), "visual": sh.get("visual", ""), "lines": lines,
                "caption": sh.get("caption", "").strip(), "link": sh.get("link", "").strip(), "intros": intros,
                "model": model, "model_explicit": bool(sh.get("model"))}


# ============================================================
# lint
# ============================================================

# 规则 6e：问句没写问号，模型念成陈述句（某部剧第1集 S18「我不是挨了一枪……」）
_Q_PARTICLE = re.compile(r"吗$")  # 「呢」常是肯定语气（「在这呢」），不算
_Q_WORD = re.compile(r"谁|什么|啥|哪|怎么|怎的|咋|为什么|为啥|几时|多少")
_Q_RHETORIC = re.compile(r"^(难道|莫非)|不是[^，,]{0,6}[了过]")


def question_without_mark(text: str) -> list[str]:
    """台词里像问句却没用「？」结尾的句子（按 。！…— 和行尾切句；逗号不切，问句中间的逗号不算）。"""
    out = []
    for m in re.finditer(r"([^。！？!?…—]+)([。！？!?…—]+|$)", text):
        body, end = m.group(1).strip("，, "), m.group(2)
        if not body or "？" in end or "?" in end:
            continue
        last = re.split(r"[，,]", body)[-1]  # 疑问词只看最后一个分句（「我知道他在哪儿，走」不算）
        last = re.sub(r"(谁|什么|啥|哪儿|哪里|哪|怎么)(都|也)", "", last)  # 泛指（「谁都别想」「什么也没有」）不是问句
        if _Q_PARTICLE.search(body) or _Q_RHETORIC.search(body) or _Q_WORD.search(last):
            out.append(body)
    return out


def carried_in(bible: "Bible", it: dict, ep: int, visuals: str) -> bool:
    """道具是否已经写在出场角色的定妆描述里（如周拾的锤子、布袋）：这种道具在角色三视图里已经画了，
    不再单独挂道具卡（省参考图名额），只在文字里写辨认标记。"""
    if any(a in visuals for a in it["aliases"]):
        return True
    # 辨认标记逐段比对，允许措辞小差别（「锤头右侧一块月牙形缺口」vs 定妆「锤头右侧有一块月牙形缺口」）：
    # 标记里任意连续 5 个字出现在定妆描述里就算
    for m in re.split(r"[，,；;]", bible.item_mark(it, ep)):
        m = re.sub(r"\s", "", m)
        if any(m[i:i + 5] in visuals for i in range(max(0, len(m) - 4))):
            return True
    return False


def far_framing(s: dict) -> str:
    """露脸镜头里让脸变小的写法：全景/远景，或画框下沿切在腿脚、全身入画。返回命中的词。"""
    m = (re.search(r"大远景|远景|中全景|全景", s.get("camera", ""))
         or re.search(r"画框下沿切在[^，。]{0,8}(?:膝|小腿|大腿|脚踝|地面)|全身(?:都在画面里|基本入画)|两个人都完整入画", s.get("keyframe", "")))
    return m[0] if m else ""


# ---------- 机位、朝向、画框（导演 agent 修稿时反复出现的错误类型，2026-12-13） ----------

_CAM_SIDE = re.compile(r"(?:从|在)(?P<who>[^，。、；\s从在]{1,6}?)的?(?P<lr>[左右])(?P<fb>[前后])?(?:方|侧|边)")
_CLAUSES = re.compile(r"[，,；;。：:]")
_FACE_DIR = re.compile(r"(?:脸|面)朝(?:着)?画面(?P<lr>[左右])")
_FACE_PART = re.compile(r"(?P<lr>[左右])(?P<part>耳垂|耳朵|耳|眉尾|眉毛|眉|颧骨|脸颊|半边脸|额角|眼角|眼睛|嘴角)")
_SPEAK = re.compile(r"说(?!明)|开口|喊|嚷|吼|骂|埋怨|嘀咕|念叨|问道|回答|急急地说|低声说|压着嗓子")
_NOT_SPEAK = re.compile(r"没有说话|没说话|不说话|没有任何人声|没有开口|还没有开口|还没开口|没接话|内心独白")
_LOW_BODY = re.compile(r"脚指头|脚趾|脚尖|脚踝|脚(?!步声)|腿|膝盖?|鞋|蹲下|跺")
_CHEST_CUT = re.compile(r"画框下沿切在(?:胸口|胸前|锁骨|下巴|肩)|^特写|^近景")


def camera_side(s: dict, e: "Episode") -> tuple[str, str, str] | None:
    """camera 字段写的「机位在谁的哪一侧」：返回 (人物 id, 'L'/'R', '前'/'后'/'')。
    「从他右前方」「从伯劳左侧」「在技术员右边」都认；「他/她」指画面里唯一露脸的人。认不出返回 None。
    规则：机位在人物右侧（含右前、右后），人物身子朝画面右；在左侧就朝画面左。"""
    m = _CAM_SIDE.search(s.get("camera", ""))
    if not m:
        return None
    who = m.group("who")
    on_screen = s["characters"] + s["extras"]
    if who in ("他", "她"):
        cand = s["faces"] or on_screen
        cid = cand[0] if len(cand) == 1 else None
    else:
        cid = next((c for c in on_screen if e.speaker_name(c) == who or who in e.speaker_name(c)), None)
    if not cid:
        return None
    return cid, ("L" if m.group("lr") == "左" else "R"), m.group("fb") or ""


def _clauses_about(text: str, name: str, alone: bool) -> list[str]:
    """keyframe 里说的是这个人的那些分句：画面只有他一个人时全部算；多人时取提到他名字的整句（到句号/分号为止）。"""
    if alone:
        return [text]
    return [seg for seg in re.split(r"[；;。]", text) if name in seg]


def lint_staging(e: "Episode", s: dict, w: str) -> None:
    """第 1、3、4、5、8、9、10 类（见 docs/漫剧剧本规则.md「导演修稿常见错误」）。"""
    kf, mo, vis, cam = s["keyframe"], s["motion"], s.get("visual", ""), s["camera"]
    mirror = "映像特写" in cam
    side = camera_side(s, e)
    # 1. 机位在人物哪一侧 ↔ 脸朝画面哪边
    if side and not mirror:
        cid, lr, fb = side
        name = e.speaker_name(cid)
        alone = len(s["characters"] + s["extras"]) == 1
        for seg in _clauses_about(kf, name, alone):
            for m in _FACE_DIR.finditer(seg):
                if (m.group("lr") == "右") != (lr == "R"):
                    e.warn(w, f"机位在{name}{'右' if lr == 'R' else '左'}{fb}侧，keyframe 却写他「{m.group(0)}」："
                              f"机位在人物右侧，他就朝画面右；在左侧就朝画面左（导演修稿错误类型 1）")
                    break
    # 3. 机位看不到写的那一侧五官
    if side and not mirror and side[2] != "后":
        cid, lr, _ = side
        far = "左" if lr == "R" else "右"
        for seg in _CLAUSES.split(kf):
            if re.search(r"另一侧|远的那只|看不见|看不到|画框外|不入画", seg):
                continue
            m = next((m for m in _FACE_PART.finditer(seg) if m.group("lr") == far), None)
            if m:
                e.warn(w, f"机位在{e.speaker_name(cid)}{'右' if lr == 'R' else '左'}侧，keyframe 写了「{m.group(0)}」，"
                          f"那一侧背着镜头、看不见；删掉交给角色卡，或换机位（导演修稿错误类型 3）")
                break
    # 4. 画面里的文字、读数
    for field, text in (("keyframe", kf), ("motion", mo), ("visual", vis)):
        for seg in _CLAUSES.split(text):
            m = re.search(r"代码|数字|倒计时|报错|字样|写着|招牌|标语|读数|进度条|一行行字|弹窗", seg)
            if m and not re.search(r"没有|不入画|看不清|看不出|不要|无", seg):
                e.warn(w, f"{field} 里写了「{m.group(0)}」：画面里的文字和读数会被画出来、而且是乱码；"
                          "改成模糊的光块、光条，或让屏幕不入画（规则 11，导演修稿错误类型 4）")
                break
        else:
            continue
        break
    # 5. 画中画：倒影、镜子、屏中屏
    if not mirror:
        m = re.search(r"(?:映出|映着|倒影|倒映|镜中|镜子里|冰面?里|冰上映|冰面上映|屏幕里|屏幕上|监视器[^，。；]{0,8}画面|画格里|格画面里)"
                      r"[^。；]{0,16}?(?:脸|人影|身影|黑影|人|自己)", kf + "。" + mo)
        if m and not re.search(r"没有人|看不到人|没有任何人|光在|照在|照亮|打在|映在(?:他|她)", m.group(0)):
            e.warn(w, f"「{m.group(0)}」是画面里再画一个画面（倒影、镜子、屏中屏），导演 agent 按致命处理："
                      "拆成 camera 写「映像特写」的一镜加本人反应一镜，或让映像不入画（导演修稿错误类型 5）")
    # 8. 台词实际占的节拍
    spoken = [l for l in s["lines"] if l["type"] in ("dialogue", "shout", "os")]
    if spoken and e.layer != "skeleton":
        beats = list(re.finditer(r"第\s*(\d+(?:\.\d+)?)\s*[–\-~到至]\s*(\d+(?:\.\d+)?)\s*秒(.*?)(?=第\s*\d+(?:\.\d+)?\s*[–\-~到至]|$)", mo))
        talk = sum(float(b.group(2)) - float(b.group(1)) for b in beats
                   if _SPEAK.search(b.group(3)) and not _NOT_SPEAK.search(b.group(3)))
        chars = sum(clean_len(l["text"]) for l in spoken if l["type"] != "os")
        if talk and chars and chars / talk > 5.5:
            e.warn(w, f"motion 里开口说话的节拍一共 {talk:g} 秒，要说 {chars} 字，每秒 {chars / talk:.1f} 字："
                      "台词按 silence 算出来的窗口铺进节拍，不要挤在一拍里（导演修稿错误类型 8）")
    # 9. 整镜没有人声，silence 要写满
    if e.layer != "skeleton" and not [l for l in s["lines"] if l["type"] != "narration"] and s["seconds"] \
            and s["silence"] < s["seconds"] and not re.search(r"哼|哭|笑出声|叫声|惨叫", mo):  # 哼歌、哭也是人声
        kind ="只有旁白" if s["lines"] else "没有台词"
        e.warn(w, f"这一镜{kind}，画面里没有人声，silence 写满 0-{s['seconds']:g}，motion 开头写「没有任何人声和内心独白」"
                  "（规则「旁白镜的 silence 写满」，导演修稿错误类型 9）")
    # 10. 景别装不下写的动作
    if _CHEST_CUT.search(kf) or re.match(r"(?:特写|近景)", cam):
        legs_in_frame = any(_LOW_BODY.search(seg) and not re.search(r"看不到|看不见|出了画|画框外|画外", seg)
                            for seg in _CLAUSES.split(kf))
        if not _LOW_BODY.search(cam) and not legs_in_frame:  # 拍的就是腿脚，或 keyframe 里腿脚本来就入画，不算
            for seg in _CLAUSES.split(mo):
                m = _LOW_BODY.search(seg)
                if m and not re.search(r"画外|画框外|看不到|声", seg):
                    e.warn(w, f"近景/特写（画框切在胸口一带），motion 却写了「{m.group(0)}」的动作：脚和腿不在画面里，"
                              "模型会自己拉远；改成画面里看得见的动作（导演修稿错误类型 10）")
                    break


def is_cold_open(s: dict) -> bool:
    """冷开场（闪前）：link 写「开场 | 冷开场…」。keyframe 只写画面，不写「冷开场」字样。"""
    return "冷开场" in s["link"]


def is_slowmo(s: dict) -> bool:
    """motion 明写要慢动作（「子弹时间」「全程极慢的慢动作」），排除「没有慢动作」这类否定句。"""
    return any(re.search(r"慢动作|子弹时间", c) and not re.search(r"没有|不要|不是|无|no", c)
               for c in re.split(r"[，,；;。]", s["motion"]))


# 规则 28–32：镜头衔接（用户 2026-12-04：上下镜不连贯，观众一脸懵）
LINK_TYPES = ("开场", "视线", "动作", "反应", "物件", "声音", "建立", "转场")
_MEMORY_RE = re.compile(r"记忆|回忆|回想|梦境|梦里|梦中")


def place_of(s: dict) -> str:
    """地点的主体：去掉括号注释，取第一个逗号前（「黑松岭活墓，墓门内侧」→「黑松岭活墓」）。"""
    loc = re.sub(r"[（(][^）)]*[）)]", "", s["location"])
    return re.split(r"[，,、]", loc)[0].strip()


def is_memory(s: dict) -> bool:
    return bool(_MEMORY_RE.search(s["location"]))


def lint_links(e: Episode) -> None:
    shots = e.shots
    if not shots:
        return
    if not any(s["link"] for s in shots):
        e.warn("全集", "没写 link（每镜靠什么接上一镜，规则 28）；2026-12-04 起新写的集每镜都要写")
    else:
        for i, s in enumerate(shots):
            w = s["id"]
            if not s["link"]:
                e.err(w, "缺 link：写这一镜靠什么接上一镜，「类型 | 接的是什么」（规则 28）")
                continue
            typ, _, note = (x.strip() for x in s["link"].partition("|"))
            if typ not in LINK_TYPES:
                e.err(w, f"link 类型「{typ}」不对，只能是 {' / '.join(LINK_TYPES)}")
                continue
            if not note:
                e.warn(w, "link 没写接的是什么（如「上一镜周拾扭头看右边的石门，这一镜给石门」）")
            if i == 0:
                continue
            p = shots[i - 1]
            if is_memory(p) != is_memory(s):
                if typ not in ("转场", "物件", "声音"):
                    e.err(w, f"这里{'进' if is_memory(s) else '出'}回忆，link 是「{typ}」：进出回忆要用转场、物件或声音接，"
                             "只靠字幕和色调不算衔接（规则 29）")
            elif place_of(p) != place_of(s) and typ in ("视线", "动作", "反应"):
                e.warn(w, f"地点从「{place_of(p)}」换到「{place_of(s)}」，link 却是「{typ}」：换地点要用建立、物件或声音（规则 28）")
    # 回忆段数、时空切换次数、只待一镜的时空（冷开场和转场镜不算）
    runs, n_mem = [], sum(1 for i, s in enumerate(shots) if is_memory(s) and (i == 0 or not is_memory(shots[i - 1])))
    if n_mem > 2:
        e.warn("全集", f"回忆分成了 {n_mem} 段，一集最多两段，每段连续讲完、不和现在时穿插（规则 29）")
    key = lambda s: (place_of(s), s["time"].split("，")[0].strip(), is_memory(s))
    for s in shots:
        if is_cold_open(s) or s["link"].startswith("转场"):
            continue
        if runs and runs[-1][0] == key(s):
            runs[-1][1].append(s["id"])
        else:
            runs.append((key(s), [s["id"]]))
    if len(runs) - 1 > 6:
        e.warn("全集", f"时空切换 {len(runs) - 1} 次（地点或时间变了就算），不超过 6 次；观众每次都要重新认一遍（规则 32）")
    lonely = [r[1][0] for r in runs if len(r[1]) == 1]
    if not e.anthology and len(runs) > 1 and lonely:
        e.warn("全集", f"这些镜头的时空只待了一镜就走：{'、'.join(lonely)}；尽量连续 2–3 镜讲完再换（规则 32）")


def lint_onscreen_names(e: Episode) -> None:
    """keyframe 写了「画面中只有/有 X、Y 和 Z」，X、Y、Z 都要在 characters（或 extras）里，
    不然挂不上角色卡、外观也不会补，人会被画错或干脆不画（第 5 集 S16 傀儡，2026-12-07）。"""
    for s in e.shots:
        listed = set(s["characters"] + s["extras"])
        for m in re.finditer(r"画面中(?:只有|有)([^。；;]+)", s["keyframe"]):
            for name in re.split(r"[、,，]|和|与|及", m.group(1)):
                name = name.strip()
                c = e.speaker(name) if name else None
                if c and c["id"] not in listed:
                    e.err(s["id"], f"keyframe 写了画面中有「{name}」，但 characters 里没有他："
                                   "加进 characters（挂角色卡、补外观），或者从画面里拿掉")
                    listed.add(c["id"])
        # 「画面中只有」名单本身也会漏人：keyframe 里写到的圣经角色，除了看向/朝着他、他在画外这类说法，都要在 characters 里
        offscreen = re.compile(r"看向|看着|望向|朝向|朝着|所在|方向|画外|侧外|画面外|画框外|镜头外|不在|没有|还没|离开|出画")
        for clause in re.split(r"[，,；;。]", s["keyframe"]):
            if offscreen.search(clause):
                continue
            for c in e.bible.chars.values():
                if c["id"] not in listed and any(len(a) >= 2 and a in clause for a in c["aliases"]):
                    e.warn(s["id"], f"keyframe 写到了「{c['name']}」（{clause.strip()[:20]}…），但 characters 里没有他："
                                    "在画面里就加进 characters，不在就写清他在画外")
                    listed.add(c["id"])


_NEG = re.compile(r"没有|没|不|别|无")
_PAIN = re.compile(r"剧痛|重伤|痛得|疼得|中弹|中枪|倒飞|惨叫")
_SMILE = re.compile(r"干笑|苦笑|冷笑|笑了一声|嘴角扯出|咧嘴笑|笑出声")
_SPIN = re.compile(r"转了?一圈|旋身[^。；，]{0,4}一圈|转个圈|原地转圈|原地打转")
_FAKE_VOICE = re.compile(r"说话声|人声|嘴唇动|张了张嘴|喃喃|嘟囔|低语|自言自语")
_ENTRY = re.compile(r"刚[^。；，]{0,10}?(飞进|射进|冲进|闯进|钻进|穿过|破窗)")
_ONGOING = re.compile(r"一寸一寸|继续往下|继续下落|越落越低|越来越低|不停地往下")
# 靠光线藏脸的写法（检查 12）和真正挡住脸的写法
_LIGHT_HIDE = re.compile(r"剪影|背光|逆光|暗处|阴影里|阴影中|黑暗里|黑暗中|一片黑|只看得见轮廓|只看得到轮廓|只剩轮廓")
_GEOM_HIDE = re.compile(r"背对|背影|出画|画框外|画外|切掉|切在|挡住|遮住|挡着|遮着|帘子后|门后|只拍到|只看得到帽顶|只看得见帽顶|帽顶和肩")
_ONGOING_END = re.compile(r"没有(关上|落到|合上|关死)|落到[^。；，]{0,6}(高|处)|停在|为止|关上|落地|合拢|撑住|抵住|扛住|卡住")


def lint_literal(e: Episode) -> None:
    """视频模型逐字照做：人读得懂的说法，模型会原样演出来（某部剧第1集返工，用户 2026-12-07，规则 11j）。"""
    shots = e.shots
    for i, s in enumerate(shots):
        w = s["id"]
        mo, kf = s["motion"], s["keyframe"]
        clauses = [c for c in re.split(r"[，,；;。：:]", mo) if c]
        # 1. 受伤/剧痛的镜头写了笑：会真的笑出来（第1集 S15「干笑」「苦笑」）
        if _PAIN.search(kf + mo + s.get("expression", "")):
            for c in clauses:
                m = _SMILE.search(c)
                if m and not _NEG.search(c):
                    e.warn(w, f"剧痛的镜头里写了「{m.group(0)}」：模型会让他真的笑出来；要表达看穿、自嘲，写眼神变化，并写「全程不笑」（规则 11j）")
                    break
        # 2. 转一圈：出来是原地转圈（第1集 S12「旋身腾起一圈」）
        for c in clauses:
            m = _SPIN.search(c)
            if m and not _NEG.search(c):
                e.warn(w, f"motion 里有「{m.group(0)}」：会拍成原地转圈；闪避写有方向的位移（扑、滚、撤步、侧仰）（规则 11j）")
                break
        # 3. 不开口的镜头写了说话声、嘴唇动：模型会替画面里的人配音（第1集 S36 铁头念自己名字）
        if not any(l["type"] in ("dialogue", "shout") for l in s["lines"]) and (s["characters"] or s["extras"]):
            for c in clauses:
                m = _FAKE_VOICE.search(c)
                if m and not _NEG.search(c):
                    e.warn(w, f"这一镜没人开口，motion 却写了「{m.group(0)}」：模型会让画面里的人张嘴说话；"
                              "写「一个字也不说、嘴一直闭着」，音效里不放人声（规则 11j）")
                    break
        # 4. 多人镜头 keyframe 里自己写了外貌：转换器还会在「画面中每个人的外观」里补一遍，写两遍会画出两个人（第2集 S07 两个钱五）
        if len(s["characters"]) + len(s["extras"]) >= 2:
            for cid in s["characters"]:
                c = e.bible.chars.get(cid)
                short = e.bible.short(c["name"]) if c else ""
                segs = {x.strip() for x in re.split(r"[、，,；;。]", short or "") if len(x.strip()) >= 4}
                hits = [x for x in segs if x in kf]
                if len(hits) >= 2:
                    e.warn(w, f"keyframe 里自己写了{c['name']}的外貌（{'、'.join(sorted(hits)[:3])}）："
                              "多人镜头转换时还会再补一遍外观，写两遍容易画出两个他；keyframe 里只写站位、动作和表情（规则 11j）")
        # 5. 持续变化的机关没写本镜停在哪：模型会一路演到底（第1集 S32 门直接关死，S34 还要从门下爬进去）
        m = _ONGOING.search(mo)
        if m and re.search(r"门|石板|闸|机关", mo) and not _ONGOING_END.search(mo):
            e.warn(w, f"motion 写了「{m.group(0)}」，但没写本镜结束时停在哪一步：模型会一路演到底；写明「落到半人高，整镜都没有关上」这类终点（规则 11j）")
        # 6. motion 写到门，第一帧却没有门：模型会凭空拍出门（第1集 S26「朝门口跑」）
        if re.search(r"门口|门洞|出门|门外", mo) and "门" not in kf:
            e.warn(w, "motion 写到了门，第一帧里却没有门：模型会凭空拍出一扇门；不想拍门就写「从画面右/左侧出画，看不到门洞」（规则 11j、20）")
        # 8. 露脸的镜头首帧没写景别：出图默认全身远景、几个人朝镜头站一排（第4集 14 镜全是这样）
        if e.layer != "skeleton" and s["faces"] and not re.search(r"特写|近景|中景|全景|远景|胸部以上|腰部以上|半身|画框(上|下)沿切在", kf):
            e.warn(w, "keyframe 没写景别（近景/腰部以上/画框下沿切在哪）：出图会画成全身远景、人站成一排、脸很小（规则 11h、11j）")
        # 9. 三人以上露脸：三视图参考会被复制，画出第二个同一个人（第7集 S01 两个铁头、第8集 S08 两个周拾）
        n_people = len(s["characters"]) + len(s["extras"])
        if n_people >= 3 and len(s["faces"]) >= 2:
            e.warn(w, f"画面里 {n_people} 个人（{len(s['faces'])} 个露脸）：三视图参考会被复制，容易画出重复的人、脸也小；"
                      "拆镜，或让一人背对/在画外（规则 9a、11j）")
        # 10. 画外有人说话、画面里有人露脸：模型把画外的声音对到露脸的人嘴上（第3集 S06 赵泥鳅画外喊「别砸」，周拾全程对口型）
        on_screen = set(s["characters"] + s["extras"])
        off = [e.speaker_name(l["character"]) for l in s["lines"]
               if l["type"] in ("dialogue", "shout") and l["character"] not in on_screen]
        if off and s["faces"]:
            e.warn(w, f"{'、'.join(dict.fromkeys(off))}在画外说话，画面里却有人露脸：模型会让露脸的人替他对口型；"
                      "让画面里的人背对镜头、嘴不在画面里，或把说话的人拍进来（规则 11j）")
        # 12. 靠光线藏脸（暗处、背光、剪影、帽檐下一片黑）：出图模型照样把脸画亮，没挂卡的脸就是它自己编的
        #     （2026-12-14 用户定：不能相信模型的光线；只认背对、出画、画框切掉、被东西挡住、俯拍只见帽顶）
        if [c for c in s["characters"] + s["extras"] if c not in s["faces"]]:
            for clause in re.split(r"[；;。]", kf + "。" + mo):
                if _LIGHT_HIDE.search(clause) and re.search(r"脸|剪影|轮廓|看不清|看不见|看不到", clause) and re.search(r"脸|人影|身影|男人|女人|他|她|人|剪影", clause) and not _GEOM_HIDE.search(clause):
                    e.warn(w, f"靠光线藏脸（「{clause.strip()[:40]}」）：出图模型照样会把脸画亮，又没挂角色卡，脸是它编的。"
                              "要么把这人写进 faces 挂卡，要么改成背对镜头、出画、画框切掉头、被门帘/东西挡住（规则 7d-2）")
                    break
        # 11. 多人同框，keyframe 里没用名字写出某人的位置（写成「一个年轻人」「瘦高个」）：转换时外观列表标不上位置，
        #     模型把排在前面那人的衣服套到最显眼的人身上，画出两个他（2026-12-14 用户反馈：主角站着躺着各一个）
        if n_people >= 2:
            people = s["characters"] + s["extras"]
            pos = shot_positions(kf, {c: e.speaker_name(c) for c in people})
            lost = [e.speaker_name(c) for c in people if c not in pos]
            if lost:
                e.warn(w, f"多人同框，keyframe 里没用名字写出{'、'.join(lost)}在画面哪个位置（同一句里要有名字和「画面左边/中下方」这类位置词）："
                          "外观列表标不上位置，模型会把衣服配错、画出两个同一个人；画面里看不清脸也照样写名字（规则 9）")
        # 7. 上一镜已经演完的进场，这一镜首帧又写「刚……进来」：同一个动作会演两次（第1集 S09→S10 子弹飞进来两次）
        m = _ENTRY.search(kf)
        if m and i > 0 and re.search(r"穿过|穿进|破窗|飞进|射进|冲进|闯进|钻进|撞碎|碎裂", shots[i - 1]["motion"]):
            e.warn(w, f"keyframe 写「{m.group(0)}」，上一镜 {shots[i - 1]['id']} 已经演过这个动作：首帧要接在上一镜的结果之后，不要再演一遍（规则 11j）")


def _synopsis_hook(e: Episode) -> str:
    """本集梗概里的「结尾钩子」一段（连续剧的分集梗概、单元剧的点子.md，格式同 web/series_routes.parse_synopsis）。"""
    files = sorted(p for p in e.dir.glob("*分集梗概*.md") if ".bak" not in p.name)
    if (e.dir / "点子.md").exists():
        files.append(e.dir / "点子.md")
    for f in files:
        parts = re.split(r"(?m)^###\s*第\s*(\d+)\s*集.*$", f.read_text(encoding="utf-8"))
        for i in range(1, len(parts) - 1, 2):
            if int(parts[i]) == e.ep:
                m = re.search(r"\*\*结尾钩子\*\*\s*[:：]\s*(.+)", parts[i + 1])
                return m.group(1) if m else ""
    return ""


def lint_hook_is_last(e: Episode) -> None:
    """最后一镜必须落在结尾钩子上，钩子之后不能再有镜头（提示词谱【节奏】）。
    按钩子里引号中的台词找它落在哪一镜；梗概的钩子没有台词、或镜头稿改写了说法时查不到，就不报。
    第 4、5 集网页 AI 都在钩子后面多写了一两镜（2026-12-07）。"""
    hook = _synopsis_hook(e)
    if not hook or not e.shots:
        return
    # 梗概常写结巴（「它……它是冲着」），镜头稿会顺掉，所以用引号里任意连续 5 个字来比对
    quotes = [clean_len_text(q) for q in re.findall(r"「([^」]+)」", hook)]
    keys = {q[i:i + 5] for q in quotes if len(q) >= 5 for i in range(len(q) - 4)}
    hit = None
    for i, s in enumerate(e.shots):
        said = clean_len_text("".join(l["text"] for l in s["lines"]))
        if any(k in said for k in keys):
            hit = i
    if hit is not None and hit < len(e.shots) - 1:
        rest = "、".join(s["id"] for s in e.shots[hit + 1:])
        e.err(e.shots[hit]["id"], f"梗概的结尾钩子落在这一镜，后面还有 {rest}：钩子之后不能再有镜头，删掉或挪到钩子之前")


def clean_len_text(t: str) -> str:
    """去掉标点、空白和省略号，只留字，用来做台词的模糊比对。"""
    return re.sub(r"[\W_]+", "", t)


def lint(e: Episode) -> None:
    """规则来源：docs/漫剧剧本规则.md 与提示词谱；结果写进 e.errors / e.warnings。"""
    os_only = {c["id"] for c in (e.bible.char(n) for n in e.cfg.get("os_only", [])) if c}
    ids = [s["id"] for s in e.shots]
    if ids != [f"S{i:02d}" for i in range(1, len(ids) + 1)]:
        e.err("镜号", f"要从 S01 起连续编号，现在是 {', '.join(ids)}")
    for bad in e.cfg.get("banned_words", []):
        if bad in str(e.header.get("title", "")):
            e.err("标题", f"标题里有禁用词「{bad}」（圣经制作参数）")
    lint_onscreen_names(e)
    lint_hook_is_last(e)
    rec = recurring_temp_people(e.dir, e.bible)
    for n in e.extras:
        if n in rec:
            e.warn("集头", "extras " + recurring_hint(n, rec[n]))
    lint_literal(e)
    shouts = {}
    for s in e.shots:
        w = s["id"]

        def agnes_err(where, msg, s=s):
            """Agnes 专属规则（规则分级索引里标 [模型:agnes] 的）：别的模型的镜头降成警告并注明待验证。"""
            if VR.family(s["model"]) == "agnes":
                e.err(where, msg)
            else:
                e.warn(where, msg + AGNES_NOTE.format(m=s["model"]))

        def agnes_warn(where, msg, s=s):
            e.warn(where, msg + ("" if VR.family(s["model"]) == "agnes" else AGNES_NOTE.format(m=s["model"])))
        on_screen = s["characters"] + s["extras"]
        hidden = [c for c in on_screen if c not in s["faces"]]
        if e.layer != "skeleton":
            lint_staging(e, s, w)
        chase = "追尾" in s["camera"]
        if chase:  # 规则 20f：追尾机位是 7d 的例外，只给没有台词的纯动作短镜
            if any(l["character"] in on_screen for l in s["lines"]):
                e.err(w, "追尾机位只用在画面里没人开口、也没有画面人物 OS 的纯动作镜（规则 20f）")
            if "看不到他的脸" not in s["motion"] and "看不到她的脸" not in s["motion"]:
                e.warn(w, "追尾机位：motion 末尾要写「他始终背对镜头，整个镜头里看不到他的脸」（规则 20f）")
            e.warn(w, "追尾机位还没验证过（规则 20f），出完把结果补进验证记录表")
        elif hidden and CAMERA_MOVES.search(s["camera"]):
            names = "、".join(e.speaker_name(c) for c in hidden)
            agnes_err(w, f"{names} 第一帧看不清脸，camera 只能写固定机位或主观视角（现在：{s['camera']}）")
        moves = set(CAMERA_MOVE_WORDS.findall(s["camera"]))
        if len(moves) >= 2:
            e.warn(w, f"camera 里有 {len(moves)} 种运镜（{'、'.join(sorted(moves))}）：一镜只用一种，要换就拆镜（外部参考 C6，待验证）")
        for bad in BANNED_CAMERA_WORDS:
            for field in ("camera", "keyframe", "motion"):
                if bad.lower() in s[field].lower():
                    e.err(w, f"{field} 里有「{bad}」（规则 20f：变速会真的放慢，「3A/游戏」会带偏画风、画出界面）")
        for bad in BANNED_MOTION:
            if bad in s["motion"]:
                e.err(w, f"motion 里有「{bad}」")
        for field in ("keyframe", "motion"):
            m = EDIT_DIRECTIVE.search(s[field])
            if m:
                e.err(w, f"{field} 里有「{m.group(0)}」：每镜都单独出分镜和视频，提示词只写本镜画面，"
                         "不引用别的镜号、不写剪辑指令（冷开场也要自己写完整，规则 20-1）")
        for field in ("keyframe", "motion", "visual"):
            m = STYLE_WORDS.search(s[field])
            if m:
                e.err(w, f"{field} 里有画风词「{m.group(0)}」：画风只由圣经「画风」对应的预设决定，剧本里不写")
        if is_slowmo(s) and any(l["type"] != "narration" for l in s["lines"]):
            e.err(w, "慢动作镜头里不能有人说话或 OS（人声会被一起拖慢），旁白可以")
        # 圣经「禁用词」（如广电整治的题材词：穿越、重生、逆袭……）：台词、画面、动作里一律不许出现
        for bad in e.cfg.get("banned_words", []):
            for field, text in [("台词", " ".join(l["text"] for l in s["lines"])), ("keyframe", s["keyframe"]),
                                ("motion", s["motion"]), ("visual", s["visual"])]:
                if bad in text:
                    e.err(w, f"{field} 里有禁用词「{bad}」（圣经制作参数），换成笼统的说法")
        motion_body = s["motion"].replace(MOTION_TAIL, "").replace(SLOWMO_TAIL, "")
        # 门槛 25 → 18（用户 2026-12-07）：已出片的第 3 集每镜 17–22 字，25 从没达到过，满屏警告把真问题淹了；
        # 只抓真正空的镜头。显示保留一位小数，免得出现「每秒 25 字，少于 25」
        if e.layer != "skeleton" and s["seconds"] and clean_len(motion_body) / s["seconds"] < 18:
            agnes_warn(w, f"motion 每秒 {clean_len(motion_body) / s['seconds']:.1f} 字，少于 18（动作写得太空，补动作细节，不要加台词）")
        # Seedance 一族（规则 12s，待验证）：按阶段写、全镜不超过 150 字；只对 seedance 镜头报，Agnes 镜头不受影响
        if e.layer != "skeleton" and VR.family(s["model"]) == "seedance" and clean_len(motion_body) > 150:
            e.warn(w, f"motion {clean_len(motion_body)} 字，Seedance 建议按阶段写、全镜不超过 150 字（规则 12s，待验证）")
        if s["motion"] and not re.search(r"第\s*0\s*[–\-~到至]\s*\d", s["motion"]):
            e.warn(w, "motion 没有「第0–2秒」式节拍")
        if s["faces"] and far_framing(s):
            agnes_warn(w, f"露脸的镜头景别太远（{far_framing(s)}），脸占画面小，出片会糊；改腰部或胸部以上，必须看全身的动作才保留（规则 11h）")
        if s["faces"] and not s.get("expression") and re.search(r"中弹|中枪|重伤|剧痛|倒飞|惨叫|尖叫|砸在|撞在", s["keyframe"] + s["motion"]):
            e.warn(w, "有受伤/惊吓动作但没写 expression（表情要单独写成看得见的肌肉动作，否则会画成面无表情）")
        if s["silence"] and "没有任何人声" not in s["motion"]:
            e.warn(w, "有 silence 窗口，但 motion 里没写「没有任何人声和内心独白，只有音效」")
        # 台词
        talk_sec = s["seconds"] - s["silence"]
        spoken = [l for l in s["lines"] if l["type"] != "narration"]  # 旁白剪辑时叠在原声上，不占画面里的说话时间
        total = sum(clean_len(l["text"]) for l in spoken)
        narr = sum(clean_len(l["text"]) for l in s["lines"] if l["type"] == "narration")
        if narr and narr / 4.0 > s["seconds"] * 1.5:
            e.warn(w, f"旁白 {narr} 字，约 {narr / 4.0:.0f} 秒，超过这一镜的一镜半（规则 1：一句旁白不超过一镜半）")
        if VR.family(s["model"]) == "seedance" and len(spoken) > 2:  # 规则 2s（待验证）
            e.warn(w, f"这一镜 {len(spoken)} 句台词，Seedance 建议每镜一两句短句，长独白口型容易对不上（规则 2s，待验证）")
        if spoken and talk_sec > 0:
            rate = total / talk_sec
            if rate > 5.5:
                agnes_err(w, f"台词 {total} 字 / {talk_sec:g} 秒 = 每秒 {rate:.1f} 字，超过 5.5")
            elif rate < 4.0 and not is_cold_open(s):  # 冷开场要给画面留气口，不查下限
                # 用户 2026-12-07：AI 照「台词太少」去凑字会灌水、甚至写出后面的剧情，提示里直接说怎么改
                fix = ("缩短这一镜的秒数，不要往台词里加字" if s["seconds"] > 4 else
                       "已经是最短的 4 秒，短反应镜可以不管，不要往台词里加字")
                agnes_warn(w, f"台词每秒 {rate:.1f} 字，低于 4.0（画面会空等）：{fix}")
        # 规则 6d：同一个人同一镜里既开口又有 OS，模型会让他把 OS 也张嘴说出来
        for cid in {l["character"] for l in s["lines"] if l["type"] == "os"}:
            if any(l["character"] == cid and l["type"] != "os" for l in s["lines"]):
                agnes_err(w, f"{e.speaker_name(cid)} 在这一镜里既开口说话又有 OS，OS 会被张嘴说出来（规则 6d）；"
                         "OS 只放在他整镜都不开口的镜头里")
        prev = None
        for l in s["lines"]:
            where = f"{w} 第{l['_line']}行"
            if l["type"] == "os" and os_only and l["character"] not in os_only:
                e.err(where, f"OS 只属于 {'、'.join(e.cfg['os_only'])}，{l['name']} 只能用对白")
            if l["type"] == "os" and prev and prev["character"] != l["character"]:
                agnes_err(where, f"OS 紧跟在 {prev['name']} 的台词后面，容易串台（规则 6c）")
            if l["type"] in ("dialogue", "shout") and l["character"] in on_screen \
                    and l["character"] not in s["faces"]:
                agnes_err(where, f"{l['name']} 在画面里说话，但不在 faces 里（说话的人第一帧必须露脸，规则 7d）")
            for o in ONOMATOPOEIA:
                if o in l["text"]:
                    e.warn(where, f"台词里有象声词「{o}」，声音写进 motion")
            for q in question_without_mark(l["text"]):
                e.warn(where, f"「{q}」像问句，但没用问号：视频会念成陈述句，写成「……吗？」（规则 6e）")
            if l["type"] == "shout":
                k = re.sub(r"[\W_]", "", l["text"])
                if k in shouts:
                    e.err(where, f"shout「{l['text']}」和 {shouts[k]} 重复")
                shouts.setdefault(k, w)
            prev = l
        blob = s["keyframe"] + s["motion"] + s["visual"] + "".join(l["text"] for l in s["lines"])
        if e.anthology:
            # 单元剧：各集互相独立，不引用别的集；location 尽量用固定场景
            m = CROSS_EPISODE.search(blob)
            if m:
                e.warn(w, f"出现「{m.group(0)}」：单元剧各集互相独立，不要引用别的集")
            if e.bible.scenes and not e.bible.scene_for(s["location"]):
                e.warn(w, f"location「{s['location']}」不在圣经固定场景表里（新场景可以用；反复出现的建议写进圣经）")
        else:
            # 专有名词
            for term, first in e.bible.terms.items():
                if term in blob and e.ep < first:
                    e.err(w, f"专有名词「{term}」第 {first} 集才能出现")
        # 提到了道具却没列
        carried = "".join(e.bible.chars[c]["visual"] for c in s["characters"])  # 定妆里自带的随身物（如破布袋）不算漏写
        # 揣着、别在腰后、看不见的不算：这种镜头挂了道具卡，模型会把它画到手上或摆在画面里（规则 20a）
        hidden_clause = re.compile(r"揣|别在|看不见|收在|收进|塞进|藏在|没有")
        visible_text = "；".join(c for c in re.split(r"[，,；;。、]", s["keyframe"] + "；" + s["motion"])
                                if not hidden_clause.search(c))
        # 参考图名额已满（角色卡 + 场景卡 + 已列道具 ≥ 4）时，照规则 9a 从 items 拿掉的道具不再报漏写，
        # 否则两条警告互相打架：加进去报超 4 张，拿掉又报没写进 items（第 4 集，2026-12-07）
        _cards = _card_ids(e.dir)
        _sc = e.bible.scene_for(s["location"])
        _slots = sum(1 for c in s["characters"] if c in _cards and c in s["faces"]) + len(s["items"]) + \
            (1 if _sc and e.bible.scene_ids.get(_sc[0]) in _cards else 0)
        for it in e.bible.items.values():
            if it["id"] not in s["items"] and not carried_in(e.bible, it, e.mark_ep, carried) \
                    and any(a in visible_text for a in it["aliases"]) \
                    and not (_slots >= 4 and it["id"] in _cards):
                e.warn(w, f"keyframe/motion 提到了「{it['name']}」，但没写进 items（不会挂道具卡和辨认标记）")
        # 道具归属：道具名里带着某个角色的名字或别名（「父亲烟袋」→ 周大夯），这个角色却不在镜头里
        for iid in s["items"]:
            it = e.bible.items[iid]
            for c in e.bible.chars.values():
                if c["id"] not in s["characters"] and any(len(a) >= 2 and a in it["name"] for a in c["aliases"]):
                    e.warn(w, f"道具「{it['name']}」看名字属于 {c['name']}，但 {c['name']} 不在这一镜；"
                              "别人手里相似的东西不要标成这件道具，只在文字里描述")
                    break
        # 参考图上限：有卡的角色 + 要挂卡的道具（定妆里自带的不挂）超过 4 张时，排在后面的挂不上
        cards = _card_ids(e.dir)
        # 只有露脸的人挂角色卡（与 build_script 的 ref_chars 一致，2026-12-14）
        face_chars = [c for c in s["characters"] if c in cards and c in s["faces"]]
        n_char = len(face_chars)
        ref_items = [i for i in s["items"] if i in cards and not carried_in(e.bible, e.bible.items[i], e.mark_ep, carried)]
        sc = e.bible.scene_for(s["location"])
        scene_card = [e.bible.scene_ids[sc[0]]] if sc and e.bible.scene_ids.get(sc[0]) in cards else []
        # 挂场景卡的镜头要写绝对朝向：转换器拿它和场景卡机位比，反方向时不挂或换反打卡（scene_card_for，2026-12-14 用户定）
        if scene_card and compass_of(s["camera"]) is None:
            e.warn(w, f"挂场景卡（{sc[0]}）的镜头，camera 没写绝对朝向（往北、朝西南……）：转换器判断不了是不是反方向拍，"
                      "会照挂场景卡，模型照搬卡的视角。按导演阐述的站位补一个方位")
        if scene_card and compass_of(e.bible.scene_card_camera.get(sc[0], "")) is None:
            e.warn(w, f"场景「{sc[0]}」的场景卡机位没写朝向，和镜头比不了方向：在圣经固定场景表「场景卡机位」里写上（往北平拍……）")
        if scene_card:  # 场景卡里本来就有的道具不再挂卡（与 build_script 一致）
            ref_items = [i for i in ref_items if not any(a in sc[1] for a in e.bible.items[i]["aliases"])]
        if n_char + len(scene_card) + len(ref_items) > 4:
            lost = (face_chars + scene_card + ref_items)[4:]
            scene_names = {v: k for k, v in e.bible.scene_ids.items()}
            names = "、".join(e.bible.chars[x]["name"] if x in e.bible.chars else
                             (scene_names[x] + "的场景卡") if x in scene_names else e.bible.items[x]["name"] for x in lost)
            e.warn(w, f"参考图会有 {n_char + len(scene_card) + len(ref_items)} 张，超过 4 张，挂不上：{names}。"
                      "不重要的道具从 items 去掉（文字里照样写），或者拆镜、让人在画外（规则 9a）")
    # 全集
    all_lines = [l for s in e.shots for l in s["lines"] if l["type"] != "narration"]
    n_narr = sum(1 for s in e.shots for l in s["lines"] if l["type"] == "narration")
    if n_narr > 3:
        e.warn("全集", f"旁白 {n_narr} 句，一集两三句（规则 1）")
    n_shout = sum(1 for l in all_lines if l["type"] == "shout")
    if all_lines and n_shout / len(all_lines) > 0.05:
        e.warn("全集", f"shout {n_shout}/{len(all_lines)} 条，超过 5%")
    total_sec = sum(s["seconds"] for s in e.shots)
    total_chars = sum(clean_len(l["text"]) for l in all_lines)
    # 规则 1c：内心戏 = OS + 画面里只有一个人时的自言自语；用户嫌多了像听书（2026-12-04）
    # 画面里只有一个人、但台词带「你」或喊了别人的名字，是对着画外的人说话（对手戏），不算
    # 别名也算（「拾儿」「易哥」是在喊人）；再加几个不属于任何角色的当面称呼
    names = {c["name"]: [c["name"], *c["aliases"]] for c in e.bible.chars.values()}
    names.update({x["name"]: [x["name"]] for x in e.extras.values()})
    ADDRESS = ("你", "您", "嫂子", "大哥", "兄弟", "婶子")

    def _addressed(l):
        me = e.speaker_name(l["character"])
        return any(a in l["text"] for a in ADDRESS) or any(
            n != me and len(a) > 1 and a in l["text"] for n, al in names.items() for a in al)
    inner = [f"{s['id']}{'(OS)' if l['type'] == 'os' else ''}" for s in e.shots for l in s["lines"]
             if l["type"] == "os" or (len(s["characters"] + s["extras"]) <= 1
                                      and l["character"] in s["characters"] + s["extras"]  # 画外有人喊他，是对手戏
                                      and not _addressed(l))]
    if len(inner) > 3:
        e.warn("全集", f"内心戏 {len(inner)} 句（OS 加单人自言自语：{'、'.join(inner)}），一集最多两三句，"
                       "改成对手戏或删掉（规则 1c）")
    lint_links(e)
    if e.anthology:
        # 单元剧：15–60 秒的短片；台词量由每镜每秒字数管，不设全集总字数
        if not 15 <= total_sec <= 60:
            e.warn("全集", f"总时长 {total_sec} 秒，单元剧目标 15–60")
        if not 2 <= len(e.shots) <= 8:
            e.warn("全集", f"{len(e.shots)} 个镜头，单元剧目标 2–8")
        return
    if not 100 <= total_sec <= 140:
        e.warn("全集", f"总时长 {total_sec} 秒，目标约 120")
    n_main = sum(1 for s in e.shots if not is_cold_open(s))  # 冷开场不算
    if not 14 <= n_main <= 20:
        e.warn("全集", f"{n_main} 个镜头（不算冷开场），目标 14–20")
    if not 300 <= total_chars <= 620:  # 2026-12-04 起动作镜可以没有台词（规则 1c），下限从 450 降到 300
        e.warn("全集", f"台词共 {total_chars} 字，目标约 300–560")


def profanity_count(e: Episode) -> int:
    words = e.cfg.get("profanity", [])
    return sum(l["text"].count(w) for s in e.shots for l in s["lines"] for w in words)


def stats(e: Episode) -> str:
    all_lines = [l for s in e.shots for l in s["lines"]]
    sec = sum(s["seconds"] for s in e.shots)
    # 旁白剪辑时叠、不占画面里的说话时间：字数和秒数都只算画面里的台词，否则旁白镜写满 silence 后每秒字数虚高
    chars = sum(clean_len(l["text"]) for l in all_lines if l["type"] != "narration")
    n_os = sum(1 for l in all_lines if l["type"] == "os")
    talk = sum(s["seconds"] - s["silence"] for s in e.shots if any(l["type"] != "narration" for l in s["lines"]))
    return (f"{len(e.shots)} 镜，{sec} 秒，台词 {chars} 字（有台词的镜头平均每秒 {chars / talk:.1f} 字）"
            if talk else f"{len(e.shots)} 镜，{sec} 秒，没有台词") + \
        (f"，OS {n_os}/{len(all_lines)} 条" if all_lines else "")


def print_report(e: Episode) -> None:
    print(f"第 {e.ep} 集：{stats(e)}")
    for m in e.errors:
        print(f"  ❌ {m}")
    for m in e.warnings:
        print(f"  ⚠️ {m}")
    if not e.errors and not e.warnings:
        print("  ✅ 没有问题")


# ============================================================
# convert
# ============================================================

def _card_ids(series_dir: pathlib.Path) -> set:
    """系列目录里已经有卡片的角色、道具和场景 ID。"""
    ids = set()
    for sub in ("characters", "items", "scenes"):
        mp = series_dir / sub / "manifest.json"
        if mp.exists():
            for k, v in json.loads(mp.read_text(encoding="utf-8")).items():
                if any(pathlib.Path(p).exists() for p in v.get("images", [])):
                    ids.add(k)
    return ids


def project_dir(e: Episode) -> pathlib.Path:
    suffix = f"_v-{e.variant}" if getattr(e, "variant", None) else ""  # 变体稿转成单独的项目，原项目不动
    return WORKSPACE_OUTPUT / f"{e.cfg['project_prefix']}_ep{e.ep:02d}{suffix}"


def _episode_card(e: Episode, cid: str) -> bool:
    """本集临时人物的卡（网页「生成角色卡」生成在本集项目 characters/ 里）。"""
    d = project_dir(e) / "characters"
    return (d / f"{cid}_sheet.png").exists() or (d / f"{cid}_full.png").exists()


# 朝向（场景卡挂不挂用）：「往北拍」「朝西南」「对着南墙」里的方位，北=0°，顺时针
_COMPASS = {"北": 0, "东北": 45, "东": 90, "东南": 135, "南": 180, "西南": 225, "西": 270, "西北": 315}


def compass_of(text: str) -> int | None:
    """镜头或场景卡机位文字里的拍摄朝向（度），没写返回 None。只认「往/朝/向/对着」后面紧跟的方位词。"""
    m = re.search(r"(?:往|朝|向|对着)(东北|东南|西北|西南|东|南|西|北)", text or "")
    return _COMPASS[m.group(1)] if m else None


def _angle(a: int, b: int) -> int:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def scene_card_for(b, name: str, camera: str, card_ids: set) -> tuple[str | None, str]:
    """这一镜挂哪张场景卡：(卡 ID 或 None, 原因)。2026-12-14 用户定：
    场景卡机位和镜头 camera 都写了朝向、两者相差 135° 以上（拍的是反方向）时不挂主卡——模型会照搬卡的视角，
    背景就画成了身后那面墙；有朝向对得上的反打卡（「场景反打卡」表）就换挂它。任何一边没写朝向照旧挂主卡。"""
    main = b.scene_ids.get(name)
    main = main if main in card_ids else None
    shot = compass_of(camera)
    card = compass_of(b.scene_card_camera.get(name, ""))
    if shot is None or card is None or _angle(shot, card) < 135:
        return main, ""
    rev = b.scene_reverse.get(name)
    rdir = compass_of(rev["camera"]) if rev else None
    if rev and rev["id"] in card_ids and rdir is not None and _angle(shot, rdir) <= 45:
        return rev["id"], "反打"
    return None, "镜头朝向和场景卡相反，不挂场景卡"


# 画面位置词（多人描述按位置分段用）：长的在前，「画面左下角」先于「画面左」
_POS_WORDS = ["画面左下角", "画面右下角", "画面左上角", "画面右上角", "画面中间偏左", "画面中间偏右", "画面左半边", "画面右半边",
              "画面左侧", "画面右侧", "画面左边", "画面右边", "画面正中", "画面中间", "画面中央", "画面上方", "画面下方",
              "画面深处", "画面前景", "前景"]


def shot_positions(kf: str, names: dict) -> dict:
    """keyframe 里每个人在画面的什么位置。按句（；。）找位置词，归给同一句里离它最近的人名（每人取第一次）；
    「朝/向/往画面左侧」说的是朝向不是位置，不算。找不到的人不出现在结果里。
    给多人描述分段用（2026-12-14 用户定：每段开头写位置加帽子、衣服颜色）。"""
    out = {}
    pat = re.compile("|".join(map(re.escape, _POS_WORDS)))
    for clause in re.split(r"[；;。]", kf):
        hits = [(m.start(), c) for c, n in names.items() if n for m in re.finditer(re.escape(n), clause)]
        if not hits:
            continue
        for m in pat.finditer(clause):
            if clause[max(0, m.start() - 1):m.start()] in ("朝", "向", "往") or clause[max(0, m.start() - 2):m.start()] in ("看向", "看着", "盯着", "望向"):
                continue
            free = [(abs(i - m.start()), c) for i, c in hits if c not in out]
            if not free:
                break
            c = min(free)[1]
            w = m.group(0)
            out[c] = w if w.startswith("画面") else "画面" + w
    return out


def build_script(e: Episode) -> dict:
    b = e.bible
    card_ids = _card_ids(e.dir)
    # 临时人物在画面里出现两镜及以上：本集出卡（存在本集项目里，不进全剧库），当作有卡角色挂参考图；
    # 只出现一镜的不出卡，长相只靠 keyframe 文字，网页角色列表里也不显示（no_card）
    shots_of = {}
    for s in e.shots:
        for x in s["extras"]:
            shots_of[x] = shots_of.get(x, 0) + 1
    carded_extras = {x for x, n in shots_of.items() if n >= 2}
    card_ids |= {x for x in carded_extras if _episode_card(e, x)}
    used = []
    for s in e.shots:
        for cid in s["characters"] + s["extras"] + [l["character"] for l in s["lines"]]:
            if cid not in used and cid != NARRATOR["id"]:  # 旁白不是角色，不进角色表
                used.append(cid)
    chars = []
    for cid in used:
        src = b.chars.get(cid) or next(x for x in e.extras.values() if x["id"] == cid)
        visual = src["visual"].rstrip("。")
        if e.states.get(cid):
            visual += "；本集：" + "；".join(e.states[cid])
        c = {"id": cid, "name": src["name"], "visual": visual + "。", "personality": src["personality"],
             "voice": src["voice"], "tier": src["tier"]}
        if cid.startswith("X") and cid not in carded_extras:
            c["no_card"] = True
        chars.append(c)
    scenes = []
    def mention_order(s, ids):
        """按 keyframe 里第一次提到的位置排序。参考图顺序要和文字里描述人物的顺序一致：
        第 1 集 S09 先写「周大夯蹲门槛抽烟袋」再写周拾，参考图却是周拾在前，连出两次周拾蹲着抽烟袋、父亲站着。"""
        def pos(cid):
            src = b.chars.get(cid) or next((x for x in e.extras.values() if x["id"] == cid), {})
            hits = [s["keyframe"].find(a) for a in src.get("aliases", [src.get("name", "")]) if a]
            hits = [h for h in hits if h >= 0]
            return min(hits) if hits else len(s["keyframe"])
        return sorted(ids, key=pos)

    for s in e.shots:
        s = dict(s, characters=mention_order(s, s["characters"] + [x for x in s["extras"] if x in carded_extras]),
                 extras=[x for x in s["extras"] if x not in carded_extras])
        item_texts = [b.item_text(b.items[i], e.mark_ep) for i in s["items"]]
        # 构图方向跟圣经的画幅走；AI 写错方向（横屏剧写了「竖构图」）也纠正过来
        orient = "横构图。" if e.cfg.get("aspect") == "landscape" else "竖构图。"
        kf = orient + re.sub(r"^\s*[竖横]构图[。，,.\s]*", "", s["keyframe"])
        scene = b.scene_for(s["location"])
        # 固定场景的样子里本来就有的道具（树洞窝里的狗食盆）不再单独补一遍文字，写两遍会画出两个
        in_scene = {i for i in s["items"] if scene and any(x in scene[1] for x in b.items[i]["aliases"])}
        # 分镜用的道具文字：有道具卡的用短描述，没卡的只能靠文字，仍用长描述
        shot_item_texts = [b.item_shot_text(b.items[i], e.mark_ep) if i in card_ids else t
                           for t, i in zip(item_texts, s["items"])]
        missing = [t for t, i in zip(shot_item_texts, s["items"])
                   if i not in in_scene and b.item_mark(b.items[i], e.mark_ep) not in kf]
        if missing:
            kf = kf.rstrip("。") + "；画面中的道具——" + "；".join(missing) + "。"
        # 固定场景：把圣经里写死的样子补进第一帧（各集的家长一样），已经写过的不重复
        scene_text = f"{scene[0]}：{scene[1].rstrip('。')}" if scene else ""
        scene_ref, scene_why = scene_card_for(b, scene[0], s["camera"], card_ids) if scene else (None, "")
        shot_scene = b.short(scene[0]) if scene_ref else ""
        if scene and scene[1][:12] not in kf:
            kf = kf.rstrip("。") + "；场景——" + (f"{scene[0]}：{shot_scene}" if shot_scene else scene_text) + "。"
        # 多人同框：逐一写死每个人的外观（规则 9）。只给参考图时，模型会把人和衣服配错
        # （第 1 集 S17 打样：周拾被画成穿阿荞衣服的女人，2026-12-01）
        kf = kf.rstrip("。；; ") + "。"
        people = s["characters"] + s["extras"]
        vis_by = {c["id"]: c for c in chars}
        # 只给露脸的人（faces）挂角色卡；背对、远处、看不清脸的人只写文字（2026-12-14 用户定，见 run.collect_storyboard_refs）
        ref_chars = [c for c in s["characters"] if c in card_ids and c in s["faces"]]
        if len(people) >= 2 or any(c not in ref_chars for c in people):
            def look(c):
                """有角色卡且圣经里写了短描述的用短描述（接上本集状态），否则用完整定妆。
                短描述「长相；衣服」两段时把衣服提到前面：多人同框先靠帽子、衣服颜色分人（2026-12-14 用户定）。"""
                short = b.short(vis_by[c]["name"]) if c in card_ids else ""
                if not short:
                    return vis_by[c]["visual"].rstrip("。")
                face, _, clothes = short.partition("；")
                text = f"{clothes}；{face}" if clothes else short
                return text + ("；本集：" + "；".join(e.states[c]) if e.states.get(c) else "")
            pos = shot_positions(kf, {c: vis_by[c]["name"] for c in people if c in vis_by})
            segs = [(f"{pos[c]}：{vis_by[c]['name']}，" if c in pos else f"{vis_by[c]['name']}：") + look(c)
                    for c in people if c in vis_by]
            kf += "画面中每个人的外观（按画面位置）——" + "；".join(segs) + "。"
        # 定妆里写了牙齿的卡通角色：单独补一句放在最后，埋在大段外貌里时出图模型照样画一颗颗的牙
        # （某部单元剧 S03 第一帧咧嘴笑露出一颗颗刻出来的牙，视频照着往下画，2026-12-02）
        for c in people:
            m = re.search(r"[^。；]*牙齿[^。；]*", vis_by[c]["visual"]) if c in vis_by else None
            if m:
                kf += f"{vis_by[c]['name']}笑或张嘴时：{m.group(0).strip('，, ')}。"
        # 参考图顺序（与 run.collect_storyboard_refs 一致：有卡的角色在前、道具在后，合计最多 n_max 张——
        # 系列默认出图模型的参考图上限，Agnes 是 4；第四轮任务 1。网页上给某一镜单独换出图模型时这句不跟着变，见进度记录）
        n_max = VR.image_get(e.cfg.get("image_model")).get("max_refs", 4)
        # 定妆里自带的随身物（周拾的锤子、布袋）已经画在角色三视图里，不再单独挂道具卡，省参考图名额
        visuals = "".join(vis_by[c]["visual"] for c in s["characters"] if c in vis_by)
        ref_items = [i for i in s["items"] if not carried_in(b, b.items[i], e.mark_ep, visuals)]
        # 固定场景的样子里本来就有的道具（树洞窝里的狗食盆）已经画在场景卡里，再挂道具卡会画出两个
        if scene and (b.scene_ids.get(scene[0]) in card_ids):
            ref_items = [i for i in ref_items if not any(a in scene[1] for a in b.items[i]["aliases"])]
        refs = [vis_by[c]["name"] + "的角色设定图" for c in ref_chars][:n_max]
        # 固定场景有场景卡就挂上（排在角色后、道具前），家里的布局和灯每镜才一样
        if scene_ref and len(refs) < n_max:
            refs.append(scene[0] + ("的反打场景图" if scene_why == "反打" else "的场景图"))
        refs += [b.items[i]["name"] + "的道具图" for i in ref_items if i in card_ids][:n_max - len(refs)]
        if refs:
            kf += f"参考图依次是：{'、'.join(refs)}。"
        visual = "；".join(x for x in [s["visual"].rstrip("。")] + item_texts + [scene_text] if x)
        motion = s["motion"].rstrip("。；; ")
        tail = SLOWMO_TAIL if is_slowmo(s) else MOTION_TAIL
        if tail not in motion:
            motion += "，" + tail
        lines = [{"type": l["type"], "character": l["character"], "text": l["text"], "emotion": l["emotion"]}
                 for l in s["lines"]]
        scenes.append({
            "id": s["id"], "location": s["location"], "time": s["time"], "characters": s["characters"],
            "extras": s["extras"], "faces": s["faces"], "ref_chars": ref_chars, "items": s["items"], "ref_items": ref_items, "scene_ref": scene_ref, "seconds": s["seconds"], "silence": s["silence"],
            "keyframe": kf, "motion": motion,
            **({"expression": s["expression"]} if s.get("expression") else {}),
            **({"video_model": s["model"]} if s.get("model_explicit") else {}),  # 镜头级选模型（阶段 5 的 compiler 用）
            "action": motion,  # 兼容旧字段（剪辑器/旧代码读 action）
            "visual": visual,  # 视频用：光线 + 道具、场景长描述
            "sb_visual": s["visual"].rstrip("。"),  # 分镜用：只有本镜写的光线细节，道具和场景已在 keyframe 里
            "blocking": "", "camera": s["camera"], "mood": s["mood"], "lines": lines,
            "caption": s["caption"],  # 剪辑时叠的镜头字幕（规则 20h），不进生成提示词
            "link": s["link"],  # 承接（规则 28），画面推演按它决定挂不挂上一镜画面（scripts/continuity.py），不进生成提示词
            "intros": s["intros"],  # 人物出场竖排字幕（圣经 4.4），剪辑时叠，不进生成提示词
            # 兼容旧字段：字幕 / TTS / 剪辑器读 dialogue；OS 也进字幕
            "dialogue": [{"character": l["character"], "text": l["text"], "type": l["type"], "intent": l["emotion"]}
                         for l in lines],
            "narration": "",
        })
    title = (f"{e.cfg['title']}·{e.header.get('title', '')}" if e.anthology  # 单元剧没有集序，标题就是短片名
             else f"{e.cfg['title']}·第{e.ep}集·{e.header.get('title', '')}")
    return {"title": title, "version": 2,
            "series": e.cfg["title"], "episode": e.ep, "characters": chars, "scenes": scenes}


def _copy_cards(src_dir: pathlib.Path, dst_dir: pathlib.Path, ids: list[str], first: str) -> tuple[dict, list]:
    """把系列卡片复制进项目，返回 (项目 manifest, 没有卡片的 ID)。first：排在最前的图（分镜优先参考）。"""
    man = json.loads((src_dir / "manifest.json").read_text(encoding="utf-8")) if (src_dir / "manifest.json").exists() else {}
    dst_dir.mkdir(parents=True, exist_ok=True)
    out, missing = {}, []
    # 保留本集自己的卡（临时人物 X01…，在网页里生成在项目目录），不被系列卡覆盖掉
    dst_man = dst_dir / "manifest.json"
    if dst_man.exists():
        for k, v in json.loads(dst_man.read_text(encoding="utf-8")).items():
            if k.startswith("X") and any(pathlib.Path(p).exists() for p in v.get("images", [])):
                out[k] = v
    for i in ids:
        imgs = [pathlib.Path(p) for p in (man.get(i) or {}).get("images", []) if pathlib.Path(p).exists()]
        if not imgs:
            missing.append(i)
            continue
        imgs.sort(key=lambda p: (first not in p.name, p.name))
        copied = []
        for p in imgs:
            d = dst_dir / p.name
            if not d.exists() or d.stat().st_mtime < p.stat().st_mtime or d.stat().st_size != p.stat().st_size:
                shutil.copy2(p, d)
            copied.append(str(d))
        out[i] = {"name": man[i].get("name", i), "images": copied}
    (dst_dir / "manifest.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out, missing


def carry_web_settings(s: dict, o: dict | None) -> None:
    """重新转换时保留网页上给这一镜单独选的设置（镜头稿里没有，只存在 script.json）。"""
    if not o:
        return
    if o.get("video_mode"):  # 项目页手动选的视频模式（首尾帧 / reference）
        s["video_mode"] = o["video_mode"]
    if o.get("video_model_web") and o.get("video_model"):  # 网页给这一镜选的视频模型（第二轮任务 2）
        s["video_model"], s["video_model_web"] = o["video_model"], True
    if o.get("image_model_web") and o.get("image_model"):  # 网页给这一镜选的出图模型（第四轮任务 1）
        s["image_model"], s["image_model_web"] = o["image_model"], True


WEB_ONLY_KEYS = ("video_mode", "video_model", "video_model_web", "image_model", "image_model_web")


def _bare(s: dict) -> dict:
    return {k: v for k, v in s.items() if k not in WEB_ONLY_KEYS}


def patch_shot(e: Episode, sid: str) -> dict:
    """制作页改了镜头稿里的一镜（用户 2026-12-14）：script.json 只换这一镜，别的镜、网页设置都不动。
    这一镜改出了新角色、新道具、新场景卡（项目里要多拷卡片），或镜头增减了，就退回整集转换。
    返回 {mode: shot|full, project, others_stale: [别的镜也和最新稿子/圣经对不上的镜号], redo: storyboard|video|none}。"""
    new = build_script(e)
    p = project_dir(e)
    sp = p / "script.json"
    if not sp.exists():
        convert(e)
        return {"mode": "full", "project": p.name, "others_stale": [], "redo": "storyboard"}
    old = json.loads(sp.read_text(encoding="utf-8"))
    old_by = {s["id"]: s for s in old.get("scenes", [])}
    new_by = {s["id"]: s for s in new["scenes"]}
    o, s = old_by.get(sid), new_by.get(sid)
    ids = lambda sc: {c["id"] for c in sc["characters"]}
    cards = lambda sc: ({i for x in sc["scenes"] for i in x.get("items", [])},
                        {x["scene_ref"] for x in sc["scenes"] if x.get("scene_ref")})
    if not o or not s or list(old_by) != list(new_by) or ids(old) != ids(new) or cards(old) != cards(new):
        convert(e)
        return {"mode": "full", "project": p.name, "others_stale": [], "redo": "storyboard"}
    carry_web_settings(s, o)
    redo = "none"
    if any(o.get(k) != s.get(k) for k in ("keyframe", "items", "expression", "characters", "sb_visual", "camera",
                                          "location", "time", "mood", "blocking", "scene_ref")):
        redo = "storyboard"
    elif _bare(o) != _bare(s):
        redo = "video"
    others = [x for x in new_by if x != sid and _bare(old_by[x]) != _bare(new_by[x])]
    bak = p / f"script.{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(sp, bak)
    old["scenes"] = [s if x["id"] == sid else x for x in old["scenes"]]
    if not others:  # 整集都和最新稿子一致：角色表、集信息一起换成新的，记下依赖（系列页就不再报「要重新转换」）
        old["characters"] = new["characters"]
    sp.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    if not others:
        import deps
        deps.save_episode_deps(p, e, old)
    return {"mode": "shot", "project": p.name, "others_stale": others, "redo": redo}


# ---- 镜头稿按镜读写（制作页 ✏️ 编辑一镜，用户 2026-12-14） ----

def _shot_segments(text: str, sid: str) -> tuple[list[str], int, int, list[list]]:
    """把某一镜的文字切成段：[字段名或 None, [原始行]]。返回 (全文行, 镜头起始行, 结束行, 段)。"""
    ls = canonicalize(text).split("\n")
    start = next((i for i, l in enumerate(ls) if re.fullmatch(rf"###\s+{re.escape(sid)}\s*", l.strip())), None)
    if start is None:
        raise KeyError(f"镜头稿里找不到 {sid}")
    end = next((i for i in range(start + 1, len(ls)) if ls[i].strip().startswith("#")), len(ls))
    segs: list[list] = []
    cur = None
    for l in ls[start + 1:end]:
        s = l.strip()
        m = KEY_RE.match(s)
        if m and m.group(1) in SHOT_KEYS:
            cur = [m.group(1), [l]]
            segs.append(cur)
            continue
        if cur and cur[0] is not None:
            if cur[0] in LIST_KEYS and (s.startswith("- ") or not s):
                cur[1].append(l)
                continue
            if s and not s.startswith(">") and cur[0] not in LIST_KEYS:  # 续行
                cur[1].append(l)
                continue
        cur = [None, [l]]
        segs.append(cur)
    return ls, start, end, segs


def shot_source(text: str, sid: str) -> dict:
    """某一镜在镜头稿里的字段 {字段: 文字}，按稿里的顺序；lines 等列表字段是「- 」开头的多行文字。"""
    _, _, _, segs = _shot_segments(text, sid)
    out = {}
    for key, rows in segs:
        if key is None:
            continue
        first = KEY_RE.match(rows[0].strip()).group(2).strip()
        if key in LIST_KEYS:
            out[key] = "\n".join(r.strip() for r in rows[1:] if r.strip().startswith("- "))
        else:
            out[key] = first + "".join(r.strip() for r in rows[1:])
    return out


def set_shot_source(text: str, sid: str, fields: dict) -> str:
    """把 fields 写回这一镜：有的字段原地替换，没有的新加（expression 放 keyframe 前面，其余放最后），写空 = 删掉这个字段。
    别的镜、集头、注释行一字不动。"""
    ls, start, end, segs = _shot_segments(text, sid)
    bad = [k for k in fields if k not in SHOT_KEYS]
    if bad:
        raise ValueError(f"镜头里没有这些字段：{', '.join(bad)}")

    def rows_for(key, val, old_rows=()):
        val = (val or "").strip()
        if not val:
            return []
        if key in LIST_KEYS:
            items = [x.strip() for x in val.splitlines() if x.strip()]
            items = ["- " + (x[2:].strip() if x.startswith("- ") else x.lstrip("-").strip()) for x in items]
            tail = []  # 原来列表后面的空行留着，镜头之间的间隔不变
            for r in reversed(old_rows):
                if r.strip():
                    break
                tail.append(r)
            return [f"{key}:"] + items + tail
        return [f"{key}: " + "".join(x.strip() for x in val.splitlines())]

    have = {k for k, _ in segs if k}
    for seg in segs:
        if seg[0] in fields:
            seg[1] = rows_for(seg[0], fields[seg[0]], seg[1])
    for key, val in fields.items():
        if key in have or not (val or "").strip():
            continue
        new = [key, rows_for(key, val)]
        at = next((i for i, (k, _) in enumerate(segs) if k == "keyframe"), None) if key == "expression" else None
        if at is None:
            at = max((i for i, (k, _) in enumerate(segs) if k), default=-1) + 1
            prev = segs[at - 1][1] if at > 0 else []
            while prev and not prev[-1].strip():  # 接在上一个字段（常是 lines 列表）后面，空行挪到新字段之后
                new[1].append(prev.pop())
        segs.insert(at, new)
    body = [r for _, rows in segs for r in rows]
    return "\n".join(ls[:start + 1] + body + ls[end:])


def convert(e: Episode) -> pathlib.Path:
    script = build_script(e)
    p = project_dir(e)
    pid = p.name
    p.mkdir(parents=True, exist_ok=True)
    # meta：保留已有的剪辑设置（transition、music_file 等），只更新系列相关字段
    mp = p / "meta.json"
    meta = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {
        "id": pid, "created_at": time.time(), "aspect": e.cfg.get("aspect", "portrait"), "audio_mode": "native",
        "enable_tts": True, "enable_sfx": True, "scene_duration": 5, "email": ""}
    meta.update({"theme": script["title"], "style": e.cfg.get("style", "国风厚涂"), "genre": e.cfg.get("genre", "仙侠"),
                 "n_scenes": len(script["scenes"]), "duration": sum(s["seconds"] for s in script["scenes"]),
                 "series": e.cfg["title"], "episode": e.ep, "source": str(e.path)})
    if not meta.get("video_model_web"):  # 视频模型：圣经制作参数；网页上给项目选过的（video_model_web）重新转换时保留（第二轮任务 2）
        meta["video_model"] = e.cfg.get("video_model", "agnes")
    if not meta.get("image_model_web"):  # 出图模型：同上（第四轮任务 1）
        meta["image_model"] = e.cfg.get("image_model", VR.DEFAULT_IMAGE)
    mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    # script：旧版先备份（不删），再写新的，并列出改动的镜头
    sp = p / "script.json"
    if sp.exists():
        old = json.loads(sp.read_text(encoding="utf-8"))
        bak = p / f"script.{time.strftime('%Y%m%d_%H%M%S')}.json"
        shutil.copy2(sp, bak)
        old_by = {s["id"]: s for s in old.get("scenes", [])}
        old_chars = {c["id"]: c for c in old.get("characters", [])}
        re_sb, re_vid = [], []
        for s in script["scenes"]:
            o = old_by.get(s["id"])
            carry_web_settings(s, o)
            chars_changed = any(old_chars.get(c, {}).get("visual") != next(
                x["visual"] for x in script["characters"] if x["id"] == c) for c in s["characters"])
            if not o or o.get("keyframe") != s["keyframe"] or o.get("items") != s["items"] \
                    or o.get("expression", "") != s.get("expression", "") \
                    or o.get("characters") != s["characters"] or chars_changed:
                re_sb.append(s["id"])
            elif any(o.get(k) != s[k] for k in ("motion", "camera", "seconds", "visual")) or \
                    [l for l in o.get("lines", []) if l.get("type") != "narration"] != \
                    [l for l in s["lines"] if l.get("type") != "narration"]:  # 旁白剪辑时叠，不进视频，改了不用重出
                re_vid.append(s["id"])
        print(f"  旧 script.json 已备份为 {bak.name}")
        print(f"  分镜要重出（视频也要重出）：{', '.join(re_sb) or '无'}")
        print(f"  只有视频要重出：{', '.join(re_vid) or '无'}")
        gone = [sid for sid in old_by if sid not in {s['id'] for s in script['scenes']}]
        if gone:
            print(f"  这些镜头新稿里没有了（分镜和视频文件保留未删）：{', '.join(gone)}")
    sp.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    # 系列层依赖（任务阶段 7）：记下这次用到的圣经条目、镜头稿的哈希，系列页据此报「哪些集要重新转换」
    import deps
    deps.save_episode_deps(p, e, script)
    # 卡片
    cids = [c["id"] for c in script["characters"] if not c["id"].startswith("X")]
    on_screen = sorted({c for s in script["scenes"] for c in s["characters"]})
    _, miss_c = _copy_cards(e.dir / "characters", p / "characters", cids, "_sheet")
    iids = sorted({i for s in script["scenes"] for i in s["items"]})
    _, miss_i = _copy_cards(e.dir / "items", p / "items", iids, "")
    lids = sorted({s["scene_ref"] for s in script["scenes"] if s.get("scene_ref")})
    if lids:
        _copy_cards(e.dir / "scenes", p / "scenes", lids, "")
    cp_path = p / ".checkpoint.json"
    cp = json.loads(cp_path.read_text(encoding="utf-8")) if cp_path.exists() else {}
    cp["script"] = "done"
    miss_screen = [c for c in miss_c if c in on_screen]
    names = {c["id"]: c["name"] for c in script["characters"]}
    miss_extra = [c for c in on_screen if c.startswith("X") and not _episode_card(e, c)]
    if miss_screen:
        print(f"  ⚠️ 这些出场角色还没有角色卡，先跑 cards：{', '.join(miss_screen)}")
    if miss_extra:
        print(f"  ⚠️ 本集临时人物出场两镜以上，要出卡（网页里点「生成角色卡」，只会补他们的）："
              f"{'、'.join(names[c] for c in miss_extra)}")
    if miss_screen or miss_extra:
        cp.pop("characters", None)
    else:
        cp["characters"] = "done"
    if miss_i:
        print(f"  ⚠️ 这些道具还没有道具卡（分镜会只靠文字画）：{', '.join(miss_i)}")
    cp_path.write_text(json.dumps(cp, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


# ============================================================
# cards
# ============================================================

class _NoCheckpoint:
    """系列卡片按文件是否存在跳过，不用项目级 checkpoint。"""
    def is_done(self, step): return False
    def mark_done(self, step): pass
    def mark_running(self, step): pass


REF_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def char_ref(series_dir: pathlib.Path, cid: str) -> pathlib.Path | None:
    """用户自己提供的角色参考图（characters/refs/C01.png，网页「角色与道具」页上传）。"""
    return next((p for p in sorted((series_dir / "characters" / "refs").glob(f"{cid}.*"))
                 if p.suffix.lower() in REF_EXTS), None)


def _client():
    from agnes_client import AgnesClient
    import os
    cfg_path = REPO / "web" / "config.json"
    key = ""
    if cfg_path.exists():
        key = json.loads(cfg_path.read_text(encoding="utf-8")).get("AGNES_API_KEY", "")
    key = key or os.environ.get("AGNES_API_KEY", "")
    if not key:
        raise SystemExit("没有 AGNES_API_KEY：在网页 ⚙️ 设置里配置")
    return AgnesClient(api_key=key)


def item_card_prompt(style: str, it: dict, bible) -> str:
    """道具卡出图提示词（出卡和审片页共用）。"""
    import run as generator
    si = generator.card_style(style)  # 卡片用卡片专用的前缀（3D仿真人的分镜前缀会招来人）
    # 画风放最前面：放在末尾时模型几乎不理，3D粘土剧的道具卡画成了写实照片
    return (f"{si['prefix']}，道具设定图，单个物件居中完整展示，质感和画风与角色一致：{it['form']}；"
            f"辨认标记清楚可见：{bible.item_mark(it, None)}；"
            f"纯浅灰色背景，没有人、没有手、没有场景，均匀柔和的棚拍光，略俯视角度；"
            f"{si.get('quality', '')}{'' if si.get('photoreal') else '，不是写实照片'}，画面中不要出现任何可读的文字"
            f"，avoid: {si.get('negative', '')}")


def scene_card_prompt(style: str, name: str, look: str, bible, camera: str | None = None) -> str:
    """场景卡出图提示词（出卡和审片页共用）。"""
    import run as generator
    # 场景卡用卡片专用的前缀，光线和色调仍用分镜那套（空镜要的是场景自己的光，不是棚拍光）
    si = {**generator.STYLE_PRESETS.get(style, generator.STYLE_PRESETS["三渲二国风"]),
          "prefix": generator.card_style(style)["prefix"]}
    camera = camera or bible.scene_card_camera.get(name, "全景，平视，完整展示整个空间的布局、陈设和灯光")
    return (f"{si['prefix']}，场景设定图，空镜，画面里没有任何人物和动物：{name}——{look}；"
            f"{camera}，{si['lighting']}，{si['palette']}；"
            f"{si.get('quality', '')}{'' if si.get('photoreal') else '，不是写实照片'}，画面中不要出现任何可读的文字"
            f"，avoid: {si.get('negative', '')}, character, person, animal")


def cards(series_dir: pathlib.Path, only: list[str] | None) -> None:
    import run as generator
    rep = check_bible(series_dir)
    if not rep["ok"]:
        print_check(rep)
        raise SystemExit("圣经体检没通过，先改圣经再出卡")
    cfg, bible = load_series(series_dir)
    style = cfg.get("style", "国风厚涂")
    client, rl = _client(), generator.RateLimiter(rpm=18)
    import compilers
    ic = compilers.image_get(compilers.card_image_model(series_cfg=cfg))  # 卡片用系列默认的出图模型（第四轮任务 1）
    print(f"🖼️ 出图模型：{ic.label}")
    chars = [c for c in bible.chars.values() if not only or c["id"] in only]
    fixed = [c for c in chars if c["id"] in bible.fixed_cards]
    if fixed:
        print("  这些是固定角色卡，不重新出：" + "、".join(f"{c['id']} {c['name']}" for c in fixed)
              + "（要改先在圣经里去掉「固定角色卡」那一行里的 ID）")
        chars = [c for c in chars if c["id"] not in bible.fixed_cards]
    for c in chars:  # 用户提供的参考图：出卡时以它为准
        ref = char_ref(series_dir, c["id"])
        if ref:
            c["ref_image"] = str(ref)
            print(f"  {c['id']} {c['name']} 有参考图：{ref.name}")
    if chars:
        char_dir = series_dir / "characters"
        char_dir.mkdir(parents=True, exist_ok=True)
        man_path = char_dir / "manifest.json"
        old = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {}
        new = generator.generate_characters(client, {"characters": chars}, style, char_dir, _NoCheckpoint(), rl,
                                            image_model=ic.key)
        old.update(new)  # --only 时保留其他角色的记录
        man_path.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    items = [i for i in bible.items.values() if not only or i["id"] in only]
    if items:
        item_dir = series_dir / "items"
        item_dir.mkdir(parents=True, exist_ok=True)
        man_path = item_dir / "manifest.json"
        man = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {}
        print(f"\n🧰 道具卡（{len(items)} 件）...")
        for it in items:
            out = item_dir / f"{it['id']}.png"
            prompt = None
            if not out.exists():
                prompt = item_card_prompt(style, it, bible)
                rl.wait()
                try:
                    ic.generate_to_file(client, prompt=prompt, out_path=out, size=ic.spec["sizes"]["square"])
                    print(f"  ✅ {it['id']} {it['name']}")
                except Exception as ex:
                    print(f"  ❌ {it['id']} {it['name']}：{ex}")
                    continue
            else:
                print(f"  {it['id']} {it['name']} 已存在，跳过")
            old = man.get(it["id"]) or {}  # 出图时的提示词记下来给审片页看；没重出就沿用上次记的
            man[it["id"]] = {"name": it["name"], "images": [str(out)],
                             **({"prompt": prompt or old["prompt"]} if prompt or old.get("prompt") else {})}
        man_path.write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
    # 场景卡：固定场景的空镜设定图，分镜时挂成参考图，让反复出现的家、店每镜布局和灯光一样
    scenes = [(sid, n, bible.scenes[n], None) for n, sid in bible.scene_ids.items() if not only or sid in only]
    scenes += [(r["id"], n, r["look"], r["camera"] or None) for n, r in bible.scene_reverse.items()
               if not only or r["id"] in only]  # 反打卡（L14R）
    if scenes:
        scene_dir = series_dir / "scenes"
        scene_dir.mkdir(parents=True, exist_ok=True)
        man_path = scene_dir / "manifest.json"
        man = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {}
        aspect = cfg.get("aspect", "portrait")
        print(f"\n🏠 场景卡（{len(scenes)} 个）...")
        for sid, name, look, cam in scenes:
            out = scene_dir / f"{sid}.png"
            prompt = None
            if not out.exists():
                prompt = scene_card_prompt(style, name, look, bible, cam)
                rl.wait()
                try:
                    ic.generate_to_file(client, prompt=prompt, out_path=out, size=ic.size_for(aspect))
                    print(f"  ✅ {sid} {name}")
                except Exception as ex:
                    print(f"  ❌ {sid} {name}：{ex}")
                    continue
            else:
                print(f"  {sid} {name} 已存在，跳过")
            old = man.get(sid) or {}
            man[sid] = {"name": name, "images": [str(out)],
                        **({"prompt": prompt or old["prompt"]} if prompt or old.get("prompt") else {})}
        man_path.write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")


# ============================================================
# CLI
# ============================================================

def _episodes(series_dir: pathlib.Path, ep: str) -> list[int]:
    if ep == "all":
        return sorted(int(m.group(1)) for f in (series_dir / "episodes").glob("ep*.md")
                      if (m := re.fullmatch(r"ep(\d+)\.md", f.name)))
    return [int(ep)]


def main():
    ap = argparse.ArgumentParser(description="系列剧流水线（docs/镜头展开格式.md）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("lint"); a.add_argument("series_dir"); a.add_argument("episode", help="集号或 all")
    a = sub.add_parser("convert"); a.add_argument("series_dir"); a.add_argument("episode")
    a.add_argument("--force", action="store_true", help="lint 有错误也转换")
    a = sub.add_parser("cards"); a.add_argument("series_dir"); a.add_argument("--only", help="逗号分隔的 ID，如 C01,I03")
    a = sub.add_parser("check", help="圣经体检"); a.add_argument("series_dir")
    args = ap.parse_args()
    sd = pathlib.Path(args.series_dir).resolve()

    if args.cmd == "check":
        rep = check_bible(sd)
        print_check(rep)
        sys.exit(0 if rep["ok"] else 1)
    if args.cmd == "cards":
        cards(sd, split_names(args.only) if args.only else None)
        return
    bad = False
    eps = []
    for n in _episodes(sd, args.episode):
        e = Episode(sd, n)
        lint(e)
        print_report(e)
        eps.append(e)
        bad |= bool(e.errors)
        if args.cmd == "convert":
            if e.errors and not args.force:
                print("  有错误，没有转换（改完再来，或加 --force）")
                continue
            p = convert(e)
            print(f"  ✅ 已写入项目 {p.name}：{p}")
    if eps and not eps[0].anthology:  # 粗口按卷统计（单元剧没有卷）
        cfg = eps[0].cfg
        per = cfg.get("episodes_per_volume", 15)
        vols: dict[int, int] = {}
        for e in eps:
            vols[(e.ep - 1) // per + 1] = vols.get((e.ep - 1) // per + 1, 0) + profanity_count(e)
        for v, cnt in vols.items():
            limit = cfg.get("profanity_per_volume", 3)
            if cnt > limit:
                print(f"⚠️ 卷{v}（已检查的集）粗口 {cnt} 处，超过 {limit}")
    sys.exit(1 if bad and args.cmd == "lint" else 0)


if __name__ == "__main__":
    main()
