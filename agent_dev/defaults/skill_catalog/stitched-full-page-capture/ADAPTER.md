# Adapter record: stitched-full-page-capture

- Origin: https://github.com/MengTo/Skills, `agent-skills/codex/stitched-full-page-capture/`,
  commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf`. Licence: MIT, Copyright (c) 2026 Meng To
  (LICENSE in this folder).
- Reviewed: 2026-11-18 for DevRoster T-23.

## Why an adapter

Upstream is built for daily UI-inspiration articles: its script reads an article `manifest.json`,
loads Playwright from the working folder, runs `ffmpeg` and macOS `sips`, removes a temporary
folder, rewrites the manifest, and the SKILL.md tells the agent to commit article assets and run
article-specific scripts.

## Changes

- Procedure only: settle, scroll, capture, stitch, validate. No script.
- Removed: the manifest, Framer/MP4 article evidence, ffmpeg/sips commands, `git diff`/commit
  instructions, article duplicate checks, demo/ and agents/.
- Added: when not to use it (normal viewport captures first), fixed headers, inner scroll areas
  and virtual lists, the "stitched composite" label, the same tool/write-scope limits as
  workflow-progress-screenshots, captures stay out of the repository and are never uploaded.

## Kept files

SKILL.md, LICENSE, this record.

## Verification

`tests/test_ui_skills.py`: catalog entry and origin, link check, licence and record files, no
scripts, adapter wording (guard, fallback, report-only), packaging globs.
