# Adapter record: design-first-ui-prompting

- Origin: https://github.com/MengTo/Skills, `agent-skills/ui/design-first-ui-prompting/SKILL.md`,
  commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf`. Licence: MIT, Copyright (c) 2026 Meng To
  (LICENSE in this folder).
- Reviewed: 2026-11-18 for DevRoster T-23.

## Why an adapter

Upstream is written for image generation: canvas sizes and safe margins, font-name examples,
"render copy exactly" and negative prompts, re-typesetting text in Figma, and saving references
into a `refs/` folder (a write that read-only roles may not do). ARTICLE.md is a marketing
playbook (selling templates, icon services) and REFERENCES.md is a link list; SKILL.md does not
link to either.

## Changes

- Kept: the GOAL / LAYOUT / constraints skeleton, "lock one system, then change one variable at a
  time", and the questions for vague requests.
- Removed: image sizes, font names, colour/material/imagery sections, copy-exact and negative
  prompt blocks, the Figma typesetting step, the `refs/` folder, ARTICLE.md, REFERENCES.md, demo/.
- Added: requirement and screen IDs, existing tokens and confirmed designs first, sample data
  marked as sample, a STATES section (normal, empty, loading, error, disabled, success),
  accessibility and responsive behaviour, read-only roles write the spec in their result only.

## Kept files

SKILL.md, LICENSE, this record.

## Verification

`tests/test_ui_skills.py`: catalog entry and origin, link check, licence and record files, no
scripts, adapter wording (guard, fallback, report-only), packaging globs.
