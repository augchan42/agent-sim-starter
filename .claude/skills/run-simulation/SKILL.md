---
name: run-simulation
description: Run a multi-agent simulation from this repo with Claude Code subagents as the players. Use when the user asks to run, continue or preview a simulation or game.
argument-hint: <game file> [run name] [--set option=value]
---

# Run a simulation

You launch the players. You never write, change or guess a player's reply. The hooks in `.claude/settings.json` give each player its exact saved request and save its exact reply.

1. Create the run: `python3 -m sim new <run> <game file> [--seed N] [--set option=value]`.
2. Run `python3 -m sim preview <run>`. Paste the full text into your reply to the user. Ask whether to go ahead. Stop here and wait.
3. Record the user's answer in their own words: `python3 -m sim approve <run> --quote "<their words>"`. Never write this quote yourself.
4. Run `python3 -m sim next <run>`. It prints one `LAUNCH:` line for each reply that is needed.
5. For every `LAUNCH: <run> <call>` line, start one Agent with `subagent_type: player` and the prompt `<run> <call>`, with nothing added. Start all of them in the same message, each with `run_in_background: false`. Do not set a model. Do not send a player a second message.
6. Their results come back together. Then go back to step 4 in the same turn. Do not end your turn before step 7. A call listed again needs a new Agent, because its last reply broke the rules.
7. Stop when `next` prints `OVER` or `STOPPED`, and tell the user what it printed.
8. After `OVER`, run `python3 -m sim check <run>` and tell the user whether the record is complete. If you may not run it, ask the user to.

If `next` prints `STOPPED`, do not edit files in `runs/` to get past it. Explain the reason to the user.

All players use the model of this session. To use another model, the user changes the session's model with `/model` before the run starts. A run stops if its replies come from more than one model.
