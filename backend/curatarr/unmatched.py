"""Compare Plex with Radarr/Sonarr and the disk, and explain every mismatch.

Titles are joined by id first (TMDB/IMDb for movies, TVDB for series) and then by
file or folder name, so the same file carrying a different identity in two programs
shows up as a wrong match instead of two unrelated gaps.
"""
import json
from collections import defaultdict
from pathlib import PurePosixPath

from . import db

CATEGORIES = [
    # id, severity, label (movies), label (series)
    ("wrong_match", "error", "Wrong match in Plex"),
    ("merged", "error", "Different files merged in Plex"),
    ("plex_unmatched", "error", "Not matched in Plex"),
    ("missing_in_plex", "warning", "Downloaded, not in Plex"),
    ("disk_only", "warning", "On disk, not in {arr}"),
    ("not_in_arr", "info", "In Plex, not in {arr}"),
    ("duplicate", "info", "Duplicates in Plex"),
]


def _name(path):
    return PurePosixPath(path).name.lower() if path else None


def _show_folder(episode_path):
    """Series folder of an episode file: skip a 'Season 01' / 'Specials' level."""
    p = PurePosixPath(episode_path).parent
    if p.name.lower().startswith(("season", "specials", "säsong")) or p.name.isdigit():
        p = p.parent
    return p.name.lower()


async def _excluded_folder_names():
    """Last path component of every excluded Plex library location, e.g. 'movies-foreign'."""
    excluded = set(map(str, await db.get_setting("plex_excluded_sections") or []))
    names = set()
    for s in await db.get_setting("plex_sections") or []:
        if s["key"] in excluded:
            names |= {PurePosixPath(l).name.lower() for l in s.get("locations") or [] if l}
    return names


def _in_excluded_folder(path, names):
    if not path or not names:
        return False
    return any(part.lower() in names for part in PurePosixPath(path).parts)


def _plex_view(r):
    return {"id": r["id"], "key": r["plex_key"], "title": r["title"], "year": r["year"], "tmdb": r["tmdb_id"],
            "imdb": r["imdb_id"], "tvdb": r["tvdb_id"], "guid": r["plex_guid"], "thumb": bool(r["plex_thumb"]),
            "matched": bool(r["plex_matched"]), "files": r.get("files", []), "folders": sorted(r.get("folders", []))}


def _arr_view(a):
    return {"id": a["arr_id"], "conn_id": a["conn_id"], "title": a["title"], "year": a["year"], "tmdb": a["tmdb_id"],
            "imdb": a["imdb_id"], "tvdb": a["tvdb_id"], "slug": a["title_slug"], "path": a["path"],
            "file": a["file_path"], "files": a["file_count"], "monitored": a["monitored"]}


