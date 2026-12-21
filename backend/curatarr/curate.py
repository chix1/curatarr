"""Curate: one flow per title instead of a dozen separate automations.

Each movie or episode goes through the same stages, in order. A stage either finishes, waits for
something (another program, a hard link, the night window), or hands the title to you with one
clear reason ("Needs you"). The next run picks up where it stopped. When the file changes (a new
release, Muxarr rewrote it) the stages it affects start again.

  1 identify   linked to Radarr/Sonarr; a wrong Plex match is matched by id (sure hits only)
  2 inspect    the file is read; 10-bit/HDR files get the HDR details (ffprobe, dovi_tool,
               hdr10plus_tool); a file Muxarr found damaged goes to replacement or to you
  3 subtitles  one regular file next to the video per language: made from what is inside the video
               (hearing-impaired cues removed when that's all there is), or found by Bazarr, or by
               trying Bazarr's weaker matches against the film's own timing. Doubts go to you
  4 tracks     once both are approved the file is rewritten once (MKV, no subtitle tracks left), then
               Muxarr removes the audio you don't keep; leftover subtitle files go to the trash
  5 picture    colour info in the header (in place), or a lossless remux where the stream
               overrides it (night window); audio tracks with no language are listed for you
  6 verify     the file is read again and Plex is told to analyze and refresh it

Light stages run whenever Curate runs; stages that rewrite a file only inside the night window you
set, one file at a time, at the lowest priority, and never on a file still hard-linked to a torrent.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, events, jobs

SCHEMA = """
CREATE TABLE IF NOT EXISTS curate_state (
    item_id     INTEGER NOT NULL,
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,          -- done | waiting | needs_you | later | failed
    note        TEXT,
    version     TEXT,                   -- the files' size and time when the stage was last decided
    updated_at  TEXT,
    PRIMARY KEY (item_id, stage)
);
CREATE INDEX IF NOT EXISTS curate_state_status ON curate_state(status);
"""

STAGES = ["identify", "inspect", "subtitles", "tracks", "picture", "verify"]
LABELS = {"identify": "Identify", "inspect": "Inspect", "subtitles": "Subtitles", "tracks": "Tracks",
          "picture": "Picture", "verify": "Verify"}
DEFAULTS = {"enabled": False, "window_start": "01:00", "window_end": "07:00", "batch": 50,
            "bazarr_search": True, "replace_damaged": False, "better_search": False, "better_per_night": 20, "smaller_search": False,
            "weaker_matches": True, "finish": "ask"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def settings() -> dict:
    s = await db.get_setting("curate") or {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def in_window(cfg: dict, now: datetime | None = None) -> bool:
    """Inside the night window, in the server's local time (TZ)."""
    now = now or datetime.now().astimezone()
    hm = now.hour * 60 + now.minute
    a = [int(x) for x in cfg["window_start"].split(":")]
    b = [int(x) for x in cfg["window_end"].split(":")]
    start, end = a[0] * 60 + a[1], b[0] * 60 + b[1]
    return start <= hm < end if start < end else (hm >= start or hm < end)


async def _version(item_id: int) -> str:
    rows = await db.fetchall("SELECT id, size, mtime FROM media_file WHERE item_id=? ORDER BY id", (item_id,))
    return ";".join(f"{r['id']}:{r['size']}:{int(r['mtime'] or 0)}" for r in rows)


async def _set(item_id: int, stage: str, status: str, note: str | None, version: str):
    await db.execute(
        "INSERT INTO curate_state (item_id, stage, status, note, version, updated_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(item_id, stage) DO UPDATE SET status=excluded.status, note=excluded.note, "
        "version=excluded.version, updated_at=excluded.updated_at", (item_id, stage, status, note, version, _now()))


class _Ctx:
    def __init__(self, job, item: dict, cfg: dict, window: bool, manual: bool = False):
        self.job, self.item, self.cfg, self.window, self.manual = job, item, cfg, window, manual
        self.id = item["id"]
        self.name = item["name"]


# ---------------------------------------------------------------- stages
# Each returns (status, note). status: done | waiting | needs_you | later | failed.

