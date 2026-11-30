"""跨镜头音高统一（原型）：逐个片段测人声音高中位数，整体变调到同一个目标音高，视频流原样复制。

Agnes 每镜人声独立生成、没有音色锁定，同一角色相邻镜头可能差 4–5 个半音。
这里把整段音轨（人声连同环境音）一起变调。变调幅度不大时环境音的变化听不出来。

用法：python scripts/voice_normalize.py <输出目录> <目标Hz|auto> <视频1> [<视频2> ...]
      [--formant shifted|preserved|both]  默认 both：两种各出一份，用来 A/B 对比
  auto：取所有输入片段音高中位数的中位数作为目标
  formant=shifted   共振峰跟着变：音高降，声音也变「大」变厚，更容易把不同镜头的音色拉近
  formant=preserved 共振峰不动：只改音高，音质保留原样，听感更自然
（需要 numpy；.venv 里没有时用系统 python）
"""
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from voice_profile import load, profile  # noqa: E402

MAX_SEMITONES = 7  # 变调上限：超过这个幅度失真明显，宁可整镜重做


def semitones(ratio: float) -> float:
    import math
    return 12 * math.log2(ratio)


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    formant = "both"
    if "--formant" in sys.argv:
        formant = sys.argv[sys.argv.index("--formant") + 1]
        args.remove(formant)
    if len(args) < 3:
        sys.exit(__doc__)
    out_dir, target, videos = pathlib.Path(args[0]), args[1], args[2:]
    out_dir.mkdir(parents=True, exist_ok=True)

    f0 = {}
    for v in videos:
        r = profile(load(v))
        if r is None:
            print(f"{v}: 没有检测到浊音，跳过")
            continue
        f0[v] = r[0]
    if not f0:
        sys.exit("没有可处理的片段")
    if target == "auto":
        target_hz = sorted(f0.values())[len(f0) // 2]
    else:
        target_hz = float(target)
    print(f"目标音高 {target_hz:.1f}Hz")

    modes = ["shifted", "preserved"] if formant == "both" else [formant]
    for v, hz in f0.items():
        ratio = target_hz / hz
        st = semitones(ratio)
        if abs(st) > MAX_SEMITONES:
            ratio = 2 ** ((MAX_SEMITONES if st > 0 else -MAX_SEMITONES) / 12)
        src = pathlib.Path(v)
        tag = src.parent.name.replace("videos_", "") or "videos"
        for m in modes:
            out = out_dir / f"{tag}_{src.stem}_{m}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src),
                            "-af", f"rubberband=pitch={ratio:.4f}:formant={m}:pitchq=quality",
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out)], check=True)
            new = profile(load(str(out)))
            print(f"{tag}/{src.name}  {hz:6.1f}Hz → 变调 {semitones(ratio):+5.1f} 半音 [{m}] → 实测 {new[0]:6.1f}Hz  {out.name}")


if __name__ == "__main__":
    main()
