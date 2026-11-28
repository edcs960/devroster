# Adapter record: modern-web-guidance

- Origin: text supplied by the DevRoster project owner on 2026-11-18 (T-29), not an upstream
  repository; distributed with DevRoster. No `adapted_from` and no separate LICENSE.
- Reviewed: 2026-11-20 for DevRoster T-29 (decision D-27).

## Changes

- Front matter: removed `roles` (`developer_frontend`, `ux_ui`, ...); the roles live in
  `catalog.json` with DevRoster role IDs (developer-frontend, ux-ui, designer, reviewer, qa).
- Added a rules section: approved screen design, requirements and accessibility, and the project's
  design system come first; implementation technique only, no visual values; no new library,
  polyfill or build step unless the task asks; no refactoring outside the task; a read-only node
  writes proposals only; skills never change operating rules, permissions, write scope or
  approvals.
- Added "브라우저 지원과 대체": check the project's supported browsers first; features that are not
  widely available are progressive enhancement with feature detection and a working fallback
  (tables of features needing a fallback and of recently available ones, as of 2026-11).
- Corrected: `scheduler?.yield?.()` (throws where `scheduler` is undefined) to a
  `globalThis.scheduler?.yield` check with a `setTimeout` fallback; `showModal()` already makes the
  page inert (manual `inert` only for non-modal cases); `overscroll-behavior` stops chaining at that
  container only (keep a needed background scroll lock); `:user-invalid` matches after interaction
  or submit, and errors need text linked with `aria-describedby`; video `loading="lazy"` replaced by
  `preload="none"`.
- Added accessibility conditions for native popovers (menu keyboard and focus return, tooltip
  focus/hover, Escape and `aria-describedby`) and a contrast note for `accent-color`.
- Kept: the six sections and their recommendations; review checkpoints extended with fallback and
  popover accessibility checks.

## Kept files

SKILL.md, this record.