async def s_identify(c: _Ctx):
    item = c.item
    show = item if item["kind"] == "movie" else await db.fetchone("SELECT * FROM item WHERE id=?", (item["parent_id"],))
    if show and show.get("arr_id"):
        return "done", await _fill_gaps(show)
    # Not linked: is it a wrong Plex match of a title Radarr/Sonarr has? Find it by file or folder.
    from . import metadata, unmatched
    kind = "movie" if item["kind"] == "movie" else "show"
    target = show["id"] if show else item["id"]
    for f in await unmatched.compute(kind):
        if f["category"] in ("wrong_match", "plex_unmatched") and f.get("plex") and f["plex"]["id"] == target and f.get("arr"):
            a = f["arr"]
            try:
                await metadata.match_to_arr(target, {"tmdb": a["tmdb"], "imdb": a["imdb"], "tvdb": a["tvdb"],
                                                     "title": a["title"], "year": a["year"]})
                return "waiting", f"Matched in Plex to {a['title']} by id; linking on the next run"
            except Exception as e:  # noqa: BLE001
                return "needs_you", f"Wrong match in Plex and no sure match by id: {e}"
    return "needs_you", f"Not in {'Radarr' if kind == 'movie' else 'Sonarr'}, so it can't be curated (Unmatched shows why)"


async def _fill_gaps(top: dict) -> str | None:
    """Plex fields left empty get Radarr's/Sonarr's value; a missing poster is listed under Fixes."""
    from . import inbox, metadata
    try:
        res = await metadata.fill_gaps(top["id"])
    except Exception as exc:  # Plex away for a moment: not a reason to stop the title
        return f"Metadata not checked: {exc}"
    if res.get("skipped"):
        return None
    if res["no_poster"]:
        await inbox.put_finding(top["id"], {"code": "match:no-poster", "group": "match", "severity": "warning",
                                            "label": "No poster in Plex", "detail": None,
                                            "actions": [{"label": "Posters", "to": f"/item/{top['id']}?tab=posters"}]})
    else:
        await inbox.drop_finding(top["id"], "match:no-poster")
    return f"Filled from Radarr/Sonarr: {', '.join(res['filled'])}" if res["filled"] else None


async def s_inspect(c: _Ctx):
    from . import damaged, scanner
    files = await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,))
    if not files:
        return "needs_you", "No video file"
    mappings = await db.get_setting("path_mappings")
    for f in files:
        if f["probe_status"] != "ok":
            await scanner.probe_file(f, mappings, force=True, job_id=c.job.id)
            await db.commit()
            f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
            if f["probe_status"] != "ok":
                return "needs_you", f"The file can't be read: {f.get('probe_error') or 'unknown error'}"
        v = json.loads(f["video"] or "{}")
        if scanner.needs_deep(v) and scanner._needs_reading(v) and f.get("local_path"):
            await c.job.message(f"{c.name} – reading the HDR details")
            await scanner.add_deep(v, f["local_path"])
            await scanner.store(f["id"], local=f["local_path"], size=f["size"], mtime=f["mtime"], container=f["container"],
                                duration=f["duration"], video=v, audio=json.loads(f["audio"] or "[]"),
                                subtitles=json.loads(f["subtitles"] or "[]"), sidecars=json.loads(f["sidecars"] or "[]"),
                                nlink=f.get("nlink"), source=f["source"])
            await db.commit()
    hurt = [r for r in (await damaged.overview())["items"] if r["item_id"] == c.id and r["status"] in ("damaged", "failed", "no_release")]
    if hurt:
        r = hurt[0]
        if c.cfg["replace_damaged"] and r["status"] == "damaged":
            res = await damaged.replace_one(r["file_name"], c.id, c.job)
            return ("waiting", "Damaged; a replacement is downloading") if res == "grabbed" else \
                ("needs_you", "Damaged and no replacement found; find a copy (Fixes → Damaged files)")
        return "needs_you", "Damaged file (Fixes → Damaged files)"
    if any(r["item_id"] == c.id and r["status"] == "grabbed" for r in (await damaged.overview())["items"]):
        return "waiting", "Replacement downloading"
    return "done", None


