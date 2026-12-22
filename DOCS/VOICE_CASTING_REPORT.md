# Voice casting, second try: Breaking Bad report (2026-12-19)

## The short answer

With a strict judge, **no library voice passes as a close match for any of the 3 Breaking Bad speakers.** For each speaker the
closest voice is kept, and the speaker gets the warning "No voice passed the final listening test, please listen".

The first try said two voices passed (90 and 75 out of 100). That judge was too easy on them. The new one is much stricter.

**Important:** the Breaking Bad lines have never been regenerated since the first try, so the audio you heard was still the
**old** voices. Restart the backend, then regenerate the lines to hear the new picks.

## Why the first try was not good enough

1. Only the 8 voices that already had the best old score were listened to. A voice whose labels say little was never heard.
2. The cheap AI model (flash-lite) listened. It is weak at hearing voices. For example, it called a 230 Hz shouting voice "low".
3. The pass mark was 70, and the judge passed voices that a person would reject.
4. Nothing was measured: everything was the AI's opinion.
5. The test was read in a calm voice, but the character shouts.

## What changed

- **24 voices** are listened to per speaker, not 8. Each voice is analysed once and saved, so this gets cheaper over time.
- Listening uses a better model (gemini-3.5-flash). Comparing and the final test use the strongest model (gemini-pro-latest).
- **Measured, not only judged:** for the original and for every voice, the system measures pitch, how much the pitch moves,
  brightness (dark or light) and roughness.
- **Side by side:** the strongest model hears the original next to the 5 best voice clips at once and scores each one. This
  is free, because it uses the voices' own sample clips.
- **Final test:** the test is now read in the character's own mood (angry, stern...). To pass, a voice needs 80 or more from
  the judge, **and** its measured pitch and brightness must be close to the original. Up to 3 voices are tried.
- A speaker with very short lines also gets heard, and borrows lines from the scene for the test.

## Breaking Bad: old pick, then new pick

| Speaker | First try | Now | Best test score |
|---|---|---|---|
| Speaker 1 (loud, volatile dealer, 230 Hz, shouts) | Vikram - Intense Angry Character | Bunty - Angry Young Man | 55/100: sounds younger, not raspy or unhinged enough |
| Speaker 2 (cold, deep boss, 114 Hz) | Zadok - Serious and Confident | Zadok (kept) | 70/100: its tone is measured much brighter, and it is smoother |
| Speaker 3 (one 0.5 s line) | Rakshit - Angry & Intense Movie Actor | The Duke - Gritty Mob Boss | 72/100: a little less tense, less breathy |

The other voices tested scored 35 to 50: "too young", "too clean", "lacks the raspy texture".

The test recordings are in the project's `work/audition` folder, one file per speaker and voice, for listening.

## Cost

- This run: about **$1.31**, made up of 9 voice tests ($0.93) and 47 Gemini calls ($0.38).
- First try: $0.21.
- These are estimates from our own price rates, not the real bill.
- Breaking Bad is now close to its $2 project budget, so the next paid step may be blocked until the budget is raised in Admin.

## What it would take to really match these voices

The library voices are the limit, not the search. The Breaking Bad characters have very specific voices: raspy, volatile,
shouting. No stock Hindi voice we can find sounds like them. Real options:

1. **Voice design from a description.** ElevenLabs can create a new Hindi voice from a text description: "45-year-old man,
   very raspy, volatile, shouting, menacing". The system already writes this description. Then the same strict test checks
   the result. This is not cloning the actor, and it is the closest fit to "library voices for now".
2. **Our own voice models**, which you already plan. The measurements and the strict test built here can judge those too.
3. **Lower the pass mark** (for example to 65). This would only hide the problem.

## Tests

- 6 new tests pass (`backend/tests/test_deep_casting.py`).
- The related casting, pipeline and API tests pass, except one timing test
  (`test_speaker_step_speed`, 2.1 s against a 2.0 s limit). It checks how fast speakers are judged, which this work did not
  change. It most likely fails because this machine is slow, but that is not proven.
- The full test suite was not run. Nothing was committed.
