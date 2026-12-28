# Methodology decision records

Civitas scored members, presidents and justices from 0 to 100 until October
2026 and computes no score now. `member-score/` and `weights.md` are kept as
the record of what those scores were; the modules they name are in git history
at commit 208be445. Current methods are in [`scoring.md`](scoring.md).

Code comments state the **current** rule. The reasons a rule changed, and the
measurements behind each change, live here. They used to be written into the
code as comment-changelogs. By 2026-09 those comment-changelogs made up about
670 lines of `score_calculator.py`'s module docstring, a 250-line comment index
above `ALGORITHM_VERSION`, and most of `config_definitions.py`. Current rules
and superseded ones sat side by side, and stale claims survived in both.

| Where | What |
|---|---|
| [`member-score/`](member-score/) | One record per member-score `ALGORITHM_VERSION`, moved verbatim from `score_calculator.py`. `v4.md` also carries the v4.x–v5.9 notes that the docstring kept under its v3 → v4 heading. |
| [`weights.md`](weights.md) | Why `SCORE_WEIGHTS` and `PRESIDENT_SCORE_WEIGHTS` are what they are, moved verbatim from `config_definitions.py` |
| [`../research/`](../research/) | The evidence notes behind v6.13 onward (Constituent Alignment through v6.27, Legislative Effectiveness v6.14 and v6.17, funding, justices, presidents v5, embedding models), each with a reproduction script |
| `frontend/src/lib/scoreVersions.ts` | The public, plain-language summary of each version, shown at `/changelog` |

**When you change a method:**
- Bump the version.
- Say why in `scoring.md` or a research note.
- Add the public summary to `scoreVersions.ts`, dated the day it reaches main (UTC), at the top of the list. Its test fails on a future date or an out-of-order entry.
- Leave the code comment describing only what the code now does.

The moved records are kept as they were written, in `text` blocks. Words like
"above", "top-of-file" and "this file" refer to the module they came from.
