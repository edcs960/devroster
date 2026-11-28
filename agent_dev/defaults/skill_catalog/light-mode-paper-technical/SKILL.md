---
name: light-mode-paper-technical
description: Design direction "Paper technical (light)" chosen for this project: warm paper surfaces inside a darker frame, thin technical rules and corner brackets, one restrained accent. Apply it only within the rules at the top (confirmed design and existing tokens first, no marketing sections or new dependencies).
---

# Design direction: Paper technical (light)

Reviewed DevRoster adapter of MengTo/Skills `agent-skills/web-design/light-mode-paper-technical` at commit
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

# Light Mode Paper Technical Skill

## Use When
- Create a light-mode technical design system with warm paper surfaces, dark outer framing, subtle diagonal texture, precise bracketed geometry, and restrained accent signals.

## Workflow

## Scope
- Apply this as a full design-system direction across shell, layout, typography, navigation, cards, mockups, background treatment, and motion.
- Use it when the interface should feel bright, refined, and technical, but warmer and more tactile than a cold white enterprise dashboard.
- This is not plain minimal light mode and not editorial paper alone. It should combine paper-like surfaces with precise product-tech framing.

## Visual target
- Build the main experience on warm off-white, parchment, or soft paper-toned surfaces instead of stark white.
- Wrap the lighter interior inside a darker outer shell or surrounding field so the content area feels framed, elevated, and intentional.
- Add subtle technical structure: thin borders, inset rules, L-brackets, tiny corner details, diagonal background texture, and measured spatial guides.
- Use one restrained accent color for active states, labels, progress, or focal details. The accent should punctuate the system rather than dominate it.
- Keep the overall result premium and contemporary: rounded container shells are acceptable, but internal layout logic should remain crisp and technical.

## Implementation guidance
- Prefer a framed master container with generous radius, soft shadow, and a light paper interior placed against a darker page background.
- Use warm neutrals for primary surfaces, then separate layers with slightly darker paper tones, soft borders, and gentle contrast instead of bright white-on-gray UI.
- Add low-contrast diagonal texture or fine patterning to large paper regions so the background feels material and lightly engineered.
- Use clean sans-serif typography for interface content and optional mono utility text for timestamps, captions, browser chrome, transcript cues, or metadata.
- Build product surfaces such as app mockups, transcript panes, sidebars, or session cards with bright clean interiors, careful spacing, and delicate border hierarchy.
- Motion should stay calm and polished: masked headline reveals, fade-up sections, controlled card entrance, and subtle activity indicators are appropriate.

## Recommended patterns
- Dark outer page with a large light rounded container holding the whole experience.
- Inner framing system using inset border rectangles, small corner brackets, and quiet technical lines over paper-toned backgrounds.
- Warm light app panels with browser chrome, transcript windows, sidebars, or dashboard modules nested inside the main shell.
- Accent-driven live states such as active bullets, tiny dividers, progress marks, highlighted words, or primary call-to-action buttons.
- Paper-technical contrast: soft, readable, welcoming surfaces paired with precise geometry and system-level visual discipline.

## Tuning knobs
- Paper warmth: shift between cooler stone paper and warmer parchment depending on the brand mood.
- Framing strength: add or reduce brackets, boundary lines, and technical rules depending on how instrumented the design should feel.
- Roundness: keep outer shells softly rounded, but avoid over-softening inner layout structures.
- Accent intensity: keep the accent crisp and memorable, but let warm neutrals carry most of the interface.
- Texture amount: maintain subtle patterning so the paper feel reads without becoming noisy or vintage.

## Avoid
- Flat plain white SaaS layouts with no material warmth or framing logic.
- Heavy vintage paper distressing that makes the interface feel old or dirty.
- Cold enterprise blue-gray systems that lose the soft paper character.
- Overusing rounded blobs or generic consumer-app softness that fights the technical structure.
- Excessive accent usage that turns the paper system into a loud marketing palette.
