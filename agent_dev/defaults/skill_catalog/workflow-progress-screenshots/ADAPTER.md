# Adapter record: workflow-progress-screenshots

- Origin: https://github.com/MengTo/Skills, `agent-skills/workflow/workflow-progress-screenshots/`,
  commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf`. Licence: MIT, Copyright (c) 2026 Meng To
  (LICENSE in this folder).
- Reviewed: 2026-11-18 for DevRoster T-23.

## Why an adapter

- Upstream tells the agent to send screenshots to the user "unasked" with a host file-sending
  tool, and ships `scripts/capture.mjs` (starts Chrome, opens any URL, runs arbitrary page
  scripts, overwrites any output path, macOS-only GPU flags, searches the Playwright cache in the
  home folder) and `scripts/compare.py` (needs Pillow).
- DevRoster roles run with Read/Grep/Glob (plus Edit/Write for code roles) and QA, UX/UI,
  Designer and Reviewer are read-only, so they cannot run a browser or write captures.

## Changes

- Procedure only: no scripts. Captures use the project's existing browser tool.
- Two contexts: working in the repository (capture) and inside a DevRoster role (capture only
  when tools and write scope allow; otherwise report "화면 캡처 안 함" with the reason and point
  to existing evidence).
- Removed: sending files unasked, the in-app browser pane, debug hooks in product code, the
  scoring-loop reference, WebGL settle times, side-by-side composition script.
- Added: never upload or capture real user data; keep captures out of the repository without
  editing `.gitignore`; use the project's check widths.
- Narrowed the description so it triggers on visible UI changes only.

## Kept files

SKILL.md, LICENSE, this record.

## Verification

`tests/test_ui_skills.py`: catalog entry and origin, link check, licence and record files, no
scripts, adapter wording (guard, fallback, report-only), packaging globs.
