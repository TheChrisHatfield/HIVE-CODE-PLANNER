---
description: Short search, fix and review loop (bug hunt light, light bug hunt)
---

<!-- Written by Hive Planner bug-hunt-light. Edits are replaced. -->

# Bug hunt light

The person asked for this in chat. Take the settings from their message:

- N, the number of loops (1 to 100). Not said: 5.
- S, the seconds between loops (0 to 600). Not said: 2. With 0, do not wait.
- What to look for: the rest of their request. Not said: the files changed since the last commit, then the rest of the project.

For example, `bug hunt light 10 loops 5 seconds the save button` is N = 10, S = 5, looking at the save button.
State the three settings in one line before the first loop.

This loop is complete in itself. Do not start the full bug hunt, run this project's other loop scripts, or
write their state files.

## Each loop, as its own pass

1. Search: pick a place not yet checked, or the one the last loop's result points to. Read it and trace it with real inputs.
2. Confirm: prove a suspected bug with a concrete check (a test, a small probe, the caller's code). A suspicion alone is not a bug.
3. Code: fix what you confirmed, with the smallest change that holds.
4. Review: read your own change again, run the tests that cover it, and fix what that turns up.
5. Report one line: "Loop k of N: what was checked, what was found (or nothing)".
6. Unless this was the last loop, wait S seconds (`py -3.11 -c "import time; time.sleep(S)"`, with a command timeout longer than the wait), then go on.

## Rules

- Run all N loops without waiting to be asked. Never count several loops as one.
- Do not commit, push, or delete files. Leave the fixes in the working tree for the operator.
- If you have to stop early, say how many loops really ran and why.

After the last loop, list the bugs found and fixed, the files changed, and what was not checked. The run is over.
