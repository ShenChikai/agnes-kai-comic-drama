# -*- coding: utf-8 -*-
"""同一镜的多个视频版本（第三轮任务 2，2026-12-10）。

    videos/S02.mp4                          当前采用的版本（剪辑、成片、过期判断都只认它，和以前一样）
    videos/.sigs/S02.json                   当前版本的指纹记录（跟着当前版本走）
    videos/_takes/S02/<id>.mp4              每次出片另存一个版本，id = <时间>_<模型>_<模式>，如 20261210-153000_seedance_reference
    videos/_takes/S02/<id>.json             这个版本的出片记录：模型、模型 ID、模式、分辨率、实际时长、tokens、
                                            请求时的提示词和片段、参考图和参考音清单、当时的指纹记录（sig_record）
    videos/_takes/S02/current.json          当前采用的是哪个版本 {take, size, mtime}
    videos/.incoming/S02.mp4                出片中的临时文件（任务号在 videos/.incoming/.pending/，断电续跑用）

规则：
- 新出的版本默认不替换当前版本；这一镜还没有视频，或出片时勾了「出完直接采用」才替换。
- 设为当前：把版本文件复制成 videos/S02.mp4（先写临时文件再原子替换），指纹记录换成这个版本出片时的记录。
- 旧项目已有的视频：第一次列版本时补一条记录（legacy，file 指向 videos/S02.mp4 本身），不移动、不改文件；
  等到要把别的版本设为当前、videos/S02.mp4 要被覆盖之前，先把它复制一份进 _takes，记录改指向副本。
- 版本文件只增不删：网页上只能标「废弃」隐藏，真正删除要人手动删文件。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import threading
import time

TAKES = "_takes"
INCOMING = ".incoming"
MODE_LABELS = {"keyframe": "首帧", "reference": "参考"}

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def _lock(p: pathlib.Path) -> threading.Lock:
    with _guard:
        return _locks.setdefault(str(pathlib.Path(p).resolve()), threading.Lock())


def take_dir(p: pathlib.Path, sid: str) -> pathlib.Path:
    return pathlib.Path(p) / "videos" / TAKES / sid


def current_path(p: pathlib.Path, sid: str) -> pathlib.Path:
    return pathlib.Path(p) / "videos" / f"{sid}.mp4"


def stage_path(p: pathlib.Path, sid: str) -> pathlib.Path:
    """出片时客户端写这里（不直接写当前版本）。任务号在 videos/.incoming/.pending/<镜号>.json。"""
    return pathlib.Path(p) / "videos" / INCOMING / f"{sid}.mp4"


def adopt_marker(p: pathlib.Path, sid: str) -> pathlib.Path:
    """出片时勾了「出完直接采用」：断电续跑时也照办。"""
    return pathlib.Path(p) / "videos" / INCOMING / f"{sid}.adopt"


def adopt_old_pending(p: pathlib.Path, sid: str) -> None:
    """2026-12-10 之前提交、还没取回的任务号在 videos/.pending/<镜号>.json：挪到 .incoming/.pending，续跑时不重复提交（不花冤枉钱）。"""
    old = pathlib.Path(p) / "videos" / ".pending" / f"{sid}.json"
    new = stage_path(p, sid).parent / ".pending" / f"{sid}.json"
    if old.exists() and not new.exists():
        new.parent.mkdir(parents=True, exist_ok=True)
        old.replace(new)


def pending_sids(p: pathlib.Path) -> list[str]:
    """有任务号没取回的镜头（新旧两个位置）。"""
    v = pathlib.Path(p) / "videos"
    return sorted({f.stem for d in (v / ".pending", v / INCOMING / ".pending") for f in d.glob("*.json")})


def _read(f: pathlib.Path) -> dict:
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write(f: pathlib.Path, data: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


def _stamp(f: pathlib.Path) -> dict:
    st = f.stat()
    return {"size": st.st_size, "mtime": int(st.st_mtime)}


def _records(p: pathlib.Path, sid: str) -> list[dict]:
    d = take_dir(p, sid)
    out = []
    for f in sorted(d.glob("*.json")):
        if f.name == "current.json":
            continue
        r = _read(f)
        if r.get("id"):
            out.append(r)
    return sorted(out, key=lambda r: (r.get("created_at") or "", r["id"]))


def migrate(p: pathlib.Path, sid: str) -> dict | None:
    """videos/S02.mp4 存在但没有任何版本对得上它（旧项目，或人手动换过文件）：补一条 legacy 记录。
    只写 _takes/S02/<id>.json 和 current.json，不动视频文件和指纹记录。返回新记录或 None。"""
    p = pathlib.Path(p)
    cur = current_path(p, sid)
    if not cur.exists():
        return None
    with _lock(p):
        cj = _read(take_dir(p, sid) / "current.json")
        stamp = _stamp(cur)
        if cj.get("take") and cj.get("size") == stamp["size"] and cj.get("mtime") == stamp["mtime"]:
            return None
        recs = _records(p, sid)
        # 已经有 legacy 记录指着它、大小也对得上：只补 current.json
        for r in recs:
            if r.get("file") == f"videos/{sid}.mp4" and r.get("size") == stamp["size"]:
                _write(take_dir(p, sid) / "current.json", {"take": r["id"], **stamp})
                return None
        sig = _read(p / "videos" / ".sigs" / f"{sid}.json")
        model = sig.get("video_model") or "agnes"
        made = sig.get("at") or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp["mtime"]))
        ts = time.strftime("%Y%m%d-%H%M%S", time.strptime(made, "%Y-%m-%d %H:%M:%S")) if sig.get("at") else \
            time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp["mtime"]))
        tid = f"{ts}_{model}_legacy"
        while any(r["id"] == tid for r in recs):
            tid += "x"
        rec = {"id": tid, "sid": sid, "file": f"videos/{sid}.mp4", "legacy": True, **stamp,
               "created_at": made, "model": model, "model_id": sig.get("model_id"), "mode": None,
               "actual_seconds": sig.get("actual_seconds"), "requested_seconds": sig.get("requested_seconds"),
               "tokens": sig.get("tokens"), "task_id": sig.get("task_id"), "prompt": sig.get("prompt"),
               "segments": None, "refs": [], "audios": [], "sig_record": sig or None,
               "note": "第三轮任务 2 之前出的视频：只补了记录，文件没动；出片时的提示词取自当时的指纹记录（有的话）"}
        _write(take_dir(p, sid) / f"{tid}.json", rec)
        _write(take_dir(p, sid) / "current.json", {"take": tid, **stamp})
        return rec


def current_take(p: pathlib.Path, sid: str) -> str | None:
    """当前采用的版本 id（videos/S02.mp4 被手动换过、对不上任何版本时返回 None）。"""
    cur = current_path(p, sid)
    if not cur.exists():
        return None
    cj = _read(take_dir(p, sid) / "current.json")
    st = _stamp(cur)
    return cj.get("take") if cj.get("size") == st["size"] and cj.get("mtime") == st["mtime"] else None


def list_takes(p: pathlib.Path, sid: str, full: bool = False) -> dict:
    """{current, takes: [...]}，按出片时间排。full=False 时不带 sig_record（网页不需要）。"""
    migrate(p, sid)
    cur = current_take(p, sid)
    out = []
    for r in _records(p, sid):
        r = dict(r)
        if not full:
            r.pop("sig_record", None)
        r["current"] = r["id"] == cur
        r["exists"] = (pathlib.Path(p) / r["file"]).exists() if r.get("file") else False
        out.append(r)
    return {"current": cur, "takes": out}


def add_take(p: pathlib.Path, sid: str, staged: pathlib.Path, rec: dict) -> dict:
    """出片完成：把临时文件（和插帧留下的 .raw.mp4）挪进 _takes，写记录。rec 里要有 model、mode。返回完整记录。"""
    p = pathlib.Path(p)
    with _lock(p):
        ts = time.strftime("%Y%m%d-%H%M%S")
        tid = f"{ts}_{rec.get('model') or 'video'}_{rec.get('mode') or 'auto'}"
        d = take_dir(p, sid)
        d.mkdir(parents=True, exist_ok=True)
        while (d / f"{tid}.mp4").exists() or (d / f"{tid}.json").exists():
            tid += "x"
        dst = d / f"{tid}.mp4"
        staged.replace(dst)
        raw = staged.with_name(staged.stem + ".raw.mp4")
        full = {"id": tid, "sid": sid, "file": dst.relative_to(p).as_posix(), "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                **rec, **_stamp(dst)}
        if raw.exists():
            raw_dst = d / f"{tid}.raw.mp4"
            raw.replace(raw_dst)
            full["raw"] = raw_dst.relative_to(p).as_posix()
        _write(d / f"{tid}.json", full)
        return full


def set_current(p: pathlib.Path, sid: str, tid: str) -> dict:
    """把版本 tid 设为当前：复制成 videos/S02.mp4、指纹记录换成它出片时的记录。
    videos/S02.mp4 原来的内容如果还没有副本（legacy 记录直接指着它），先复制进 _takes。"""
    p = pathlib.Path(p)
    migrate(p, sid)
    with _lock(p):
        recs = {r["id"]: r for r in _records(p, sid)}
        t = recs.get(tid)
        if not t:
            raise KeyError(f"{sid} 没有版本 {tid}")
        cur = current_path(p, sid)
        d = take_dir(p, sid)
        if t.get("file") == f"videos/{sid}.mp4":  # 本来就是当前文件
            _write(d / "current.json", {"take": tid, **_stamp(cur)})
            return t
        src = p / t["file"]
        if not src.exists():
            raise FileNotFoundError(f"版本文件不见了：{t['file']}")
        if cur.exists():
            for r in recs.values():  # 要覆盖的文件只有 legacy 记录指着它：先留一份副本
                if r.get("file") == f"videos/{sid}.mp4":
                    keep = d / f"{r['id']}.mp4"
                    shutil.copy2(cur, keep)
                    r["file"] = keep.relative_to(p).as_posix()
                    r["archived_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    old_raw = cur.with_name(f"{sid}.raw.mp4")
                    if old_raw.exists() and not r.get("raw"):
                        shutil.copy2(old_raw, d / f"{r['id']}.raw.mp4")
                        r["raw"] = (d / f"{r['id']}.raw.mp4").relative_to(p).as_posix()
                    _write(d / f"{r['id']}.json", r)
        tmp = cur.with_name(f"{sid}.adopting.mp4")
        shutil.copy2(src, tmp)
        tmp.replace(cur)
        sig = dict(t.get("sig_record") or {})
        sigf = p / "videos" / ".sigs" / f"{sid}.json"
        if sig:
            sig["take"] = tid
            _write(sigf, sig)
        else:  # 没有指纹记录（legacy 视频当初就没记）：去掉现在的记录，过期判断会报「出片时没记指纹」，和当初一样
            if sigf.exists():
                bak = sigf.with_name(f"{sid}.json.before_{tid}")
                sigf.replace(bak)
        _write(d / "current.json", {"take": tid, **_stamp(cur)})
        t["adopted_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(d / f"{tid}.json", t)
        return t


def set_discarded(p: pathlib.Path, sid: str, tid: str, discarded: bool = True) -> dict:
    """标「废弃」（网页隐藏）或取消。当前版本不能标废弃。文件不删。"""
    p = pathlib.Path(p)
    with _lock(p):
        f = take_dir(p, sid) / f"{tid}.json"
        r = _read(f)
        if not r:
            raise KeyError(f"{sid} 没有版本 {tid}")
    if discarded and current_take(p, sid) == tid:
        raise ValueError("这是当前采用的版本，先把别的版本设为当前再废弃")
    with _lock(p):
        r = _read(f)
        if discarded:
            r["discarded"] = time.strftime("%Y-%m-%d %H:%M:%S")
        else:
            r.pop("discarded", None)
        _write(f, r)
        return r


def summary(p: pathlib.Path, sids: list[str]) -> dict:
    """每镜版本数（不含废弃的）和当前版本，给镜头板 / 项目页显示。不触发迁移以外的写。"""
    out = {}
    for sid in sids:
        if not take_dir(p, sid).exists() and not current_path(p, sid).exists():
            continue
        t = list_takes(p, sid)
        n = sum(1 for r in t["takes"] if not r.get("discarded"))
        out[sid] = {"n": n, "current": t["current"]}
    return out
