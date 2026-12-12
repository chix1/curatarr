"""Translate an approved subtitle into a language that is missing or poor, through Lingarr.

Nothing is sent on its own: you start each translation yourself, after seeing how many lines and
characters will go to the paid service Lingarr is set up with. Curatarr sends the lines the same
way Bazarr does (Lingarr's /api/translate/content), keeps every timing as it was, and the result
becomes a proposal like Clean & sync's: check it in the lab, then save or discard it. Saving keeps
an existing file of that language in /config/backup.

When a language counts as a candidate: no subtitle for it, or the one there scores below 75 and
isn't approved; and there is an approved English subtitle to translate from.
"""
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import db, events, jobs, library
from .clients import ServiceError, client_for

POOR = 75
NAMES = {"sv": "Swedish", "en": "English", "da": "Danish", "no": "Norwegian", "nb": "Norwegian", "fi": "Finnish", "de": "German"}


async def _client():
    rows = await library.connections("lingarr")
    if not rows:
        raise ServiceError("No Lingarr configured. Add it under Settings → Connections.")
    return client_for(rows[0])


async def _lines(sub: dict) -> tuple[list, object]:
    """The source subtitle as pysubs2 events, read the same way Clean & sync reads it."""
    import ftfy
    import pysubs2
    from . import subfix
    src, _ = await subfix._source(sub)
    raw = src.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    subs = pysubs2.SSAFile.from_string(ftfy.fix_text(text, uncurl_quotes=False))
    return [e for e in subs if not e.is_comment], subs


async def candidates(item_id: int) -> list[dict]:
    from . import subfix
    rows = await subfix._subs_of(item_id)
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    p = subfix.plan(rows, wanted)
    by_id = {r["id"]: r for r in rows}
    approved = {lang: by_id[s["winner"]] for lang, s in p["slots"].items()
                if s.get("winner") and lang in wanted and by_id[s["winner"]].get("approved_at")
                and by_id[s["winner"]]["status"] == "ok"}
    out = []
    for target in wanted:
        slot = p["slots"].get(target) or {}
        current = by_id.get(slot.get("winner"))
        if current and (current.get("approved_at") or (current["status"] == "ok" and (current["score"] or 0) >= POOR)):
            continue
        if current and current["status"] in ("embedded", "image"):
            continue        # not read yet, or can't be judged: read it first
        if target == "en" or "en" not in approved:
            continue
        src = approved["en"]
        try:
            events_, _ = await _lines(src)
        except Exception:  # noqa: BLE001 - file not reachable or not read; not a candidate now
            continue
        texts = [e.plaintext for e in events_ if e.plaintext.strip()]
        pending = await db.fetchone("SELECT id FROM subfix WHERE kind='translation' AND item_id=? AND language=? AND status='pending'",
                                    (item_id, target))
        out.append({"target": target, "target_name": NAMES.get(target, target.upper()),
                    "source_id": src["id"], "source": src["language"], "source_name": NAMES.get(src["language"], (src["language"] or "").upper()),
                    "source_ref": src["ref"] if src["kind"] == "external" else f"embedded track {int(src['ref']) + 1}",
                    "lines": len(texts), "chars": sum(len(t) for t in texts),
                    "why": "missing" if not current else f"scores {current['score']}",
                    "replaces": current["ref"] if current and current["kind"] == "external" else None,
                    "pending": pending["id"] if pending else None})
    return out


