"""Normalise language codes from ffprobe tags, file names and Bazarr to ISO 639-1."""

_ISO2_TO_1 = {
    "swe": "sv", "eng": "en", "nor": "no", "nob": "no", "nno": "no", "dan": "da", "fin": "fi", "isl": "is",
    "ice": "is", "ger": "de", "deu": "de", "fre": "fr", "fra": "fr", "spa": "es", "ita": "it", "por": "pt",
    "dut": "nl", "nld": "nl", "pol": "pl", "rus": "ru", "ukr": "uk", "cze": "cs", "ces": "cs", "slo": "sk",
    "slk": "sk", "hun": "hu", "rum": "ro", "ron": "ro", "bul": "bg", "gre": "el", "ell": "el", "tur": "tr",
    "ara": "ar", "heb": "he", "per": "fa", "fas": "fa", "hin": "hi", "tha": "th", "vie": "vi", "ind": "id",
    "may": "ms", "msa": "ms", "chi": "zh", "zho": "zh", "jpn": "ja", "kor": "ko", "est": "et", "lav": "lv",
    "lit": "lt", "hrv": "hr", "srp": "sr", "slv": "sl", "bos": "bs", "mac": "mk", "mkd": "mk", "alb": "sq",
    "sqi": "sq", "cat": "ca", "baq": "eu", "eus": "eu", "glg": "gl", "wel": "cy", "cym": "cy", "gle": "ga",
    "tgl": "tl", "fil": "tl", "ben": "bn", "tam": "ta", "tel": "te", "urd": "ur", "kur": "ku",
}
_NAMES = {
    "swedish": "sv", "english": "en", "norwegian": "no", "danish": "da", "finnish": "fi", "german": "de",
    "french": "fr", "spanish": "es", "italian": "it", "portuguese": "pt", "dutch": "nl", "polish": "pl",
    "russian": "ru", "japanese": "ja", "korean": "ko", "chinese": "zh", "icelandic": "is",
    "svenska": "sv", "engelska": "en",
}
_ISO1 = set(_ISO2_TO_1.values())

NAMES_SV = {
    "sv": "Svenska", "en": "English", "no": "Norsk", "da": "Dansk", "fi": "Suomi", "de": "Deutsch",
    "fr": "Français", "es": "Español", "it": "Italiano", "nl": "Nederlands", "ja": "日本語",
}


def normalize(code: str | None) -> str | None:
    if not code:
        return None
    c = code.strip().lower().replace("_", "-")
    if c in ("und", "unk", "zxx", "mul", ""):
        return None
    base = c.split("-")[0]
    if base in _ISO1:
        return base
    if base in _ISO2_TO_1:
        return _ISO2_TO_1[base]
    return _NAMES.get(c)


def is_language_token(token: str) -> bool:
    return normalize(token) is not None


_ISO1_TO_2 = {}
for _three, _one in _ISO2_TO_1.items():
    _ISO1_TO_2.setdefault(_one, _three)          # the first listed is the bibliographic code MKV uses


def to_iso2(code: str | None) -> str | None:
    """ISO 639-1 (or a name) → the three-letter code Matroska's language field uses."""
    one = normalize(code)
    return _ISO1_TO_2.get(one) if one else None
