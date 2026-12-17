<!-- Generated from plugin/skills/html-designer/references/learn-style.md by scripts/sync_codex.py. Do not edit by hand. -->

# Mode 1: learn the visual language of the examples

When the user asks, or before designing if the library's `resources/style-guide.md` does not exist or is older
than any example HTML in the library (its index is the library's `README.md` or `LEEME.md`).

1. Read each example in full (CSS and JS included), one at a time, taking notes; for very heavy ones with
   embedded images, only the CSS and the screenshots. Capture them with
   `python "$CASE_HOME/scripts/html_capture.py" <example> --out <temp folder>` (`--page` if they are not slides)
   and look at the images: the real look beats the code.
2. Write `resources/style-guide.md` in the library, on two levels:
   - **Brand invariants**: logos and their use, palette with the role of each colour, type families and their
     fallback stack, contrast. As CSS variables.
   - **Design principles**: why what works in the examples works, so that it can be applied to new designs.
     Hierarchy (how what matters stands out), density and air, grid and alignment, rhythm between slides, use of
     colour (background to accent proportion), treatment of figures, images and diagrams, recurring motifs.
   - **Observed repertoire**: layouts and components of the examples, each with its origin, as reference, not as a
     closed catalogue.
   - **What does not fit** the brand (for example, loud gradients or hard shadows).
   - **Doubts**: contradictions between examples.
3. Write `resources/base.html`: only the infrastructure (brand tokens as CSS variables, canvas, navigation,
   printing, footer and numbering) and a couple of neutral layouts. It must meet the technical contract
   ([contract.md](contract.md)) even if the examples use another navigation mechanism.
4. Hand back a summary of the principles and the doubts.