async def s_subtitles(c: _Ctx):
    """One regular file next to the video per wanted language. In order: what's there or inside the video
    (regular, else hearing-impaired with its cues removed), then Bazarr, then Bazarr's weaker matches if one
    lines up with the film. Everything is kept first, so any of it can be put back."""
    from . import bazarr, goal, scanner, subauto, subfix, subtitles, versions
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    mappings = await db.get_setting("path_mappings")

    async def look() -> tuple[dict, dict]:
        for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,)):
            await scanner.probe_file(f, mappings, force=False, job_id=c.job.id)      # the languages lists and filters go by
            f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
            await subtitles.inventory_file(f, mappings, force=True, job_id=c.job.id)
        await db.commit()
        rows = await subfix._subs_of(c.id)
        return subfix.plan(rows, wanted), {r["id"]: r for r in rows}

    def winner(plan, by_id, lang):
        w = by_id.get((plan["slots"].get(lang) or {}).get("winner"))
        return w if goal.usable(w) else None

    plan, by_id = await look()
    if await versions.guard(c.id):
        plan, by_id = await look()
    for lang in wanted:                          # approved before pins existed: pin what was approved
        w = winner(plan, by_id, lang)
        if w and w["kind"] == "external" and w.get("approved_at") and (w["approved_size"], w["approved_mtime"]) == (w["size"], w["mtime"]) \
                and lang not in await versions.pins(c.id):
            got = await versions.video_of(c.id)
            await versions.pin(c.id, lang, got[1].parent / w["ref"], "you")

    def finished(lang):
        w = winner(plan, by_id, lang)
        return bool(w and w["kind"] == "external" and w.get("approved_at"))

    # The text inside the video first: it may be the subtitle, and it's what any other one is timed against.
    if not all(finished(l) for l in wanted) and any(r["status"] == "embedded" for r in by_id.values()):
        if not c.window:
            return "later", "The subtitles inside the video are copied out in the night window"
        for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,)):
            await c.job.message(f"{c.name} – copying out the subtitles inside the video")
            res = await subtitles.read_embedded(f, mappings, job=_Quiet(c.job))
            await db.commit()
            if res.get("error"):
                await c.job.log("subtitles", f"{c.name}: {res['error']}", level="warning", item_id=c.id)
        plan, by_id = await look()
    await versions.keep_all(c.id)

    doubtful: list[str] = []

    async def settle(lang: str):
        """Clean and sync the one that stays, and make it a regular file next to the video."""
        nonlocal plan, by_id
        for _ in range(2):
            w = winner(plan, by_id, lang)
            if not w or (w["kind"] == "external" and w.get("approved_at")):
                return
            pending = await db.fetchone("SELECT review FROM subfix WHERE subtitle_id=? AND status='pending' AND "
                                        "(message IS NULL OR message != 'Nothing to change') ORDER BY id DESC LIMIT 1", (w["id"],))
            if pending:
                doubtful.append(f"{lang.upper()}: {pending['review'] or 'a proposal to look at'}")
                return
            if w["kind"] == "external" and not w["sdh"] and await goal.checked(w):
                return
            if p := await subauto.paused():
                doubtful.append(f"Clean & sync is paused: {p['why']}")
                return
            await c.job.message(f"{c.name} – Clean & sync {lang.upper()}")
            q = _Quiet(c.job)
            q.where = c.name
            verdict, reason = await subauto.process_one(c.job, q, w, await subauto._settings())
            if verdict in ("review", "put_back", "error"):
                doubtful.append(f"{lang.upper()}: {reason}")
                return
            plan, by_id = await look()

    def order():
        """What came with the video first, so the other language can be timed against it."""
        ws = {l: winner(plan, by_id, l) for l in wanted}
        return sorted((l for l in wanted if ws[l]), key=lambda l: ws[l]["kind"] != "embedded")

    for lang in order():
        await settle(lang)

    missing = [l for l in wanted if not winner(plan, by_id, l)]
    connected = bool(await _bazarr_there())
    if missing and c.cfg["bazarr_search"] and connected:
        for lang in list(missing):
            got, asked = False, await db.fetchone("SELECT 1 FROM sub_try WHERE item_id=? AND language=? AND provider='bazarr' AND at>?",
                                                  (c.id, lang, _days_ago(7)))
            if not asked or c.manual:
                await c.job.message(f"{c.name} – asking Bazarr for {goal.name_of(lang)}")
                try:
                    got = (await bazarr.auto_search(c.id, lang)).get("replaced")
                    if got:
                        plan, by_id = await look()
                        got = bool(winner(plan, by_id, lang))
                    if not got and c.cfg["weaker_matches"]:
                        got = bool(await goal.try_weaker(c.job, c.id, lang, c.name))
                        plan, by_id = await look()
                except jobs.Stopped:
                    raise
                except Exception as e:  # noqa: BLE001 - not in Bazarr, or a provider down: said in the log
                    await c.job.log("bazarr", f"{c.name}: {e}", level="warning", item_id=c.id)
                if not got:
                    await db.execute("INSERT INTO sub_try (item_id, language, provider, result, at) VALUES (?,?,'bazarr','no_fit',?)", (c.id, lang, _now()))
            if got and winner(plan, by_id, lang):
                missing.remove(lang)
                await settle(lang)
    if missing:
        what = " and ".join(goal.name_of(l) for l in missing)
        return "needs_you", f"No {what} subtitle found" + ("; Bazarr is asked again every week" if connected and c.cfg["bazarr_search"] else "")
    if doubtful:
        return "needs_you", "; ".join(doubtful)[:500]
    if c.cfg["finish"] == "auto":
        await goal.approve_ready(c.id, "curatarr")
        plan, by_id = await look()
    if not all(finished(l) for l in wanted):
        return "ready", "Both subtitles are in place; look at them and approve"
    return "done", None


