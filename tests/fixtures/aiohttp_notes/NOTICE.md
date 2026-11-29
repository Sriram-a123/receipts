# aiohttp's real release notes, recorded for the release-note name check

- `CHANGES/`: every release-note fragment (`<number>.<type>.rst`) in aiohttp's
  `CHANGES/` folder, as it stood in the copy of aiohttp at commit `da88ca8`
  (29 Nov 2026). aiohttp is licensed under the Apache License 2.0.
- Redacted: every `:user:` role, which names a person, now reads
  `:user:`someone``. Nothing else was changed.
- `project-names.json`: the names aiohttp's own code defines at that commit
  (receipts.notes.project_names: its public interface without names imported
  from other packages, every name its code defines, its files' names), kept
  only where a code name in these notes uses them (each part and each leading
  part of a dotted name), so the file stays small.

Made with (from the receipts folder, with the copy of aiohttp at ~/code/aiohttp-receipts-demo):

    uv run python - <<'PY'
    import json, re
    from pathlib import Path
    from receipts.ai.workspace import tracked_files
    from receipts.interface import public_interface
    from receipts.notes import code_names, project_names
    copy, out = Path.home() / "code" / "aiohttp-receipts-demo", Path("tests/fixtures/aiohttp_notes")
    used = set()
    for f in sorted((copy / "CHANGES").glob("[0-9]*.*.rst")):
        text = re.sub(r":user:`[^`]+`", ":user:`someone`", f.read_text())
        (out / "CHANGES" / f.name).write_text(text)
        for name in code_names(text):
            parts = name.split(".")
            used.update(parts)
            used.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    known = project_names("aiohttp", [public_interface(copy, "aiohttp")], [copy / "aiohttp"],
                          sorted(tracked_files(copy)))
    (out / "project-names.json").write_text(json.dumps(sorted(n for n in used if n in known), indent=0) + "\n")
    PY
