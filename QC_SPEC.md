# QC
Per-clip: clipping, silence, dropouts, clicks, overrun, optional round-trip transcript. Mix: loudness vs profile (netflix -27±2 LUFS/-2 dBTP, ebu_r128 -23, web, custom), true peak, total duration, bed sync lag. Severity blocker/major/minor; blockers stop export (`qc_blocked`) until fixed or waived with a reason. Implementation `app/qc/engine.py`; tests `tests/test_qc_audio.py`.
