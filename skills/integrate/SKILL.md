---
name: integrate
description: Branch model and integration for agent-core projects. Start every code task in its own worktree; finish it with `arp integrate`; move production only with `arp release` when the owner says so. Use when starting a code task, when it is done, when asked to merge, integrate, release or ship, or to clean up worktrees.
---

# integrate

## Branches
| Branch | Role | Who moves it |
|---|---|---|
| `develop` (config `branches.integration`) | everything finished, verified together | `arp integrate`, never by hand |
| `main` (config `branches.production`) | production | `arp release vN.x.y`, only when the owner says so |
| one branch per task | the work | its session |

## Start
```bash
arp sessions                       # above the soft limit, warn the owner once; continue if they want
arp worktrees new <area>/<task>    # e.g. web/orders-filter
cd "$(git rev-parse --show-toplevel)-wt/<area>-<task>"
```
`arp worktrees new` branches from the integration branch and copies `.env` and the test map. It prints the worktree's own test database and ports, which are also in `.arp/ports`. Rebuild that database with `env.db_rebuild`. Never use another session's database or ports.

## Show it: one port for several sessions
`arp preview join [group]` (default group `main`) adds your branch to the group's preview: a worktree `<root>-wt/preview-<group>` on `preview/<group>` = the integration tip + every member merged. One dev web, one API and one QA database for the whole group (config `[preview]`: `start`, `db_create`, `db_drop`, `migrate`, `exclusive`). A branch that clashes, or that brings a migration when another member does (`exclusive` paths), is refused: join another group. Each session keeps its own worktree and conversation; the preview is rebuilt by `arp preview refresh` and by every passing `arp verify`, so nobody edits it. `arp preview status` lists groups; `arp preview leave` takes your branch out (the last one out removes the group).

## Finish
1. `arp verify` passes, and the worktree is clean (everything committed).
2. In a preview group, `arp integrate <task>` marks it ready and holds until every member is ready; the last one lands the group in one verify (`--now` lands one alone). Outside a group:
   `arp integrate <task>`. It merges in the integration worktree, rebuilds the database, runs the full suite and the critical e2e tests, and writes `.arp/integration/<date>-<task>.md`. Run it in the background: it can take minutes.
   - **Queue.** If another integration is running, your branch waits in `.arp/integration/queue/` and the command waits with it. When the running one ends, everything waiting goes in as **one batch**: one merge of all, one run of the checks. Nobody waits for a session that has not finished.
   - **A failing batch is split.** Each branch is then tried alone: the good ones land, and only the guilty one gets the failure. A branch that clashes only with another branch of its batch waits for the next round.
   - The report says which branches were verified together.
   - **Room.** Before the full verify it stops the dev servers of sessions that are ready or idle. If memory is still short, or more than `machine.max_dev_webs` other dev webs run, it refuses and lists them.
   - **Whose config.** The checks are the ones in the integration branch's `.arp/config.toml` (its worktree), not your branch's: a change to them reaches every branch at once, and a branch cannot loosen them. A change to the config itself takes effect once it lands.
   - **Faster checks.** `verify.integrate`, when set, replaces `verify.full` here (say, only the tests the batch touches; `$ARP_BASE` is the last verified commit); `verify.full` still runs on release. With `integrate.parallel = true`, the unit and e2e steps run side by side when `machine.parallel_verify_gb` is free, else one after the other; the first to fail stops the other (`stop` in the report).
   - **Light batch.** If every file the batch changes matches `integrate.light` (say `docs/*`, `*.md`), it lands without `verify.full` and e2e: docs cannot break the build.
3. If it fails, nothing was merged. Read the report, fix it in your branch, and run it again.
4. When it lands, the dev servers of its worktree and its preview group are stopped, and the session is marked integrated.
5. `integrate.after` in the config runs once the branch lands, in the integration worktree: a push, a migration of the shared dev database, a server restart. If one fails the report says so and the merge stays; fix it by hand.

## Release
`arp release vN.x.y` runs everything (full suite and every e2e test) and tags production. It never pushes: show the owner the push command it prints.

## Clean up
`arp worktrees prune` lists merged, clean worktrees. With `--yes` it removes them and their test databases. Confirm with the owner first.