async def _bazarr_there() -> bool:
    from . import library
    return bool(await library.connections("bazarr"))


def _days_ago(n: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat(timespec="seconds")


async def s_tracks(c: _Ctx):
    """The video file itself: rewritten once (MKV, no subtitle tracks left), then Muxarr for the audio."""
    from . import goal, library, muxarr, scanner, subclean, subembed
    mappings = await db.get_setting("path_mappings")
    for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,)):
        await scanner.probe_file(f, mappings, force=False, job_id=c.job.id)      # is a torrent still sharing it?
    await db.commit()
    files = await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,))
    # Leftover subtitle files: light, any time.
    extra = await subclean.candidates(c.id)
    ready = [e for e in extra.get("external", []) if e.get("ready", True)]
    if ready:
        await subclean.remove(_Quiet(c.job), c.id, [e["subtitle_id"] for e in ready if e.get("subtitle_id")] or None)
    if any((f.get("nlink") or 1) > 1 for f in files):
        return "waiting", "Still hard-linked to a torrent; tracks are changed once qbit_manage has removed it"
    todo = any(e["tracks"] for e in await subembed.candidates(c.id)) or any(not f["plex_path"].lower().endswith(".mkv") for f in files)
    if todo:
        if not c.window:
            return "later", "The video file is rewritten in the night window"
        done, waits = await subembed.rewrite(_Quiet(c.job), c.id)
        if waits:
            return "waiting", waits
        files = await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,))
        if any("to MKV" in d for d in done) and c.item["kind"] == "episode":
            return "waiting", "Now an MKV; Sonarr is picking up the new name before Muxarr gets it"
    # Muxarr, once per version of the file.
    if await library.connections("muxarr"):
        for f in files:
            name = Path(f["plex_path"]).name
            seen = await goal.audio_done(f)
            if seen and seen["event"] == "Failed":
                return "needs_you", "Muxarr couldn't process the file (Fixes → Subtitles and tracks)"
            if not seen:
                sent = await db.fetchone("SELECT note, version, updated_at FROM curate_state WHERE item_id=? AND stage='tracks'", (c.id,))
                if sent and (sent["note"] or "").startswith("Sent to Muxarr") and sent["version"] == await _version(c.id):
                    if sent["updated_at"] > (datetime.now(timezone.utc) - timedelta(minutes=50)).isoformat():
                        return "keep", sent["note"]
                    conv = await muxarr._find_conversion(await muxarr._client(), name)
                    if conv and (conv.get("state") or "").lower() not in muxarr.DONE_STATES:
                        return "keep", sent["note"]
                    # Muxarr makes no conversion for a file that already matches its profile, so silence is an answer.
                    await muxarr.record("Unneeded", name, None, None, "api")
                    continue
                if not c.window:
                    return "later", "Muxarr runs in the night window"
                item = await db.fetchone("SELECT * FROM item WHERE id=?", (c.id,))
                client = await muxarr._client()
                payloads = await muxarr._payloads(item)
                if not payloads:
                    return "waiting", "Sonarr doesn't list the file yet"
                for nm, payload in payloads:
                    await client.webhook(payload, item_id=c.id, job_id=c.job.id, describe=f"Muxarr: process “{nm}”")
                return "waiting", "Sent to Muxarr; it reports back when done"
    # Flags and languages in the header (instant), and what's worth a look goes to Fixes.
    from . import checks
    res = await checks.check_title(c.id, c.job)
    return "done", "; ".join(res["fixed"]) or None


