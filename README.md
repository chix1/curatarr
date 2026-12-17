# Curatarr

Curate your Plex library for forever storage. Curatarr reads your whole library from Plex, links it to
Radarr and Sonarr, scans every file with ffprobe and shows what each title still needs: subtitles,
a better file, an AV1 encode, a poster. Once a title is perfect you lock it so nothing replaces it.

Curatarr doesn't reimplement what other programs already do well. It calls Bazarr, Radarr, Sonarr and
Posterizarr through their APIs, and every call is shown in the activity log as it happens.

## Install

One container, one port, one config folder.

```sh
docker run -d --name curatarr -p 8611:8611 \
  -e PUID=99 -e PGID=100 -e TZ=Etc/UTC \
  -v /mnt/user/appdata/curatarr:/config \
  -v /mnt/user/data/media:/media \
  ghcr.io/chix1/curatarr:latest
```

On **Unraid**, use the template in [`unraid/curatarr.xml`](unraid/curatarr.xml): copy it to
`/boot/config/plugins/dockerMan/templates-user/my-curatarr.xml`, then *Docker → Add Container → Template:
curatarr*. The `latest` tag follows `main`, so *Check for Updates* picks up every new build.

Or use `docker-compose.yml`. Open `http://<server>:8611` and:

1. **Settings → Connections**: add Plex (URL and [Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/)),
   then Radarr, Sonarr, Bazarr and Posterizarr (URL and API key). Each one is tested when saved.
2. **Settings → Library**: map the path Plex uses for your media to `/media`, for example
   `/data/media → /media`. Without it, Curatarr can see your library but can't read the files.
3. Adding Plex starts the first import and scan. After that, changes in Plex arrive live.

Optional: in Radarr and Sonarr, add a Webhook under *Settings → Connect* pointing at the URLs shown in
Curatarr's settings. In Muxarr, add a Webhook under *Settings → Notifications* (Completed and Failed) pointing at
`/api/webhooks/muxarr`: finished files are read again right away, and failures are listed under Fixes. Muxarr's API
has no log per file; to see its full log in Curatarr, also mount Muxarr's appdata folder read-only at `/muxarr`
(for example `-v /mnt/user/appdata/muxarr:/muxarr:ro`). Curatarr reads a copy of its database and never writes to it.

## How it works

- **Plex is the library.** Movies, series and episodes are imported from Plex with their TMDB, IMDb and
  TVDB ids. Radarr movies are linked by TMDB id, Sonarr series by TVDB id.
- **Plex is the fast copy, the file is the truth.** Track info is first taken from Plex (50 titles per
  request, no disk access). Plex can be outdated – for example after Muxarr rewrote a file – so:
  files Muxarr processed are picked up and read again; a nightly batch verifies the files checked longest
  ago against the disk; info read from a file is never replaced by Plex's copy; and whenever Plex turns
  out to be outdated, Curatarr asks it to analyze the title. Media info shows which source you're looking at.
- **One naming standard.** Names follow Radarr/Sonarr media info and the TRaSH Guides: dynamic range
  DV / DV HDR10 / DV HLG / DV SDR / HDR10 / HDR10+ / HLG / PQ / SDR; audio TrueHD Atmos, DTS-X, DTS-HD MA,
  DD+ Atmos, DD+, DD, AAC, FLAC …; video codec (AVC, HEVC, AV1) kept apart from the encoder (x264, x265).
- **Live everywhere.** Plex's notification socket, Radarr/Sonarr webhooks and Curatarr's own jobs push
  changes to the browser over Server-Sent Events. There are no refresh buttons.
- **Nothing is a black box.** Every request to another program is logged with method, path, status and
  time, globally and per title.
- Storage is a single SQLite file in `/config`.

## Roadmap

- [x] **Unmatched**: Plex compared with Radarr/Sonarr and the disk by id and by file; wrong matches,
  merged files, unmatched titles, downloads missing in Plex, unmanaged folders, duplicates. "Match to
  Radarr/Sonarr" searches Plex by the Arr's TMDB/IMDb/TVDB id and takes Plex's sure hit for that id, whatever year
  Plex gives it; afterwards it checks that Plex carries the id and puts the previous match back if not. "Match all"
  does it for every wrong match
- [x] **Choose Plex libraries** to curate; left-out libraries are still used to avoid false "missing"
- [x] **1. Foundation**: Docker, connections, Plex import, Radarr/Sonarr linking, ffprobe scan, library grid,
  detail pages, live activity log
