#!/usr/bin/env python3
"""Create a fixed, crossfaded TV mix from existing local wedding audio."""
import json
import math
import pathlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
MEDIA = ROOT / "media"
OUT = MEDIA / "mix"
FADE = 3.0
TARGET = -16.0
PEAK = -2.0
# Gentle arrival -> romantic wedding songs -> warmer, upbeat finale.
ORDER = [
    "romantic-piano.mp3",
    "canon-in-d-cello-piano.mp3",
    "13-beautiful-in-white.mp3",
    "en-a-thousand-years-christina-perri.mp3",
    "en-perfect-ed-sheeran.mp3",
    "07-ngay-dau-tien.mp3",
    "vn-hon-ca-yeu-duc-phuc.mp3",
    "vn-anh-nang-cua-anh-duc-phuc.mp3",
    "em-dong-y-i-do-duc-phuc-911.mp3",
    "vn-le-duong-kai-dinh.mp3",
    "vn-cau-hon-van-mai-huong.mp3",
    "vn-cuoi-nhau-di-bui-anh-tuan-hien-ho.mp3",
    "vn-mai-mai-ben-nhau-noo-phuoc-thinh.mp3",
    "vn-mot-nha-da-lab.mp3",
]

def ffmpeg(*args, capture=False):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *map(str, args)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    return p.stderr

def duration(path):
    v = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                 "format=duration", "-of", "default=nk=1:nw=1", str(path)], text=True)
    return float(v.strip())

def detect_edges(path, total):
    log = ffmpeg("-i", path, "-af", "silencedetect=n=-45dB:d=0.3", "-f", "null", "-")
    spans = []
    begin = None
    for line in log.splitlines():
        a = re.search(r"silence_start:\s*([-\d.]+)", line)
        b = re.search(r"silence_end:\s*([-\d.]+)", line)
        if a:
            begin = float(a.group(1))
        if b and begin is not None:
            spans.append((begin, float(b.group(1))))
            begin = None
    if begin is not None:
        spans.append((begin, total))
    start = 0.0
    end = total
    for a, b in spans:
        if a <= 0.05:
            start = max(start, min(8.0, b - 0.15))
        if b >= total - 0.08:
            end = min(end, max(total - 8.0, a + 0.15))
    if end - start < 15:
        raise RuntimeError(f"Unexpectedly short trim: {path}")
    return max(0, start), min(total, end)

def trim_and_normalize(src, dst):
    total = duration(src)
    start, end = detect_edges(src, total)
    base = f"atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS"
    log = ffmpeg("-i", src, "-af", base + ",loudnorm=I=-16:TP=-2:LRA=11:print_format=json", "-f", "null", "-")
    matches = re.findall(r'\{\s*"input_i"[\s\S]*?\}', log)
    if not matches:
        raise RuntimeError(f"Unable to measure loudness: {src}")
    measured = json.loads(matches[-1])
    loudness = float(measured["input_i"])
    truepeak = float(measured["input_tp"])
    if not math.isfinite(loudness) or not math.isfinite(truepeak):
        raise RuntimeError(f"Invalid loudness: {src}")
    # Static gain preserves musical dynamics; limit gain by measured true peak.
    gain = min(TARGET - loudness, PEAK - truepeak)
    ffmpeg("-i", src, "-af", base + f",volume={gain:.4f}dB,aresample=44100",
           "-ac", "2", "-c:a", "flac", dst)
    actual = duration(dst)
    print(f"{src.name}: trim={start:.2f}/{total-end:.2f}s gain={gain:+.2f}dB duration={actual:.2f}s", flush=True)
    return actual

def main():
    raw = (MEDIA / "playlist.js").read_text(encoding="utf-8")
    catalog = json.loads(raw[raw.index("["):raw.rindex("]") + 1])
    by_file = {t["file"]: t for t in catalog}
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wedding-mix-") as temp:
        temp = pathlib.Path(temp)
        inputs = []
        chapters = []
        position = 0.0
        for i, name in enumerate(ORDER):
            src = MEDIA / "bgm" / name
            if name not in by_file or not src.is_file():
                raise FileNotFoundError(src)
            dst = temp / f"{i:02}.flac"
            actual = trim_and_normalize(src, dst)
            if actual <= FADE * 2:
                raise RuntimeError(f"Track too short: {src}")
            chapters.append({"title": by_file[name]["title"], "file": name,
                             "start": round(position, 3), "end": round(position + actual, 3)})
            position += actual - FADE
            inputs.append(dst)

        # Crossfade encoded waveforms offline, so only one decoder runs on TV.
        args = []
        for path in inputs:
            args.extend(["-i", path])
        graph = []
        prev = "[0:a]"
        for i in range(1, len(inputs)):
            out = f"[mix{i}]"
            graph.append(f"{prev}[{i}:a]acrossfade=d={FADE}:c1=qsin:c2=qsin{out}")
            prev = out
        graph.append(f"{prev}alimiter=limit=0.89:level=false:latency=true[out]")
        output = OUT / "wedding-continuous-v1.mp3"
        ffmpeg(*args, "-filter_complex", ";".join(graph), "-map", "[out]",
               "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100",
               "-ac", "2", output)
        actual = duration(output)
        expected = position + FADE
        if abs(actual - expected) > 0.5:
            raise RuntimeError(f"Duration mismatch: {actual} vs {expected}")
        if output.stat().st_size > 95 * 1024**2:
            raise RuntimeError("Mix exceeds safe GitHub file size")
        manifest = {"version": "1.3.0", "file": output.name, "duration": round(actual, 3),
                    "crossfade": FADE, "tracks": chapters}
        (OUT / "manifest.js").write_text("window.WEDDING_MIX = " + json.dumps(manifest, ensure_ascii=False, indent=2) + ";\n", encoding="utf-8")
        print(f"Mix ready: {actual/60:.2f} minutes, {output.stat().st_size/1024**2:.2f} MiB", flush=True)

if __name__ == "__main__":
    main()
