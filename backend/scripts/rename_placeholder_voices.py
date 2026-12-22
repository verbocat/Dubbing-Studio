"""Rename ElevenLabs account voices that older builds added as "nd_xxxxxxxx" to their real library names.

Free calls only: GET /v2/voices (list) and POST /v1/voices/{id}/edit (rename). No generation, nothing deleted.
The key is read from backend/.env (ELEVENLABS_API_KEY) and never printed.

Usage (from the backend folder):
    python scripts/rename_placeholder_voices.py          # dry run: shows the planned renames
    python scripts/rename_placeholder_voices.py --apply  # does the renames
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.core.config import _load_env_file  # noqa: E402

_load_env_file(ROOT / ".env")
from app.connectors.real.elevenlabs import ElevenLabsVoices, _check, _client, is_placeholder_name  # noqa: E402


def account_voices() -> list[dict]:
    out, token = [], None
    with _client(60) as c:
        for _ in range(20):
            params = {"page_size": 100, "next_page_token": token}
            body = _check(c.get("/v2/voices", params={k: v for k, v in params.items() if v})).json()
            out += body.get("voices", [])
            token = body.get("next_page_token")
            if not body.get("has_more") or not token:
                break
    return out


def plan(voices: list[dict]) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    taken = {v.get("name", "") for v in voices if not is_placeholder_name(v.get("name", ""))}
    todo, skipped = [], []
    for v in sorted(voices, key=lambda v: v.get("name", "")):
        old, vid = v.get("name", ""), v.get("voice_id", "")
        if not is_placeholder_name(old):
            continue
        real = ((v.get("sharing") or {}).get("name") or "").strip()
        if not real:
            skipped.append((vid, old, "real name unknown (no library record)"))
            continue
        new, n = real, 2
        while new in taken:  # same voice added twice, or the name is already used: keep both, number the extra one
            new, n = f"{real} ({n})", n + 1
        taken.add(new)
        todo.append((vid, old, new))
    return todo, skipped


if __name__ == "__main__":
    apply = "--apply" in sys.argv
    voices = account_voices()
    todo, skipped = plan(voices)
    print(f"{len(voices)} voices in the account, {len(todo) + len(skipped)} with nd_ names")
    for vid, old, new in todo:
        print(f"  RENAME  {old} -> {new}   [{vid}]")
    for vid, old, why in skipped:
        print(f"  SKIP    {old}: {why}   [{vid}]")
    if not apply:
        print("Dry run only. Add --apply to rename.")
        sys.exit(0)
    prov, ok, bad = ElevenLabsVoices(), 0, 0
    for vid, old, new in todo:
        try:
            prov.rename_voice(vid, new)
            ok += 1
            print(f"  done    {old} -> {new}")
        except Exception as e:  # keep going; report each failure
            bad += 1
            print(f"  FAILED  {old}: {str(e)[:200]}")
    print(f"Renamed {ok}, failed {bad}, skipped {len(skipped)}.")