- [x] **2. Metadata**: edit fields and fill gaps from Radarr/Sonarr, written back to Plex with field locks;
  Fix match from the detail page and from Unmatched; "Missing metadata" filter
- [x] **Curate**: one flow per movie and episode instead of separate automations: identify (Radarr/Sonarr link,
  wrong Plex matches fixed by id), inspect (file, HDR details with dovi_tool/hdr10plus_tool, damage), subtitles
  (Swedish and English: Bazarr search, Clean & sync by the evidence rules), tracks (Muxarr, leftover files,
  replaced embedded tracks), picture (colour info; audio without a language is listed) and verify (read again, tell
  Plex). Each stage is remembered per version of the file; a changed file starts again where it matters. Stages
  that rewrite a file run only inside a night window you set (01:00–07:00 by default, in the container's TZ), one
  at a time at the lowest priority, never on hard-linked files. What a stage can't decide goes to Fixes.
  "Let Curate take over" switches off the automations it does the work of (and back)
- [x] **Fixes**: one list of the titles that need you, instead of five pages. Each row is a poster and every
  problem the title has – wrong Plex match, damaged file, missing or poor subtitle, proposal to look at, colour info,
  unlabelled audio, worth replacing, where Curate stopped – each with the action that fixes it right on the row
  (Match to Radarr, Replace, Search Bazarr, Save, Remux, Ignore, Not a problem) or a link to the tab where it's fixed.
  A series is one row; problems shared by its episodes are counted. Filters per kind of problem with the bulk
  actions for that kind; Curate's progress and night-window settings sit at the top
- [x] **Tracks and quality** (a Curate step): in the MKV header, instantly and without touching picture or sound, a
  file's only audio track with no language gets the title's original language from Radarr/Sonarr, exactly one audio
  track is default (the first in the original language), and ordinary subtitles are no longer forced on. The file
  keeps its modification time, so nothing takes the edit for a new file. Listed under Fixes: unlabelled audio among
  several tracks, duplicated and commentary tracks, video codecs from before HD (MPEG-2, VC-1, Xvid), standard
  definition, and a bitrate far too low for the resolution and codec (bits per pixel)
- [x] **Better releases** (Curate, night window): titles with a poor file are searched in Radarr/Sonarr – at most 20 a
  night (adjustable), each at most every two weeks, series per season for season packs. A release that the profile
  accepts, doesn't lower the custom-format score, has seeders, and is a higher quality, a much larger encode, or a
  current codec becomes a proposal under Fixes with a Grab button. Nothing is downloaded on its own. Off by default;
  each movie, series or season can be set to "always" or "never" on its Replace tab. Nothing locked as final is
  ever upgraded or replaced by Curatarr – no proposal, no grab from Fixes or the Replace tab, no damaged-file
  replacement, and no season pack for a season with a locked episode – until it's unlocked
- [x] **Smaller files** (off by default): done by **ab-av1** (alexheretic/ab-av1, in the image). `ab-av1 crf-search`
  encodes samples from across the film and finds the highest CRF whose samples keep VMAF ≥ 95 (ab-av1's default) and
  save at least 25 %; `ab-av1 encode` then encodes the whole file at that CRF – the picture only, audio, subtitles and
  fonts copied. Curatarr picks candidates, runs it in the night window or when you press "Test now" / "Shrink now",
  checks the new file (same length, same streams, smaller) before swapping it in, keeps the original a week for Undo,
  and tells Radarr/Sonarr and Plex. The image ships ffmpeg 8.1 from BtbN/FFmpeg-Builds (the build ab-av1's own
  Dockerfile uses) because ab-av1 needs VMAF; the image build fails if VMAF, SVT-AV1 or x265 is missing. HDR10 is kept
  (signalling, mastering display and light levels, verified); Dolby Vision, HDR10+, HLG, files still shared with a
  torrent and – unless allowed – titles locked as final are left alone. "Look for smaller releases" asks Radarr/Sonarr for the same quality at most 60 % of the size
- [x] **AV1 page** (a tab on every movie, series and episode): Intel GPU status checked step by step (device in the
  container, permission, Intel driver, a real AV1 test encode), the encoder in use, Test / Shrink now / Shrink
  tonight / Undo per file and per season, a live progress bar that says what is happening (each sample ab-av1
  encodes and measures, each CRF tried with its VMAF and size, the encode's percentage, speed and time left, the
  checks and the swap), figures before / predicted / after (size, saving, codec, bitrate, GB per hour, VMAF, CRF,
  encode time), how ab-av1 searched, and three 20-second clips from the film to compare frame by frame with the
  original – in fullscreen, with the line dragged in the picture, A to flip the whole picture between original and
  AV1 on the same frame, and ←/→ to step frames. A test panel sets encoder, preset, minimum VMAF, minimum saving and
  how thorough the test is (quick: 4 × 10 s, normal: ab-av1's default, thorough: one sample per 6 minutes), in plain
  words. Every test is kept with its settings, results and clips, so tests can be compared; "Use this" picks the one
  "Shrink" uses, and the encode always uses the settings of that test. AV1 jobs run one at a time. With an Intel GPU (Arc and newer) passed to the container (`--device=/dev/dri`)
  encoding can use Quick Sync (`av1_qsv`, ab-av1's own support); the image carries Intel's media driver and VPL runtime.
  Buttons always show; when a file can't be shrunk the reason is beside them. Dolby Vision 7 / 8.1 and HDR10+ keep
  their HDR10 picture and lose the dynamic metadata – only when you choose "Test as HDR10" for the file (never at
  night); Dolby Vision 5 and 8.4 and HLG are never shrunk. Every HDR encode is checked to still be HDR10 (PQ), or it's
  thrown away; mastering values missing from the stream are written into the MKV header. HDR10 on the GPU is allowed
  once the GPU check has encoded an HDR10 test picture on your GPU and found PQ kept
- [x] **Metadata gaps** (Curate, Identify): fields Plex has left empty – summary, year, release date, genres,
  studio, content rating – are filled from Radarr/Sonarr and locked; nothing with a value or a lock is changed.
  A title without a poster is listed under Fixes
- [x] **Posters through Posterizarr**: a Posters tab shows the poster in Plex next to Posterizarr's poster, background
  and season posters for the title, found in Posterizarr's asset tree (LibraryFolders on: library/folder/file). "Find a
  new …" asks Posterizarr for candidates from TMDB, TVDB and Fanart.tv by the title's ids; the one you pick is handed to
  Posterizarr's Asset Replacer, which (in "Posterizarr style") runs Manual Mode with its text and overlays and uploads
  it to Plex. While a Posterizarr run is going, it's queued until Posterizarr is idle. Everything goes through
  Posterizarr's API with an API key made in Posterizarr; nothing needs to be mounted
- [x] **Logs**: what Curatarr does, which program it asks (Plex, Radarr, Sonarr, Bazarr, Muxarr, ffmpeg, ffprobe,
  ffsubsync, mkvpropedit, subcleaner…), in which job and how long each step, tool run and request takes; Python's own
  warnings and errors with stack traces. Filters for warnings, errors, debug, program and job, a per-job "where the
  time went", search, live view and download. Kept in /config/logs.db for a number of days you set; saved keys and
  tokens are masked
- [x] **Jobs** can be paused, resumed and stopped; **Automations** run any job on an interval, daily or weekly;
  a **Calendar** shows planned runs and past jobs, with details, run now and edit
- [x] **Fixes**: write missing colour info into MKV files with mkvpropedit, verify it reads back (undo otherwise),
  then let Plex analyze the file. 8-bit is SDR (BT.709/BT.601); for 10-bit the first frames decide: HDR10 gets
  BT.2020/PQ with its mastering display and light levels, HLG gets BT.2020/HLG, no HDR metadata gets BT.709. When
  the video stream overrides the header (common with x265), a lossless remux rewrites only the colour fields of
  the stream's parameter sets (ffmpeg's hevc/h264/av1_metadata), checked before it replaces the original. Hard-linked files are skipped until
  qbit_manage has removed the torrent (webhook) or the daily hard-link check sees it.
- [x] **Muxarr**: run it on one title from Curatarr and follow it to the end; schedule "process everything"
- [x] **Media info** per file in sections (general, video, HDR & colour, audio, subtitles) with a list of
  what to clean up; library filters for dynamic range, resolution, codec, audio format, audio and subtitle
  languages; critic and audience ratings with sorting
- [x] **Custom format scores** from Radarr/Sonarr on posters, sortable, with a "below CF cutoff" filter
- [x] **Replace**: the current file as Radarr/Sonarr see it (quality, each custom format with its score, release,
  history, profile cutoff), interactive search with everything Radarr/Sonarr show (score and quality versus the
  current file, size, age, peers, indexer, languages, flags, every rejection), grab, and follow the download
- [x] **Player lab**: play any title from Plex in the browser the way Plex Web does (direct stream or transcode,
  the Plex token stays in Curatarr), with Curatarr's own subtitle drawn on top on every frame; measures start
  and seek times. The base for the subtitle review page.
- [x] **Subtitle inventory and scores**: every subtitle, external and embedded, is read and scored 0–100 (green,
  yellow, orange, red) from what is in it: wrong language, broken characters, ads, Swedish text without å/ä/ö or with
  it missing in words, OCR errors, missing spaces, broken times, running past the end of the video with a framerate
  hint, hearing-impaired tags. Words missing from the word lists are shown but don't lower the score (names and
  made-up words count too). Embedded text tracks are copied out with ffmpeg on request or in small nightly batches.
  A Subtitles page with counts and filters, and a Subtitles tab per title with a row per track, details on demand,
  and a link that opens the player lab at a line.
- [x] **Approve and lock**: approving a movie's subtitle locks the movie in Bazarr (no language profile, so Bazarr
  neither searches nor upgrades); series can be locked as a whole. Curatarr remembers the old profile for unlocking
  and checks every hour that locks are still in place.
- [x] **Bazarr per title**: what Bazarr knows and why it will or won't replace a subtitle, its history with scores,
  automatic search per language, and manual search with Bazarr's scores and matches, then download.
- [x] **One subtitle per language**: all tracks of a language (external, embedded, SDH, forced) are candidates; copies
  of the same text are recognised, and one is chosen (approved, regular over SDH over forced, score, embedded text
  over external). The rest is folded away under the chosen one.
- [x] **Clean & sync with established tools**, on a copy: subcleaner (ads; downloaded into /config on request, it has
  no licence to ship), cleanit (OCR errors in English, hearing-impaired cues), ffsubsync (timing and
  framerate against the clearest trusted reference: another subtitle of the file or its audio; any language works,
  it compares timing only). Each step's
  changes are listed, the proposal can be played in the lab, and saving keeps the original in /config/backup (undo).
  Bazarr and Plex are told about the new file.
- [x] **Clean & sync on its own** (automation): built to run over thousands of files so that only the truly
  doubtful ones reach you. Timing has no fixed limit in seconds; a move is made only when the evidence is clear:
  a trusted subtitle of the file (embedded, Bazarr 100 % or one you marked), two independent signals that agree
  (another subtitle, or about 25 minutes of the film's audio from ffsubsync's voice detection, read only when it
  can change the outcome and cached once per file in /config), or very
  clear audio alone. Every signal is measured the same way (where it fits best, how clearly that stands out, and
  whether another place fits almost as well), and ffsubsync's result is measured again before it counts. Signals
  that disagree go to you; when nothing is clear, nothing changes. What a text tool removes or changes must also pass
  Curatarr's own check (an ad by its ad patterns, or a short credit right next to one; a real hearing-impaired cue,
  not a sentence in brackets; a small character fix), and anything else is put back and shown as kept, since
  subcleaner can take ordinary lines that occur twice and cleanit removes translator's notes. Text changes are
  judged by kind: removing
  hearing-impaired cues and ads is fine in any amount within guards (ads are few, most lines stay, a removed line
  must look like a cue), character fixes must be small, and only a few other changes are allowed. After saving the
  file is checked again and put back if it is off. A run that looks unusual pauses itself until you resume it, and
  a test run shows what would happen without saving anything
