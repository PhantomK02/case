<!-- Generated from plugin/skills/html-designer/references/contract.md by scripts/sync_codex.py. Do not edit by hand. -->

# Technical contract (every generated HTML and `base.html`)

- **One self-contained file**: CSS and JS inline, SVG logos inline, images as data URIs. No CDNs, no remote fonts
  (a local fallback stack) and no network requests: it must work offline in the client's room. If images exceed
  about 15 MB, they may sit in `assets/` next to it; say so.
- Fixed design canvas of 1920×1080, scaled to the window without distortion.
- Navigation: arrows, space, PageUp/PageDown, Home/End; `F` for full screen; `N` shows the speaker notes. **The
  hash `#n` (from 1) opens slide n** and updates while navigating: the capture script depends on it.
- Printing: `@page` the size of the canvas and one slide per page; notes are not printed.
- Slide number and brand footer on every slide except the cover. Nothing else in the footer.
- `lang` set to the language of the content, UTF-8, AA contrast for text, nothing that depends on the system's
  light or dark theme.
- Animations, if any, sober, and turned off with `prefers-reduced-motion` and when printing.
