---
description: Run the implementation loop for a finished Hive spec
---

# Implementation loop (1-pack)

Roles: coordinator

Read `.hive/implementation-loop/roles/coordinator.md` and follow it.

Call the Python coordinator gates. Do not `git commit`, edit `state.json` round trips, or write `handoff.md` by hand.

```text
py -3.11 -m hive_planner implementation-loop start --feature <id>
py -3.11 -m hive_planner implementation-loop handoff --role coordinator
py -3.11 -m hive_planner implementation-loop check
py -3.11 -m hive_planner implementation-loop accept --role <role>
py -3.11 -m hive_planner implementation-loop commit
```

If this is a 1-pack, the coordinator performs implement, then Python check, then commit. Review and sign-off are not loop gates.

If `.hive/implementation-loop/state.json` already shows `status` `running` for the feature (Controls starts it), do not run `start` again: continue with `handoff`.

If a bug hunt is already in progress, finish or pause it before starting this loop.

`accept --role <role>` reads that role's own entry in `result.md`, so write the entry first. A 1-pack goes from `check` to `commit` and needs no `accept`.

After a failed check or a stall, continue the current task; after a passing commit, take the next open task. A project with the loop's stop hook gets a ping for each; without one, go on yourself. Do not wait for the human to say continue.

Do not merge, force-push, or deploy. Do not push to trunk yourself; `commit` pushes there only when the `allow_trunk` setting is on.
