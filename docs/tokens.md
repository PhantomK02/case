# What a session costs

Claude Code sends the whole conversation again with every step, so what is there from the start, and what a command prints
early on, is paid many times. CASE keeps both small:

- **Skill descriptions.** Claude Code lists every skill you have in each session. In CASE projects the descriptions are cut
  at 200 characters (`skillListingMaxDescChars`). All the skills stay available. If one of yours is no longer
  picked by itself, put what it is for at the beginning of its description, or call it by name.
- **Command output.** A session sees up to 16,000 characters of a command's output instead of 30,000
  (`BASH_MAX_OUTPUT_LENGTH`).
- **No agents by default.** A request is done directly. The agents, with their tasks and reviews, start when you ask.
- **Instructions.** The shared rules and the skills are short, and what is only needed now and then (onboarding, closing the
  day, presentations) is in files read at that moment. A test keeps their size.

`case.py sync` writes these settings in each project.

What you can do:

- **One session per task.** This matters most. The state is in the task and `project.md`, so a new session loses nothing.
- **Connectors you do not use here.** The instructions of your claude.ai connectors are in every session too.
  `claude_ai_connectors = false` in `project.toml`, and `case.py sync`, leaves them out of one project.
- **See it.** `/context` in a session says what takes up the space, and calls no model.

A smaller model is the last resort: it changes the quality of the work, and none of the above does it on purpose.
