# Adapter record: animation-systems

- Origin: https://github.com/MengTo/Skills, `agent-skills/web-design/animation-systems/SKILL.md`,
  commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf`. Licence: MIT, Copyright (c) 2026 Meng To
  (LICENSE in this folder).
- Reviewed: 2026-11-18 for DevRoster T-23.

## Why an adapter

Upstream recommends adding GSAP or Framer Motion, tells the agent to ask the user questions
(DevRoster runs are not interactive) and treats reduced motion as a question to ask.

## Changes

- Added a rules paragraph: web only, confirmed design and existing motion tokens first, no new
  library unless asked, hero sequences only where a hero exists, reduced motion required,
  read-only roles describe only.
- Replaced: "use a single motion library (GSAP or Framer Motion)" with the project's existing
  library; library easing names with CSS cubic-bezier or the existing library; "ask the user" with
  stating assumptions in the result; the reduced-motion question with a requirement; the code
  recipe with CSS or the existing library.
- Kept unchanged: goals, shared traits, primitives, duration/easing/stagger defaults,
  choreography, performance rules.
- Removed: demo/.

## Kept files

SKILL.md, LICENSE, this record.

## Verification

`tests/test_ui_skills.py`: catalog entry and origin, link check, licence and record files, no
scripts, adapter wording (guard, fallback, report-only), packaging globs.
