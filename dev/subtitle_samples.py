"""Made-up subtitles with known problems, for testing the subtitle analysis.

All text is written for these tests; nothing comes from a real subtitle.
"""
import random

SV = [
    "Jag vet inte vad du pratar om.", "Vi måste gå härifrån innan det blir mörkt.",
    "Hon sa att hon skulle komma tillbaka i morgon.", "Det här är inte så lätt som det ser ut.",
    "Kan du hjälpa mig med väskorna?", "Han har aldrig varit här förut.",
    "Varför sitter du ensam i köket?", "Vi får se vad som händer i kväll.",
    "Jag förstår precis vad du menar.", "Är du säker på att dörren är låst?",
    "Ge mig nycklarna, så kör jag.", "Hör du mig? Svara om du hör mig.",
    "Det är för sent att ångra sig nu.", "Vi ses vid bron om en timme.",
    "Jag lovade att inte säga något.", "Hur länge har du vetat om det här?",
]
EN = [
    "I don't know what you're talking about.", "We have to get out of here before dark.",
    "She said she would come back tomorrow.", "This isn't as easy as it looks.",
    "Can you help me with the bags?", "He has never been here before.",
    "Why are you sitting alone in the kitchen?", "We'll see what happens tonight.",
    "I understand exactly what you mean.", "Are you sure the door is locked?",
    "Give me the keys, I'll drive.", "Can you hear me? Answer if you can hear me.",
    "It's too late to regret it now.", "See you at the bridge in an hour.",
    "I promised not to say anything.", "How long have you known about this?",
]


def _ts(t: float) -> str:
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)):03d}"


def build(lines: list[str], *, duration: float = 6000, n: int = 600, seed: int = 1,
          extra: dict[int, str] | None = None, stretch: float = 1.0) -> str:
    rnd = random.Random(seed)
    step = duration * 0.9 / n
    out = []
    for i in range(n):
        start = 30 + i * step * stretch
        text = (extra or {}).get(i) or rnd.choice(lines)
        out.append(f"{i + 1}\n{_ts(start)} --> {_ts(start + 2.2)}\n{text}\n")
    return "\n".join(out)


def strip_aao(text: str) -> str:
    return text.translate(str.maketrans("åäöÅÄÖ", "aaoAAO"))


def samples(duration: float = 6000) -> dict[str, bytes]:
    """name suffix -> file content"""
    good_sv = build(SV, duration=duration, seed=1)
    ads = {0: "Undertexter från www.example-subs.se", 599: "Synced and corrected by someone"}
    no_aao = strip_aao(build(SV, duration=duration, seed=2, extra=ads))
    spaces = build(SV, duration=duration, seed=3, extra={i: "Jag vet.Du vet inte,eller hur?" for i in range(5, 60, 6)})
    ocr_en = build(EN, duration=duration, seed=4, extra={i: t for i, t in zip(range(3, 300, 9),
                   ["l'm not going anywhere.", "Where is the 0ther one?", "| told you so.", "lt's over now."] * 20)})
    hi_en = build(EN, duration=duration, seed=5, extra={i: t for i, t in zip(range(2, 600, 15),
                  ["[DOOR SLAMS]", "JOHN: Over here!", "(SIGHS)", "♪ Soft music playing ♪"] * 20)})
    moji = build(SV, duration=duration, seed=6).encode("utf-8").decode("latin-1").encode("utf-8")
    wrong_lang = build(EN, duration=duration, seed=7)
    fps = build(SV, duration=duration / 0.9 * 0.995, seed=8, stretch=25 / 23.976)
    return {
        "good.sv.srt": good_sv.encode(),
        "noaao.sv.srt": no_aao.encode(),
        "spaces.sv.srt": spaces.encode(),
        "ocr.en.srt": ocr_en.encode(),
        "hi.en.srt": hi_en.encode(),
        "mojibake.sv.srt": moji,
        "wronglang.sv.srt": wrong_lang.encode(),
        "fps.sv.srt": fps.encode(),
        "cp1252.sv.srt": good_sv.encode("cp1252"),
    }
