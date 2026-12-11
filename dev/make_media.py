"""Create tiny test media files matching dev/mock_services.py."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from mock_services import FOREIGN, MOVIES, SHOWS  # noqa: E402

root = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/curatarr-media")
SRT = "1\n00:00:00,500 --> 00:00:01,500\nHej!\n"


def make(path: Path, *, hdr=False, codec="libx264", subs=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=24:duration=2",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
    if subs:
        sub = path.with_suffix(".tmp.srt")
        sub.write_text(SRT)
        cmd += ["-i", str(sub)]
    cmd += ["-map", "0:v", "-map", "1:a", "-map", "1:a"]
    if subs:
        cmd += ["-map", "2:s", "-c:s", "srt", "-metadata:s:s:0", "language=eng"]
    cmd += ["-c:v", codec, "-c:a", "aac", "-ac:a:1", "6",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=Stereo",
            "-metadata:s:a:1", "language=swe", "-metadata:s:a:1", "title=Surround 5.1"]
    if hdr:
        cmd += ["-color_trc", "smpte2084", "-color_primaries", "bt2020", "-colorspace", "bt2020nc"]
    subprocess.run(cmd + [str(path)], check=True)
    if subs:
        sub.unlink()


from subtitle_samples import samples  # noqa: E402

SAMPLES = samples()
# External subtitles with known problems, per movie (the first stays the tiny one the player lab uses).
EXTRA_SUBS = {1: ["noaao.sv.srt", "ocr.en.srt"], 2: ["mojibake.sv.srt", "hi.en.srt", "fps.sv.2.srt"],
              3: ["good.sv.srt", "wronglang.sv.2.srt", "cp1252.sv.3.srt"]}

for i, m in enumerate(MOVIES):
    p = root / m["file"]
    make(p, hdr=(i == 2), subs=(i == 0), codec="libsvtav1" if i == 1 else "libx264")
    if i == 0:
        p.with_name(p.stem + ".sv.srt").write_text(SRT)
    for name in EXTRA_SUBS.get(i, []):
        sample = name.replace(".2.", ".").replace(".3.", ".")
        p.with_name(p.stem + "." + name).write_bytes(SAMPLES[sample])
for m in FOREIGN:
    make(root / m["file"])
for s in SHOWS:
    for season, ep, _ in s["episodes"]:
        p = root / "tv" / s["title"] / f"Season {season:02d}" / f"{s['title']} - S{season:02d}E{ep:02d}.mkv"
        make(p)
        if ep == 1:
            p.with_name(p.stem + ".sv.srt").write_text(SRT)
            p.with_name(p.stem + ".en.forced.srt").write_text(SRT)
print("media in", root)
