---
description: Ask what is being sold, agree on the ideal customer, then deliver a scored call list of the local businesses closest to it in the area the user names
argument-hint: "[what you sell] [where], both optional, e.g. websites in Gent and surroundings, or booking software for barbers in Lyon"
---

Raw request: `$ARGUMENTS`

This is the repository's own copy of the leads tool, opened without installing it as a plugin. Read `skills/leads/SKILL.md` in this repository and follow it for this request, with these folders:

- **Tool folder:** this repository (the folder with `lead_list.py`).
- **Data folder:** `data/` in this repository. Pass it as `--data data`.
- **Python:** `.venv/Scripts/python.exe` on Windows, `.venv/bin/python` elsewhere. If `.venv` is missing, create it there and install `requirements.txt` into it.
- **Delivery folder:** the folder the user names; otherwise `exports/` in this repository.
