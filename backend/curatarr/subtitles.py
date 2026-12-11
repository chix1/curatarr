"""Subtitle inventory and grades.

Every subtitle track gets a row: embedded tracks from the file's track list, external files
from the folder next to the video. External text subtitles are read and measured; nothing is
ever changed here. Each measurement is stored on its own with a few examples, so the page can
show why a subtitle got its grade, and the grade is computed from them.

Reading is kept to what is needed: a title is only looked at again when its subtitle list in
Plex (or the last scan) changed, and an external file is only re-read when its size or time changed.
"""
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from . import db, events, jobs
from .scanner import find_sidecars, map_path

TEXT_FORMATS = {"srt", "ass", "ssa", "vtt", "sub"}
IMAGE_CODECS = {"pgs", "hdmv_pgs_subtitle", "vobsub", "dvd_subtitle", "dvb_subtitle", "dvdsub"}
DICT_DIR = Path(os.environ.get("CURATARR_DICT_DIR", "/usr/share/curatarr/dict"))
ANALYSER_VERSION = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS subtitle (
    id            INTEGER PRIMARY KEY,
    media_file_id INTEGER NOT NULL,
    item_id       INTEGER NOT NULL,
    kind          TEXT NOT NULL,            -- external | embedded
    ref           TEXT NOT NULL,            -- file name, or track index for embedded
    format        TEXT,
    language      TEXT,
    forced        INTEGER NOT NULL DEFAULT 0,
    sdh           INTEGER NOT NULL DEFAULT 0,
    title         TEXT,
    size          INTEGER,
    mtime         REAL,
    status        TEXT NOT NULL DEFAULT 'pending',   -- pending | ok | embedded | image | error | missing
    error         TEXT,
    grade         TEXT,                     -- A..F, null when not analysed
    score         INTEGER,
    grade_after   TEXT,                     -- expected grade after the safe automatic fixes
    detected_lang TEXT,
    encoding      TEXT,
    metrics       TEXT,                     -- json
    issues        TEXT,                     -- json list
    analysed_at   TEXT,
    version       INTEGER,
    UNIQUE (media_file_id, kind, ref)
);
CREATE INDEX IF NOT EXISTS subtitle_item ON subtitle(item_id);
CREATE TABLE IF NOT EXISTS bazarr_lock (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,             -- movie | series
    arr_id        INTEGER NOT NULL,          -- radarr movie id or sonarr series id
    item_id       INTEGER,
    title         TEXT,
    previous_profile INTEGER,
    locked_at     TEXT NOT NULL,
    checked_at    TEXT,
    UNIQUE (kind, arr_id)
);
CREATE INDEX IF NOT EXISTS subtitle_grade ON subtitle(grade);
"""


EXTRA_COLUMNS = (("score_after", "INTEGER"), ("approved_at", "TEXT"), ("approved_size", "INTEGER"),
                 ("approved_mtime", "REAL"), ("cache_path", "TEXT"))


async def migrate(conn):
    async with conn.execute("PRAGMA table_info(subtitle)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    for col, decl in EXTRA_COLUMNS:
        if col not in cols:
            await conn.execute(f"ALTER TABLE subtitle ADD COLUMN {col} {decl}")


def band(score) -> str | None:
    """Colour for a 0–100 score."""
    if score is None:
        return None
    return "green" if score >= 90 else "yellow" if score >= 75 else "orange" if score >= 50 else "red"


BAND_SQL = {"green": "s.score >= 90", "yellow": "s.score >= 75 AND s.score < 90",
            "orange": "s.score >= 50 AND s.score < 75", "red": "s.score < 50"}


# ---------------------------------------------------------------- dictionaries

@lru_cache(maxsize=4)
def words(lang: str) -> frozenset[str] | None:
    path = DICT_DIR / f"{lang}.txt"
    if not path.exists():
        return None
    with open(path, encoding="utf-8", errors="ignore") as f:
        return frozenset(w.strip().lower() for w in f if w.strip())


def dictionaries() -> dict:
    return {lang: bool((DICT_DIR / f"{lang}.txt").exists()) for lang in ("sv", "en")}


# ---------------------------------------------------------------- measurements

AD_PATTERNS = [r"https?://", r"\bwww\.", r"\b[\w-]+\.(com|net|org|se|nu|info|tv|io|to)\b",
               r"\bsub(title)?s?\s*(by|from)\b", r"\b(synced?|sync|corrected|ripped|encoded|resynced?)\s+(and\s+\w+\s+)?by\b",
               r"opensubtitles", r"addic7ed", r"subscene", r"podnapisi", r"yify", r"undertexter", r"swesub",
               r"downloaded\s+(from|by)", r"advertise\s+your", r"support\s+us", r"become\s+(a\s+)?vip",
               r"\btext(ning)?\s*:\s*\S", r"\b(översättning|översatt\s+av|svensk\s+text)\b", r"\bsubtitulos\b"]
AD_RE = re.compile("|".join(AD_PATTERNS), re.I)
HI_RE = re.compile(r"\[[^\]]{2,}\]|\([A-ZÅÄÖ][A-ZÅÄÖ\s,.'-]{2,}\)|♪|♫|^\s*-?\s*[A-ZÅÄÖ][A-ZÅÄÖ .'-]{1,25}:\s", re.M)
MOJIBAKE_RE = re.compile(r"Ã[\x80-\xbf¡-¿]|â€|Â[\xa0-\xbf]|Ã¥|Ã¤|Ã¶|Ã…|Ã„|Ã–|�")
SPACE_RE = re.compile(r"[a-zåäöéü]{2,}[!?,;][A-Za-zÅÄÖåäö]|[a-zåäöéü]{2,}\.[A-ZÅÄÖ][a-zåäö]")
OCR_TOKEN_RE = re.compile(r"\w*[|¦]\w*|\b[a-zåäö]+[0-9]+[a-zåäö]+\b|\b0[a-zåäö]{2,}\b|\b[a-zåäö]+[A-ZÅÄÖ]{2,}[a-zåäö]*\b"
                          r"|(?<![\w'])l'(m|ll|d|ve|s)\b|(?<![\w'])lt('s)?\b|(?<![\w'])l(?=\s+[a-zåäö])(?![\w'])")
WORD_RE = re.compile(r"[A-Za-zÅÄÖåäöÉéÜüÆæØø']+")
SENTENCE_START_RE = re.compile(r"(^|[.!?♪-]\s+|^\s*-\s*)$")
SWAPS = {"a": ("å", "ä"), "o": ("ö",), "A": ("Å", "Ä"), "O": ("Ö",)}


def _variants(word: str, limit: int = 64) -> set[str]:
    """Every way of putting å/ä/ö back on a word written with plain a/o."""
    out = {""}
    for ch in word:
        opts = (ch,) + SWAPS.get(ch, ())
        out = {p + o for p in out for o in opts}
        if len(out) > limit:
            return set()
    out.discard(word)
    return out


def _decode(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig",):
        try:
            return raw.decode(enc), "utf-8"
        except UnicodeDecodeError:
            pass
    return raw.decode("cp1252", "replace"), "cp1252"


def _example(lst: list, text: str, start: float | None = None, n: int = 4, hl: list[str] | None = None):
    """Keep the whole line (up to 300 characters) so it can be judged in context; hl marks the words in question."""
    if len(lst) < n and not any(e["text"] == text[:300] for e in lst):
        lst.append({"t": round(start, 1) if start is not None else None, "text": text[:300], **({"hl": hl} if hl else {})})


def analyse_text(raw: bytes, fmt: str, language: str | None, video_duration: float | None, forced: bool) -> dict:
    import pysubs2

    text, encoding = _decode(raw)
    m: dict = {"encoding": encoding}
    issues: list[dict] = []
    try:
        subs = pysubs2.SSAFile.from_string(text, format_=None if fmt not in ("srt", "ass", "ssa", "vtt") else
                                           {"srt": "srt", "ass": "ass", "ssa": "ssa", "vtt": "vtt"}[fmt])
    except Exception as exc:  # noqa: BLE001 - any parse failure is a finding, not a crash
        return {"error": f"Could not read the subtitle: {exc}"[:200]}
    cues = [(ev.start / 1000, ev.end / 1000, ev.plaintext.strip()) for ev in subs if not ev.is_comment]
    cues = [c for c in cues if c[2]]
    # Broken characters (UTF-8 read as Latin-1 and the like) are counted once, then the rest is
    # measured on a repaired copy, so they don't also show up as missing å/ä/ö and unknown words.
    broken = sum(1 for c in cues if MOJIBAKE_RE.search(c[2]))
    if broken:
        import ftfy
        moji_examples = []
        for c in cues:
            if MOJIBAKE_RE.search(c[2]):
                _example(moji_examples, c[2], c[0])
        cues = [(a, b, ftfy.fix_text(t)) for a, b, t in cues]
    cues.sort(key=lambda c: c[0])
    m["cues"] = len(cues)
    if not cues:
        return {"error": "The subtitle has no lines", "metrics": m}
    m["first"], m["last"] = round(cues[0][0], 1), round(max(c[1] for c in cues), 1)

    ads, hi, moji, space, ocr, overlaps, long_cues, bad_dur = [], [], [], [], [], [], [], []
    n_ads = n_hi = n_moji = n_space = n_ocr = n_overlap = n_long = n_bad = 0
    tokens_total = 0
    unknown = Counter()
    unknown_examples: list = []
    aao_sure, aao_ambiguous = Counter(), Counter()
    aao_examples: list = []
    no_aao_examples: list = []
    letters = special = 0
    hits = {"sv": 0, "en": 0}
    dict_sv, dict_en = words("sv"), words("en")
    lang = (language or "").lower()[:2]
    own = {"sv": dict_sv, "en": dict_en}.get(lang)
    prev_end = -1.0

    for start, end, line in cues:
        if AD_RE.search(line):
            n_ads += 1; _example(ads, line, start)
        if HI_RE.search(line):
            n_hi += 1; _example(hi, line, start)
        if SPACE_RE.search(line) and not AD_RE.search(line):
            n_space += 1; _example(space, line, start)
        if OCR_TOKEN_RE.search(line) and not AD_RE.search(line):
            n_ocr += 1; _example(ocr, line, start)
        if start < prev_end - 0.05:
            n_overlap += 1; _example(overlaps, line, start)
        if end - start > 10 and not HI_RE.search(line):
            n_long += 1; _example(long_cues, line, start)
        if end <= start:
            n_bad += 1; _example(bad_dur, line, start)
        prev_end = max(prev_end, end)
        if AD_RE.search(line):
            continue
        if len(line) > 25:
            _example(no_aao_examples, line, start)
        clean = HI_RE.sub(" ", line)
        for match in WORD_RE.finditer(clean):
            w = match.group(0).strip("'")
            if len(w) < 2:
                continue
            before = clean[:match.start()]
            names_allowed = w[0].isupper() and not SENTENCE_START_RE.search(before)
            lw = w.lower()
            letters += len(lw)
            special += sum(lw.count(c) for c in "åäö")
            tokens_total += 1
            if dict_sv and lw in dict_sv:
                hits["sv"] += 1
            if dict_en and lw in dict_en:
                hits["en"] += 1
            if own is None or names_allowed or lw in own:
                continue
            unknown[lw] += 1
            if len(unknown_examples) < 6 and unknown[lw] == 1:
                _example(unknown_examples, line, start, n=6, hl=[w])
            if lang == "sv" and ("a" in lw or "o" in lw):
                found = [v for v in _variants(lw) if v in own]
                if len(found) == 1:
                    aao_sure[f"{lw}→{found[0]}"] += 1
                elif len(found) > 1:
                    aao_ambiguous[f"{lw}→{'/'.join(sorted(found)[:3])}"] += 1
                if found:
                    _example(aao_examples, line, start, n=8, hl=[w])

    if broken:
        n_moji, moji = broken, moji_examples
    m["fp"] = fingerprint([c[2] for c in cues])
    m.update({"words": tokens_total, "ads": n_ads, "hi": n_hi, "mojibake": n_moji, "missing_space": n_space,
              "ocr": n_ocr, "overlaps": n_overlap, "long_cues": n_long, "bad_durations": n_bad})
    known = sum(unknown.values())
    m["unknown_pct"] = round(100 * known / tokens_total, 1) if tokens_total and own is not None else None
    m["unknown_top"] = [w for w, _ in unknown.most_common(12)]
    m["aao_sure"] = sum(aao_sure.values())
    m["aao_ambiguous"] = sum(aao_ambiguous.values())
    m["aao_top"] = [k for k, _ in (aao_sure + aao_ambiguous).most_common(10)]
    m["aao_pct"] = round(100 * special / letters, 2) if letters else None
    if dict_sv and dict_en and tokens_total >= 30:
        sv, en = hits["sv"] / tokens_total, hits["en"] / tokens_total
        m["lang_hits"] = {"sv": round(100 * sv), "en": round(100 * en)}
        m["detected_lang"] = "sv" if sv > en + 0.1 else "en" if en > sv + 0.1 else None

    def add(code, count, severity, auto, examples=None, **extra):
        if count:
            issues.append({"code": code, "count": count, "severity": severity, "auto": auto,
                           "examples": examples or [], **extra})

    # Score: start at 100 and take off per finding. The limits are to be calibrated with the test bench.
    score = 100.0
    auto_penalty = 0.0
    lines = max(1, len(cues))

    detected = m.get("detected_lang")
    if lang in ("sv", "en") and detected and detected != lang:
        add("wrong_language", 1, "high", False, [], detected=detected)
        score = min(score, 20)
    if n_moji:
        p = min(25, 5 + 100 * n_moji / lines)
        score -= p; auto_penalty += p
        add("encoding", n_moji, "high", True, moji)
    if n_ads:
        p = min(25, 8 * n_ads)
        score -= p; auto_penalty += p
        add("ads", n_ads, "medium", True, ads)
    wrong = any(i["code"] == "wrong_language" for i in issues)
    if wrong:
        pass
    elif lang == "sv" and m["aao_pct"] is not None and tokens_total > 200 and m["aao_pct"] < 0.6:
        score -= 45
        add("no_aao", 1, "high", False, no_aao_examples, aao_pct=m["aao_pct"])
    elif m["aao_sure"] + m["aao_ambiguous"]:
        p_sure = min(20, 800 * m["aao_sure"] / max(1, tokens_total))
        p_amb = min(15, 800 * m["aao_ambiguous"] / max(1, tokens_total))
        score -= p_sure + p_amb
        add("aao", m["aao_sure"] + m["aao_ambiguous"], "medium", False, aao_examples, sure=m["aao_sure"],
            ambiguous=m["aao_ambiguous"], words=m["aao_top"])
    if n_ocr:
        p = min(30, 600 * n_ocr / lines)
        score -= p
        add("ocr", n_ocr, "medium", False, ocr)
    if n_space:
        p = min(15, 300 * n_space / lines)
        score -= p; auto_penalty += p
        add("missing_space", n_space, "low", True, space)
    if not wrong and tokens_total >= 50 and m["unknown_pct"] is not None and m["unknown_pct"] > 4:
        # Information only: names, places and words made up for a film's world are "unknown" too,
        # so this does not lower the score.
        add("unknown_words", round(m["unknown_pct"]), "info", False,
            unknown_examples, pct=m["unknown_pct"], words=m["unknown_top"])
    if n_overlap + n_bad:
        p = min(15, 300 * (n_overlap + n_bad) / lines)
        score -= p
        add("timing", n_overlap + n_bad, "low", False, overlaps + bad_dur, overlaps=n_overlap, bad=n_bad)
    if n_long:
        add("long_lines", n_long, "low", False, long_cues)
    if n_hi and not forced:
        # The goal is a regular subtitle: hearing-impaired cues count against it, but only a little,
        # since "Clean & sync" removes them (cleanit no-sdh).
        share = n_hi / lines
        m["hi_pct"] = round(100 * share, 1)
        p = min(12, 3 + 100 * share)
        score -= p; auto_penalty += p
        add("hi", n_hi, "low", True, hi, pct=m["hi_pct"])
    if video_duration and video_duration > 600:
        if m["last"] > video_duration + 30:
            ratio = m["last"] / video_duration
            fps = next((name for name, r in (("25 → 23.976 fps", 25 / 23.976), ("23.976 → 25 fps", 23.976 / 25),
                                              ("24 → 23.976 fps", 24 / 23.976)) if abs(ratio - r) < 0.015), None)
            add("past_end", 1, "high", False, [], last=m["last"], duration=round(video_duration), fps=fps)
            score = min(score, 45)
        if not forced and len(cues) < max(40, video_duration / 120) and m["last"] < video_duration * 0.6:
            add("few_lines", len(cues), "medium", False, [])
            score -= 15

    score = max(0, round(score))
    after = max(0, min(100, round(score + auto_penalty)))
    return {"metrics": m, "issues": issues, "score": score, "grade": grade(score), "score_after": after,
            "grade_after": grade(after), "encoding": encoding, "detected_lang": detected}


def _norm_line(text: str) -> str:
    text = HI_RE.sub(" ", text)
    text = re.sub(r"<[^>]+>|\{[^}]*\}", " ", text)
    return re.sub(r"[^\wåäö]+", " ", text.lower()).strip()


def fingerprint(lines: list[str]) -> list[int]:
    """Small hashes of the normalised lines (tags, HI cues and punctuation removed), to tell
    whether two subtitles carry the same text: copies, SDH versions, re-timed versions."""
    import zlib
    out = set()
    for t in lines:
        n = _norm_line(t)
        if len(n) > 3:
            out.add(zlib.crc32(n.encode()) & 0xFFFFFF)
    return sorted(out)


def similarity(a: list[int], b: list[int]) -> float:
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    return len(sa & sb) / min(len(sa), len(sb))


def grade(score: float) -> str:
    return "A" if score >= 90 else "B" if score >= 80 else "C" if score >= 65 else "D" if score >= 50 else "F"


# ---------------------------------------------------------------- inventory

def _signature(subtitles: list, sidecars: list) -> str:
    """What Plex or the last scan says about a file's subtitles; a change means look again."""
    ext = sorted(f"{s.get('language')}|{bool(s.get('forced'))}|{bool(s.get('sdh'))}|{s.get('format')}" for s in sidecars or [])
    emb = sorted(f"{s.get('language')}|{bool(s.get('forced'))}|{s.get('codec')}" for s in subtitles or [])
    return json.dumps([ext, emb])