async def s_picture(c: _Ctx):
    from . import fixes
    files = [f for f in await fixes._files() if f["item_id"] == c.id]
    notes = []
    for f in files:
        cl = fixes.classify_color(f)
        if not cl:
            pass
        elif cl["status"] == "fixable":
            await fixes.apply_color(_Quiet(c.job), [f["id"]])
        elif cl["status"] == "remux":
            if not c.window:
                return "later", "Colour info needs a lossless remux; waits for the night window"
            await fixes.remux_color(_Quiet(c.job), [f["id"]])
        elif cl["status"] == "rescan":
            await fixes.rescan_for_color(_Quiet(c.job))
            return "waiting", "Reading colour and HDR info first"
        elif cl["status"] == "hardlinked":
            return "waiting", "Still hard-linked to a torrent"
        elif cl["status"] == "unsupported":
            pass                      # listed under Fixes by the colour check; nothing Curate can do
        v = f.get("video") or {}
        if (v.get("deep") or {}).get("dv_rpu") and v.get("dv_profile") is None:
            notes.append({"code": f"picture:dv-unsignalled:{f['id']}", "group": "picture", "severity": "warning",
                          "label": "Dolby Vision not signalled",
                          "detail": f"{Path(f['plex_path']).name}: Dolby Vision data is in the video but the container doesn't say so, "
                                    "so Plex shows it as HDR10 at most. A new release (or a remux with dovi_tool) fixes it.",
                          "actions": [{"label": "Find a better release", "to": f"/item/{c.id}?tab=replace"}]})
    # Not stops: the title goes on to Verify, and what needs a decision is listed under Fixes.
    from . import inbox
    old = [r["code"] for r in await db.fetchall("SELECT code FROM title_finding WHERE item_id=? AND code LIKE 'picture:%'", (c.id,))]
    for code in old:
        if code not in [n["code"] for n in notes]:
            await db.execute("DELETE FROM title_finding WHERE item_id=? AND code=?", (c.id, code))
    for n in notes:
        await db.execute("INSERT INTO title_finding (item_id, code, grp, severity, label, detail, actions, version) VALUES (?,?,?,?,?,?,?,?) "
                         "ON CONFLICT(item_id, code) DO UPDATE SET detail=excluded.detail",
                         (c.id, n["code"], n["group"], n["severity"], n["label"], n["detail"], json.dumps(n["actions"]), await _version(c.id)))
    inbox.invalidate()
    return "done", f"{len(notes)} listed under Fixes" if notes else None


async def s_verify(c: _Ctx):
    from . import fixes, scanner
    mappings = await db.get_setting("path_mappings")
    for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (c.id,)):
        await scanner.probe_file(f, mappings, force=False, job_id=c.job.id)
    await db.commit()
    await fixes.tell_plex({c.id}, c.job.id)
    return "done", "Curated"


RUN = {"identify": s_identify, "inspect": s_inspect, "subtitles": s_subtitles, "tracks": s_tracks,
       "picture": s_picture, "verify": s_verify}


class _Quiet:
    """Hands the Curate job to functions written for their own jobs, without them resetting its progress."""
    def __init__(self, job):
        self._job = job
        self.id = job.id
        self.where = ""

    @property
    def stop_requested(self):
        return self._job.stop_requested

    async def set_total(self, *a, **k): pass
    async def advance(self, *a, message=None, **k):
        if message:
            await self.message(message)
        await self._job.checkpoint()
    async def message(self, text): await self._job.message(f"{self.where} – {text}" if self.where else text)
    async def checkpoint(self): await self._job.checkpoint()
    async def log(self, *a, **k): await self._job.log(*a, **k)


