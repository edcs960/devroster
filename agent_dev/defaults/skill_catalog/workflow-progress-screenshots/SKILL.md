---
name: workflow-progress-screenshots
description: Capture before, key-moment and after screenshots of a visible UI change under the same viewport and state, and list them as evidence with one-line captions. Use when a task changes what a screen looks like and a browser tool is available; when it is not, say what could not be captured.
---

# Progress screenshots

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/workflow/workflow-progress-screenshots`
at commit `3cc93458c4949c39a04e938ea7892a1d6d3d40bf` (MIT, see LICENSE; changes in ADAPTER.md).

People judge visual work by looking at it. Describing a change is not showing it.

## Can you capture here?

- **Working in the repository yourself** (Claude Code, Codex, a person): use the browser tool the
  project already uses (for example its Playwright setup). Do not install a new one for this.
- **Running inside a DevRoster role**: capture only when your role's tools and write scope allow
  running a browser and writing the image files. Read-only roles (UX/UI, Designer, QA, Reviewer)
  and roles without a shell do not capture. Then write "화면 캡처 안 함: <reason>" in the result
  and point to the evidence that does exist: screenshots you were given and the verification
  commands DevRoster ran.
- Never upload screenshots or page data to an outside service, and never send them anywhere
  the person did not ask for.

## Rules

1. **Start, key moment, result.** For a change with a before and after, capture each with the
   same framing: the state before, the interaction (menu open, field focused, error shown) and
   the outcome. For a fix, show the bug, then the fix.
2. **Real renders only.** Capture the running page with demo or test data, not a mock-up or an
   idea of it. Never capture real user data.
3. **Same conditions.** Same viewport, zoom, scale, theme, state and data for every image in a
   comparison. Use the widths the project checks (for example 1440, 1024, 768, 390).
4. **Look before you list.** Recapture when a stray toast, hover state, half-loaded font or
   image, wrong screen or stale number makes the picture show something else than the caption.
5. **Caption what it proves.** One line per image: what changed and what it verifies.
6. **Label honestly.** Say "headless browser capture" or "browser viewport". A 390-px viewport is
   a narrow-browser check, not a device test. Name staged moments as staged.
7. **Keep captures out of the repository.** Save them in a folder outside the repository or one
   the repository already ignores; do not edit `.gitignore` for them.

## In the result

- List each image path with its caption after the summary of what changed.
- Say which captures were headless and which widths were checked.
- If something could not be captured, say what and why. Do not substitute a description.
