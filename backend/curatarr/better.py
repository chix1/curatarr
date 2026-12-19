"""Better releases: for titles whose file looks poor, ask Radarr/Sonarr whether a clearly better release exists.

Only titles the quality checks flagged (old codec, standard definition, very low bitrate) are searched,
a limited number per night and each at most every two weeks, so indexers aren't hammered. A series is
searched per season, for season packs. What's found is a proposal under Fixes with a Grab button;
nothing is downloaded on its own.

A release is "clearly better" when Radarr/Sonarr would accept it (or only reject it as "not an
upgrade", which by quality name alone it may not be), it doesn't lower your custom-format score, a
torrent has seeders, and it either has a higher quality in your profile, or – for a poor encode of the
same quality – is at least 60 % larger (a better encode) or, for an old codec, uses a current one.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from . import db, events
from .damaged import OK_REJECTION

SCHEMA = """
CREATE TABLE IF NOT EXISTS better_check (
    item_id     INTEGER PRIMARY KEY,
    checked_at  TEXT NOT NULL,
    season      INTEGER,
    found       TEXT                 -- the release proposed, as JSON, or NULL
);
CREATE TABLE IF NOT EXISTS better_pref (
    item_id     INTEGER PRIMARY KEY,  -- a movie or a series (kept for older versions; see better_pref2)
    mode        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS better_pref2 (
    item_id     INTEGER NOT NULL,     -- a movie or a series
    season      INTEGER NOT NULL DEFAULT -1,   -- -1: the whole title; else one season of the series
    mode        TEXT NOT NULL,        -- 'on': always look, even with the search off; 'off': never
    PRIMARY KEY (item_id, season)
);
INSERT OR IGNORE INTO better_pref2 (item_id, season, mode) SELECT item_id, -1, mode FROM better_pref;
"""
RECHECK_DAYS = 14
MODERN = re.compile(r"\b(x26[45]|h\.?26[45]|hevc|avc|av1)\b", re.I)
GB = 1024 ** 3


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _usable(r: dict) -> bool:
    return bool(r.get("approved")) or (bool(r.get("rejections")) and all(OK_REJECTION.search(x or "") for x in r["rejections"]))


def pick(releases: list[dict], reasons: set[str], current: dict, season: bool) -> tuple[dict | None, str | None]:
    """The best clearly-better release and why, or (None, None)."""
    best, why = None, None
    for r in releases:
        if not _usable(r) or (r.get("score_delta") or 0) < 0:
            continue
        if r.get("protocol") == "torrent" and (r.get("seeders") or 0) < 3:
            continue
        if season and not r.get("full_season"):
            continue
        qd = r.get("quality_delta")
        if "size:large" in reasons and not season and current.get("size") and r.get("size") and (qd or 0) >= 0 \
                and r["size"] <= current["size"] * 0.6 and MODERN.search(r.get("title") or ""):
            reason = (f"same quality{' or better' if (qd or 0) > 0 else ''}, "
                      f"{current['size'] / GB:.1f} → {r['size'] / GB:.1f} GB")
            key = (0, r.get("score_delta") or 0, -(r.get("size") or 0), r.get("seeders") or 0)
            if best is None or key > best[0]:
                best, why = (key, r), reason
            continue
        if not reasons - {"size:large"}:
            continue
        if qd is not None and qd > 0:
            reason = f"higher quality ({current.get('quality') or '?'} → {r['quality']})"
        elif qd is not None and qd < 0:
            continue
        elif "quality:old-codec" in reasons and MODERN.search(r.get("title") or ""):
            reason = "a current video codec"
        elif reasons & {"quality:low-bitrate", "quality:old-codec"} and current.get("size") and r.get("size") \
                and not season and r["size"] >= current["size"] * 1.6:
            reason = f"a much larger encode ({current['size'] / GB:.1f} → {r['size'] / GB:.1f} GB)"
        else:
            continue
        key = (r.get("quality_delta") or 0, r.get("score_delta") or 0, r.get("size") or 0, r.get("seeders") or 0)
        if best is None or key > best[0]:
            best, why = (key, r), reason
    return (best[1], why) if best else (None, None)


async def _flagged() -> dict[int, set[str]]:
    rows = await db.fetchall("SELECT item_id, code FROM title_finding WHERE dismissed=0 AND code LIKE 'quality:%'")
    out: dict[int, set[str]] = {}
    for r in rows:
        out.setdefault(r["item_id"], set()).add(r["code"])
    return out


async def _save(item_id: int, season: int | None, found: dict | None, why: str | None, members: list[int]):
    from . import inbox
    await db.execute("INSERT INTO better_check (item_id, checked_at, season, found) VALUES (?,?,?,?) ON CONFLICT(item_id) DO UPDATE "
                     "SET checked_at=excluded.checked_at, season=excluded.season, found=excluded.found",
                     (item_id, _now().isoformat(timespec="seconds"), season, json.dumps({**found, "why": why}) if found else None))
    for m in members:
        if m != item_id:
            await db.execute("INSERT INTO better_check (item_id, checked_at, season) VALUES (?,?,?) ON CONFLICT(item_id) DO UPDATE "
                             "SET checked_at=excluded.checked_at", (m, _now().isoformat(timespec="seconds"), season))
    if not found:
        await inbox.drop_finding(item_id, "replace:better")
        return
    size = f"{found['size'] / GB:.1f} GB" if found.get("size") else "?"
    score = f", score {found['score']}" + (f" ({found['score_delta']:+d})" if found.get("score_delta") else "") if found.get("score") is not None else ""
    seeds = f", {found['seeders']} seeders" if found.get("protocol") == "torrent" else ""
    await inbox.put_finding(item_id, {
        "code": "replace:better", "group": "replace", "severity": "warning",
        "label": (f"Smaller {'season pack' if season is not None else 'release'} found: {why}" if why and why.startswith("same quality")
                  else f"Better {'season pack' if season is not None else 'release'} found: {why}"),
        "detail": f"{found['title']} · {found.get('quality')} · {size}{score}{seeds} · {found.get('indexer')}",
        "actions": [{"label": "Grab", "post": f"/fixes/better/{item_id}/grab"},
                    {"label": "Compare all", "to": f"/item/{item_id}?tab=replace"}]})


async def check(item_id: int, reasons: set[str], season: int | None = None, members: list[int] | None = None) -> dict | None:
    from . import replace
    res = await replace.search(item_id, season)
    found, why = pick(res["releases"], reasons, res.get("current") or {}, season is not None)
    await _save(item_id, season, found, why, members or [item_id])
    if found:
        await events.log("better", f"Better release found: {found['title']} ({why})", level="info", item_id=item_id)
    return found


async def prefs() -> dict[tuple[int, int], str]:
    return {(r["item_id"], r["season"]): r["mode"] for r in await db.fetchall("SELECT item_id, season, mode FROM better_pref2")}


def mode_for(pref: dict, top_id: int, season: int | None) -> str | None:
    """A season's own choice wins over the series'; None follows the general setting."""
    if season is not None and (top_id, season) in pref:
        return pref[(top_id, season)]
    return pref.get((top_id, -1))


async def set_pref(item_id: int, mode: str | None, season: int | None = None):
    """mode 'on' / 'off' for a movie, a series or one season of it; None to follow what's above it."""
    from . import inbox
    s = -1 if season is None else int(season)
    if mode in ("on", "off"):
        await db.execute("INSERT INTO better_pref2 (item_id, season, mode) VALUES (?,?,?) ON CONFLICT(item_id, season) "
                         "DO UPDATE SET mode=excluded.mode", (item_id, s, mode))
    else:
        await db.execute("DELETE FROM better_pref2 WHERE item_id=? AND season=?", (item_id, s))
    if mode == "off":       # its proposals go too, the episodes' included
        rows = await db.fetchall("SELECT id FROM item WHERE parent_id=?" + ("" if season is None else " AND season=?"),
                                 (item_id,) if season is None else (item_id, s))
        for i in [item_id] + [r["id"] for r in rows]:
            await inbox.drop_finding(i, "replace:better")
            await db.execute("UPDATE better_check SET found=NULL WHERE item_id=?", (i,))


# Large files worth asking for a smaller release of the same quality: older codecs at a high bitrate.
LARGE_MIN_BPP = {"h264": 0.06, "hevc": 0.045, "mpeg2video": 0.0, "vc1": 0.0, "mpeg4": 0.0, "vp9": 0.05}


def _dynamic_hdr(v: dict) -> bool:
    """Dolby Vision, HDR10+ or HLG: a smaller release could well lose it, so such files aren't asked about."""
    deep = v.get("deep") or {}
    return (v.get("dv_profile") is not None or bool(deep.get("dv_rpu")) or bool(deep.get("hdr10plus"))
            or bool((deep.get("hdr10plus_tool") or {}).get("present"))
            or (v.get("color_transfer") or deep.get("transfer")) == "arib-std-b67")


async def large_files() -> list[int]:
    """Items whose file is large for what it is, biggest per hour first."""
    from . import checks
    rows = await db.fetchall("SELECT mf.*, i.id AS iid FROM media_file mf JOIN item i ON i.id=mf.item_id "
                             "WHERE mf.probe_status='ok' AND i.kind IN ('movie','episode')")
    out = []
    for f in rows:
        v = json.loads(f["video"] or "{}")
        codec = v.get("codec")
        dur = float(f.get("duration") or 0)
        if not codec or codec == "av1" or dur < 300 or _dynamic_hdr(v):
            continue
        bpp = checks.bits_per_pixel(f, v, json.loads(f["audio"] or "[]"))
        if bpp is None or bpp < LARGE_MIN_BPP.get(codec, 0.06):
            continue
        out.append(((f["size"] or 0) / (dur / 3600), f["iid"]))
    return [i for _, i in sorted(out, reverse=True)]


async def run(job, limit: int, everywhere: bool = True, smaller: bool = False) -> str | None:
    """Search the flagged titles that are due, up to `limit` searches in twelve hours. With the
    general search off, only titles you switched on are searched; titles you switched off never are.
    With `smaller`, large files are also asked about a release of the same quality at most 60 % of the size."""
    from . import locks
    pref = await prefs()
    if not everywhere and not smaller and "on" not in pref.values():
        return None
    locked = await locks.locked_set()
    since = (_now() - timedelta(hours=12)).isoformat(timespec="seconds")
    used = (await db.fetchone("SELECT count(DISTINCT checked_at) AS n FROM better_check WHERE checked_at>=?", (since,)))["n"]
    room = max(0, limit - used)
    if not room:
        return "search limit for tonight reached"
    due_before = (_now() - timedelta(days=RECHECK_DAYS)).isoformat(timespec="seconds")
    checked = {r["item_id"]: r["checked_at"] for r in await db.fetchall("SELECT item_id, checked_at FROM better_check")}
    flagged = await _flagged() if (everywhere or "on" in pref.values()) else {}
    big: set[int] = set()
    if smaller:
        # Large files: ask for a release of the same quality at most 60 % of the size.
        for item_id in await large_files():
            flagged.setdefault(item_id, set()).add("size:large")
            big.add(item_id)
    groups: dict[tuple, dict] = {}
    for item_id, reasons in flagged.items():
        if checked.get(item_id, "") >= due_before:
            continue
        it = await db.fetchone("SELECT id, kind, parent_id, season FROM item WHERE id=?", (item_id,))
        if not it:
            continue
        if item_id in locked:
            continue                      # approved and locked: never upgraded
        ep = it["kind"] == "episode"
        mode = mode_for(pref, it["parent_id"] if ep else item_id, it["season"] if ep else None)
        if mode == "off":
            continue
        if mode != "on" and not everywhere:
            if item_id not in big:
                continue
            reasons = {"size:large"}
        pack_ok = ep and not await locks.locked_episodes(it["parent_id"], it["season"])
        key = ("s", it["parent_id"], it["season"]) if pack_ok else ("m", item_id)
        g = groups.setdefault(key, {"first": item_id, "reasons": set(), "members": [],
                                    "season": it["season"] if pack_ok else None})
        g["reasons"] |= reasons
        g["members"].append(item_id)
    found = searched = 0
    for g in list(groups.values())[:room]:
        if job:
            await job.checkpoint()
        try:
            if await check(g["first"], g["reasons"], g["season"], g["members"]):
                found += 1
        except Exception as exc:  # one title's failed search shouldn't stop the rest
            await events.log("better", f"Search for a better release failed: {exc}", level="warning", item_id=g["first"])
        searched += 1
    return f"searched {searched} for better releases, {found} found" if searched else "no titles due for a better-release search"


async def grab(item_id: int) -> int:
    """Grab the proposed release: search again (Radarr/Sonarr only grab from a fresh search) and take
    the same release."""
    from . import inbox, replace
    row = await db.fetchone("SELECT * FROM better_check WHERE item_id=?", (item_id,))
    found = json.loads(row["found"]) if row and row["found"] else None
    if not found:
        raise LookupError("No better release is proposed for this title")
    from . import locks
    await locks.guard(item_id, row["season"])
    if row["season"] is None:
        await locks.guard(item_id)
    res = await replace.search(item_id, row["season"])
    same = next((r for r in res["releases"] if r["guid"] == found["guid"]), None) \
        or next((r for r in res["releases"] if r["title"] == found["title"] and _usable(r)), None)
    if not same:
        await _save(item_id, row["season"], None, None, [item_id])
        raise LookupError("The release is no longer offered by the indexers; the proposal is removed")
    job_id = await replace.grab(item_id, same["guid"])
    await inbox.drop_finding(item_id, "replace:better")
    await db.execute("UPDATE better_check SET found=NULL WHERE item_id=?", (item_id,))
    return job_id
