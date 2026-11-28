# Adapter record: clean-minimal-beige-light-mode

- Origin: https://github.com/MengTo/Skills, `agent-skills/web-design/clean-minimal-beige-light-mode/SKILL.md`, commit
  `3cc93458c4949c39a04e938ea7892a1d6d3d40bf`. Licence: MIT, Copyright (c) 2026 Meng To (LICENSE in this folder).
- Reviewed: 2026-11-18 for DevRoster T-23 (D-24: one design direction per project).

## Why an adapter

The upstream skill is a full-page art direction ("apply as a full design-system direction across
page background, hero, shell…") with hero/CTA patterns, and says nothing about confirmed designs,
existing tokens, contrast or reduced motion. Installed as is, an agent could open it without any
precedence rule (interactive use, or a DevRoster run that opens only this file).

## Changes

- New description (DevRoster-written) naming it as the project's chosen direction.
- Added the "Apply this direction within these rules" block before the upstream text: confirmed
  design (`approved_design`, design references) first, existing tokens next, borrow rather than
  import, no marketing sections / WebGL / new dependencies unless asked, WCAG AA contrast, focus,
  reduced motion, role boundaries.
- Upstream body kept unchanged under "Upstream direction (unchanged)".
- Removed: demo/ (HTML, preview image, prompt).

## Kept files

SKILL.md, LICENSE, this record. No scripts.

## Verification

`tests/test_ui_skills.py`: catalog entry and origin, link check, licence and record files, no
scripts, adapter wording (guard, fallback, report-only), packaging globs.
