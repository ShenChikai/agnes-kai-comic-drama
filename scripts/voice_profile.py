"""粗测各视频片段人声的音高（F0 中位数/分布）与亮度（频谱质心），用来比较跨镜头音色是否一致。
用法：python scripts/voice_profile.py <视频1> [<视频2> ...]   （需要 numpy；.venv 里没有时用系统 python）
粗测：自相关估 F0，只看浊音帧。数值用来横向比较同一角色在不同镜头的音高，不是精确测量。"""
import subprocess, sys, pathlib
import numpy as np

SR = 16000

def load(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768

def profile(x):
    n = int(0.04 * SR); hop = n // 2
    f0s, cents = [], []
    win = np.hanning(n)
    energies = [np.sqrt(np.mean(x[i:i + n] ** 2)) for i in range(0, len(x) - n, hop)]
    thr = max(np.percentile(energies, 60), 0.01)
    freqs = np.fft.rfftfreq(n, 1 / SR)
    for k, i in enumerate(range(0, len(x) - n, hop)):
        fr = x[i:i + n]
        if energies[k] < thr:
            continue
        fr = (fr - fr.mean()) * win
        ac = np.correlate(fr, fr, "full")[n - 1:]
        lo, hi = int(SR / 300), int(SR / 70)
        lag = lo + np.argmax(ac[lo:hi])
        if ac[lag] > 0.35 * ac[0]:            # 有足够周期性才算浊音
            f0s.append(SR / lag)
            mag = np.abs(np.fft.rfft(fr))
            cents.append((freqs * mag).sum() / mag.sum())
    if not f0s:
        return None
    f0s = np.array(f0s)
    return np.median(f0s), np.percentile(f0s, 25), np.percentile(f0s, 75), np.median(cents), len(f0s)

if __name__ == "__main__":
    for p in sys.argv[1:]:
        r = profile(load(p))
        name = "/".join(pathlib.Path(p).parts[-2:])
        print(f"{name:28s}" + ("无浊音" if r is None else
              f"F0 中位 {r[0]:6.1f}Hz  (25–75%: {r[1]:5.1f}–{r[2]:5.1f})  质心 {r[3]:6.0f}Hz  浊音帧 {r[4]}"))