# ---------------------------------------------------------------- running

async def _items(limit: int, only: list[int] | None = None, window: bool = True) -> list[dict]:
    """Titles with a file that aren't curated for their current version: new ones first, then the ones
    looked at longest ago, so a batch of waiting titles never holds up the rest."""
    from .subproblems import _title
    sql = ("SELECT i.*, p.title AS show_title, COALESCE(p.id, i.id) AS poster_id FROM item i "
           "LEFT JOIN item p ON p.id=i.parent_id")
    if only:
        rows = await db.fetchall(sql + f" WHERE i.id IN ({','.join('?' * len(only))})", tuple(only))
    else:
        rows = await db.fetchall(
            sql + " WHERE i.kind IN ('movie','episode') AND EXISTS (SELECT 1 FROM media_file mf WHERE mf.item_id=i.id) "
            "AND NOT EXISTS (SELECT 1 FROM final_lock fl WHERE fl.item_id=i.id)")
    out = []
    for r in rows:
        v = await _version(r["id"])
        st = {s["stage"]: s for s in await db.fetchall("SELECT * FROM curate_state WHERE item_id=?", (r["id"],))}
        if not only and all(st.get(s, {}).get("status") == "done" and st[s]["version"] == v for s in STAGES):
            continue
        same = [x for x in st.values() if x["version"] == v]
        if not only and any(x["status"] in ("needs_you", "ready") for x in same):
            # Waits for you; picked up again when you act or the file changes, or (a missing subtitle) after a week.
            if not any(x["status"] == "needs_you" and (x["note"] or "").startswith("No ") and "asked again" in x["note"]
                       and x["updated_at"] < _days_ago(7) for x in same):
                continue
        if not only and not window and any(x["status"] == "later" for x in same):
            continue                     # nothing to do until the night
        out.append({**r, "name": _title(r), "_seen": max((x["updated_at"] or "" for x in st.values()), default="")})
    out.sort(key=lambda r: (r["_seen"], r["id"]))
    return out[:limit]


async def curate_item(job, item: dict, cfg: dict, window: bool, manual: bool = False) -> tuple[str, str, str | None]:
    """Run the stages for one title until one isn't done. Returns (last stage, status, note).
    A subtitle that can't be found doesn't hold up the video file: container, audio and picture go on."""
    from . import goal
    c = _Ctx(job, item, cfg, window, manual)
    held: tuple[str, str, str | None] | None = None
    from . import versions
    await versions.guard(item["id"])
    v = await _version(item["id"])
    st = {s["stage"]: s for s in await db.fetchall("SELECT * FROM curate_state WHERE item_id=?", (item["id"],))}
    for stage in STAGES:
        prev = st.get(stage)
        if stage == "verify" and held:
            break
        if prev and prev["status"] == "done" and prev["version"] == v:
            continue
        await job.message(f"{c.name} – {LABELS[stage]}")
        try:
            status, note = await RUN[stage](c)
        except jobs.Stopped:
            raise
        except Exception as e:  # noqa: BLE001
            status, note = "failed", f"{type(e).__name__}: {e}"[:400]
            await job.log("curate", f"{c.name}: {LABELS[stage]} failed: {e}", level="error", item_id=item["id"])
        v = await _version(item["id"])          # a stage may have changed the file
        if status == "keep":                    # still waiting for the same thing: the time it started counts
            status = "waiting"
        else:
            await _set(item["id"], stage, status, note, v)
        if status != "done":
            held = held or (stage, status, note)
            if not (stage == "subtitles" and status == "needs_you"):
                break
    await goal.refresh(item["id"])
    events.item_changed(item["id"])
    return held or ("verify", "done", "Curated")


_active: set[int] = set()


