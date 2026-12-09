# -*- coding: utf-8 -*-
"""带来源的提示词片段（第三轮任务 1，2026-12-10）。

编译器不只返回一整串提示词，还给出片段列表 [{text, source, ref, warnings?}]：按顺序拼起来和提示词逐字一致，
追溯视图（public/trace.html）按 source 着色、悬停显示 ref，不在前端用正则猜。

source 分类（前端图例、占比条按 GROUPS 归并）：
  视频 / 分镜提示词：
    field   镜头稿字段（ref = 字段名：keyframe / motion / camera / lines[2] / expression / visual / location / time …）
    char    角色卡（ref = 角色 ID，如 C01；定妆、音色）
    item    道具卡（ref = 道具 ID）
    scene   场景卡（ref = 场景 ID）
    style   画风预设（ref = 预设名·哪一项，如「三渲二国风·quality」）
    model   模型专属写法（ref = 哪一条补丁：稳脸、牙齿、real-time speed、<Picture 1> 首帧、素材说明、无配乐无字幕……）
    glue    编译器自己生成的连接文字（「镜头语言：」「，」）
  镜头稿提示词（prompt_builder）：
    bible   圣经条目（ref = 条目键，如「角色:周拾」；layer = 常驻 / 本集 / 设定）
    rule    规则（ref = 提示词谱小节和规则号）
    prev    上一集（梗概、状态账本、最后几镜、定稿）
    synopsis 梗概（本卷概要、本集、下一集）
    draft   已写好的部分 / 当前稿
    template 模板固定文字（输出格式、输出要求、分隔线、小节标题）
"""
from __future__ import annotations

GROUPS = {  # 占比条：每类来源归到哪一组
    "field": "镜头稿", "char": "卡片", "item": "卡片", "scene": "卡片", "style": "画风", "model": "模型写法", "glue": "连接文字",
    "bible": "圣经", "rule": "规则", "prev": "上一集", "synopsis": "梗概", "draft": "已写部分", "template": "模板文字",
}
LABELS = {
    "field": "镜头稿字段", "char": "角色卡", "item": "道具卡", "scene": "场景卡", "style": "画风预设",
    "model": "模型专属写法", "glue": "连接文字", "bible": "圣经条目", "rule": "规则", "prev": "上一集",
    "synopsis": "梗概", "draft": "已写部分", "template": "模板固定文字",
}


class Segs:
    """片段列表。add 空文本不记；text() 就是提示词。"""

    def __init__(self, items: list | None = None):
        self.items: list[dict] = list(items or [])

    def add(self, text: str, source: str, ref: str = "", warnings: list | None = None, **extra) -> "Segs":
        if text:
            d = {"text": text, "source": source, "ref": ref, **extra}
            if warnings:
                d["warnings"] = list(warnings)
            self.items.append(d)
        return self

    def glue(self, text: str) -> "Segs":
        return self.add(text, "glue")

    def extend(self, other: "Segs") -> "Segs":
        self.items += other.items
        return self

    def join(self, parts: list["Segs"], sep: str) -> "Segs":
        """像 sep.join(...)：parts 里空的跳过。"""
        first = True
        for p in parts:
            if not p.items:
                continue
            if not first:
                self.glue(sep)
            self.extend(p)
            first = False
        return self

    def warn(self, source: str, ref: str, msg: str) -> bool:
        """把提醒挂到第一个 source/ref 匹配的片段上；找不到返回 False。"""
        for it in self.items:
            if it["source"] == source and (not ref or it["ref"] == ref):
                it.setdefault("warnings", []).append(msg)
                return True
        return False

    def map(self, fn) -> "Segs":
        """逐片段改写文本（如去掉材质话），改空的片段去掉。"""
        out = Segs()
        for it in self.items:
            t = fn(it["text"])
            if t:
                out.items.append({**it, "text": t})
        return out

    def text(self) -> str:
        return "".join(it["text"] for it in self.items)

    def __bool__(self):
        return bool(self.items)

    def to_list(self) -> list[dict]:
        return [dict(it) for it in self.items]


def seg(text: str, source: str, ref: str = "") -> Segs:
    return Segs().add(text, source, ref)


def checked(prompt: str, segs: Segs | list, where: str = "") -> list[dict]:
    """片段拼起来必须和提示词逐字一致；对不上（不该发生）就整段当一个连接片段，带一条提醒，免得前端显示错的来源。"""
    items = segs.to_list() if isinstance(segs, Segs) else list(segs)
    if "".join(i["text"] for i in items) == prompt:
        return items
    return [{"text": prompt, "source": "glue", "ref": "片段拼接和提示词对不上",
             "warnings": [f"{where}片段拼接和提示词对不上，来源着色不可用（程序 bug，请反馈）"]}]


def stats(items: list[dict]) -> dict:
    """按组统计字数：{组名: 字数}，给占比条。"""
    out: dict[str, int] = {}
    for it in items:
        g = GROUPS.get(it["source"], it["source"])
        out[g] = out.get(g, 0) + len(it["text"])
    return out
