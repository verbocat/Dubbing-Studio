# Data flow
video → ffmpeg extract → separation (vocals/background) → transcription (words) → speakers → segmenter → translation → fit_text (LLM shorten) → [review] → TTS per line → fit_audio → mixer (stems, ducked bed, M&E) → QC → exports (audio, video, SRT/VTT, XLSX/CSV, TTML, QC report, project JSON). Media is only reachable via signed URLs.