async def translate(job: jobs.Job, item_id: int, source_id: int, target: str) -> str:
    from . import bazarr, subfix
    from .subtitles import analyse_text
    import pysubs2
    src = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (source_id,))
    if not src or not src.get("approved_at"):
        raise LookupError("Translate only from an approved subtitle")
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    events_, subs = await _lines(src)
    lines = [{"position": i, "line": e.plaintext} for i, e in enumerate(events_) if e.plaintext.strip()]
    t = await bazarr._target(item_id)   # Radarr / Sonarr ids, which Lingarr uses to find the title
    if t["kind"] == "movie":
        arr_id, media_type = t["radarr_id"], "Movie"
    elif t["kind"] == "episode":
        arr_id, media_type = t["episode_id"], "Episode"
    else:
        raise LookupError("Translate an episode, not the whole series")
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (src["media_file_id"],))
    from .paths import map_path
    video = Path(f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings")))
    target_path = video.parent / f"{video.stem}.{target}.srt"

    await job.set_total(1)
    await job.message(f"Lingarr: {len(lines)} lines {src['language']} → {target}")
    client = await _client()
    title = item["title"] if item["kind"] != "episode" else f"{t.get('series_title') or ''} {item['title']}".strip()
    res = await client.translate_content({
        "arrMediaId": arr_id, "mediaType": media_type, "title": f"{title} · {target_path.name}",
        "sourceLanguage": src["language"], "targetLanguage": target, "lines": lines,
        "translatedSubtitlePath": str(target_path)}, item_id=item_id, job_id=job.id,
        describe=f"Lingarr: translate {len(lines)} lines {src['language']} → {target}")
    if not isinstance(res, list):
        raise ServiceError(f"Lingarr answered something unexpected: {str(res)[:200]}")
    got = {r["position"]: r["line"] for r in res if isinstance(r, dict) and "position" in r and r.get("line")}
    missing = [ln["position"] for ln in lines if ln["position"] not in got]

    work = subfix._config() / "work" / f"translate-{item_id}-{target}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    changes = []
    for i, e in enumerate(events_):
        if i in got:
            changes.append({"t": round(e.start / 1000, 2), "old": e.plaintext, "new": got[i]})
            e.plaintext = got[i]
    out = pysubs2.SSAFile()
    out.events = list(events_)
    proposal = work / f"proposal.{target}.srt"
    out.save(str(proposal), format_="srt", encoding="utf-8")
    score = analyse_text(proposal.read_bytes(), "srt", target, None, False).get("score")
    current = await db.fetchone("SELECT score FROM subtitle WHERE media_file_id=? AND kind='external' AND ref=?",
                                (src["media_file_id"], target_path.name))
    steps = [{"tool": "lingarr", "what": f"Translated from {NAMES.get(src['language'], src['language'])}",
              "changed": len(got), **({"missing": len(missing)} if missing else {}),
              "source": src["ref"] if src["kind"] == "external" else f"embedded track {int(src['ref']) + 1}"}]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    await db.execute("UPDATE subfix SET status='rejected' WHERE kind='translation' AND item_id=? AND language=? AND status='pending'",
                     (item_id, target))
    await db.execute(
        "INSERT INTO subfix (subtitle_id, item_id, created_at, status, steps, changes, path, target, message, score_before, score_after, "
        "kind, language) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (src["id"], item_id, now, "pending", json.dumps(steps), json.dumps(changes), str(proposal), str(target_path),
         f"{len(missing)} lines came back untranslated" if missing else None,
         current["score"] if current else None, score, "translation", target))
    await job.advance()
    msg = f"Translated {len(got)} lines to {NAMES.get(target, target)}" + (f"; {len(missing)} came back empty" if missing else "") + \
        " – check the proposal and save it"
    await job.log("subtitles", msg, level="success" if not missing else "warning", item_id=item_id)
    events.item_changed(item_id)
    return msg


async def overview() -> dict:
    """Titles where a translation could fill a gap, for the Subtitles page."""
    rows = await db.fetchall("SELECT DISTINCT item_id FROM subtitle WHERE approved_at IS NOT NULL")
    titles = []
    for r in rows:
        c = await candidates(r["item_id"])
        if not c:
            continue
        item = await db.fetchone("SELECT i.id, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title "
                                 "FROM item i LEFT JOIN item p ON p.id=i.parent_id WHERE i.id=?", (r["item_id"],))
        if item:
            titles.append({**item, "candidates": c})
    return {"titles": titles, "configured": bool(await library.connections("lingarr"))}
