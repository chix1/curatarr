"""One naming standard for everything Curatarr shows about a file.

Names follow the conventions of Radarr/Sonarr media info and the TRaSH Guides custom formats,
which most *arr users already know:
- Dynamic range: DV, DV HDR10, DV HLG, DV SDR, HDR10, HDR10+, HLG, PQ, SDR
- Audio: TrueHD Atmos, DTS-X, DTS-HD MA, DTS-HD HRA, DTS-ES, DTS, DD+ Atmos, DD+, DD, AAC, FLAC, PCM, Opus, MP3
- Video codec is the format (AVC, HEVC, AV1 …); the encoder (x264, x265, SVT-AV1 …) is a separate field.
  "HEVC", "H.265" and "x265" are therefore shown as codec HEVC, encoder x265.
- Languages: ISO 639-1 codes, shown with English names.

Both Plex stream data and ffprobe output are normalised here, so the rest of the app only
ever sees one shape.
"""
import re

from . import languages

VIDEO_CODECS = {
    "h264": "AVC", "avc": "AVC", "avc1": "AVC", "x264": "AVC",
    "hevc": "HEVC", "h265": "HEVC", "x265": "HEVC", "hev1": "HEVC", "hvc1": "HEVC",
    "av1": "AV1", "vp9": "VP9", "vp8": "VP8", "mpeg2video": "MPEG-2", "mpeg2": "MPEG-2",
    "mpeg4": "MPEG-4", "msmpeg4v3": "DivX 3", "vc1": "VC-1", "wmv3": "WMV", "mpeg1video": "MPEG-1",
}

SUB_FORMATS = {
    "subrip": "SRT", "srt": "SRT", "ass": "ASS", "ssa": "SSA", "hdmv_pgs_subtitle": "PGS", "pgs": "PGS", "sup": "PGS",
    "dvd_subtitle": "VobSub", "vobsub": "VobSub", "idx": "VobSub", "sub": "VobSub", "webvtt": "WebVTT", "vtt": "WebVTT",
    "mov_text": "TX3G", "tx3g": "TX3G", "dvb_subtitle": "DVB", "eia_608": "CC", "smi": "SAMI",
}

LANGUAGE_NAMES = {
    "en": "English", "sv": "Swedish", "no": "Norwegian", "da": "Danish", "fi": "Finnish", "is": "Icelandic",
    "de": "German", "fr": "French", "es": "Spanish", "it": "Italian", "pt": "Portuguese", "nl": "Dutch",
    "pl": "Polish", "ru": "Russian", "uk": "Ukrainian", "cs": "Czech", "sk": "Slovak", "hu": "Hungarian",
    "ro": "Romanian", "bg": "Bulgarian", "el": "Greek", "tr": "Turkish", "ar": "Arabic", "he": "Hebrew",
    "fa": "Persian", "hi": "Hindi", "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "ms": "Malay",
    "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "et": "Estonian", "lv": "Latvian", "lt": "Lithuanian",
    "hr": "Croatian", "sr": "Serbian", "sl": "Slovenian", "bs": "Bosnian", "mk": "Macedonian", "sq": "Albanian",
    "ca": "Catalan", "eu": "Basque", "gl": "Galician", "cy": "Welsh", "ga": "Irish", "tl": "Filipino",
    "bn": "Bengali", "ta": "Tamil", "te": "Telugu", "ur": "Urdu", "ku": "Kurdish",
}

HDR_ORDER = ["DV HDR10", "DV HLG", "DV SDR", "DV", "HDR10+", "HDR10", "HLG", "PQ", "SDR"]

# Text that belongs to a release name, not a track title.
JUNK = re.compile(r"(\.mkv|\.mp4|x26[45]|hevc|h\.?26[45]|web-?dl|bluray|remux|\b\d{3,4}p\b|-[A-Za-z0-9]{2,}$|www\.|\[.*?\])", re.I)


def language_name(code):
    return LANGUAGE_NAMES.get(code, code.upper() if code else "Unknown")


def resolution(width, height):
    w, h = width or 0, height or 0
    if w >= 3800 or h >= 2100:
        return "2160p"
    if w >= 1900 or h >= 1060:
        return "1080p"
    if w >= 1260 or h >= 700:
        return "720p"
    if h >= 560:
        return "576p"
    if h >= 470:
        return "480p"
    return f"{h}p" if h else None


def channels_label(channels, layout=None):
    if layout:
        m = re.match(r"(\d+\.\d)", layout)
        if m:
            return m.group(1)
        if layout in ("stereo",):
            return "2.0"
        if layout in ("mono",):
            return "1.0"
    return {1: "1.0", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}.get(channels or 0, f"{channels}ch" if channels else "")


def dynamic_range(*, transfer=None, dv=False, dv_compat=None, hdr10plus=False):
    """Radarr-style dynamic range type."""
    if dv:
        return {1: "DV HDR10", 6: "DV HDR10", 4: "DV HLG", 2: "DV SDR"}.get(dv_compat, "DV")
    if transfer == "smpte2084":
        return "HDR10+" if hdr10plus else "HDR10"
    if transfer == "arib-std-b67":
        return "HLG"
    return "SDR"


