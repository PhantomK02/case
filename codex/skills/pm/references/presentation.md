<!-- Generated from plugin/skills/pm/references/presentation.md by scripts/sync_codex.py. Do not edit by hand. -->

# Preparing a presentation or a document with wide context

Used by `pm` only when the user asks for a presentation, a report or another deliverable that needs a broad
view of the project. Uses `researcher` (dossier) and `html-designer` (visual direction, layout and self-critique).

1. Create the task with `agent: html-designer`.
2. Interview the user in **one block**, with a proposal for each answer: audience, goal and main message,
   length, partner logos, what must not be shown, and date.
3. Delegate the **dossier** to `researcher` (`$CASE_HOME/templates/dossier.md`), saved in `research/`. This
   is the only step that reads much of the project; PM reads only the dossier.
4. Write the **script** from `$CASE_HOME/templates/script.md` in `artifacts/<name>/script.md`: one section per
   slide with everything shown on screen, every figure with its source in the dossier, and speaker notes.
   Show it to the user and **wait for approval**: this is the moment to change content.
5. Delegate the **visual direction** to `html-designer`: `<ID> — propose visual directions for
   artifacts/<name>/script.md`. Show the 2 or 3 directions with their screenshots and recommendation, and
   **wait for the user to choose** or ask for a mix.
6. Delegate the layout and self-critique (mode 4) to `html-designer`: `<ID> — lay out artifacts/<name>/script.md with direction <X>`.
7. Show the result: path, `[MISSING: …]` gaps, and the main art-director/audience checks. Apply only what
   the user approves: content changes go to the script and the slides are laid out again; style changes go
   straight to `html-designer`.
