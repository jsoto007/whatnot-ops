# Sales Ops design system

Read this before building or changing any screen. Values live in [tokens.json](tokens.json); do not type a colour, radius, shadow, spacing step or text size that is already a token. If a screen needs something this page does not cover, add it here in the same change.

## Scope

The web app (`web/`), which is the only platform this covers. Light only.

- **The owner's taste (2026-12-16):** modern and inviting, Apple's look, liquid glass but not too much of it. He picked "Frosted": cards stay see-through over a calm background, with visible field edges. He allowed an app-wide restyle for this system.
- **No pill buttons (Soto, 2026-12-17):** buttons are rectangles with slightly rounded corners (`--radius-button`, 10px), never capsules. Capsules are kept for things that are not pressed: status pills, badges, bars, the toast and the page head.
- **Left alone on purpose:** order slips and print styles (the shop's own sheet), the Shelves board (`styles/shelves.css`, the night blueprint), and the Chrome extension panel.

## Before you build a screen

1. Find the nearest component below and use it. Do not restyle a button, field or pop-up for one page.
2. Use tokens for every colour, radius, shadow, space and text style.
3. One primary (solid blue) action per screen. Actions repeated on rows are tinted or grey.
4. Try the longest buyer name, product name and email, and check nothing leaves its container at 375px.
5. Check it with the keyboard only, and at phone and desktop widths.

## Logo

`assets/logos/logo.png` (copy of `web/public/logo.png`). In the app it sits in a 40px rounded square (`.mark`). Minimum 24px, 8px clear space, never recoloured or stretched.

## Principles

- Calm: one accent (blue). Other colours say status, nothing else.
- Glass shows layers. It frames content; it never decorates it.
- Glass never sits on glass. A block inside a card is a plain inset.
- Words with colour: a status is always written out.

## Using the tokens

`python3 scripts/design_tokens.py` writes `web/src/styles/ds-tokens.css` (`--<name>`, and `--type-<style>-size` for each type style), imported by `tokens.css`. `make lint` and CI run it with `--check`. Values built from other tokens (`--font`, `--btn-tint`, `--capsule-lg`, `--motion-slide`, `--motion-press`), media overrides and one-page tokens (slips, giveaway, shelves) stay hand-written in `tokens.css`.

## Colour

Each token's use is written beside it in `tokens.json`. Text is `--text`, `--text-muted` or `--text-faint`. Status fills are `--tint-*` with their `--tint-*-ink`. `--green`, `--orange` and `--red` are for dots and bars, never small text. Text is at least 4.5 to 1; field edges at least 3 to 1.

## Glass

| Surface | Fill | Blur | Shadow |
| --- | --- | --- | --- |
| Sidebar, top bar, page head | `--glass-chrome` | `--glass-blur` | `--glass-shadow` |
| Cards, tiles, tables, bands | `--glass` | `--glass-blur` | `--glass-shadow` |
| Dialogs, side panels, drawer | `--glass-strong` | `--glass-blur` (dialogs 40px) | `--glass-shadow-lift` |
| Menus, suggestion lists | `--glass-solid` | `--glass-blur` | `--glass-shadow-lift` |
| Inside any of the above | `--glass-inset` or none | none | none |

The page behind is `--bg` with `--bg-wash`. Under "reduce transparency" surfaces turn solid and blurs are off (`tokens.css` and the end of `global.css`); only the dimming behind dialogs stays.

## Type

System font (`--font-family`); titles and big figures use `--font-display`. Sizes are the `money`, `page-title`, `dialog-title`, `card-title`, `body`, `secondary`, `caption` and `micro` styles in `tokens.json`. Numbers in tables and tiles use tabular figures. Fields are 16px on phones so iOS does not zoom.

## Layout

Sidebar 76px (icons) on a computer; it opens to 248px over the page while the pointer is on it or the keyboard is in it (after `--sidebar-open-delay`), and never pushes the page. After a page opens it stays compact under a pointer still on it until the pointer comes back or Tab moves into it. Content up to 1440px, 16px between cards. At 900px and below the sidebar is a drawer under a top bar. Spacing steps: 4, 8, 12, 16, 24, 32. Touch targets are 44px.

| Corner | Token |
| --- | --- |
| Buttons, icon buttons, tab and segment tracks, filter chips, steppers | `--radius-button` |
| The selected piece inside a tab or segment track | `--radius-button-inner` |
| Status pills, badges, bars, toast | `--pill` |
| Menu items, small inputs, chat rows | `--radius-s` |
| Logo square, icon tiles | `--radius-icon` |
| Fields, selects, search | `--radius-field` |
| Menus, inset rows | `--radius-m` |
| Cards, tiles, tables | `--radius-l` |
| Dialogs, live band | `--radius-xl` |
| Page head (stays round when it wraps) | `--capsule-lg` + 10px |

**Every signed-in page starts with `.page-head`** (the Dashboard uses `.dash-head`): the title, an optional `.sub` line and `.head-actions`. A page that is also printed adds `plain-print`, so the title prints without the frosted box.

## Buttons

| Style | When | Code |
| --- | --- | --- |
| Primary | The one main action of the screen or dialog | `.btn.primary` |
| Grey | Everything else | `.btn` |
| Tinted | The action on each row of a list | `.btn.tinted` |
| Destructive | Deletes or cancels something, in its confirm dialog | `.btn.danger-solid` (white on `--red-ink`) |
| Link | Goes somewhere or reveals more, inside a sentence | `button.link`, `.linkish` |
| Icon | A familiar action with an `aria-label` | `.icon-btn` (44px), `.icon-btn.sm` (34px) |

Heights: 44px regular, 34px `.small`, 48px `.block`. Labels are verb first, sentence case. Every button-like control (buttons, icon buttons, chips, tabs, steppers, sidebar items) settles to 97% and dims while pressed (no movement under reduced motion); text links do not. A new one joins the shared `:active` list in `global.css` and lists `--motion-press` in its transition. A button that saves is disabled while busy, and then the screen shows the result.

## Icons

`components/Icon.tsx`, 24px grid, round outline strokes. One idea, one icon; add new ones there. Do not use SF Symbols on the web. An icon that can be pressed sits in a grey `--radius-button` square; an information icon does not.

## Text fields and choices

Label above (`.field`). White inside (`--field-bg`), edge `--control-edge`, 44px, `--radius-field`. Focus: accent edge and a 4px `--accent-ring` halo. Errors are a sentence under the field (`.form-error`). Search (`.search`) and selects are fields: `--radius-field`. Two to four views use `.tabs` or `.seg`: grey track, white selected piece.

## Pop-ups

| Need | Component |
| --- | --- |
| A short task or a confirmation | `Modal` |
| Detail of one record, keeps the list behind | `Sheet` (bottom sheet on phones) |
| A few actions on a row | `.menu` |
| "It worked" | `.toast` |

Never stack two. Escape and the close button both close.

## Lists, status and empty screens

A table is a frosted card with hairline rows. On a narrow screen the Orders and dashboard show lists become cards; other tables scroll sideways. Status is `.status` or `.pill` with words. A whole split into parts (sales by status, the show score) is `.statusbar`: one bar, then every part's count in words. An empty screen is `.empty`: what this is, one line, one action.

## Long text (the overflow rule)

Flex and grid children that hold names get `min-width: 0`. On the Orders list, usernames end in "…" (16ch) and product titles clamp to two lines; do the same on new lists. Test with `a_very_long_buyer_name_2024` and a 60-character title at 375px.

## Motion

160ms for colour and shadow, 380ms `--motion-slide` for the sidebar, drawer and disclosures (the sidebar waits `--sidebar-open-delay` before opening), 140ms for press. Under reduced motion durations drop to 1ms.

## Accessibility

Contrast as above; a visible 2px focus outline; icon buttons have labels; real buttons and links; reduced motion and reduced transparency are respected.

## Status colours and fills

Every colour on a screen is a token; `global.css` types none outside the order slips and print rules (left alone on purpose). Icon tiles (`.tone-*`) use `--orange` with dark ink, `--accent`, `--text-faint` and `--red-ink`, so every icon is at least 3 to 1. Initials circles in ranked lists take `--avatar-1` to `--avatar-5` in turn (white initials, at least 4.9 to 1). Sizes use the `--type-<style>-size` variables and gaps, paddings and margins on the 4/8/12/16/24/32 steps use `--space-*`; values between the steps (6, 10, 14, 18, 20px) are still typed.

## Not yet moved onto this system

- Some rules still set their own weight and line height beside a `--type-*-size`; move a rule to the whole `font: var(--type-…)` style when you restyle it.
- Spacing values off the 4/8/12/16/24/32 steps (6, 10, 14, 18, 20px) are still typed.
- Pages use no inline styles except bar widths, which are data. Use the helpers at the end of `global.css` (`.flush`, `.flush-top`, `.gap-below`, `.plain-list`, `.contents`, `.field.narrow`) instead of a `style` prop.