- [x] **Clean-up rules** (inspired by Maintainerr): rule groups for movies or series with sections of conditions
  (AND before OR) on Plex, Radarr/Sonarr and Curatarr fields: year and release dates, IMDb/TMDB/Trakt ratings and
  votes, Rotten Tomatoes, Metacritic, popularity, genres, tags, language, watched and last watched, size, resolution,
  codec, HDR, audio and subtitle languages, custom-format score, final lock. A live preview shows what matches and
  why. Matches wait a set number of days (optionally as a "Leaving soon" collection in Plex) and are then deleted,
  unmonitored, or unmonitored with the files deleted, by Radarr/Sonarr, optionally with an import list exclusion; a
  limit per run, titles you keep and favourites are never touched, and every action is in the history.
  Watch history counts every account on the Plex server (times watched, how many people, last watched by anyone),
  read incrementally from Plex's history after each sync. "GB per hour of runtime" weighs storage against what it
  holds. Favourites – locked as final, rated at least 4 stars by you in Plex, or tagged "keep" in Radarr/Sonarr (both
  adjustable) – are protected from every rule
- [x] **Damaged files** (Fixes): files Muxarr reports as broken (couldn't read part of it, truncated, shorter than
  it should be) get their own list. Replace has Radarr/Sonarr search, skips the release the damaged file came from
  and anything the profile turns down (for an episode with nothing on its own, season packs are tried), deletes
  the damaged file only when a replacement is there, and grabs the best one; the import (webhook) marks it replaced. Radarr/Sonarr delete the subtitle files with the video, so
  Curatarr keeps them aside in /config/backup/replaced and puts them back next to the new file (a subtitle Bazarr
  already fetched for it is kept); Clean & sync then checks their timing. When nothing is found the file stays, for
  you to find a copy
