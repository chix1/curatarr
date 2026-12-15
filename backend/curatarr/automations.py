"""Automatic jobs: what runs, and when.

Every job Curatarr can run is registered here once, with a label and description. An
automation pairs one job type with a schedule. New job types (Muxarr, Bazarr, AV1 …) only
need an entry in JOB_TYPES to become schedulable.
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from . import db, events, jobs

SCHEMA = """
CREATE TABLE IF NOT EXISTS automation (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    job_type    TEXT NOT NULL,
    params      TEXT NOT NULL DEFAULT '{}',
    schedule    TEXT NOT NULL,              -- json, see next_run()
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_run    TEXT,
    last_job_id INTEGER,
    next_run    TEXT
);
"""


def _job_types():
    from . import bazarr, cleanup, curate, final, fixes, library, muxarr, plexmedia, scanner, subauto, subclean, subembed, subtitles
    return {
        "sync": {"details": 'Asks Plex for new and changed titles and files, and Radarr/Sonarr for their movies, series and custom-format scores. Only what changed is stored. Reads nothing from disk. Talks to: Plex, Radarr, Sonarr (reads only).',
                 "label": "Library sync", "touches_disks": False,
                 "description": "Read Plex, Radarr and Sonarr through their APIs. Only new or changed files are read.",
                 "run": library.full_sync},
        "link_arr": {"details": 'Matches every title to its movie in Radarr or series in Sonarr (ids, paths, quality, monitored), used for links, Unmatched and locking. Talks to: Radarr, Sonarr (reads only).',
                 "label": "Link Radarr/Sonarr", "touches_disks": False,
                     "description": "Refresh Radarr/Sonarr data used for links and Unmatched.",
                     "run": library.link_job},
        "plexmedia": {"details": "Copies codec, HDR, audio and subtitle-track info from Plex for files Curatarr hasn't read itself. Files Curatarr read from disk keep that info. Talks to: Plex (reads only).",
                 "label": "Refresh media info from Plex", "touches_disks": False,
                      "description": "Read codec, HDR, audio and subtitle info for every file from Plex. No disk access.",
                      "run": plexmedia.refresh_all},
        "plex_resync": {"details": "Takes Plex's media info for every file as the truth, replacing what Curatarr stored (also what it read from disk), then updates the subtitle lists and reads external subtitle files that changed. Use it when Plex is up to date and Curatarr isn't. Talks to: Plex (reads only).",
                        "label": "Sync media info with Plex (whole library)", "touches_disks": False,
                        "description": "Take Plex's info for every file, replacing what Curatarr stored, and update the subtitle lists.",
                        "run": plexmedia.resync_all},
        "hardlinks": {"details": 'Checks the files that were still shared with the torrent client, to see which are free now (needed before any file is rewritten). Also started when qbit_manage notifies Curatarr. Reads file info on disk.',
                 "label": "Check hard links", "touches_disks": True,
                      "description": "Check files that were shared with the torrent client; only those files are read.",
                      "run": scanner.recheck_hardlinks},
        "fix_color": {"details": "Writes missing colour info into the header of MKV files (mkvpropedit, the video isn't touched): BT.709/BT.601 for SDR; for 10-bit files it goes by what the first frames carry, so HDR10 gets BT.2020/PQ with its mastering display and light levels, HLG gets BT.2020/HLG, and 10-bit without HDR metadata gets BT.709. Hard-linked files are skipped. Then tells Plex to re-read the file. Talks to: Plex (analyze).",
                 "label": "Set colour info", "touches_disks": True,
                      "description": "Write missing colour info (SDR, HDR10, HLG) into MKV headers. Hard-linked files are skipped.",
                      "run": lambda job: fixes.apply_color(job)},
        "curate": {"details": "Takes every movie and episode through the same stages in order: identify (Radarr/Sonarr link, wrong Plex matches by id), inspect (file and HDR details, damage), subtitles (Swedish and English: Bazarr search, Clean & sync), tracks (Muxarr, leftover files, replaced embedded tracks), picture (colour info) and verify (read again, tell Plex). Stages that rewrite a file only run inside the night window you set, one at a time at the lowest priority, never on hard-linked files. What it can't decide goes to Curate → Needs you. Talks to: Plex, Radarr, Sonarr, Bazarr, Muxarr.",
                   "label": "Curate", "touches_disks": True,
                   "description": "Take titles through identify, inspect, subtitles, tracks, picture and verify; rewrites only in the night window.",
                   "run": lambda job: curate.run(job)},
        "hdr_details": {"details": "Reads the first frames of every 10-bit or HDR file Curatarr hasn't looked into yet: HDR10 mastering display and light levels (MaxCLL/MaxFALL), HDR10+ dynamic metadata, Dolby Vision RPUs and the transfer the frames carry. New files get this when they are scanned. Reads a few MB at the start of each file; changes nothing.",
                        "label": "Read HDR details", "touches_disks": True,
                        "description": "Read HDR10, HDR10+ and Dolby Vision details from the first frames of 10-bit/HDR files.",
                        "run": lambda job: scanner.read_hdr_details(job)},
        "muxarr_queue": {"details": "Asks Muxarr to queue every file that doesn't match your Muxarr profile. Muxarr then removes audio and subtitle tracks and fixes metadata as its profile says, rewriting those files; hard-linked files are skipped by Muxarr. Talks to: Muxarr (sends a request).",
                 "label": "Muxarr: process everything that needs work", "touches_disks": True,
                         "description": "Ask Muxarr to queue every file that needs track or metadata work.",
                         "run": muxarr.queue_all},
        "muxarr_pickup": {"details": "Asks Muxarr which files it finished or failed since the last check. Finished files are read again (tracks and subtitles) and Plex is told to analyze and refresh them; failures are listed under Fixes. With Muxarr's Webhook notification set up, finished files are picked up right away instead. Talks to: Muxarr (reads), Plex (analyze, refresh).",
                 "label": "Muxarr: pick up processed files", "touches_disks": True,
                          "description": "Read files Muxarr changed since the last check (tracks and subtitles), and have Plex analyze and refresh them. Only those files are read.",
                          "run": muxarr.pick_up_processed},
        "verify_batch": {"details": 'Reads a batch of the files checked longest ago straight from disk and compares with what Plex says; when Plex was outdated, Plex is told to analyze the file. Talks to: Plex (analyze).',
                 "label": "Verify a batch against the files", "touches_disks": True,
                         "description": "Check the files verified longest ago (or never) against the disk; Plex is told when its info was outdated.",
                         "run": scanner.verify_batch},
        "subtitles": {"details": 'Lists the subtitle tracks and files of titles that are new or changed, and reads and grades external subtitle files (ads, OCR, timing, language). Nothing is changed. Reads small subtitle files only.',
                 "label": "Analyse subtitles", "touches_disks": True,
                      "description": "Read and grade external subtitles of titles that are new or whose subtitles changed in Plex. Nothing is changed.",
                      "run": lambda job: subtitles.analyse(job, mode="pending")},
        "subtitles_all": {"details": 'Reads and grades every external subtitle file again. Nothing is changed. Wakes all disks.',
                 "label": "Analyse all subtitles again", "touches_disks": True,
                          "description": "Read and grade every external subtitle. Wakes all disks.",
                          "run": lambda job: subtitles.analyse(job, mode="all")},
        "bazarr_locks": {"details": "Titles whose subtitle you approved have no language profile in Bazarr, so Bazarr won't replace it. This checks that's still so (Bazarr's sync with Radarr/Sonarr can put a profile back) and removes it again. Talks to: Bazarr (reads, changes the profile).",
                 "label": "Check Bazarr locks", "touches_disks": False,
                         "description": "Make sure titles locked by Curatarr still have no language profile in Bazarr; put the lock back if not.",
                         "run": lambda job: bazarr.verify_locks(job)},
        "subtitles_embedded": {"details": 'Copies out the embedded text subtitles of a batch of files and grades them. Reads each whole video file once, slowly and at the lowest priority. Nothing is changed.',
                 "label": "Read embedded subtitles (batch)", "touches_disks": True,
                               "description": "Copy out and grade the embedded text subtitles of a batch of files. Reads each whole video file once.",
                               "run": lambda job: subtitles.read_embedded_job(job)},
        "subtitles_autofix": {"details": "Runs Clean & sync (subcleaner, cleanit, ffsubsync, alass) on the subtitle that stays for each language when it isn't approved. Timing is moved only when the evidence is clear (a trusted subtitle of the file, two signals that agree, or very clear audio) and is measured again before and after saving; text changes are judged by kind (cues and ads fine, other changes few). Keeps the original as backup and puts a file back if the check after saving fails. Pauses itself when a run looks unusual. Doubtful files are left as proposals under Fixes. Then tells Bazarr (scan disk) and Plex (refresh). Talks to: Bazarr (scores, scan disk), Plex.",
                 "label": "Clean & sync subtitles", "touches_disks": False,
                              "description": "Run Clean & sync on the subtitle that stays for each language (not approved ones). "
                                             "Saved only when the result is clearly safe; everything else is left as a proposal to review.",
                              "run": lambda job: subauto.run(job)},
        "cleanup": {"details": "Checks every clean-up rule against the library: titles that match are queued (and shown in the rule's Plex collection if it has one); titles that no longer match leave the queue. Titles that have waited the rule's number of days are handled by Radarr or Sonarr: deleted with their files, unmonitored, or unmonitored with the files deleted, and added to the import list exclusions if the rule says so; at most the rule's limit per run. Titles you keep, and titles locked as final, are never touched. Talks to: Radarr, Sonarr (delete, unmonitor, exclusions), Plex (collection, folder scan).",
                    "label": "Clean-up rules", "touches_disks": False,
                    "description": "Queue titles that match the clean-up rules, and have Radarr/Sonarr remove the ones whose waiting time is over.",
                    "run": lambda job: cleanup.run(job)},
        "final_locks": {"details": 'For titles locked as final: unmonitors them again if Radarr/Sonarr monitor them, and flags files that changed since locking. Talks to: Radarr, Sonarr (reads, unmonitors).',
                 "label": "Check final locks", "touches_disks": False,
                        "description": "Titles locked as final: unmonitor them again if Radarr/Sonarr monitor them, and flag files that changed since.",
                        "run": lambda job: final.verify(job)},
        "subtitles_embedded_strip": {"details": 'Rewrites MKV files without the embedded subtitle tracks whose language has an approved external subtitle (mkvmerge, no re-encoding), after checking the new file. Hard-linked files are skipped. Then tells Plex to analyze and refresh. Writes a full copy of each file. Talks to: Plex.',
                 "label": "Remove replaced embedded subtitles", "touches_disks": True,
                                     "description": "Rewrite MKV files without the embedded subtitle tracks whose language has an approved "
                                                    "external subtitle (mkvmerge, no re-encoding). Writes a full copy of each file; hard-linked files are skipped.",
                                     "run": lambda job: subembed.strip_all(job)},
        "subtitles_other_languages": {"details": "Removes external subtitle files in languages you don't keep, going by the language code in the file name; files without one are left alone. Through Bazarr when it knows the file (it logs it), otherwise directly; a copy goes to the trash for 30 days. Talks to: Bazarr (delete), Plex (refresh).",
                 "label": "Remove subtitles in other languages", "touches_disks": False,
                                      "description": "Remove external subtitle files in languages you don't keep (by the language code in the "
                                                     "file name; files without one are left alone). Embedded tracks are Muxarr's job. Copies go to the trash.",
                                      "run": lambda job: subclean.remove_all(job, roles={"unwanted"})},
        "subtitles_cleanup": {"details": "Removes external subtitle files that aren't needed: duplicates and SDH copies of the one that stays, and forced or other versions once the one that stays is approved, plus other languages. Through Bazarr where possible; copies go to the trash. Talks to: Bazarr (delete), Plex (refresh).",
                 "label": "Remove extra subtitles", "touches_disks": False,
                              "description": "Remove the external subtitle files that are ready to go (duplicates, SDH copies, forced and other "
                                             "versions next to an approved one, languages you don't keep). Copies are kept in the trash.",
                              "run": lambda job: subclean.remove_all(job)},
        "verify": {"details": 'Reads every file and folder on disk and compares with what Plex says. Wakes all disks. Talks to: Plex (analyze where it was outdated).',
                 "label": "Verify all files", "touches_disks": True,
                   "description": "Check every file and folder on disk. Wakes all disks.",
                   "run": lambda job: scanner.scan(job, mode="verify", retry_missing=True)},
    }


def catalog():
    return [{"id": k, "label": v["label"], "description": v["description"], "details": v.get("details"), "touches_disks": v["touches_disks"]}
            for k, v in _job_types().items()]


DEFAULTS = [
    ("Library sync", "sync", {"type": "interval", "hours": 6}, 1),
    ("Curate", "curate", {"type": "interval", "hours": 1}, 0),
    ("Check hard links", "hardlinks", {"type": "daily", "time": "04:00"}, 1),
    ("Set colour info", "fix_color", {"type": "daily", "time": "05:00"}, 0),
    ("Read HDR details", "hdr_details", {"type": "daily", "time": "04:45"}, 1),
    ("Verify all files", "verify", {"type": "weekly", "days": [6], "time": "03:00"}, 0),
    ("Verify a batch against the files", "verify_batch", {"type": "daily", "time": "02:30"}, 1),
    ("Analyse subtitles", "subtitles", {"type": "daily", "time": "03:30"}, 1),
    ("Read embedded subtitles", "subtitles_embedded", {"type": "daily", "time": "01:30"}, 0),
    ("Clean & sync subtitles", "subtitles_autofix", {"type": "daily", "time": "02:30"}, 0),
    ("Remove replaced embedded subtitles", "subtitles_embedded_strip", {"type": "daily", "time": "03:00"}, 0),
    ("Remove extra subtitles", "subtitles_cleanup", {"type": "daily", "time": "04:30"}, 0),
    ("Clean-up rules", "cleanup", {"type": "daily", "time": "05:30"}, 1),
    ("Check final locks", "final_locks", {"type": "interval", "hours": 1}, 1),
    ("Check Bazarr locks", "bazarr_locks", {"type": "interval", "hours": 1}, 1),
    ("Muxarr: pick up processed files", "muxarr_pickup", {"type": "interval", "hours": 1}, 1),
    ("Muxarr: process everything that needs work", "muxarr_queue", {"type": "daily", "time": "01:00"}, 1),
    ("Remove subtitles in other languages", "subtitles_other_languages", {"type": "daily", "time": "04:15"}, 1),
]


def next_run(schedule: dict, after: datetime) -> datetime:
    """interval: every N hours · daily: at HH:MM · weekly: on days (0=Mon) at HH:MM."""
    kind = schedule.get("type")
    if kind == "interval":
        return after + timedelta(hours=max(float(schedule.get("hours") or 6), 0.25))
    hh, mm = (int(x) for x in (schedule.get("time") or "03:00").split(":"))
    days = set(schedule.get("days") or range(7)) if kind == "weekly" else set(range(7))
    candidate = after.replace(hour=hh, minute=mm, second=0, microsecond=0)
    for _ in range(8):
        if candidate > after and candidate.weekday() in days:
            return candidate
        candidate += timedelta(days=1)
        candidate = candidate.replace(hour=hh, minute=mm)
    return after + timedelta(days=1)


def validate_schedule(s: dict) -> dict:
    kind = s.get("type")
    if kind == "interval":
        return {"type": "interval", "hours": max(float(s.get("hours") or 6), 0.25)}
    if kind in ("daily", "weekly"):
        t = s.get("time") or "03:00"
        hh, mm = (int(x) for x in t.split(":"))
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError("time must be HH:MM")
        out = {"type": kind, "time": f"{hh:02d}:{mm:02d}"}
        if kind == "weekly":
            days = sorted({int(d) for d in s.get("days") or [] if 0 <= int(d) <= 6})
            if not days:
                raise ValueError("choose at least one day")
            out["days"] = days
        return out
    raise ValueError("schedule type must be interval, daily or weekly")


async def setup():
    await db.db().executescript(SCHEMA)
    await db.commit()
    if not await db.fetchone("SELECT 1 FROM automation LIMIT 1"):
        hours = await db.get_setting("sync_interval_hours") or 6
        now = datetime.now()
        for name, jt, sched, enabled in DEFAULTS:
            if jt == "sync":
                sched = {"type": "interval", "hours": hours}
            await db.execute("INSERT INTO automation(name, job_type, schedule, enabled, next_run) VALUES (?,?,?,?,?)",
                             (name, jt, json.dumps(sched), enabled, next_run(sched, now).isoformat(timespec="minutes")))
    await add_missing_defaults()


async def add_missing_defaults():
    """New default automations in later versions are added to existing installs once."""
    have = {r["job_type"] for r in await db.fetchall("SELECT job_type FROM automation")}
    seeded = set(await db.get_setting("automation_defaults_seen") or [])
    if not seeded and have:
        seeded = {"sync", "hardlinks", "fix_color", "verify"}   # the defaults versions before 0.7 shipped
    now = datetime.now()
    for name, jt, sched, enabled in DEFAULTS:
        if jt not in have and jt not in seeded:
            await db.execute("INSERT INTO automation(name, job_type, schedule, enabled, next_run) VALUES (?,?,?,?,?)",
                             (name, jt, json.dumps(sched), enabled, next_run(sched, now).isoformat(timespec="minutes")))
    await db.set_setting("automation_defaults_seen", [d[1] for d in DEFAULTS])


async def all_rows():
    rows = await db.fetchall("SELECT * FROM automation ORDER BY id")
    for r in rows:
        r["schedule"] = json.loads(r["schedule"])
        r["params"] = json.loads(r["params"])
    return rows


async def run_now(row: dict) -> int:
    jt = _job_types().get(row["job_type"])
    if not jt:
        raise ValueError(f"Unknown job type {row['job_type']}")
    job_id = await jobs.start(row["job_type"], row["name"], jt["run"], automation_id=row["id"])
    now = datetime.now()
    await db.execute("UPDATE automation SET last_run=?, last_job_id=?, next_run=? WHERE id=?",
                     (now.isoformat(timespec="minutes"), job_id,
                      next_run(json.loads(row["schedule"]) if isinstance(row["schedule"], str) else row["schedule"], now)
                      .isoformat(timespec="minutes"), row["id"]))
    events.publish("automations", {})
    return job_id


async def loop():
    await asyncio.sleep(20)
    while True:
        try:
            now = datetime.now()
            for row in await db.fetchall("SELECT * FROM automation WHERE enabled=1 AND next_run IS NOT NULL"):
                if datetime.fromisoformat(row["next_run"]) <= now:
                    await events.log("curatarr", f"Automation “{row['name']}” started")
                    await run_now(row)
        except Exception as exc:  # noqa: BLE001
            await events.log("curatarr", f"Automation scheduler error: {exc}", level="error")
        await asyncio.sleep(60)


async def calendar(start: datetime, end: datetime) -> dict:
    """Planned runs of enabled automations plus jobs that ran, between start and end (local time)."""
    planned = []
    for row in await all_rows():
        if not row["enabled"]:
            continue
        t = datetime.fromisoformat(row["next_run"]) if row["next_run"] else next_run(row["schedule"], datetime.now())
        count = 0
        while t < end and count < 400:
            if t >= start:
                planned.append({"automation_id": row["id"], "at": t.isoformat(timespec="minutes")})
            t = next_run(row["schedule"], t)
            count += 1
    ran = await db.fetchall(
        "SELECT id, kind, title, status, message, automation_id, item_id, started_at, finished_at, total, done FROM job "
        "WHERE started_at >= ? AND started_at < ? ORDER BY started_at",
        (_utc(start), _utc(end)))
    return {"automations": await all_rows(), "job_types": catalog(), "planned": planned, "ran": ran}


def _utc(local: datetime) -> str:
    """Job timestamps are stored in UTC; calendar ranges arrive in local time."""
    return local.astimezone().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
