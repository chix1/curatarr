"""The goal, per movie and episode, and how far each title is from it.

  container   the video is an MKV file
  audio       only the audio tracks Muxarr's profile keeps
  en, sv      one regular subtitle file next to the video per wanted language: not SDH, not forced
  inside      no subtitle tracks left inside the video

Curate does the work; this module says what is true now, in words, from what is already in the
database. A title is "ready" when both subtitles are in place and checked, and only your OK is
missing (or given on its own, when you've set that). Embedded tracks stay until then.

It also holds the last resort before translation: when Bazarr has nothing above its minimum score,
the weaker matches are tried one by one. Bazarr's score only says how well the release names match.
What decides here is whether the lines fall where the film's own subtitle has them: another cut or
the wrong film doesn't line up anywhere, a subtitle that is merely shifted does, and can be synced.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, events

SCHEMA = """
CREATE TABLE IF NOT EXISTS goal_state (
    item_id    INTEGER PRIMARY KEY,
    state      TEXT NOT NULL,           -- done | ready | needs_you | working
    rows       TEXT NOT NULL,           -- json, see assess()
    next       TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS sub_try (
    id       INTEGER PRIMARY KEY,
    item_id  INTEGER NOT NULL,
    language TEXT NOT NULL,
    video    TEXT,
    provider TEXT,
    release  TEXT,
    score    REAL,
    result   TEXT NOT NULL,             -- fits | no_fit | unclear | failed
    note     TEXT,
    at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sub_try_item ON sub_try(item_id, language);
"""

LANG = {"sv": "Swedish", "en": "English"}
MIN_SCORE = 75                 # below this a subtitle is never approved on its own
MAX_HI_LEFT = 0.01             # share of lines that may still look like hearing-impaired cues


def name_of(lang: str) -> str:
    return LANG.get(lang, lang.upper())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def usable(w: dict | None) -> bool:
    """A subtitle that can become the title's one: text, and not a forced one (those only cover a few lines)."""
    return bool(w and not w["forced"] and w["status"] == "ok")


async def checked(sub: dict) -> dict | None:
    """The Clean & sync run this very file came out of, or went through without needing anything."""
    r = await db.fetchone("SELECT * FROM subfix WHERE item_id=? AND kind='fix' AND status='applied' AND substr(target, -length(?))=? AND result_size IS ? "
                          "ORDER BY id DESC LIMIT 1", (sub["item_id"], "/" + sub["ref"], "/" + sub["ref"], sub["size"]))
    return r or await db.fetchone(
        "SELECT * FROM subfix WHERE subtitle_id=? AND kind='fix' AND source_size IS ? AND source_mtime IS ? "
        "AND (message IS NULL OR message != 'Dry run') ORDER BY id DESC LIMIT 1", (sub["id"], sub["size"], sub["mtime"]))


def timing_of(fix: dict | None) -> str:
    """known | unsure: was the timing confirmed against something?"""
    if not fix:
        return "unsure"
    s = next((s for s in json.loads(fix["steps"] or "[]") if s.get("tool") == "ffsubsync"), {})
    return "known" if s.get("applied") or s.get("verdict") == "in_sync" else "unsure"


def hi_left(sub: dict) -> int:
    m = json.loads(sub.get("metrics") or "{}")
    # Lines with ♪ can be lyrics, which regular subtitles have too, so they're told apart (see music_left).
    n, cues = (m.get("hi") or 0) - (m.get("music") or 0), m.get("cues") or 0
    return n if n > max(3, cues * MAX_HI_LEFT) else 0


def music_left(sub: dict) -> int:
    return json.loads(sub.get("metrics") or "{}").get("music") or 0


async def language_row(item_id: int, lang: str, rows: list[dict], plan: dict, cur: dict | None) -> dict:
    out = {"key": lang, "label": name_of(lang), "state": "working", "text": "", "how": None, "warn": None, "subtitle_id": None, "file": None}
    w = next((r for r in rows if r["id"] == (plan["slots"].get(lang) or {}).get("winner")), None)
    inside = [r for r in rows if r["kind"] == "embedded" and r["language"] == lang and not r["forced"]]
    if not usable(w):
        if any(r["status"] == "embedded" for r in inside):
            return {**out, "text": "Inside the video; copied out at night"}
        why = "Only a forced one" if w and w["forced"] else "Only as pictures (PGS), which can't be checked" if any(r["status"] == "image" for r in inside) else "None"
        tried = await db.fetchone("SELECT count(*) AS n FROM sub_try WHERE item_id=? AND language=? AND provider != 'bazarr' AND result != 'fits'", (item_id, lang))
        stopped = cur and cur["status"] in ("needs_you", "failed")
        text = why + (f"; {tried['n']} weaker match{'es' if tried['n'] != 1 else ''} tried, none fits the film" if tried["n"] else "")
        return {**out, "state": "needs_you" if stopped else "missing", "text": text if stopped or why != "None" else "Not found yet"}
    out["subtitle_id"], out["score"] = w["id"], w["score"]
    pending = await db.fetchone("SELECT review FROM subfix WHERE subtitle_id=? AND status='pending' AND "
                                "(message IS NULL OR message != 'Nothing to change') ORDER BY id DESC LIMIT 1", (w["id"],))
    if pending:
        return {**out, "state": "needs_you", "text": pending["review"] or "A proposal to look at", "file": w["ref"] if w["kind"] == "external" else None}
    if w["kind"] == "embedded":
        return {**out, "text": "Inside the video" + (", hearing-impaired" if w["sdh"] else "") + "; will be made a file"}
    out["file"] = w["ref"]
    pin = await db.fetchone("SELECT by, sha FROM sub_pin WHERE item_id=? AND language=?", (item_id, lang))
    how = await db.fetchone("SELECT how FROM sub_version WHERE item_id=? AND origin='external' AND name=? AND how IS NOT NULL "
                            + ("AND sha=? " if pin else "") + "ORDER BY id DESC LIMIT 1", (item_id, w["ref"], *([pin["sha"]] if pin else [])))
    out["how"] = how["how"] if how else "Was already next to the video"
    out["media_file_id"] = w["media_file_id"]
    if w.get("approved_at"):
        return {**out, "state": "ok", "text": "In place, passed every check" if pin and pin["by"] == "curatarr" else "In place, approved by you"}
    fix = await checked(w)
    if w["sdh"] or not fix:
        return {**out, "text": "Hearing-impaired; cues will be removed" if w["sdh"] else "Found; not cleaned and checked yet"}
    warn = []
    if (w["score"] or 0) < MIN_SCORE:
        warn.append(f"scores only {w['score']}")
    if timing_of(fix) == "unsure":
        warn.append("the timing couldn't be confirmed")
    if n := hi_left(w):
        warn.append(f"{n} lines still look like hearing-impaired cues")
    text = "; ".join(warn)
    music = f"; {n} music line{'s' if n != 1 else ''} (♪) left in" if (n := music_left(w)) else ""
    return {**out, "state": "ready", "warn": text or None, "text": ((text[0].upper() + text[1:]) if text else "Cleaned, in sync") + music}


async def audio_done(f: dict) -> dict | None:
    """Muxarr's latest word on this version of the file."""
    name = Path(f["plex_path"]).name
    ev = await db.fetchone("SELECT event, at FROM muxarr_event WHERE file_name=? AND event IN ('Completed','Failed','Unneeded') ORDER BY id DESC LIMIT 1", (name,))
    if ev and datetime.fromisoformat(ev["at"].replace("Z", "+00:00")).timestamp() >= (f["mtime"] or 0) - 120:
        return ev
    return None


async def assess(item_id: int) -> dict:
    from . import library, subfix
    rows = await subfix._subs_of(item_id)
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    p = subfix.plan(rows, wanted)
    st = {s["stage"]: s for s in await db.fetchall("SELECT * FROM curate_state WHERE item_id=?", (item_id,))}
    files = await db.fetchall("SELECT * FROM media_file WHERE item_id=? ORDER BY id", (item_id,))
    out = []
    if not files:
        return {"state": "needs_you", "rows": [], "next": "No video file"}

    other = sorted({Path(f["plex_path"]).suffix.lstrip(".").upper() for f in files if not f["plex_path"].lower().endswith(".mkv")})
    linked = any((f.get("nlink") or 1) > 1 for f in files)
    out.append({"key": "container", "label": "MKV file", "state": "working" if other else "ok",
                "text": f"{', '.join(other)}; repacked as MKV at night, nothing re-encoded" if other else "MKV"})

    tracks = [f"{(a.get('language') or '?').upper()} {a.get('format') or a.get('codec') or ''}".strip() for f in files for a in json.loads(f["audio"] or "[]")]
    listed = ", ".join(tracks[:6]) + (f" and {len(tracks) - 6} more" if len(tracks) > 6 else "")
    if not await library.connections("muxarr"):
        out.append({"key": "audio", "label": "Audio", "state": "ok", "text": f"{listed} (Muxarr isn't connected, so left as it is)"})
    else:
        seen = [await audio_done(f) for f in files]
        if any(e and e["event"] == "Failed" for e in seen):
            out.append({"key": "audio", "label": "Audio", "state": "needs_you", "text": "Muxarr couldn't process the file"})
        else:
            ok = all(seen)
            out.append({"key": "audio", "label": "Audio", "state": "ok" if ok else "working",
                        "text": listed + ("" if ok else "; Muxarr hasn't gone through it yet")})

    langs = [await language_row(item_id, l, rows, p, st.get("subtitles")) for l in sorted(wanted)]
    out += langs
    inside = [r for r in rows if r["kind"] == "embedded"]
    pics = sum(1 for r in inside if r["status"] == "image")
    out.append({"key": "inside", "label": "No subtitles inside", "state": "working" if inside else "ok",
                "text": (f"{len(inside)} track{'s' if len(inside) != 1 else ''} inside the video"
                         + (f" ({pics} as pictures)" if pics else "") + "; removed when both files are approved") if inside else "None inside the video"})

    stop = next((s for s in ("identify", "inspect", "subtitles", "tracks", "picture", "verify")
                 if s in st and st[s]["status"] in ("needs_you", "failed")), None)
    states = {r["state"] for r in out}
    if await db.fetchone("SELECT 1 FROM final_lock WHERE item_id=?", (item_id,)):
        state, nxt = "done", None if states == {"ok"} else "Locked as final, so it's left as it is"
    elif states == {"ok"}:
        state, nxt = "done", None
    elif "needs_you" in states or stop:
        state = "needs_you"
        nxt = next((f"{r['label']}: {r['text']}" for r in out if r["state"] == "needs_you"), None) or st[stop]["note"]
    elif all(r["state"] in ("ok", "ready") for r in langs):
        state = "ready" if any(r["state"] == "ready" for r in langs) else "working"
        nxt = "Look at the subtitles and approve them" if state == "ready" else None
    else:
        state, nxt = "working", None
    if state == "working":
        w = next((st[s] for s in ("identify", "inspect", "subtitles", "tracks", "picture", "verify") if s in st and st[s]["status"] in ("waiting", "later")), None)
        nxt = "Still shared with a torrent; the file itself is changed once it's gone" if linked and all(r["state"] == "ok" for r in langs) else \
            (w["note"] if w else "Not started yet" if not st else "Continues on the next run")
    return {"state": state, "rows": out, "next": nxt}


async def refresh(item_id: int) -> dict:
    a = await assess(item_id)
    await db.execute("INSERT INTO goal_state (item_id, state, rows, next, updated_at) VALUES (?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                     "state=excluded.state, rows=excluded.rows, next=excluded.next, updated_at=excluded.updated_at",
                     (item_id, a["state"], json.dumps(a["rows"]), a["next"], _now()))
    return a


async def fill_in(job, limit: int = 100000) -> str:
    """Where titles stand that Curate hasn't been to yet. Reads the database only, no files."""
    rows = await db.fetchall("SELECT i.id FROM item i WHERE i.kind IN ('movie','episode') AND EXISTS (SELECT 1 FROM media_file m WHERE m.item_id=i.id) "
                             "AND NOT EXISTS (SELECT 1 FROM goal_state g WHERE g.item_id=i.id) LIMIT ?", (limit,))
    await job.set_total(len(rows))
    for k, r in enumerate(rows, 1):
        await refresh(r["id"])
        if k % 50 == 0:
            await job.advance(50)
    return f"Worked out where {len(rows)} titles stand"


async def approve_ready(item_id: int, by: str) -> list[str]:
    """Approve the subtitles that are in place and checked. On its own (by curatarr) only when nothing is in doubt.
    A movie is then also left alone by Bazarr; a series once every episode is approved (Bazarr has one profile per series)."""
    from . import subtitles
    a = await assess(item_id)
    langs = [r for r in a["rows"] if r["key"] in (await db.get_setting("subtitle_languages") or ["sv", "en"])]
    if by == "curatarr" and any(r["state"] not in ("ok", "ready") or r.get("warn") for r in langs):
        return []
    done = []
    for r in langs:
        if r["state"] == "ready":
            await subtitles.approve(r["subtitle_id"], True, by=by)
            done.append(r["key"])
    if done:
        await _lock_bazarr(item_id)
    return done


async def _lock_bazarr(item_id: int):
    from . import bazarr
    item = await db.fetchone("SELECT id, kind, parent_id FROM item WHERE id=?", (item_id,))
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    if item["kind"] == "episode":
        left = await db.fetchone(
            "SELECT count(*) AS n FROM item i WHERE i.parent_id=? AND EXISTS (SELECT 1 FROM media_file m WHERE m.item_id=i.id) "
            "AND (SELECT count(DISTINCT language) FROM sub_pin p WHERE p.item_id=i.id) < ?", (item["parent_id"], len(wanted)))
        if left["n"]:
            return                      # Bazarr still has work in this series; approved episodes are guarded by their pins
    else:
        have = await db.fetchone("SELECT count(DISTINCT language) AS n FROM sub_pin WHERE item_id=?", (item_id,))
        if have["n"] < len(wanted):
            return
    try:
        await bazarr.lock(item_id, reason="both subtitles are approved")
    except Exception as e:  # noqa: BLE001 - not in Bazarr, or Bazarr away: the pins still hold
        await events.log("bazarr", f"Couldn't lock in Bazarr: {e}", level="warning", item_id=item_id)


# ---------------------------------------------------------------- weaker matches

async def try_weaker(job, item_id: int, lang: str, name: str, limit: int = 3) -> str | None:
    """Try Bazarr's matches below its minimum score. Returns how the one that fits was found, or None."""
    from . import bazarr, scanner, subclean, subfix, subtitles, syncsignal, versions
    got = await versions.video_of(item_id)
    if not got or not got[1].exists():
        return None
    f, video = got
    mappings = await db.get_setting("path_mappings")
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    tried = {(r["provider"], r["release"]) for r in await db.fetchall(
        "SELECT provider, release FROM sub_try WHERE item_id=? AND language=? AND video=? AND at>?", (item_id, lang, video.stem, since))}
    await job.message(f"{name} – looking at weaker {name_of(lang)} matches in Bazarr")
    found = [r for r in (await bazarr.manual_search(item_id))["results"] if r["language"].split("-")[0] == lang and not r["forced"]]
    found.sort(key=lambda r: (-(r["score"] or 0), r["hi"]))
    n = 0
    for r in found:
        rel = ", ".join(r["release_info"])[:200]
        if (r["provider"], rel) in tried:
            continue
        if n >= limit:
            break
        n += 1
        before = {s["file"]: s["mtime"] for s in scanner.find_sidecars(str(video))}
        what = f"{r['provider']}, score {r['score']} %"
        result, note, sub = "failed", None, None
        await job.message(f"{name} – trying {name_of(lang)} from {what}")
        try:
            await bazarr.manual_download(item_id, {**r, "language": lang}, quiet=True)
            await subtitles.inventory_file(await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],)), mappings, force=True)
            await db.commit()
            new = [s["file"] for s in scanner.find_sidecars(str(video)) if before.get(s["file"]) != s["mtime"]]
            sub = await db.fetchone(f"SELECT * FROM subtitle WHERE media_file_id=? AND kind='external' AND ref IN ({','.join('?' * len(new)) or 'NULL'})",
                                    (f["id"], *new))
            if not sub:
                note = "Bazarr didn't save a file"
            elif sub["status"] != "ok" or (sub["detected_lang"] and sub["detected_lang"] != lang):
                result, note = "no_fit", sub["error"] or f"The text is {name_of(sub['detected_lang'] or '?')}"
            else:
                signals, _ = await subfix._signals(sub, subfix._cues(video.parent / sub["ref"]), job=job)
                d = syncsignal.decide(signals)
                if d["verdict"] in ("in_sync", "shift"):
                    result, note = "fits", f"Lines up with {d['basis'][0]}" + (f" when moved {d['offset']} s" if d["verdict"] == "shift" else "")
                else:
                    result = "no_fit" if d["verdict"] == "review" else "unclear"
                    note = d["why"] if d["verdict"] == "review" else "Doesn't line up with the film anywhere" if signals else "Nothing in the film to measure it against"
        except Exception as e:  # noqa: BLE001
            note = str(e)[:200]
        await db.execute("INSERT INTO sub_try (item_id, language, video, provider, release, score, result, note, at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (item_id, lang, video.stem, r["provider"], rel, r["score"], result, note, _now()))
        await job.log("subtitles", f"{name_of(lang)} from {what}: {note}", level="success" if result == "fits" else "info", item_id=item_id)
        if sub and result == "fits":
            how = f"Weaker match from {what}. {note}"
            await versions.keep_file(item_id, video.parent / sub["ref"], how=how)
            return how
        if sub:                     # not this film's: out of the way again (a copy stays in the trash)
            await versions.keep_file(item_id, video.parent / sub["ref"], how=f"Tried and taken away again: {what}. {note}")
            await subclean._remove_one(job, item_id, sub, {"role": "alternative", "reason": "Didn't fit the film"})
    return None


# ---------------------------------------------------------------- the whole library

async def overview() -> dict:
    total = (await db.fetchone("SELECT count(*) AS n FROM item i WHERE i.kind IN ('movie','episode') "
                               "AND EXISTS (SELECT 1 FROM media_file mf WHERE mf.item_id=i.id)"))["n"]
    rows = await db.fetchall("SELECT g.state, g.rows FROM goal_state g JOIN item i ON i.id=g.item_id WHERE EXISTS "
                             "(SELECT 1 FROM media_file mf WHERE mf.item_id=i.id)")
    states: dict[str, int] = {"done": 0, "ready": 0, "needs_you": 0, "working": 0}
    parts: dict[str, dict] = {}
    for r in rows:
        states[r["state"]] = states.get(r["state"], 0) + 1
        for x in json.loads(r["rows"]):
            p = parts.setdefault(x["key"], {"key": x["key"], "label": x["label"], "ok": 0})
            p["ok"] += x["state"] == "ok"
    order = ["container", "audio", *sorted(await db.get_setting("subtitle_languages") or ["sv", "en"]), "inside"]
    return {"total": total, "seen": len(rows), "states": states, "parts": [parts[k] for k in order if k in parts]}


async def for_show(show_id: int) -> dict[int, dict]:
    rows = await db.fetchall("SELECT g.* FROM goal_state g JOIN item i ON i.id=g.item_id WHERE i.parent_id=?", (show_id,))
    return {r["item_id"]: {"state": r["state"], "next": r["next"], "rows": json.loads(r["rows"])} for r in rows}


async def titles(state: str, limit: int = 60, q: str = "") -> dict:
    from .subproblems import ITEM_SQL, _title
    args: list = [state]
    where = "g.state=?"
    if q:
        where += " AND (i.title LIKE ? OR p.title LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    base = "FROM goal_state g JOIN item i ON i.id=g.item_id LEFT JOIN item p ON p.id=i.parent_id WHERE " + where
    total = (await db.fetchone(f"SELECT count(*) AS n {base}", tuple(args)))["n"]
    out = []
    for g in await db.fetchall(f"SELECT g.* {base} ORDER BY g.updated_at DESC LIMIT ?", (*args, limit)):
        it = await db.fetchone(ITEM_SQL + " WHERE i.id=?", (g["item_id"],))
        if it:
            out.append({"id": g["item_id"], "poster_id": it["poster_id"], "name": _title(it), "rows": json.loads(g["rows"]), "next": g["next"]})
    return {"total": total, "items": out}
