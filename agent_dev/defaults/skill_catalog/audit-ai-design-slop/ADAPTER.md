# Adapter record: audit-ai-design-slop

- Origin: https://github.com/MengTo/Skills, `agent-skills/ui/audit-ai-design-slop/SKILL.md`,
  commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf`. Licence: MIT, Copyright (c) 2026 Meng To
  (LICENSE in this folder).
- Reviewed: 2026-11-18 for DevRoster T-23.

## Why an adapter

- Upstream links to `../no-ai-design-slop/ARTICLE.md` (a sibling skill). A skill is cached and
  installed alone, so the link breaks; DevRoster refuses skills whose links leave their folder.
- That ARTICLE.md combines third-party catalogues whose redistribution terms are not stated, so
  it is not copied. This adapter carries its own short checklist instead.
- DevRoster runs audits in read-only roles (ux-ui, qa, reviewer).

## Changes

- Replaced the ARTICLE.md reference with a self-written checklist (same headings as upstream's
  "What to Flag", rewritten and shortened).
- Added: report only, never edit; confirmed designs and existing tokens are the reference;
  say when the page could not be rendered instead of presenting code reading as a visual check;
  sample data must be recognisable.
- Kept: boundaries, evidence rule, removal test, P0–P3, output format.
- Removed: REFERENCES.md (links only), agents/openai.yaml (another host's metadata).

## Kept files

SKILL.md, LICENSE, this record. No scripts.

## Verification

`tests/test_ui_skills.py`: catalog entry and origin, link check, licence and record files, no
scripts, adapter wording (guard, fallback, report-only), packaging globs.
