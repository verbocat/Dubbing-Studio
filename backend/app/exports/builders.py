"""Dubbing script (XLSX/CSV), W3C DAPT (TTML2), QC report (XLSX/PDF), project JSON."""
from __future__ import annotations

import csv
import io
import json
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.core.text import strip_tags
from app.core.timebase import tc
from app.models import Project, QcIssue, Segment, Speaker, Track

HEAD = ["Cue", "In", "Out", "Character", "Source dialogue", "Target dialogue", "Annotations"]


def _annot(s: Segment) -> str:
    d = s.delivery or {}
    bits = []
    if d.get("emotion") and d["emotion"] != "neutral":
        bits.append(f"{d['emotion']} ({d.get('intensity', 1)})")
    if d.get("pace") and d["pace"] != "normal":
        bits.append(d["pace"])
    if d.get("volume") and d["volume"] != "normal":
        bits.append(d["volume"])
    if d.get("notes"):
        bits.append(d["notes"])
    if s.status == "needs_review":
        bits.append(f"NEEDS REVIEW: {s.status_reason}")
    if s.kind != "dialogue":
        bits.append(s.kind.replace("_", " "))
    return "; ".join(bits)  # delivery notes live here, never in the dialogue text


def script_rows(segs: list[Segment], spk: dict[str, Speaker]) -> list[list]:
    rows = []
    for i, s in enumerate(sorted(segs, key=lambda x: (x.start_ms, x.end_ms)), 1):
        name = (spk[s.speaker_id].name if s.speaker_id in spk else "").upper()
        rows.append([i, tc(s.start_ms, "."), tc(s.end_ms, "."), name, s.text, strip_tags(s.translation), _annot(s)])
    return rows


def script_csv(rows: list[list]) -> bytes:
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(HEAD)
    w.writerows(rows)
    return b"\xef\xbb\xbf" + b.getvalue().encode("utf-8")  # BOM so Excel reads Devanagari


def script_xlsx(rows: list[list], tracks: list[Track]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Dialogue list"
    ws.append(HEAD)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append(r)
    for col, w in zip("ABCDEFG", (6, 14, 14, 18, 50, 50, 40)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    t = wb.create_sheet("Tracks")
    t.append(["Track", "Type", "Gain dB", "Pan", "Mute"])
    for x in tracks:
        t.append([x.name, x.type, x.gain_db, x.pan, x.mute])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def dapt(p: Project, segs: list[Segment], spk: dict[str, Speaker]) -> bytes:
    """W3C DAPT (TTML2 dubbing profile). Spoken target text in <p>, original in a <span>, delivery in <metadata>/desc."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             f'<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata" xmlns:daptm="http://www.w3.org/ns/ttml/profile/dapt#metadata" '
             f'xml:lang="{p.dub_lang}" ttp:contentProfiles="http://www.w3.org/ns/ttml/profile/dapt1.0/content" '
             'xmlns:ttp="http://www.w3.org/ns/ttml#parameter" daptm:workflowType="dubbing" daptm:scriptRepresents="audio.dialogue" '
             f'daptm:scriptType="preTranslationScript" daptm:langSrc="{p.source_lang}">',
             "<head><metadata>"]
    for s in spk.values():
        lines.append(f'<ttm:agent xml:id="{s.id}" type="character"><ttm:name type="alias">{escape(s.name)}</ttm:name></ttm:agent>')
    lines.append("</metadata></head><body><div>")
    for i, s in enumerate(sorted(segs, key=lambda x: x.start_ms), 1):
        a = f' ttm:agent="{s.speaker_id}"' if s.speaker_id in spk else ""
        lines.append(f'<div xml:id="c{i}" begin="{tc(s.start_ms, ".")}" end="{tc(s.end_ms, ".")}"{a} daptm:represents="audio.dialogue">')
        note = _annot(s)
        if note:
            lines.append(f'<metadata><ttm:desc daptm:descType="pronunciation">{escape(note)}</ttm:desc></metadata>')
        lines.append(f'<p xml:lang="{p.source_lang}">{escape(s.text)}</p><p xml:lang="{p.dub_lang}">{escape(strip_tags(s.translation))}</p></div>')
    lines.append("</div></body></tt>")
    return "\n".join(lines).encode("utf-8")


def project_json(p: Project, segs: list[Segment], spk: list[Speaker], tracks: list[Track]) -> bytes:
    d = {
        "format": "noun-dubbing/1", "project": {"id": p.id, "name": p.name, "mode": p.mode, "source_lang": p.source_lang,
                                               "dub_lang": p.dub_lang, "subtitle_langs": p.subtitle_langs, "duration_ms": p.duration_ms,
                                               "glossary": p.glossary, "pronunciations": p.pronunciations, "settings": p.settings},
        "speakers": [{"id": s.id, "name": s.name, "gender": s.gender, "age": s.age, "voice_id": s.voice_id, "notes": s.notes} for s in spk],
        "tracks": [{"id": t.id, "name": t.name, "type": t.type, "gain_db": t.gain_db, "pan": t.pan, "mute": t.mute, "solo": t.solo} for t in tracks],
        "segments": [{"id": s.id, "speaker": s.speaker_id, "track": s.track_id, "start": s.start_ms / 1000, "end": s.end_ms / 1000,
                      "text": s.text, "translation": s.translation, "kind": s.kind, "status": s.status, "delivery": s.delivery} for s in segs],
    }
    return json.dumps(d, ensure_ascii=False, indent=1).encode("utf-8")


def qc_xlsx(issues: list[QcIssue]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "QC"
    ws.append(["Severity", "Area", "Check", "Time", "Message", "Suggested fix", "Status", "Waiver reason"])
    for c in ws[1]:
        c.font = Font(bold=True)
    for i in sorted(issues, key=lambda x: ({"blocker": 0, "major": 1, "minor": 2, "info": 3}[x.severity], x.at_ms)):
        ws.append([i.severity, i.area, i.check, tc(i.at_ms, "."), i.message, i.fix, i.status, i.waive_reason])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def qc_pdf(p: Project, issues: list[QcIssue]) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

    b = io.BytesIO()
    doc = SimpleDocTemplate(b, pagesize=A4, title=f"QC report {p.name}")
    ss = getSampleStyleSheet()
    cnt = {k: sum(1 for i in issues if i.severity == k and i.status == "open") for k in ("blocker", "major", "minor", "info")}
    el = [Paragraph(f"QC report: {escape(p.name)}", ss["Title"]),
          Paragraph(f"Open issues: {cnt['blocker']} blocker, {cnt['major']} major, {cnt['minor']} minor, {cnt['info']} info", ss["Normal"]), Spacer(1, 12)]
    rows = [["Sev", "Time", "Check", "Message", "Status"]]
    for i in sorted(issues, key=lambda x: ({"blocker": 0, "major": 1, "minor": 2, "info": 3}[x.severity], x.at_ms))[:400]:
        rows.append([i.severity, tc(i.at_ms, "."), i.check, Paragraph(escape(i.message[:160].encode("ascii", "replace").decode()), ss["BodyText"]), i.status])
    el.append(Table(rows, repeatRows=1, colWidths=[50, 70, 90, 250, 50]))
    doc.build(el)
    return b.getvalue()