async def compute(kind: str) -> list[dict]:
    """kind: 'movie' or 'show'. Returns findings, most important first."""
    movie = kind == "movie"
    arr_kind = "movie" if movie else "series"
    arr_kinds = ("radarr",) if movie else ("sonarr",)
    plex = await db.fetchall("SELECT * FROM item WHERE kind=?", (kind,))
    by_id = {p["id"]: p for p in plex}
    for p in plex:
        p["files"], p["folders"] = [], set()
    if movie:
        for f in await db.fetchall("SELECT mf.item_id, mf.plex_path FROM media_file mf JOIN item i ON i.id=mf.item_id "
                                   "WHERE i.kind='movie'"):
            p = by_id[f["item_id"]]
            p["files"].append(f["plex_path"])
            p["folders"].add(PurePosixPath(f["plex_path"]).parent.name.lower())
    else:
        for f in await db.fetchall("SELECT e.parent_id, mf.plex_path FROM media_file mf JOIN item e ON e.id=mf.item_id "
                                   "WHERE e.kind='episode'"):
            p = by_id.get(f["parent_id"])
            if p:
                p["folders"].add(_show_folder(f["plex_path"]))
                if len(p["files"]) < 3:
                    p["files"].append(f["plex_path"])

    conns = {c["id"]: c for c in await db.fetchall(
        f"SELECT id, kind, name, url FROM connection WHERE enabled=1 AND kind IN ({','.join('?' * len(arr_kinds))})",
        arr_kinds)}
    arr = [a for a in await db.fetchall("SELECT * FROM arr_item WHERE kind IN (?, 'folder')", (arr_kind,))
           if a["conn_id"] in conns]
    other = await db.fetchall("SELECT * FROM plex_other WHERE kind=?", ("movie" if movie else "show",))
    other_ids = {("tmdb", o["tmdb_id"]) for o in other if o["tmdb_id"]} | \
                {("imdb", o["imdb_id"]) for o in other if o["imdb_id"]} | \
                {("tvdb", o["tvdb_id"]) for o in other if o["tvdb_id"]}
    excluded_folders = await _excluded_folder_names()

    plex_by = defaultdict(list)
    for p in plex:
        for k in ("tmdb", "imdb", "tvdb"):
            if p[f"{k}_id"]:
                plex_by[(k, p[f"{k}_id"])].append(p)
        for f in p["files"] if movie else []:
            plex_by[("file", _name(f))].append(p)
        for folder in p["folders"]:
            plex_by[("folder", folder)].append(p)

    id_keys = ("tmdb", "imdb") if movie else ("tvdb", "tmdb", "imdb")
    findings, linked_plex = [], set()

    def add(category, key, title, year, plex_item=None, arr_item=None, reason="", conn=None):
        findings.append({"key": key, "category": category, "title": title, "year": year,
                         "plex": _plex_view(plex_item) if plex_item else None,
                         "arr": _arr_view(arr_item) if arr_item else None,
                         "arr_name": conn["name"] if conn else None, "arr_kind": conn["kind"] if conn else None,
                         "arr_url": conn["url"] if conn else None, "reason": reason})

    for a in arr:
        conn = conns[a["conn_id"]]
        if a["kind"] == "folder":
            if _in_excluded_folder(a["path"], excluded_folders):
                continue
            on_plex = plex_by.get(("folder", _name(a["path"])))
            add("disk_only", f"folder:{a['conn_id']}:{a['path']}", a["title"], None, on_plex[0] if on_plex else None,
                a, f"Folder in a {conn['kind'].capitalize()} root folder that no {arr_kind} points at"
                + (" – Plex has it" if on_plex else ""), conn)
            continue
        by_ids = next((plex_by[(k, a[f'{k}_id'])][0] for k in id_keys if a[f"{k}_id"] and plex_by.get((k, a[f"{k}_id"]))), None)
        if movie:
            by_file = (plex_by.get(("file", _name(a["file_path"]))) or plex_by.get(("folder", _name(a["path"])))) \
                if a["file_count"] else None
        else:
            by_file = plex_by.get(("folder", _name(a["path"]))) if a["file_count"] else None
        holder = by_file[0] if by_file else None
        main_id = "tmdb" if movie else "tvdb"
        if holder and holder[f"{main_id}_id"] and a[f"{main_id}_id"] and holder[f"{main_id}_id"] != a[f"{main_id}_id"]:
            linked_plex.add(holder["id"])
            add("wrong_match", f"wrong:{a['conn_id']}:{a['arr_id']}", a["title"], a["year"], holder, a,
                f"Same {'file' if movie else 'folder'}, but Plex says {main_id.upper()} {holder[f'{main_id}_id']} "
                f"(“{holder['title']}”) and {conn['kind'].capitalize()} says {a[f'{main_id}_id']}", conn)
            continue
        match = by_ids or holder
        if match:
            linked_plex.add(match["id"])
            continue
        if not a["file_count"]:
            continue   # wanted but not downloaded: that's Radarr/Sonarr's business
        if any((k, a[f"{k}_id"]) in other_ids for k in id_keys if a[f"{k}_id"]) or \
                _in_excluded_folder(a["path"], excluded_folders):
            continue
        add("missing_in_plex", f"missing:{a['conn_id']}:{a['arr_id']}", a["title"], a["year"], None, a,
            f"{conn['kind'].capitalize()} has {'the file' if movie else str(a['file_count']) + ' episode files'}, "
            "but no Plex library has this title", conn)

    have_arr = bool(conns)
    arr_label = "Radarr" if movie else "Sonarr"
    seen_ids = defaultdict(list)
    for p in plex:
        if not p["plex_matched"]:
            add("plex_unmatched", f"unmatched:{p['plex_key']}", p["title"], p["year"], p, None,
                "Plex has no agent match for this title (local or none)")
        if len(p["folders"]) > 1:
            add("merged", f"merged:{p['plex_key']}", p["title"], p["year"], p, None,
                f"Plex shows files from {len(p['folders'])} different folders as one title: "
                + ", ".join(sorted(p["folders"])[:4]))
        if have_arr and p["id"] not in linked_plex and p["plex_matched"]:
            add("not_in_arr", f"noarr:{p['plex_key']}", p["title"], p["year"], p, None,
                f"No {arr_label} entry has this id or file")
        main = p["tmdb_id"] if movie else p["tvdb_id"]
        if main:
            seen_ids[main].append(p)
    for ident, group in seen_ids.items():
        if len(group) > 1:
            for p in group:
                add("duplicate", f"dup:{p['plex_key']}", p["title"], p["year"], p, None,
                    f"{len(group)} Plex items share {'TMDB' if movie else 'TVDB'} {ident}")

    order = {c[0]: i for i, c in enumerate(CATEGORIES)}
    findings.sort(key=lambda f: (order[f["category"]], (f["title"] or "").lower()))
    return findings


