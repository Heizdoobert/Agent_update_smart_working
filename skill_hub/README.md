# skill_hub

One skill per file, `skill_hub/<name>.md`, injected into the dynamic tail of a brief by `agent_system/observe/_wtail.py`.

- `<name>`: lower case letters, digits, `-` and `_`, beginning with a letter or digit.
- Line 1 is the routing metadata, `# <name> | <roles> | <keywords> | <file patterns>`: Dr. Eggbot is shown it and picks by it. At most 200 characters of it are read.
- At most 44 lines (the loader takes 49) and 4000 characters (`SKILL_CHARS` in `_wtail.py`, newlines between lines counted) of UTF-8, with `\n` line ends only, and without the two tail marker lines.
- At most one skill per call. It is not stored, and the next call gets it only if it names it again.
- A skill of the job replaces the default skill of the role. `SKILL: none` injects nothing.
- This README and `SOURCE_MAP.md` are never injected.
