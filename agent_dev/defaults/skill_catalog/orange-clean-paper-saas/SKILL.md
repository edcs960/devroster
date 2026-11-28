---
name: orange-clean-paper-saas
description: Design direction "Orange paper SaaS (light)" chosen for this project: warm paper neutrals with an orange signal colour, rounded soft forms and cards. Apply it only within the rules at the top (confirmed design and existing tokens first, no marketing sections or new dependencies).
---

# Design direction: Orange paper SaaS (light)

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/web-design/orange-clean-paper-saas` at commit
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

# Orange Clean Paper SaaS Skill

## Use When
- Create a clean paper-toned SaaS design system with warm neutrals, orange accent signals, rounded premium forms, and polished product illustration surfaces.

## Workflow

## Scope
- Apply this as a full design-system direction across page shell, forms, product mockups, cards, CTAs, illustration zones, and motion.
- Use it when the interface should feel like a refined SaaS onboarding or product experience built on warm paper tones rather than cold white dashboards.
- This is not generic startup UI and not a purely technical paper system. It should feel welcoming, polished, and product-led while staying premium.

## Visual target
- Build the interface with warm off-white, cream, parchment, and pale stone surfaces instead of stark white.
- Use orange as the primary signal and action color for steps, buttons, active states, icons, focused inputs, and small emphasis details.
- Keep the overall system clean and modern, with generous radius, soft shadows, and carefully layered surfaces that feel tactile but not skeuomorphic.
- Pair a functional form or onboarding area with a polished visual product panel, such as illustrated cards, floating stats, or a dimensional app object.
- Let the mood feel calm and premium, with orange used as a warm energetic accent rather than a loud marketing blast.

## Implementation guidance
- Prefer a large rounded master container with subtle gradient-border treatment and a warm background shell around the main UI.
- Build forms with high-quality light inputs: paper-toned fill, delicate borders, subtle focus rings, and soft hover states tied to the orange accent.
- Use orange in a disciplined way for step markers, primary CTAs, highlight icons, link text, micro-badges, and small progress indicators.
- Create a companion product-illustration region using warm gradients, floating cards, soft glassy white UI panels, or rendered product objects to communicate the platform visually.
- Use clean sans-serif typography, light-to-regular weight body copy, and restrained hierarchy so the experience feels elegant and approachable.
- Motion should stay polished and product-grade: masked text reveals, gentle floating elements, smooth input focus transitions, and calm ambient movement in the illustration zone.

## Recommended patterns
- Split onboarding card with a form panel on one side and a visual product demonstration panel on the other.
- Warm paper surfaces layered inside a slightly brighter or softer radial page background.
- Rounded white or cream cards with light gradient borders and soft orange-tinted shadows.
- Floating UI chips, balance cards, card objects, or product visuals that add depth without clutter.
- Orange primary button paired with quiet secondary actions and neutral dividers to preserve the clean SaaS tone.

## Tuning knobs
- Paper warmth: shift between cooler cream and richer parchment depending on the brand feel.
- Orange energy: keep the accent vivid enough to feel active, but restrained enough that the interface remains calm.
- Radius and softness: use generous rounding and shadow lift, but avoid turning the system into bubbly consumer UI.
- Visual richness: add or reduce floating product elements depending on how illustration-heavy the page should be.
- Contrast: preserve clear readability between warm backgrounds, white cards, gray copy, and orange actions.

## Avoid
- Cold blue-gray SaaS UI that ignores the warm paper character.
- Flat white forms with no softness, product depth, or premium surface treatment.
- Oversaturating the whole page with orange instead of using it as a signal color.
- Heavy vintage paper distressing that makes the SaaS product feel old-fashioned.
- Overcomplicated illustrations or noisy 3D objects that distract from the clean onboarding experience.
