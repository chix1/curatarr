"""Six made-up films, one per way subtitles arrive, for testing the goal (files next to the video, none inside).

    python dev/goal_cases.py /tmp/goal-media            # makes the films and what mock Bazarr can find for them
    GOAL_CASES=1 python dev/mock_services.py /tmp/goal-media

Each is 25 minutes of a small still picture with silent audio, so files are tiny but the timing is film-like.
"""
import json
import random
import subprocess
import sys
from pathlib import Path

MOVIES = [{"ratingKey": str(401 + i), "title": t, "year": 2020 + i, "tmdb": str(700001 + i), "imdb": f"tt70000{i + 1:02d}",
           "file": f"movies/{t} ({2020 + i})/{t} ({2020 + i}).{ext}", "color": c}
          for i, (t, ext, c) in enumerate([("Both Inside", "mkv", "0x34495e"), ("English Inside", "mkv", "0x16a085"), ("Only Hearing Impaired", "mkv", "0x8e44ad"),
                                           ("Weak Swedish", "mkv", "0xd35400"), ("Packed As Mp4", "mp4", "0x7f8c8d"), ("Nothing Fits", "mkv", "0xc0392b")])]
WHO = {"en": ["the doctor", "my brother", "the captain", "her sister", "the old man", "your friend"],
       "sv": ["läkaren", "min bror", "kaptenen", "hennes syster", "den gamle mannen", "din vän"]}
DO = {"en": ["waited by the window", "never came back", "opened the wrong door", "lost the key again", "knew about the letter", "left before the storm"],
      "sv": ["väntade vid fönstret", "kom aldrig tillbaka", "öppnade fel dörr", "tappade nyckeln igen", "kände till brevet", "gick före stormen"]}
WHEN = {"en": ["yesterday", "after the war", "last winter", "in the morning", "that night", "years ago"],
        "sv": ["igår", "efter kriget", "förra vintern", "på morgonen", "den kvällen", "för många år sedan"]}
CUES = ["[DOOR SLAMS]", "(SIGHS)", "[THUNDER RUMBLING]", "♪ Soft music playing ♪"]
LENGTH = 1500


def script(seed: int) -> list[tuple[float, float, tuple[int, int, int]]]:
    r, t, out = random.Random(seed), 20.0, []
    while t < LENGTH - 20:
        d = r.uniform(1.1, 3.4)
        out.append((t, t + d, (r.randrange(6), r.randrange(6), r.randrange(6))))
        t += d + (r.uniform(8, 30) if r.random() < 0.12 else r.uniform(0.15, 2.5))
    return out


def ts(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt(sc, lang: str, *, hi=False, shift=0.0, scale=1.0, ad=False) -> str:
    rows = []
    for i, (a, b, (w, d, n)) in enumerate(sc):
        s = f"{WHO[lang][w]} {DO[lang][d]} {WHEN[lang][n]}."
        s = s[0].upper() + s[1:]
        if hi and i % 9 == 4:
            s = "JOHN: " + s
        rows.append((a, b, s))
        if hi and i % 7 == 3 and i + 1 < len(sc) and sc[i + 1][0] - b > 1.0:
            rows.append((b + 0.1, sc[i + 1][0] - 0.1, CUES[i % 4]))
    if ad:
        rows.insert(0, (2.0, 6.0, "Undertexter från www.example-subs.se"))
    return "\n".join(f"{k + 1}\n{ts(a * scale + shift)} --> {ts(b * scale + shift)}\n{t}\n" for k, (a, b, t) in enumerate(rows))


def make(path: Path, tracks: list[tuple[str, str, str, str]]):
    """tracks: (iso3, title, disposition, text)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x203040:size=320x180:rate=5:duration={LENGTH}",
           "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={LENGTH}"]
    tmp = []
    for k, t in enumerate(tracks):
        f = path.with_name(f"tmp{k}.srt")
        f.write_text(t[3])
        tmp.append(f)
        cmd += ["-i", str(f)]
    cmd += ["-map", "0:v", "-map", "1:a", "-map", "1:a"]
    for k, (iso, title, disp, _) in enumerate(tracks):
        cmd += ["-map", f"{k + 2}:s", f"-metadata:s:s:{k}", f"language={iso}", f"-metadata:s:s:{k}", f"title={title}", f"-disposition:s:{k}", disp]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-b:a", "32k", "-c:s", "mov_text" if path.suffix == ".mp4" else "srt",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=ger", str(path)]
    subprocess.run(cmd, check=True)
    for f in tmp:
        f.unlink()


if __name__ == "__main__":
    root = Path(sys.argv[1])
    sc = [script(100 + i) for i in range(6)]
    en = lambda i, **k: srt(sc[i], "en", **k)
    sv = lambda i, **k: srt(sc[i], "sv", **k)
    p = [root / m["file"] for m in MOVIES]
    make(p[0], [("eng", "English", "0", en(0)), ("swe", "Swedish", "0", sv(0)), ("dan", "Danish", "0", sv(0))])
    make(p[1], [("eng", "English", "0", en(1))])
    make(p[2], [("eng", "English SDH", "hearing_impaired", en(2, hi=True))])
    make(p[3], [("eng", "English SDH", "hearing_impaired", en(3, hi=True))])
    make(p[4], [("eng", "English", "0", en(4))])
    p[4].with_name(p[4].stem + ".sv.srt").write_text(sv(4, ad=True))
    make(p[5], [("eng", "English", "0", en(5))])
    # What mock Bazarr finds: Radarr id -> matches. 80 and up is above its minimum score.
    wrong = lambda s, **k: srt(script(s), "sv", **k)
    found = {2: [(92, "English.Inside.1080p.BluRay", sv(1, shift=1.4))],
             3: [(88, "Only.Hearing.Impaired.1080p.WEB", sv(2))],
             4: [(74, "Weak.Swedish.Another.Film", wrong(900)), (61, "Weak.Swedish.PAL.DVDRip", sv(3, shift=7.3, scale=23.976 / 25))],
             6: [(70, "Nothing.Fits.A", wrong(901)), (66, "Nothing.Fits.B", wrong(902)), (52, "Nothing.Fits.C", wrong(903))]}
    out = root / "bazarr-finds.json"
    out.write_text(json.dumps({str(k): [{"score": a, "release": b, "text": c} for a, b, c in v] for k, v in found.items()}))
    print("films in", root)