async def summary(kind: str, include_ignored=False):
    findings = await compute(kind)
    ignored = {r["key"] for r in await db.fetchall("SELECT key FROM unmatched_ignore")}
    for f in findings:
        f["ignored"] = f["key"] in ignored
    visible = [f for f in findings if include_ignored or not f["ignored"]]
    arr = "Radarr" if kind == "movie" else "Sonarr"
    counts = [{"id": c, "severity": sev, "label": label.format(arr=arr),
               "count": sum(1 for f in visible if f["category"] == c)} for c, sev, label in CATEGORIES]
    return {"categories": counts, "findings": visible, "ignored": sum(1 for f in findings if f["ignored"]),
            "machine_id": await db.get_setting("plex_machine_id"),
            "plex_url": (await db.fetchone("SELECT url FROM connection WHERE kind='plex' AND enabled=1 ORDER BY id")
                         or {}).get("url")}


async def fix_all_wrong(job, kind: str) -> str:
    """Match every wrong match (not ignored) to the title Radarr/Sonarr has."""
    import asyncio
    from . import library, metadata
    ignored = {r["key"] for r in await db.fetchall("SELECT key FROM unmatched_ignore")}
    todo = [f for f in await compute(kind) if f["category"] == "wrong_match" and f["key"] not in ignored and f["plex"] and f["arr"]]
    await job.set_total(len(todo))
    done, failed, sent = 0, 0, []
    for f in todo:
        await job.checkpoint()
        a = f["arr"]
        ids = {"tmdb": a["tmdb"], "imdb": a["imdb"], "tvdb": a["tvdb"], "title": a["title"], "year": a["year"]}
        try:
            res = await metadata.match_to_arr(f["plex"]["id"], ids, follow=False)
            sent.append((f["plex"]["id"], f["plex"]["key"], ids, res.get("before")))
        except Exception as e:  # noqa: BLE001
            failed += 1
            await job.log("plex", f"{a['title']}: {e}", level="warning", item_id=f["plex"]["id"])
        await job.advance(message=a["title"])
        await asyncio.sleep(1)                   # give Plex a moment between matches
    if sent:
        await job.message("waiting for Plex to fetch the new metadata")
        await asyncio.sleep(20)
        for item_id, key, ids, before in sent:
            await library.refresh_plex_item(key)
            after = await db.fetchone("SELECT tmdb_id, tvdb_id FROM item WHERE id=?", (item_id,))
            k = "tmdb" if kind == "movie" else "tvdb"
            if after and ids.get(k) and str(after[f"{k}_id"]) == str(ids[k]):
                done += 1
            else:
                failed += 1
                await job.log("plex", f"{ids['title']}: Plex didn't end up with {k.upper()} {ids.get(k)}; the previous match is put back. "
                              "Check it with Search", level="warning", item_id=item_id)
                await metadata.undo_match(item_id, key, before)
        await library.link_job(job)
    return f"Matched {done} of {len(todo)} to {'Radarr' if kind == 'movie' else 'Sonarr'}" + (f", {failed} need a look" if failed else "")
