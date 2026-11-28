---
name: clean-minimal-beige-light-mode
description: Design direction "Clean minimal beige (light)" chosen for this project: warm beige and stone neutrals, low-contrast borders, quiet modular grids, one sparse accent. Apply it only within the rules at the top (confirmed design and existing tokens first, no marketing sections or new dependencies).
---

# Design direction: Clean minimal beige (light)

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/web-design/clean-minimal-beige-light-mode` at commit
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

# Clean Minimal Beige Light Mode Skill

## Use When
- Create a clean minimal beige light-mode design system with warm neutral shells, quiet process grids, restrained accent color, and elegant low-contrast structure.

## Workflow

## Scope
- Apply this as a full design-system direction across page background, hero, shell, grid modules, cards, buttons, and motion.
- Use it when the interface should feel light, calm, premium, and process-oriented, with warm beige neutrals instead of cold white enterprise UI.
- This is not generic bright SaaS and not an ornate paper system. It should stay clean, minimal, and quietly operational.

## Visual target
- Build the page on layered beige, stone, cream, and off-white surfaces with very low-contrast borders and subtle tonal separation.
- Use a centered master container or framed application shell that holds the experience together in a precise but understated way.
- Pair a simple centered hero with a modular lower information grid or process layout made of evenly divided blocks.
- Keep accent color sparse and purposeful, used only for key badges, active indicators, progress, or primary action states.
- Let the design feel highly organized and premium without relying on strong shadows, loud gradients, or heavy decorative effects.

## Implementation guidance
- Prefer warm neutral backgrounds with a gentle radial or painted wash behind the main UI rather than flat plain white.
- Use thin borders, soft dividers, and restrained panel contrast to create hierarchy between sections and cards.
- Organize lower content into a rigid modular grid with equal columns, calm labels, short descriptions, and simple functional mock components.
- Buttons and pills should feel light, refined, and understated, using soft fills, tiny radius or low-radius corners, and subtle border treatment.
- Typography should remain modern and readable: clean sans-serif, modest weight contrast, quiet tracking, and balanced spacing.
- Motion should be subtle and clean: masked text reveals, mild fade-ins, and gentle background drift are enough.

## Recommended patterns
- Large warm neutral hero with centered heading, small badge, and minimal CTA stack.
- Framed app shell or product block using light beige backgrounds and thin internal dividers.
- Process columns or modular info panels with consistent heights and restrained descriptive content.
- Small dark or tinted inset cards used sparingly as contrast moments within a mostly light composition.
- Tiny status dots, low-key progress bars, and minimal approval or routing cards that communicate process without clutter.

## Tuning knobs
- Beige warmth: shift from cooler stone to warmer parchment depending on brand mood.
- Contrast level: keep enough separation between shells and panels to feel crisp, but avoid harsh black-on-white jumps.
- Accent intensity: use the accent as a signal color only, not as a dominant palette driver.
- Grid density: make the modular lower section information-rich but still breathable.
- Surface softness: allow slight softness in shadows and gradients, but keep the overall result disciplined and minimal.

## Avoid
- Stark white SaaS layouts with cold gray borders and no warmth.
- Overdecorated paper textures, vintage distressing, or ornate editorial flourishes.
- Heavy shadows, high-saturation accents, or thick cards that break the quiet minimal tone.
- Filling every module with too much content until the process grid feels noisy.
- Turning the design into a dashboard-heavy system instead of a calm structured product presentation.