- [x] **Catching up after a restart**: notifications sent while Curatarr was down are lost, so a minute after
  starting it asks Muxarr for its finished and failed conversions, checks the hard links and whether
  replacements of damaged files were imported
- [x] **Subtitle problems under Fixes**: Muxarr failures (with its log), missing languages (Bazarr search),
  poor subtitles (Clean & sync, Bazarr search; "Search all" for a whole list, where a poor file is copied aside
  and put back if Bazarr's new one scores lower), unreadable ones, proposals, extra files and embedded tracks to remove
- [x] **Languages you don't keep**: Muxarr removes embedded subtitle and audio tracks by its own profile (queued
  nightly); afterwards Curatarr reads those files again (tracks and subtitles) and has Plex analyze and refresh them.
  External subtitle files in other languages are removed nightly (by the language code in the file name)
- [x] **Clean-up of external files**: duplicates and SDH copies of the subtitle that stays, forced and other versions
  once that one is approved, and languages you don't keep. Removed through Bazarr's API (it logs it and tells Plex),
  with a copy in /config/trash for a set number of days; a file put back is never removed again. Per title, for all
  titles, or as an automation (off by default).
- [x] **Clean-up of embedded tracks**: once a language has an approved external subtitle, its embedded tracks are
  removed by rewriting the MKV with mkvmerge (no re-encoding). Hard-linked files, other containers and too little free
  space are skipped; each track's language is checked against the file, and the new file is read back (video, audio,
  remaining subtitles, duration, chapters, size) before it replaces the original. Per title, for all, or as an
  automation (off by default)
