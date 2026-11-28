---
name: stitched-full-page-capture
description: Capture a long page as settled viewport screenshots stitched top to bottom when a one-shot full-page capture comes out blank, cut off or missing lazy-loaded content. Use only for long pages; it does not replace normal viewport captures.
---

# Stitched full-page capture

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/codex/stitched-full-page-capture` at
commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf` (MIT, see LICENSE; changes in ADAPTER.md).

A browser's one-shot full-page screenshot often misses content that mounts while scrolling
(lazy images, reveal animations, virtual lists). Settled viewport captures are more reliable.

## When

- Only when a normal viewport capture cannot show the content you need to check, and only with
  the browser tool the project already uses. The same tool and write-scope limits as
  `workflow-progress-screenshots` apply: inside a read-only DevRoster role, do not capture; say so.
- Not for every check: use normal viewport captures at the project's widths first.

## Steps

1. Open the real page with demo or test data.
2. Scroll from top to bottom once so lazy content mounts, then return to the top.
3. Scroll down in viewport-sized steps with a small overlap.
4. Wait for the page to settle after each step (about two seconds, or until a ready condition).
5. Capture the settled viewport each time.
6. Stitch the captures vertically into one image.
7. Compare it with what you saw while scrolling; reject results with blank or grey bands, a tiny
   content strip or missing lower sections.

## Know what you are looking at

- **Fixed or sticky headers** repeat in every slice; crop them from all but the first, or say
  they repeat.
- **Inner scroll areas** (panels, tables, modals) do not move with the page; capture them
  separately.
- **Virtual lists** render only what is visible; a stitched image shows them as they were at each
  step, not the whole list.
- Label the result "stitched composite of N viewport captures at W px". It is not a single render
  and does not replace viewport captures for layout checks.

Keep captures out of the repository and never upload them.