async def inventory_file(row: dict, mappings, *, force: bool = False, job_id=None) -> dict:
    """Bring the subtitle rows of one media file up to date. Returns counts."""
    counts = {"read": 0, "unchanged": 0, "missing": 0}
    subtitles = json.loads(row.get("subtitles") or "[]")
    sidecars_known = json.loads(row.get("sidecars") or "[]")
    sig = _signature(subtitles, sidecars_known)

    # Embedded tracks: recorded, not read (that would mean reading the whole video file).
    keep_embedded = set()
    for i, s in enumerate(subtitles):
        ref = str(i)                     # order among the file's subtitle tracks (ffmpeg's 0:s:N)
        keep_embedded.add(ref)
        codec = (s.get("codec") or "").lower()
        status = "image" if codec in IMAGE_CODECS else "embedded"
        # A track that was read keeps its result until the video file changes.
        await db.execute_nocommit(
            "INSERT INTO subtitle (media_file_id, item_id, kind, ref, format, language, forced, sdh, title, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(media_file_id, kind, ref) DO UPDATE SET format=excluded.format, "
            "language=excluded.language, forced=excluded.forced, sdh=excluded.sdh, title=excluded.title, "
            "status=CASE WHEN subtitle.status IN ('ok','error') AND excluded.status='embedded' "
            "AND (subtitle.size IS ? OR subtitle.size IS ? OR subtitle.size IS NULL) THEN subtitle.status ELSE excluded.status END",
            (row["id"], row["item_id"], "embedded", ref, codec or None, s.get("language"), int(bool(s.get("forced"))),
             int(bool(s.get("sdh"))), s.get("title"), status, row.get("size"), row.get("plex_size")))
    await _delete_missing(row["id"], "embedded", keep_embedded)

    outdated = await db.fetchone("SELECT 1 FROM subtitle WHERE media_file_id=? AND kind='external' AND status IN ('ok','error') "
                                 "AND coalesce(version, 0) < ?", (row["id"], ANALYSER_VERSION))
    if not force and not outdated and row.get("subs_sig") == sig and row.get("subs_checked_at"):
        counts["unchanged"] += 1
        return counts

    local = row.get("local_path") or map_path(row["plex_path"], mappings)
    if not local or not os.path.exists(local):
        counts["missing"] += 1
        return counts
    found = find_sidecars(local)
    keep = set()
    duration = row.get("duration")
    for sc in found:
        keep.add(sc["file"])
        old = await db.fetchone("SELECT id, size, mtime, status, version FROM subtitle WHERE media_file_id=? AND kind='external' AND ref=?",
                                (row["id"], sc["file"]))
        same = (old and not force and old["size"] == sc.get("size") and old["mtime"] == sc.get("mtime")
                and old["status"] in ("ok", "error") and old["version"] == ANALYSER_VERSION)
        base = (row["id"], row["item_id"], "external", sc["file"], sc.get("format"), sc.get("language"),
                int(bool(sc.get("forced"))), int(bool(sc.get("sdh"))), sc.get("size"), sc.get("mtime"))
        if same:
            counts["unchanged"] += 1
            continue
        result: dict = {}
        if (sc.get("format") or "") in TEXT_FORMATS:
            try:
                raw = (Path(local).parent / sc["file"]).read_bytes()
                result = analyse_text(raw, sc.get("format") or "srt", sc.get("language"), duration, bool(sc.get("forced")))
            except OSError as exc:
                result = {"error": f"Could not read the file: {exc}"[:200]}
        else:
            result = {"error": "Not a text subtitle"}
        counts["read"] += 1
        status = "error" if result.get("error") else "ok"
        await db.execute_nocommit(
            "INSERT INTO subtitle (media_file_id, item_id, kind, ref, format, language, forced, sdh, size, mtime, "
            "status, error, grade, score, grade_after, detected_lang, encoding, metrics, issues, analysed_at, version, score_after) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(media_file_id, kind, ref) DO UPDATE SET "
            "format=excluded.format, language=excluded.language, forced=excluded.forced, sdh=excluded.sdh, size=excluded.size, "
            "mtime=excluded.mtime, status=excluded.status, error=excluded.error, grade=excluded.grade, score=excluded.score, "
            "grade_after=excluded.grade_after, detected_lang=excluded.detected_lang, encoding=excluded.encoding, "
            "metrics=excluded.metrics, issues=excluded.issues, analysed_at=excluded.analysed_at, version=excluded.version, "
            "score_after=excluded.score_after",
            (*base, status, result.get("error"), result.get("grade"), result.get("score"), result.get("grade_after"),
             result.get("detected_lang"), result.get("encoding"), json.dumps(result.get("metrics") or {}),
             json.dumps(result.get("issues") or []), datetime.now(timezone.utc).isoformat(timespec="seconds"),
             ANALYSER_VERSION, result.get("score_after")))
    await _delete_missing(row["id"], "external", keep)
    await db.execute_nocommit("UPDATE media_file SET subs_sig=?, subs_checked_at=? WHERE id=?",
                              (sig, datetime.now(timezone.utc).isoformat(timespec="seconds"), row["id"]))
    return counts


TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}


_embedded_lock = None
EMBEDDED_READ_MBPS = 40


def _lowest_priority(args: list[str]) -> list[str]:
    """Run at the lowest CPU and disk priority, so Plex and the rest of the server come first."""
    import shutil
    out = list(args)
    if shutil.which("ionice"):
        out = ["ionice", "-c", "3"] + out
    if shutil.which("nice"):
        out = ["nice", "-n", "19"] + out
    return out


async def _mark_embedded(file_id: int, refs, status: str, error: str | None):
    for ref in refs:
        await db.execute_nocommit("UPDATE subtitle SET status=?, error=? WHERE media_file_id=? AND kind='embedded' AND ref=?",
                                  (status, error, file_id, str(ref)))


async def read_embedded(row: dict, mappings, *, job=None) -> dict:
    """Copy the embedded text subtitles of one file out with ffmpeg, cache them in /config and score
    them like external ones.

    ffmpeg has to read the whole video file for this. To keep the server responsive it reads at
    most EMBEDDED_READ_MBPS, at the lowest CPU and disk priority, and only one file at a time."""
    import asyncio

    from .db import CONFIG_DIR

    global _embedded_lock
    if _embedded_lock is None:
        _embedded_lock = asyncio.Lock()
    rows = await db.fetchall("SELECT ref FROM subtitle WHERE media_file_id=? AND kind='embedded'", (row["id"],))
    refs = [r["ref"] for r in rows]
    local = row.get("local_path") or map_path(row["plex_path"], mappings)
    if not local or not os.path.exists(local):
        msg = "The video file is not reachable inside the container"
        await _mark_embedded(row["id"], refs, "error", msg)
        return {"error": msg}
    st = os.stat(local)
    probe = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-select_streams", "s", "-show_entries",
        "stream=index,codec_name:stream_tags=language,title:stream_disposition=forced,hearing_impaired",
        "-show_entries", "format=duration", "-of", "json", local,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await probe.communicate()
    try:
        info = json.loads(out or b"{}")
    except ValueError:
        info = {}
    streams = info.get("streams", [])
    duration = float((info.get("format") or {}).get("duration") or row.get("duration") or 0)
    if probe.returncode != 0:
        msg = f"ffprobe could not read the file: {(err or b'').decode(errors='replace')[-200:]}"
        await _mark_embedded(row["id"], refs, "error", msg)
        return {"error": msg}
    text = [(n, (s.get("codec_name") or "").lower()) for n, s in enumerate(streams)
            if (s.get("codec_name") or "").lower() in TEXT_CODECS]
    # Tracks the file has but our list doesn't (Plex and the file disagree): add them, so nothing is skipped.
    for n, s in enumerate(streams):
        if str(n) not in refs:
            tags, disp = s.get("tags") or {}, s.get("disposition") or {}
            from . import languages
            lang = languages.normalize(tags.get("language")) if tags.get("language") else None
            await db.execute_nocommit(
                "INSERT OR IGNORE INTO subtitle (media_file_id, item_id, kind, ref, format, language, forced, sdh, title, status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (row["id"], row["item_id"], "embedded", str(n), (s.get("codec_name") or "").lower(), lang,
                 int(bool(disp.get("forced"))), int(bool(disp.get("hearing_impaired"))), tags.get("title"),
                 "embedded" if (s.get("codec_name") or "").lower() in TEXT_CODECS else "image"))
    if not text:
        return {"read": 0, "image": len(streams)}

    cache = CONFIG_DIR / "subcache" / str(row["id"])
    cache.mkdir(parents=True, exist_ok=True)
    # Read speed as a multiple of real time: EMBEDDED_READ_MBPS divided by the file's own data rate.
    per_second = st.st_size / duration if duration else 0
    readrate = max(1.0, round(EMBEDDED_READ_MBPS * 1_000_000 / per_second, 1)) if per_second else None
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-progress", "pipe:1", "-nostats"]
    if readrate:
        args += ["-readrate", str(readrate)]
    args += ["-i", local]
    for n, _ in text:
        args += ["-map", f"0:s:{n}", "-c:s", "srt", str(cache / f"{n}.srt")]

    async with _embedded_lock:
        proc = await asyncio.create_subprocess_exec(*_lowest_priority(args), stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        last_report = 0.0
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                key, _, value = line.decode(errors="ignore").strip().partition("=")
                if key == "out_time_us" and value.isdigit() and duration and job:
                    pct = min(100, int(int(value) / 1_000_000 / duration * 100))
                    now = asyncio.get_running_loop().time()
                    if now - last_report > 3:
                        last_report = now
                        await job.advance(0, message=f"Reading {Path(local).name}: {pct}%")
            err = await proc.stderr.read()
            await proc.wait()
        except asyncio.CancelledError:
            proc.terminate()
            raise
    if proc.returncode != 0:
        msg = f"ffmpeg could not copy the subtitles: {(err or b'').decode(errors='replace')[-200:]}"
        await _mark_embedded(row["id"], [n for n, _ in text], "error", msg)
        return {"error": msg}
    read = 0
    for n, codec in text:
        path = cache / f"{n}.srt"
        sub = await db.fetchone("SELECT id, language, forced FROM subtitle WHERE media_file_id=? AND kind='embedded' AND ref=?",
                                (row["id"], str(n)))
        if not sub:
            continue
        if not path.exists() or path.stat().st_size == 0:
            await _mark_embedded(row["id"], [n], "error", "ffmpeg wrote nothing for this track (empty track?)")
            continue
        result = analyse_text(path.read_bytes(), "srt", sub["language"], duration or row.get("duration"), bool(sub["forced"]))
        status = "error" if result.get("error") else "ok"
        await db.execute_nocommit(
            "UPDATE subtitle SET status=?, error=?, grade=?, score=?, grade_after=?, score_after=?, detected_lang=?, "
            "encoding=?, metrics=?, issues=?, analysed_at=?, version=?, size=?, mtime=?, cache_path=? WHERE id=?",
            (status, result.get("error"), result.get("grade"), result.get("score"), result.get("grade_after"),
             result.get("score_after"), result.get("detected_lang"), result.get("encoding"),
             json.dumps(result.get("metrics") or {}), json.dumps(result.get("issues") or []),
             datetime.now(timezone.utc).isoformat(timespec="seconds"), ANALYSER_VERSION, st.st_size, st.st_mtime,
             str(path), sub["id"]))
        read += 1
    return {"read": read, "image": len(streams) - len(text)}


async def read_embedded_job(job: jobs.Job, *, item_id: int | None = None):
    """Read embedded text subtitles: for one title, or a nightly batch of titles not read yet."""
    mappings = await db.get_setting("path_mappings")
    if item_id:
        rows = await db.fetchall("SELECT * FROM media_file WHERE item_id=? OR item_id IN (SELECT id FROM item WHERE parent_id=?)",
                                 (item_id, item_id))
    else:
        size = int(await db.get_setting("embedded_batch_size") or 20)
        rows = await db.fetchall(
            "SELECT f.* FROM media_file f WHERE EXISTS (SELECT 1 FROM subtitle s WHERE s.media_file_id=f.id "
            "AND s.kind='embedded' AND s.status='embedded') ORDER BY f.id LIMIT ?", (size,))
    await job.set_total(len(rows))
    totals = Counter()
    for r in rows:
        await job.checkpoint()
        await job.advance(0, message=f"Reading {Path(r['plex_path']).name}")
        res = await read_embedded(r, mappings, job=job)
        if res.get("error"):
            totals["error"] += 1
            await job.log("subtitles", f"{Path(r['plex_path']).name}: {res['error']}", level="warning",
                          item_id=r["item_id"])
        totals["read"] += res.get("read", 0)
        await db.commit()
        events.library_changed()
        await job.advance(message=Path(r["plex_path"]).name)
    left = (await db.fetchone("SELECT count(DISTINCT media_file_id) AS n FROM subtitle WHERE kind='embedded' AND status='embedded'"))["n"]
    msg = f"Embedded subtitles: read {totals['read']} tracks from {len(rows)} files" + (f", {left} files left" if not item_id else "")
    await job.log("subtitles", msg, level="success", item_id=item_id)
    return msg


async def approve(sub_id: int, approved: bool) -> dict:
    row = await db.fetchone("SELECT s.*, f.size AS file_size, f.mtime AS file_mtime FROM subtitle s "
                            "JOIN media_file f ON f.id=s.media_file_id WHERE s.id=?", (sub_id,))
    if not row:
        raise LookupError("Subtitle not found")
    if approved:
        size, mtime = (row["size"], row["mtime"]) if row["kind"] == "external" else (row["file_size"], row["file_mtime"])
        await db.execute("UPDATE subtitle SET approved_at=?, approved_size=?, approved_mtime=? WHERE id=?",
                         (datetime.now(timezone.utc).isoformat(timespec="seconds"), size, mtime, sub_id))
    else:
        await db.execute("UPDATE subtitle SET approved_at=NULL, approved_size=NULL, approved_mtime=NULL WHERE id=?", (sub_id,))
    await events.log("subtitles", f"{'Approved' if approved else 'Approval removed'}: {row['ref'] if row['kind'] == 'external' else 'embedded track ' + row['ref']}",
                     item_id=row["item_id"])
    events.item_changed(row["item_id"], None)
    return {"ok": True}


async def _delete_missing(file_id: int, kind: str, keep: set):
    rows = await db.fetchall("SELECT id, ref FROM subtitle WHERE media_file_id=? AND kind=?", (file_id, kind))
    gone = [r["id"] for r in rows if r["ref"] not in keep]
    for sid in gone:
        await db.execute_nocommit("DELETE FROM subtitle WHERE id=?", (sid,))


async def analyse(job: jobs.Job, *, mode: str = "pending", item_id: int | None = None):
    """pending: titles never checked or whose subtitle list changed. all: every title (reads every folder)."""
    mappings = await db.get_setting("path_mappings")
    if not words("sv") or not words("en"):
        await job.log("subtitles", "Word lists are missing; language and spelling checks are skipped", level="warning")
    where, args = "WHERE item_id IS NOT NULL", []
    if item_id:
        where += " AND (item_id=? OR item_id IN (SELECT id FROM item WHERE parent_id=?))"; args += [item_id, item_id]
    rows = await db.fetchall(f"SELECT * FROM media_file {where} ORDER BY id", tuple(args))
    if mode == "pending" and not item_id:
        # A newer analysis also counts as a change, so improved checks reach every subtitle once.
        outdated = {r["media_file_id"] for r in await db.fetchall(
            "SELECT DISTINCT media_file_id FROM subtitle WHERE kind='external' AND status IN ('ok','error') "
            "AND coalesce(version, 0) < ?", (ANALYSER_VERSION,))}
        rows = [r for r in rows if r["id"] in outdated or r.get("subs_checked_at") is None
                or r.get("subs_sig") != _signature(json.loads(r.get("subtitles") or "[]"), json.loads(r.get("sidecars") or "[]"))]
    await job.set_total(len(rows))
    totals = Counter()
    for i, r in enumerate(rows):
        await job.checkpoint()
        c = await inventory_file(r, mappings, force=(mode == "all" or bool(item_id)), job_id=job.id)
        totals.update(c)
        if i % 25 == 0:
            await db.commit()
            events.library_changed()
        await job.advance(message=Path(r["plex_path"]).name)
    await db.commit()
    events.library_changed()
    msg = (f"Subtitles: looked at {len(rows)} files, read {totals['read']} subtitle files, "
           f"{totals['unchanged']} unchanged" + (f", {totals['missing']} files not reachable" if totals["missing"] else ""))
    if item_id and not totals["read"] and not totals["unchanged"] and totals["missing"]:
        msg = "The video file is not reachable inside the container, so its subtitles could not be read. Check the path mappings."
        await job.log("subtitles", msg, level="warning", item_id=item_id)
        return msg
    await job.log("subtitles", msg, level="success", item_id=item_id)
    return msg


# ---------------------------------------------------------------- queries for the UI

ISSUE_LABELS = {
    "wrong_language": "Wrong language", "encoding": "Broken characters", "ads": "Ads",
    "no_aao": "Written without å/ä/ö", "aao": "å/ä/ö missing in words", "ocr": "OCR errors",
    "missing_space": "Missing spaces", "unknown_words": "Unknown words", "timing": "Overlapping or broken times",
    "long_lines": "Lines on screen very long", "hi": "Hearing-impaired tags", "past_end": "Runs past the end of the video",
    "few_lines": "Very few lines",
}


def _row(r: dict) -> dict:
    from .standards import SUB_FORMATS, language_name

    out = {k: r.get(k) for k in ("id", "item_id", "media_file_id", "kind", "ref", "format", "language", "title", "status",
                                 "error", "score", "score_after", "detected_lang", "encoding", "analysed_at", "approved_at")}
    out["forced"], out["sdh"] = bool(r["forced"]), bool(r["sdh"])
    out["band"], out["band_after"] = band(r.get("score")), band(r.get("score_after"))
    out["metrics"] = {k: v for k, v in json.loads(r.get("metrics") or "{}").items() if k != "fp"}
    out["issues"] = json.loads(r.get("issues") or "[]")
    out["language_name"] = language_name(r.get("language")) if r.get("language") else None
    out["format_name"] = SUB_FORMATS.get((r.get("format") or "").lower(), (r.get("format") or "?").upper())
    out["approved_changed"] = bool(r.get("approved_at")) and (
        (r["kind"] == "external" and (r.get("approved_size"), r.get("approved_mtime")) != (r.get("size"), r.get("mtime")))
        or (r["kind"] == "embedded" and r.get("file_size") is not None and r.get("approved_size") != r.get("file_size")))
    return out


async def for_item(item_id: int) -> list[dict]:
    from . import subfix
    rows = await db.fetchall(
        "SELECT s.*, f.size AS file_size, f.subtitles AS file_subs, i.kind AS item_kind, i.season, i.episode, "
        "i.title AS item_title FROM subtitle s JOIN media_file f ON f.id=s.media_file_id JOIN item i ON i.id=s.item_id "
        "WHERE s.item_id=? OR s.item_id IN (SELECT id FROM item WHERE parent_id=?) "
        "ORDER BY i.season, i.episode, s.kind DESC, s.language, s.ref", (item_id, item_id))
    out = []
    for r in rows:
        d = _row(r)
        if r["kind"] == "embedded":
            subs = json.loads(r.get("file_subs") or "[]")
            n = int(r["ref"]) if str(r["ref"]).isdigit() else -1
            d["default"] = bool(subs[n].get("default")) if 0 <= n < len(subs) else False
        else:
            d["default"] = False
        if r["item_kind"] == "episode":
            d["episode_label"] = f"S{(r['season'] or 0):02d}E{(r['episode'] or 0):02d}"
            d["episode_title"] = r["item_title"]
        out.append(d)
    # Role of every track in its language slot (winner, duplicate, SDH copy, forced …), per title.
    plans = {}
    for d in out:
        if d["item_id"] not in plans:
            plans[d["item_id"]] = await subfix.plan_for_item(d["item_id"])
        d.update(plans[d["item_id"]]["roles"].get(d["id"], {}))
    return out


async def overview() -> dict:
    bands = {}
    for name, cond in BAND_SQL.items():
        bands[name] = (await db.fetchone(f"SELECT count(*) AS n FROM subtitle s WHERE s.status='ok' AND {cond}"))["n"]
    approved = (await db.fetchone("SELECT count(*) AS n FROM subtitle WHERE approved_at IS NOT NULL"))["n"]
    embedded_unread = (await db.fetchone("SELECT count(*) AS n FROM subtitle WHERE kind='embedded' AND status='embedded'"))["n"]
    status = {r["status"]: r["n"] for r in await db.fetchall(
        "SELECT status, count(*) AS n FROM subtitle GROUP BY status")}
    auto = (await db.fetchone("SELECT count(*) AS n FROM subtitle WHERE status='ok' AND score_after > score AND score < 90 "
                              "AND approved_at IS NULL"))["n"]
    issues = Counter()
    for r in await db.fetchall("SELECT issues FROM subtitle WHERE status='ok' AND issues != '[]'"):
        for i in json.loads(r["issues"]):
            issues[i["code"]] += 1
    langs = await db.get_setting("subtitle_languages") or ["sv", "en"]
    missing = {}
    for lang in langs:
        missing[lang] = (await db.fetchone(
            "SELECT count(DISTINCT i.id) AS n FROM item i JOIN media_file f ON f.item_id=i.id "
            "WHERE i.kind IN ('movie','episode') AND f.sub_langs NOT LIKE ?", (f"%,{lang},%",)))["n"]
    pending = (await db.fetchone("SELECT count(*) AS n FROM media_file WHERE item_id IS NOT NULL AND subs_checked_at IS NULL"))["n"]
    return {"bands": bands, "approved": approved, "embedded_unread": embedded_unread, "status": status, "auto_fixable": auto, "issues": dict(issues), "labels": ISSUE_LABELS,
            "missing": missing, "files_pending": pending, "dictionaries": dictionaries()}


async def listing(*, bands: list[str] | None = None, issue: str | None = None, language: str | None = None,
                  q: str | None = None, sort: str = "score", auto: bool = False, approved: bool | None = None,
                  limit: int = 100, offset: int = 0) -> dict:
    where = ["s.status IN ('ok','error')"]
    args: list = []
    if auto:
        where.append("s.score_after > s.score AND s.score < 90 AND s.approved_at IS NULL")
    if bands:
        where.append("(" + " OR ".join(BAND_SQL[b] for b in bands if b in BAND_SQL) + ")")
    if approved is not None:
        where.append("s.approved_at IS NOT NULL" if approved else "s.approved_at IS NULL")
    if issue:
        where.append("s.issues LIKE ?"); args.append(f'%"code": "{issue}"%')
    if language:
        where.append("s.language=?"); args.append(language)
    if q:
        where.append("(i.title LIKE ? OR p.title LIKE ?)"); args += [f"%{q}%", f"%{q}%"]
    order = {"score": "s.status='ok', s.score ASC, i.title", "title": "coalesce(p.title, i.title), i.season, i.episode"}.get(sort, "s.score ASC")
    sql = (f"FROM subtitle s JOIN item i ON i.id=s.item_id LEFT JOIN item p ON p.id=i.parent_id WHERE {' AND '.join(where)}")
    total = (await db.fetchone(f"SELECT count(*) AS n {sql}", tuple(args)))["n"]
    rows = await db.fetchall(
        f"SELECT s.*, i.title AS item_title, i.year AS item_year, i.kind AS item_kind, i.season, i.episode, "
        f"p.title AS parent_title, p.id AS parent_id {sql} ORDER BY {order} LIMIT ? OFFSET ?",
        tuple(args) + (limit, offset))
    out = []
    for r in rows:
        d = _row(r)
        d.update({"title": r["item_title"], "year": r["item_year"], "item_kind": r["item_kind"], "season": r["season"],
                  "episode": r["episode"], "parent_title": r["parent_title"], "parent_id": r["parent_id"]})
        out.append(d)
    return {"total": total, "items": out}
