"""Keeping money for the dub itself.

Deep casting (listening to many voices and testing the best one with a paid voice recording) costs about 0.40 USD per
speaker. On a video with many speakers that used to eat the project's whole spending limit BEFORE the dub lines were
voiced: on the "New principal" video (4 speakers, 1.6 USD of casting, 2 USD limit) the limit was reached while the lines
were being voiced, and only the first minute of the dub existed.

So the dub comes first: the estimated cost of voicing every line is set aside, and deep casting only gets what is left.
Speakers who do not fit in that money are cast the ordinary way (free scoring plus one cheap AI choice), most talkative
speakers first. Nothing here calls a paid service.
"""
from __future__ import annotations

DEEP_PER_SPEAKER_USD = 0.45  # measured: 0.41 on a real 4-speaker video (listening 0.12 + side by side 0.02 + test recordings 0.25)
MAX_DEEP = 8  # also keeps the casting step short: about 100 s per deeply cast speaker
ENGLISH_GROWTH = 1.1  # translated lines against the source in characters (measured 1.00 on the real video; some room)
RETAKE_MARGIN = 1.35  # lip-sync retakes, shorter/fuller lines, lines made again by the user
PER_LINE_AI_USD = 0.003  # delivery analysis, a possible shorten or fuller line (measured 0.0023)


def dub_reserve_usd(chars: int, lines: int, usd_per_char: float) -> float:
    """What voicing and fitting the whole video will probably cost."""
    return chars * ENGLISH_GROWTH * usd_per_char * RETAKE_MARGIN + lines * PER_LINE_AI_USD + 0.05


def deep_speaker_count(speakers: int, remaining_usd: float, reserve_usd: float, per_speaker: float = DEEP_PER_SPEAKER_USD) -> int:
    """How many speakers (the most talkative first) may be cast with the deep, paid listening."""
    room = remaining_usd - reserve_usd
    if room <= 0 or speakers <= 0:
        return 0
    return min(speakers, MAX_DEEP, int(room // per_speaker))
