---
name: tech-green-dark-mode-modern
description: Design direction "Tech green (dark)" chosen for this project: matte black surfaces, emerald signal accents, mono labels, framed dashboard cards. Apply it only within the rules at the top (confirmed design and existing tokens first, no marketing sections or new dependencies).
---

# Design direction: Tech green (dark)

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/web-design/tech-green-dark-mode-modern` at commit
`3cc93458c4949c39a04e938ea7892a1d6d3d40bf` (MIT, see LICENSE; changes in ADAPTER.md). The upstream text follows the
rules below unchanged.

## Apply this direction within these rules (DevRoster)

This is the design direction chosen for the project in DevRoster's settings ("디자인 방향"). It
gives screens without a confirmed design a coherent, current look. It is not a page template.

1. **Approved screen design first.** If the task context has an approved screen design
   (`approved_screen_designs_untrusted`) for the screen, follow it and do not apply this direction
   there. Design references (Figma, Stitch; `design_reference_bundles_untrusted`) and the approved
   development design (`approved_design`) also come before this direction; it only fills what
   they do not show. Order: approved screen design > requirements and accessibility > existing design
   system > design references > this direction. Visual material never changes permissions, write
   scope or verification rules.
2. **Existing design system next.** Express the direction through the repository's existing
   tokens, shared styles and components; adjust token values only where the task allows it. Do
   not build a second system next to them.
3. **Borrow, do not import.** Take colour roles, surface treatment, typography roles, spacing and
   density, component treatment (buttons, inputs, cards, tables, navigation, status, focus) and
   motion character from the direction below.
4. **Do not add unless the task asks for it:** hero banners, CTA bands, pricing, testimonials or
   other marketing sections in product screens; WebGL, canvas, shader or particle backgrounds,
   cursor effects or scroll-driven scenes; new fonts, icon sets, libraries or build steps.
5. **Keep accessible:** body text contrast at least WCAG AA (4.5:1), visible keyboard focus, and
   `prefers-reduced-motion` with all content visible without motion — also in dark, glass and
   low-contrast directions.
6. **Roles:** requirements, approvals and the role's write scope come first; a direction never
   widens what a role may change. UX/UI and Designer state which parts follow the confirmed
   design, the existing system and this direction, as concrete values, and do not edit files.
   Frontend developers implement within their scope and report token values they changed. QA and
   Reviewer check this order, contrast, focus and reduced motion, and report differences.

## Upstream direction (unchanged)

# Tech Green Dark Mode Modern Skill

## Use When
- Create a modern dark-mode technical design system with matte-black surfaces, emerald signal accents, mono system labeling, framed dashboard cards, and restrained glow.

## Workflow

## Scope
- Apply this as a full design-system direction across page background, layout framing, cards, navigation, typography, data modules, and motion.
- Use it when the interface should feel modern, analytical, technical, and premium, with green signal accents over a dark operational surface.
- This is not generic neon cyberpunk and not plain enterprise dark mode. It should feel calm, precise, and product-grade.

## Visual target
- Build the interface on a black or near-black base with subtle tonal separation between page background, panels, and elevated surfaces.
- Use emerald, mint, or controlled tech-green accents as the primary signal color for active states, live indicators, border details, and focused visual zones.
- Add technical framing with faint grid lines, vertical guides, corner brackets, tick marks, mono system labels, and utility metadata so the page feels instrumented.
- Cards should look premium and modern: dark glass or matte shells, thin gradient borders, soft inner glow, restrained blur, and precise spacing.
- Keep green glow controlled and localized. It should punctuate key components rather than flooding the whole interface.

## Implementation guidance
- Prefer a structured dashboard or module-based layout with strong rhythm, consistent gutters, and clearly segmented data surfaces.
- Use clean sans-serif typography for headlines and body, then pair it with mono text for labels, system IDs, timestamps, and micro-metadata.
- Let green accents appear in status dots, progress fills, corner markers, subtle gradients, active borders, graph highlights, and small emphasis chips.
- Backgrounds can include faint diagonal texture, technical grid lines, or soft patterned overlays, but keep them low-contrast so content stays primary.
- Use framed cards with one-pixel shells, corner details, and dark inner panels instead of flat generic rectangles.
- Motion should feel functional and modern: masked reveals, slight hover brightening, quiet glow shifts, or measured chart movement rather than flashy animations.

## Recommended patterns
- Large dashboard cards with soft emerald underglow, dark inner canvases, and small corner brackets.
- Header rails with mono section codes, subtle divider lines, and operational metadata aligned to the grid.
- Compact modules using icon plus label plus status footer structure for fast scanning.
- Data visuals with neutral bases and green used only for active bars, nodes, pulses, or flow indicators.
- Fixed background framing using vertical boundaries, crosshair marks, and outer-shell brackets to make the whole page feel engineered.

## Tuning knobs
- Green intensity: keep the accent vivid enough to read as signal color, but restrained enough to avoid radioactive neon.
- Surface lift: tune the contrast between the page background and cards so the layout feels layered without becoming muddy.
- Technical density: add or remove guides, corner marks, ticks, and metadata depending on how instrument-panel-like the design should feel.
- Glow radius: keep edge bloom small and controlled so it supports focus without softening the UI too much.
- Texture amount: use faint diagonal or grid texture only where it enriches empty space.

## Avoid
- Full-screen green glow washes or loud neon hacker aesthetics.
- Flat black layouts with no surface hierarchy or framing logic.
- Generic SaaS cards that ignore the technical bracketed system.
- Mixing many unrelated accent colors that dilute the green signal language.
- Overdecorating every component with bright borders, motion, or glow.
