# skill_hub

One skill per file, `skill_hub/<name>.md`, injected into the dynamic tail of a brief by `agent_system/observe/_wtail.py`.

- `<name>`: lower case letters, digits, `-` and `_`, beginning with a letter or digit.
- At most 49 lines and 4000 characters (`SKILL_CHARS` in `_wtail.py`, newlines between lines counted) of UTF-8, with `\n` line ends only, and without the two tail marker lines.
- At most one skill per call. It is not stored, and the next call gets it only if it names it again.
- This README is never injected.
