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
ANALYSER_VERSION = 2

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
CREATE INDEX IF NOT EXISTS subtitle_grade ON subtitle(grade);
"""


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


def _example(lst: list, text: str, start: float | None = None, n: int = 4):
    if len(lst) < n and not any(e["text"] == text[:140] for e in lst):
        lst.append({"t": round(start, 1) if start is not None else None, "text": text[:140]})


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
            if len(unknown_examples) < 4 and unknown[lw] == 1:
                _example(unknown_examples, line, start)
            if lang == "sv" and ("a" in lw or "o" in lw):
                found = [v for v in _variants(lw) if v in own]
                if len(found) == 1:
                    aao_sure[f"{lw}→{found[0]}"] += 1
                elif len(found) > 1:
                    aao_ambiguous[f"{lw}→{'/'.join(sorted(found)[:3])}"] += 1

    if broken:
        n_moji, moji = broken, moji_examples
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
        add("no_aao", 1, "high", False, [], aao_pct=m["aao_pct"])
    elif m["aao_sure"] + m["aao_ambiguous"]:
        p_sure = min(20, 800 * m["aao_sure"] / max(1, tokens_total))
        p_amb = min(15, 800 * m["aao_ambiguous"] / max(1, tokens_total))
        score -= p_sure + p_amb; auto_penalty += p_sure
        add("aao", m["aao_sure"] + m["aao_ambiguous"], "medium", False, [], sure=m["aao_sure"],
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
        p = min(35, (m["unknown_pct"] - 4) * 4)
        score -= p
        add("unknown_words", round(m["unknown_pct"]), "medium" if m["unknown_pct"] < 10 else "high", False,
            unknown_examples, pct=m["unknown_pct"], words=m["unknown_top"])
    if n_overlap + n_bad:
        p = min(15, 300 * (n_overlap + n_bad) / lines)
        score -= p
        add("timing", n_overlap + n_bad, "low", False, overlaps + bad_dur, overlaps=n_overlap, bad=n_bad)
    if n_long:
        add("long_lines", n_long, "low", False, long_cues)
    if n_hi and not forced:
        share = n_hi / lines
        m["hi_pct"] = round(100 * share, 1)
        add("hi", n_hi, "info", True, hi, pct=m["hi_pct"])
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
    return {"metrics": m, "issues": issues, "score": score, "grade": grade(score),
            "grade_after": grade(after), "encoding": encoding, "detected_lang": detected}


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
        ref = str(s.get("index", i))
        keep_embedded.add(ref)
        codec = (s.get("codec") or "").lower()
        await db.execute_nocommit(
            "INSERT INTO subtitle (media_file_id, item_id, kind, ref, format, language, forced, sdh, title, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(media_file_id, kind, ref) DO UPDATE SET format=excluded.format, "
            "language=excluded.language, forced=excluded.forced, sdh=excluded.sdh, title=excluded.title, status=excluded.status",
            (row["id"], row["item_id"], "embedded", ref, codec or None, s.get("language"), int(bool(s.get("forced"))),
             int(bool(s.get("sdh"))), s.get("title"), "image" if codec in IMAGE_CODECS else "embedded"))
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
            "status, error, grade, score, grade_after, detected_lang, encoding, metrics, issues, analysed_at, version) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(media_file_id, kind, ref) DO UPDATE SET "
            "format=excluded.format, language=excluded.language, forced=excluded.forced, sdh=excluded.sdh, size=excluded.size, "
            "mtime=excluded.mtime, status=excluded.status, error=excluded.error, grade=excluded.grade, score=excluded.score, "
            "grade_after=excluded.grade_after, detected_lang=excluded.detected_lang, encoding=excluded.encoding, "
            "metrics=excluded.metrics, issues=excluded.issues, analysed_at=excluded.analysed_at, version=excluded.version",
            (*base, status, result.get("error"), result.get("grade"), result.get("score"), result.get("grade_after"),
             result.get("detected_lang"), result.get("encoding"), json.dumps(result.get("metrics") or {}),
             json.dumps(result.get("issues") or []), datetime.now(timezone.utc).isoformat(timespec="seconds"),
             ANALYSER_VERSION))
    await _delete_missing(row["id"], "external", keep)
    await db.execute_nocommit("UPDATE media_file SET subs_sig=?, subs_checked_at=? WHERE id=?",
                              (sig, datetime.now(timezone.utc).isoformat(timespec="seconds"), row["id"]))
    return counts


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
    out = {k: r[k] for k in ("id", "item_id", "media_file_id", "kind", "ref", "format", "language", "status", "error",
                             "grade", "score", "grade_after", "detected_lang", "encoding", "analysed_at")}
    out["forced"], out["sdh"] = bool(r["forced"]), bool(r["sdh"])
    out["metrics"] = json.loads(r.get("metrics") or "{}")
    out["issues"] = json.loads(r.get("issues") or "[]")
    return out


async def for_item(item_id: int) -> list[dict]:
    rows = await db.fetchall("SELECT s.* FROM subtitle s WHERE s.item_id=? OR s.item_id IN (SELECT id FROM item WHERE parent_id=?) "
                             "ORDER BY s.kind DESC, s.language, s.ref", (item_id, item_id))
    return [_row(r) for r in rows]


async def overview() -> dict:
    grades = {r["grade"] or "-": r["n"] for r in await db.fetchall(
        "SELECT grade, count(*) AS n FROM subtitle WHERE kind='external' AND status='ok' GROUP BY grade")}
    status = {r["status"]: r["n"] for r in await db.fetchall(
        "SELECT status, count(*) AS n FROM subtitle GROUP BY status")}
    auto = (await db.fetchone("SELECT count(*) AS n FROM subtitle WHERE status='ok' AND grade_after < grade"))["n"]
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
    return {"grades": grades, "status": status, "auto_fixable": auto, "issues": dict(issues), "labels": ISSUE_LABELS,
            "missing": missing, "files_pending": pending, "dictionaries": dictionaries()}


async def listing(*, grade: str | None = None, issue: str | None = None, language: str | None = None,
                  q: str | None = None, sort: str = "score", auto: bool = False, limit: int = 100, offset: int = 0) -> dict:
    where = ["s.kind='external'", "s.status IN ('ok','error')"]
    args: list = []
    if auto:
        where.append("s.grade_after < s.grade")
    if grade:
        where.append("s.grade IN (" + ",".join("?" * len(grade)) + ")"); args += list(grade)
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
