# URX Core75 SE RGB controller

Reverse-engineering and (eventually) a standalone Windows app for per-key RGB on the URX Core75 SE.
Status: captures analysed; protocol layer built; live Stage 0 (read) and Stage 1 (write key A) done on hardware (see `docs/HANDOFF.md`). Stage 2 (write key S) was also run and reported successful. Nothing further is approved. Only the reviewed Stage scripts talk to the keyboard, and only with explicit per-stage approval.

```
python -m pytest -q
python -I -c "import sys; sys.path.insert(0,'.'); from analysis.run_phase1 import main; main()"
```

See `CLAUDE.md` (rules), `docs/phase1_report.md` (results), `docs/protocol.md`, `docs/key_mapping.md`, `docs/experiments.md`.