async def run(job: jobs.Job, only: list[int] | None = None, now: bool = False) -> str:
    """now: you asked for these titles, so what normally waits for the night is done right away."""
    from . import goal
    cfg = await settings()
    window = in_window(cfg) or now
    todo = await _items(len(only) if only else int(cfg["batch"]), only, window)
    await job.set_total(len(todo))
    tally: dict[str, int] = {}
    for it in todo:
        await job.checkpoint()
        if it["id"] in _active:             # another run (you pressed the button, say) has this title now
            continue
        _active.add(it["id"])
        try:
            stage, status, note = await curate_item(job, it, cfg, window, manual=bool(only) and now)
        finally:
            _active.discard(it["id"])
        tally[status] = tally.get(status, 0) + 1
        if status in ("needs_you", "failed"):
            await job.log("curate", f"{it['name']}: {LABELS[stage]} – {note}", level="warning", item_id=it["id"])
        await job.advance(message=it["name"])
    parts = [f"{n} {k.replace('_', ' ')}" for k, n in sorted(tally.items(), key=lambda x: -x[1])]
    if not only:
        await goal.fill_in(_Quiet(job))
    if window and not only:
        from . import better, versions
        last = await db.get_setting("guarded_on")
        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        if last != today:                    # once a night: approved subtitles are still what you approved
            await job.message("Checking that approved subtitles are untouched")
            back = await versions.guard_all(job)
            await db.set_setting("guarded_on", today)
            if back:
                parts.append(f"{back} approved subtitles put back")
        msg = await better.run(job, int(cfg.get("better_per_night", 20)), bool(cfg.get("better_search")),
                               bool(cfg.get("smaller_search")))
        if msg:
            parts.append(msg)
    return (f"Curate ({'night window' if window else 'outside the night window: light stages only'}): "
            + (", ".join(parts) if parts else "nothing to do"))


async def overview() -> dict:
    """Where every title stands, and what needs you."""
    from .subproblems import ITEM_SQL, _title
    rows = await db.fetchall("SELECT * FROM curate_state")
    by_item: dict[int, dict] = {}
    for r in rows:
        by_item.setdefault(r["item_id"], {})[r["stage"]] = r
    total = (await db.fetchone("SELECT count(*) AS n FROM item i WHERE i.kind IN ('movie','episode') "
                               "AND EXISTS (SELECT 1 FROM media_file mf WHERE mf.item_id=i.id)"))["n"]
    counts = {s: {"done": 0, "waiting": 0, "needs_you": 0, "later": 0, "failed": 0, "ready": 0} for s in STAGES}
    curated, needs = 0, []
    for item_id, st in by_item.items():
        if all(st.get(s, {}).get("status") == "done" for s in STAGES):
            curated += 1
        for s in STAGES:
            if s in st and st[s]["status"] in counts[s]:
                counts[s][st[s]["status"]] += 1
        stop = next((st[s] for s in STAGES if s in st and st[s]["status"] != "done"), None)
        if stop and stop["status"] in ("needs_you", "failed"):
            needs.append((item_id, stop))
    items = []
    for item_id, stop in sorted(needs, key=lambda x: x[1]["updated_at"] or "", reverse=True)[:500]:
        it = await db.fetchone(ITEM_SQL + " WHERE i.id=?", (item_id,))
        if it:
            items.append({"id": item_id, "poster_id": it["poster_id"], "name": _title(it), "stage": stop["stage"],
                          "status": stop["status"], "note": stop["note"], "at": stop["updated_at"]})
    cfg = await settings()
    return {"total": total, "seen": len(by_item), "curated": curated, "counts": counts, "needs_you": items,
            "settings": cfg, "in_window": in_window(cfg)}


async def retry(item_id: int) -> dict:
    """After you've acted: run the title through again from the stage that stopped."""
    await db.execute("DELETE FROM curate_state WHERE item_id=? AND status != 'done'", (item_id,))
    return {"ok": True}


async def state(item_id: int) -> list[dict]:
    st = {r["stage"]: r for r in await db.fetchall("SELECT * FROM curate_state WHERE item_id=?", (item_id,))}
    v = await _version(item_id)
    return [{"stage": s, "label": LABELS[s], "status": (st[s]["status"] if s in st else "not yet"),
             "stale": bool(s in st and st[s]["version"] != v), "note": st[s]["note"] if s in st else None,
             "at": st[s]["updated_at"] if s in st else None} for s in STAGES]