def audio_name(codec, profile=None, title=None, display=None):
    c = (codec or "").lower()
    p = (profile or "").lower()
    text = " ".join(x for x in (p, (title or "").lower(), (display or "").lower()) if x)
    atmos = "atmos" in text
    if c == "truehd":
        return "TrueHD Atmos" if atmos else "TrueHD"
    if c in ("dca", "dts"):
        if "dts:x" in text or "dts-x" in text or p == "x":
            return "DTS-X"
        if "ma" == p or "hd ma" in text or "dts-hd ma" in text or "master" in text:
            return "DTS-HD MA"
        if p == "hra" or "hra" in text or "high res" in text:
            return "DTS-HD HRA"
        if p == "es" or "dts-es" in text:
            return "DTS-ES"
        return "DTS"
    if c == "eac3":
        return "DD+ Atmos" if atmos else "DD+"
    if c == "ac3":
        return "DD"
    if c.startswith("pcm") or c in ("lpcm",):
        return "PCM"
    return {"aac": "AAC", "flac": "FLAC", "opus": "Opus", "mp3": "MP3", "mp2": "MP2", "vorbis": "Vorbis",
            "alac": "ALAC", "wmapro": "WMA Pro", "wmav2": "WMA"}.get(c, (codec or "?").upper())


def video_codec(codec):
    return VIDEO_CODECS.get((codec or "").lower(), (codec or "?").upper())


def encoder_from(*texts):
    for t in texts:
        if not t:
            continue
        m = re.search(r"\b(x264|x265|svt-?av1|rav1e|aomenc|nvenc|qsv|vp9)\b", t, re.I)
        if m:
            return m.group(1).lower().replace("svtav1", "svt-av1").replace("svt-av1", "SVT-AV1")
    return None


def normalise(video, audio, subtitles, sidecars=None):
    """Add standard names to the raw track dicts in place and return them."""
    if video:
        video["codec_name"] = video_codec(video.get("codec"))
        video["resolution"] = resolution(video.get("width"), video.get("height"))
        video["dynamic_range"] = video.get("dynamic_range") or dynamic_range(
            transfer=video.get("color_transfer"), dv=bool(video.get("dv_profile") is not None or (video.get("hdr") or "").startswith("Dolby")
                   or (video.get("deep") or {}).get("dv_rpu")),
            dv_compat=video.get("dv_compat"), hdr10plus=bool(video.get("hdr10plus")))
        video["hdr"] = None if video["dynamic_range"] == "SDR" else video["dynamic_range"]
    for a in audio or []:
        a["format"] = audio_name(a.get("codec"), a.get("profile"), a.get("title"), a.get("display"))
        a["channels_label"] = channels_label(a.get("channels"), a.get("layout"))
        a["language_name"] = language_name(a.get("language"))
    for s in (subtitles or []) + (sidecars or []):
        s["format_name"] = SUB_FORMATS.get((s.get("codec") or s.get("format") or "").lower(), (s.get("codec") or s.get("format") or "?").upper())
        s["language_name"] = language_name(s.get("language"))
    return video, audio, subtitles


def issues(video, audio, subtitles, sidecars=None, container=None) -> list[dict]:
    """Things that make metadata unclean. Each has a short text and, where possible, who can fix it."""
    out = []
    if video:
        if not video.get("color_transfer") and not video.get("color_primaries") and video.get("dynamic_range") == "SDR" \
                and "color_transfer" in video:
            out.append({"area": "video", "text": "No colour info (Plex shows “unknown”)", "fix": "Fixes"})
    audio = audio or []
    for a in audio:
        if not a.get("language"):
            out.append({"area": "audio", "text": f"Audio track {a.get('index', '?')} has no language", "fix": "Muxarr"})
        if a.get("title") and JUNK.search(a["title"]):
            out.append({"area": "audio", "text": f"Audio title looks like release info: “{a['title']}”", "fix": "Muxarr"})
    defaults = [a for a in audio if a.get("default")]
    if len(audio) > 1 and len(defaults) != 1:
        out.append({"area": "audio", "text": "No default audio track" if not defaults else "Several default audio tracks", "fix": "Muxarr"})
    for s in subtitles or []:
        if not s.get("language"):
            out.append({"area": "subtitles", "text": f"Subtitle track {s.get('index', '?')} has no language", "fix": "Muxarr"})
        if s.get("title") and JUNK.search(s["title"]):
            out.append({"area": "subtitles", "text": f"Subtitle title looks like release info: “{s['title']}”", "fix": "Muxarr"})
    for s in sidecars or []:
        if not s.get("language"):
            out.append({"area": "subtitles", "text": f"External subtitle without language: {s.get('file') or s.get('format_name')}", "fix": "Bazarr"})
    if video and video.get("title") and JUNK.search(video["title"]):
        out.append({"area": "video", "text": f"Video title looks like release info: “{video['title']}”", "fix": "Muxarr"})
    if container and container not in ("matroska", "mkv"):
        out.append({"area": "general", "text": f"Container is {container}, not MKV", "fix": None})
    return out


def derived_columns(video, audio, subtitles, sidecars):
    """Values stored in their own columns so the library can be filtered and sorted quickly."""
    audio_langs = sorted({a.get("language") for a in audio or [] if a.get("language")})
    sub_all = sorted({s.get("language") for s in (subtitles or []) + (sidecars or []) if s.get("language")})
    return {
        "video_codec": (video or {}).get("codec_name"),
        "resolution": (video or {}).get("resolution"),
        "dynamic_range": (video or {}).get("dynamic_range"),
        "audio_langs": "," + ",".join(audio_langs) + "," if audio_langs else ",",
        "audio_best": best_audio(audio),
        "sub_all_langs": "," + ",".join(sub_all) + "," if sub_all else ",",
    }


AUDIO_RANK = ["TrueHD Atmos", "DTS-X", "DD+ Atmos", "TrueHD", "DTS-HD MA", "FLAC", "PCM", "DTS-HD HRA",
              "DTS-ES", "DTS", "DD+", "DD", "AAC", "Opus", "MP3"]


def best_audio(audio):
    names = [a.get("format") for a in audio or [] if a.get("format")]
    ranked = sorted(names, key=lambda n: AUDIO_RANK.index(n) if n in AUDIO_RANK else 99)
    return ranked[0] if ranked else None