- [x] **alass** in Clean & sync (downloaded on request, GPL): when part of the film is off by a different amount than
  the rest, each part is moved on its own against an embedded subtitle of the same file; never saved automatically,
  and each part links to that moment in the lab
- [x] **Translation** with Lingarr: where a language is missing or scores below 75 and the English is approved.
  Started by hand per title after seeing how many lines and characters go to the paid service; sent the way Bazarr
  does (`/api/translate/content`), timings kept, and the result is a proposal to check in the lab before saving
- [x] **HDR details** from the first frames of 10-bit/HDR files: HDR10 mastering display and MaxCLL/MaxFALL,
  HDR10+ dynamic metadata, Dolby Vision RPUs and profile, the transfer the frames carry; and with dovi_tool and
  hdr10plus_tool (quietvoid, MIT, in the image) on the first 20 seconds of the stream: Dolby Vision FEL/MEL, CM
  version, RPU mastering and L6 levels, and HDR10+ for certain with its profile. Shown in media info
- [ ] **3. Subtitles via Bazarr**: search and pick manually, download missing, sync, Bazarr mods for
  clean-up, a manual editor, and a sync check with the video
- [ ] **4. Replace files**: Radarr/Sonarr interactive search inside Curatarr
- [ ] **5. AV1**: quality test with ab-av1 (VMAF) and side-by-side comparison, then encode with SVT-AV1,
  keeping HDR10+ and Dolby Vision
- [ ] **6. Posters via Posterizarr**
- [x] **7. Lock as final** (movie or episode): a checklist of what's done (file read, each language's subtitle
  approved, no extra files, no replaced embedded tracks, no open proposals), then unmonitor in Radarr
  (`PUT /api/v3/movie/editor`) or Sonarr (`PUT /api/v3/episode/monitor`) and lock in Bazarr. An hourly check
  unmonitors titles that were monitored again and flags files that changed since; unlocking monitors it again if it
  was before. Series: lock the episodes that are done in one go. Library badges and filters (final, not final,
  changed)

## Development

```sh
# backend
cd backend && pip install -r requirements.txt
CURATARR_CONFIG=./config uvicorn curatarr.main:app --reload --port 8611

# frontend (proxies /api to :8611)
cd frontend && npm install && npm run dev

# fake Plex/Radarr/Sonarr with tiny generated media
python dev/make_media.py /tmp/curatarr-media
python dev/mock_services.py /tmp/curatarr-media
# Plex: http://localhost:32400 token "dev", Radarr/Sonarr: http://localhost:7878 key "dev"
# Path mapping: /data/media → /tmp/curatarr-media
```

API documentation is at `/docs`.
