---
name: audit-ai-design-slop
description: Audit a rendered UI, screenshot, mockup or design code for generic generated-looking defaults and established UI defects, with evidence for every finding and the smallest removal or fix. Report only; do not edit the artifact. Use for a formal design review, an anti-slop review or a removal-first cleanup plan.
---

# Audit AI Design Slop

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/ui/audit-ai-design-slop` at commit
`3cc93458c4949c39a04e938ea7892a1d6d3d40bf` (MIT, see LICENSE; changes in ADAPTER.md).

Run a diagnostic, evidence-backed audit. Identify the smallest set of removals or corrections
that would improve the interface while preserving its existing direction.

## Boundaries

- **Report only.** Do not edit files, styles or copy. If your role may write code, still leave the
  fix to the implementing step; an audit is never an implementation task.
- Do not guess whether AI made the design. Do not assign a numeric score.
- Do not reject a technique in isolation: a gradient, serif, dark theme, glass effect, card or
  animation can be intentional.
- Do not prescribe a new font, palette, layout, design system or art direction unless asked.
- A confirmed design (Figma, Stitch) and the project's existing design tokens are the reference;
  a difference from them is a finding, a difference from your taste is not.
- Mark anything outside the evidence you actually inspected as unknown.

## Audit the evidence

Inspect what the task provides: screenshots, rendered pages and viewports, state changes,
source code, tokens, assets, copy, and console or runtime failures that affect the experience.
If you cannot render or capture the page (no browser tool, read-only role), say so and audit
the code and any screenshots you were given; never present code reading as a visual check.

For every finding, cite a concrete location, component, behaviour or line of copy.

## Checklist

Use only the items relevant to the inspected artifact; group symptoms by root cause.

- **Decorative stacking:** several glows, gradient texts, glass layers, borders, shadows, grids,
  particles or floating shapes doing the same decorative job or competing with content.
- **Template repetition:** cards around nearly every block; interchangeable icon–heading–text
  tiles; nested rounded containers that show no hierarchy; labels, pills or eyebrows that
  repeat nearby text.
- **Typography and copy:** duplicate or filler text, empty superlatives, long centred paragraphs,
  forced line breaks, type roles that look accidental.
- **Motion:** motion that delays access, moves targets, blocks input, loops for no reason or
  ignores `prefers-reduced-motion`.
- **Fake proof:** invented metrics, customers, testimonials, ratings or activity presented as
  real. Sample data must be recognisable as sample data.
- **Established UI failures:** competing primary actions; low contrast; clipping, overflow or
  overlap at a checked width; broken assets, links or controls; information only on hover;
  missing empty, loading, error, disabled or success states the flow needs; unclear labels,
  roles, feedback or keyboard focus; inconsistent spacing, type, colour, radius or icons.

## Removal test

For every candidate: state the information, state, action or hierarchy it provides; ask whether
removing it improves clarity without losing that; if yes recommend removal or consolidation,
otherwise the smallest correction within the existing system. Suggest a replacement only when
deletion would lose something real.

## Prioritise

- **P0:** blocks completion, severe accessibility issue, or deceptive proof
- **P1:** materially harms comprehension, trust, navigation or interaction
- **P2:** repeated pattern or inconsistency that weakens hierarchy
- **P3:** minor polish with limited impact

Return the five to eight highest-impact findings; group repeats into one systemic finding.

## Output

```md
## Verdict
One paragraph: the dominant problems and what to remove first.

## Checked scope
- Artifact, screen, state and viewport actually inspected (and how: rendered, screenshot, code)

## Findings
| Priority | Class | Pattern | Evidence | Harm | Remove or fix |
|---|---|---|---|---|---|

## Unknowns
- States or behaviour that could not be verified
```

Lead with evidence, not taste. End with the single change that would help most.
