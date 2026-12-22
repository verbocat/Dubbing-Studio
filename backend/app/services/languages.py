"""Language registry: adding a language is configuration only.

The list is every language Centroid (Noun's translation service) offers. Most of them the voice service
(ElevenLabs eleven_v3) can speak and the transcription service (Scribe) can hear; the rest are marked voice=False
(no dub, subtitles only) and/or transcribe=False (cannot be the language spoken in the video). Speaking rates and
subtitle limits are starting values: real voices are recalibrated per language from the clips they make
(services/tts.py). The UI never names the outside services (see core/brand.py).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class Language:
    code: str
    name: str
    script: str
    cps: float  # speaking rate, characters per second (default; recalibrated per voice and language from real clips)
    max_cpl: int  # subtitle characters per line
    max_lines: int = 2
    max_cps_read: float = 17.0  # subtitle reading speed
    rtl: bool = False
    locale: str = ""  # BCP-47 locale for services that want one (Google)
    spaces: bool = True  # False: words are not separated by spaces (Chinese, Japanese, Thai...): wrap by character
    iso3: tuple[str, ...] = field(default=())  # three-letter codes some services answer with when they detect the language
    voice: bool = True  # the voice service can speak it (False: subtitles only, it cannot be the dub language)
    transcribe: bool = True  # the transcription service can hear it (False: it cannot be the language spoken in the video)


def _lat(code, name, iso3, locale, cps=15.0, **kw):
    return Language(code, name, "Latin", cps, 42, locale=locale, iso3=iso3, **kw)


def _ind(code, name, script, iso3, locale, cps=12.5, **kw):  # Indic scripts
    return Language(code, name, script, cps, 42, 2, 15.0, locale=locale, iso3=iso3, **kw)


_ALL = [
    _lat("en", "English", ("eng",), "en-US"),
    Language("hi", "Hindi", "Devanagari", 13.0, 34, 2, 13.0, locale="hi-IN", iso3=("hin",)),
    _lat("es", "Spanish", ("spa",), "es-ES", 16.0),
    _lat("fr", "French", ("fra", "fre"), "fr-FR", 16.0),
    _lat("de", "German", ("deu", "ger"), "de-DE", 14.5),
    _lat("it", "Italian", ("ita",), "it-IT", 16.0),
    _lat("pt", "Portuguese", ("por",), "pt-BR", 15.5),
    Language("ar", "Arabic", "Arabic", 12.0, 42, rtl=True, locale="ar-XA", iso3=("ara", "arb")),
    Language("ur", "Urdu", "Arabic", 12.0, 42, 2, 15.0, rtl=True, locale="ur-PK", iso3=("urd",)),
    Language("fa", "Persian", "Arabic", 12.0, 42, rtl=True, locale="fa-IR", iso3=("fas", "per", "pes")),
    Language("ps", "Pashto", "Arabic", 12.0, 42, rtl=True, locale="ps-AF", iso3=("pus", "pbt")),
    Language("sd", "Sindhi", "Arabic", 12.0, 42, rtl=True, locale="sd-IN", iso3=("snd",)),
    Language("he", "Hebrew", "Hebrew", 12.0, 42, rtl=True, locale="he-IL", iso3=("heb",)),
    _ind("bn", "Bengali", "Bengali", ("ben",), "bn-IN"),
    _ind("as", "Assamese", "Bengali", ("asm",), "as-IN"),
    _ind("mr", "Marathi", "Devanagari", ("mar",), "mr-IN", 13.0),
    _ind("ne", "Nepali", "Devanagari", ("nep", "npi"), "ne-NP", 13.0),
    _ind("gu", "Gujarati", "Gujarati", ("guj",), "gu-IN"),
    _ind("pa", "Punjabi", "Gurmukhi", ("pan",), "pa-IN"),
    _ind("or", "Odia", "Oriya", ("ori", "ory"), "or-IN"),
    _ind("ta", "Tamil", "Tamil", ("tam",), "ta-IN", 13.0),
    _ind("te", "Telugu", "Telugu", ("tel",), "te-IN"),
    _ind("kn", "Kannada", "Kannada", ("kan",), "kn-IN"),
    _ind("ml", "Malayalam", "Malayalam", ("mal",), "ml-IN", 13.0),
    Language("zh", "Chinese (Mandarin)", "Han", 5.5, 16, 2, 9.0, locale="cmn-CN", spaces=False, iso3=("zho", "chi", "cmn")),
    Language("yue", "Cantonese", "Han", 6.0, 16, 2, 9.0, locale="yue-HK", spaces=False, iso3=("yue",)),
    Language("ja", "Japanese", "Japanese", 8.0, 16, 2, 7.0, locale="ja-JP", spaces=False, iso3=("jpn",)),
    Language("ko", "Korean", "Hangul", 7.0, 16, 2, 12.0, locale="ko-KR", iso3=("kor",)),
    Language("th", "Thai", "Thai", 12.0, 35, 2, 15.0, locale="th-TH", spaces=False, iso3=("tha",)),
    Language("my", "Burmese", "Myanmar", 10.0, 35, 2, 12.0, locale="my-MM", spaces=False, iso3=("mya", "bur")),
    Language("ru", "Russian", "Cyrillic", 14.0, 42, locale="ru-RU", iso3=("rus",)),
    Language("uk", "Ukrainian", "Cyrillic", 14.0, 42, locale="uk-UA", iso3=("ukr",)),
    Language("be", "Belarusian", "Cyrillic", 14.0, 42, locale="be-BY", iso3=("bel",)),
    Language("bg", "Bulgarian", "Cyrillic", 14.0, 42, locale="bg-BG", iso3=("bul",)),
    Language("mk", "Macedonian", "Cyrillic", 14.0, 42, locale="mk-MK", iso3=("mkd", "mac")),
    Language("sr", "Serbian", "Cyrillic or Latin", 14.0, 42, locale="sr-RS", iso3=("srp",)),
    Language("kk", "Kazakh", "Cyrillic", 14.0, 42, locale="kk-KZ", iso3=("kaz",)),
    Language("ky", "Kyrgyz", "Cyrillic", 14.0, 42, locale="ky-KG", iso3=("kir",)),
    Language("tg", "Tajik", "Cyrillic", 14.0, 42, locale="tg-TJ", iso3=("tgk",)),
    Language("mn", "Mongolian", "Cyrillic", 14.0, 42, locale="mn-MN", iso3=("mon", "khk")),
    Language("el", "Greek", "Greek", 14.0, 42, locale="el-GR", iso3=("ell", "gre")),
    Language("ka", "Georgian", "Georgian", 13.0, 42, locale="ka-GE", iso3=("kat", "geo")),
    Language("hy", "Armenian", "Armenian", 13.0, 42, locale="hy-AM", iso3=("hye", "arm")),
    _lat("af", "Afrikaans", ("afr",), "af-ZA"),
    _lat("ast", "Asturian", ("ast",), "ast-ES", 16.0),
    _lat("az", "Azerbaijani", ("aze", "azj"), "az-AZ"),
    _lat("bs", "Bosnian", ("bos",), "bs-BA", 14.0),
    _lat("ca", "Catalan", ("cat",), "ca-ES", 16.0),
    _lat("ceb", "Cebuano", ("ceb",), "ceb-PH"),
    _lat("ny", "Chichewa", ("nya",), "ny-MW"),
    _lat("hr", "Croatian", ("hrv",), "hr-HR", 14.0),
    _lat("cs", "Czech", ("ces", "cze"), "cs-CZ", 14.0),
    _lat("da", "Danish", ("dan",), "da-DK"),
    _lat("nl", "Dutch", ("nld", "dut"), "nl-NL"),
    _lat("et", "Estonian", ("est",), "et-EE", 14.0),
    _lat("fil", "Filipino", ("fil", "tgl"), "fil-PH", 15.5),
    _lat("fi", "Finnish", ("fin",), "fi-FI", 14.0),
    _lat("gl", "Galician", ("glg",), "gl-ES", 16.0),
    _lat("ha", "Hausa", ("hau",), "ha-NG"),
    _lat("hu", "Hungarian", ("hun",), "hu-HU", 14.0),
    _lat("is", "Icelandic", ("isl", "ice"), "is-IS", 14.0),
    _lat("id", "Indonesian", ("ind",), "id-ID", 15.5),
    _lat("ga", "Irish", ("gle",), "ga-IE"),
    _lat("jv", "Javanese", ("jav",), "jv-ID"),
    _lat("lv", "Latvian", ("lav", "lvs"), "lv-LV", 14.0),
    _lat("ln", "Lingala", ("lin",), "ln-CD"),
    _lat("lt", "Lithuanian", ("lit",), "lt-LT", 14.0),
    _lat("lb", "Luxembourgish", ("ltz",), "lb-LU", 14.5),
    _lat("ms", "Malay", ("msa", "may", "zsm"), "ms-MY", 15.5),
    _lat("mt", "Maltese", ("mlt",), "mt-MT"),
    _lat("mi", "Maori", ("mri", "mao"), "mi-NZ"),
    _lat("no", "Norwegian", ("nor", "nob", "nno"), "nb-NO"),
    _lat("oc", "Occitan", ("oci",), "oc-FR", 16.0),
    _lat("pl", "Polish", ("pol",), "pl-PL", 14.0),
    _lat("ro", "Romanian", ("ron", "rum"), "ro-RO", 15.5),
    _lat("sk", "Slovak", ("slk", "slo"), "sk-SK", 14.0),
    _lat("sl", "Slovenian", ("slv",), "sl-SI", 14.0),
    _lat("so", "Somali", ("som",), "so-SO"),
    _lat("sw", "Swahili", ("swa", "swh"), "sw-KE"),
    _lat("sv", "Swedish", ("swe",), "sv-SE"),
    _lat("tr", "Turkish", ("tur",), "tr-TR", 14.5),
    _lat("uz", "Uzbek", ("uzb", "uzn"), "uz-UZ", 14.5),
    _lat("vi", "Vietnamese", ("vie",), "vi-VN", 13.0),
    _lat("cy", "Welsh", ("cym", "wel"), "cy-GB"),
    _lat("yo", "Yoruba", ("yor",), "yo-NG"),
    # Centroid languages the voice service cannot speak yet: subtitles only. transcribe=False where the
    # transcription service does not list it either.
    _lat("sq", "Albanian", ("sqi", "alb"), "sq-AL", voice=False, transcribe=False),
    Language("am", "Amharic", "Ethiopic", 12.0, 42, locale="am-ET", iso3=("amh",), voice=False),
    _lat("eu", "Basque", ("eus", "baq"), "eu-ES", 14.5, voice=False, transcribe=False),
    Language("dz", "Dzongkha", "Tibetan", 10.0, 35, locale="dz-BT", spaces=False, iso3=("dzo",), voice=False, transcribe=False),
    _lat("ht", "Haitian Creole", ("hat",), "ht-HT", voice=False, transcribe=False),
    _lat("ig", "Igbo", ("ibo",), "ig-NG", voice=False),
    Language("ks", "Kashmiri", "Arabic", 12.0, 42, rtl=True, locale="ks-IN", iso3=("kas",), voice=False, transcribe=False),
    Language("km", "Khmer", "Khmer", 10.0, 35, 2, 12.0, locale="km-KH", spaces=False, iso3=("khm",), voice=False),
    _lat("rw", "Kinyarwanda", ("kin",), "rw-RW", voice=False, transcribe=False),
    _ind("kok", "Konkani", "Devanagari", ("kok", "gom"), "kok-IN", 13.0, voice=False, transcribe=False),
    _lat("ku", "Kurdish (Kurmanji)", ("kur", "kmr"), "ku-TR", voice=False),
    Language("ckb", "Kurdish (Sorani)", "Arabic", 12.0, 42, rtl=True, locale="ckb-IQ", iso3=("ckb",), voice=False, transcribe=False),
    Language("lo", "Lao", "Lao", 10.0, 35, 2, 12.0, locale="lo-LA", spaces=False, iso3=("lao",), voice=False),
    _lat("la", "Latin", ("lat",), "la", 14.5, voice=False, transcribe=False),
    _ind("mai", "Maithili", "Devanagari", ("mai",), "mai-IN", 13.0, voice=False, transcribe=False),
    _lat("mg", "Malagasy", ("mlg", "plt"), "mg-MG", voice=False, transcribe=False),
    _ind("mni", "Manipuri (Meitei)", "Bengali", ("mni",), "mni-IN", voice=False, transcribe=False),
    _lat("om", "Oromo", ("orm", "gaz"), "om-ET", voice=False, transcribe=False),
    _ind("sa", "Sanskrit", "Devanagari", ("san",), "sa-IN", 12.0, voice=False, transcribe=False),
    _ind("si", "Sinhala", "Sinhala", ("sin",), "si-LK", voice=False),
    _lat("su", "Sundanese", ("sun",), "su-ID", voice=False, transcribe=False),
    Language("tt", "Tatar", "Cyrillic", 14.0, 42, locale="tt-RU", iso3=("tat",), voice=False, transcribe=False),
    Language("bo", "Tibetan", "Tibetan", 10.0, 35, locale="bo-CN", spaces=False, iso3=("bod", "tib"), voice=False, transcribe=False),
    Language("ti", "Tigrinya", "Ethiopic", 12.0, 42, locale="ti-ER", iso3=("tir",), voice=False, transcribe=False),
    _lat("tk", "Turkmen", ("tuk",), "tk-TM", 14.5, voice=False, transcribe=False),
    Language("ug", "Uyghur", "Arabic", 12.0, 42, rtl=True, locale="ug-CN", iso3=("uig",), voice=False, transcribe=False),
    _lat("xh", "Xhosa", ("xho",), "xh-ZA", voice=False),
    Language("yi", "Yiddish", "Hebrew", 12.0, 42, rtl=True, locale="yi", iso3=("yid", "ydd"), voice=False, transcribe=False),
    _lat("zu", "Zulu", ("zul",), "zu-ZA", voice=False),
]

LANGUAGES: dict[str, Language] = {lang.code: lang for lang in _ALL}
_BY_ISO3: dict[str, str] = {c: lang.code for lang in _ALL for c in lang.iso3}

# Unicode ranges per script, used by QC to spot a translation written in the wrong script.
SCRIPT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "Latin": ((0x0041, 0x024F), (0x1E00, 0x1EFF)),
    "Cyrillic": ((0x0400, 0x052F),),
    "Greek": ((0x0370, 0x03FF), (0x1F00, 0x1FFF)),
    "Arabic": ((0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)),
    "Hebrew": ((0x0590, 0x05FF), (0xFB1D, 0xFB4F)),
    "Devanagari": ((0x0900, 0x097F), (0xA8E0, 0xA8FF)),
    "Bengali": ((0x0980, 0x09FF),),
    "Gurmukhi": ((0x0A00, 0x0A7F),),
    "Gujarati": ((0x0A80, 0x0AFF),),
    "Oriya": ((0x0B00, 0x0B7F),),
    "Tamil": ((0x0B80, 0x0BFF),),
    "Telugu": ((0x0C00, 0x0C7F),),
    "Kannada": ((0x0C80, 0x0CFF),),
    "Malayalam": ((0x0D00, 0x0D7F),),
    "Thai": ((0x0E00, 0x0E7F),),
    "Myanmar": ((0x1000, 0x109F),),
    "Georgian": ((0x10A0, 0x10FF), (0x1C90, 0x1CBF)),
    "Armenian": ((0x0530, 0x058F),),
    "Hangul": ((0xAC00, 0xD7AF), (0x1100, 0x11FF), (0x3130, 0x318F)),
    "Ethiopic": ((0x1200, 0x139F), (0x2D80, 0x2DDF)),
    "Khmer": ((0x1780, 0x17FF), (0x19E0, 0x19FF)),
    "Lao": ((0x0E80, 0x0EFF),),
    "Sinhala": ((0x0D80, 0x0DFF),),
    "Tibetan": ((0x0F00, 0x0FFF),),
    "Han": ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF)),
    "Japanese": ((0x3040, 0x30FF), (0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0x31F0, 0x31FF), (0xFF66, 0xFF9F)),
}

AUTO = "auto"  # source language: let the transcription service detect it


def normalize(code: str) -> str:
    """'hi-IN' -> 'hi', 'HIN' -> 'hi'. Unknown codes are returned lower-cased and unchanged."""
    c = (code or "").strip().replace("_", "-").lower()
    if not c:
        return ""
    if c in LANGUAGES:
        return c
    if c in _BY_ISO3:
        return _BY_ISO3[c]
    base = c.split("-")[0]
    if base in ("cmn", "zh"):
        return "zh"
    if base == "nb" or base == "nn":
        return "no"
    if base == "tl":
        return "fil"
    if base == "iw":
        return "he"
    return base if base in LANGUAGES else _BY_ISO3.get(base, base)


def can_voice(code: str) -> bool:
    """The voice service can speak it (so it can be a dub language). Unknown codes are not blocked here."""
    c = normalize(code)
    return LANGUAGES[c].voice if c in LANGUAGES else True


def can_transcribe(code: str) -> bool:
    """The transcription service can hear it (so it can be the language spoken in the video)."""
    c = normalize(code)
    return LANGUAGES[c].transcribe if c in LANGUAGES else True


def get_language(code: str) -> Language:
    base = normalize(code) or "en"
    return LANGUAGES.get(base) or Language(base, base, "Latin", 14.0, 40)


def name_of(code: str) -> str:
    """Plain language name for prompts and labels ('hi' -> 'Hindi'); an unknown code stays as it is."""
    c = normalize(code)
    return LANGUAGES[c].name if c in LANGUAGES else (code or "")


def script_ranges(code: str) -> tuple[tuple[int, int], ...] | None:
    return SCRIPT_RANGES.get(get_language(code).script)


def registry() -> list[dict]:
    first = [LANGUAGES["en"], LANGUAGES["hi"]]  # the two this team uses most stay on top; the rest are A to Z
    rest = sorted((lang for lang in _ALL if lang.code not in ("en", "hi")), key=lambda x: x.name)
    return [{**asdict(lang), "iso3": list(lang.iso3)} for lang in first + rest]
