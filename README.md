# Agent simulation starter

Run a simulation in which several LLM agents talk and act, and keep an exact record of what each one was told. You write the rules in one Python file. The players are Claude Code subagents, or any model behind an OpenAI-compatible server such as vLLM.

## Quick start

You need Python 3.10 or later and Claude Code 2.1.271 or later. There is nothing else to install.

```bash
git clone https://github.com/augchan42/agent-sim-starter
cd agent-sim-starter
claude
```

Run the example, in which three towns fish the same bay:

```text
/run-simulation games/fishery.py my-run --set rounds=1
```

Or describe your own simulation. Claude asks what it needs to know, writes the game file and tests it without a model:

```text
/new-simulation Four housemates split the chores each week. They can message each other in private.
```

Before any player starts, Claude shows you exactly what the players will receive and waits for your approval.

## What it checks

For every reply it saves the request, the reply, the model and what was hidden from that player. Before each request is sent, it checks that:

- the request contains every recorded event the player may see, including the player's own earlier messages and actions
- it contains no recorded event that is hidden from the player, word for word
- it names the player

It never fills in a missing or broken reply. A player is asked again, up to three times in total, and then the run stops.

## Try it without a model

```bash
python3 -m sim new demo games/fishery.py
python3 -m sim fake demo
python3 -m sim show demo 0002-message-Alder     # a wrong name prints the list of requests
python3 -m unittest discover -s tests
```

`games/fishery.py` is a small example. Three towns fish the same bay, send private messages, and choose how much to catch.

## Play with Claude Code

Open Claude Code in this folder and type:

```text
/run-simulation games/fishery.py my-run
```

Claude shows you the requests and waits for your approval. It then launches one subagent for each player on each turn. Hooks give each player its saved request and save its reply, so the main session does not write either.

The players use the model of your session. They have no tools and do not receive `CLAUDE.md`, memory or the git status. Claude Code does add some text of its own: see [the full text](docs/text-added-by-claude-code.md). It includes the path of this folder, so do not name the folder after what you are testing.

A game needs one subagent for each player on each turn. Seven players with three turns a round for 20 rounds is up to 420 subagents. One such game with Claude Opus 5.6 used 381 subagents, took 26 minutes and cost about $54 at API list price. Start with a short game to see how much of your usage limit it takes.

To run an approved game without an open session:

```bash
claude -p "/run-simulation Continue the run my-run, which is already created and approved. Start at step 4 and go on until next prints OVER or STOPPED." \
  --model claude-opus-5-6 --allowedTools "Bash(python3 -m sim next:*)" "Agent" < /dev/null
```

If the session ends before the game is over, run the same command again. It goes on from the saved replies.

Do not change `sim/` or the game file while a game runs. The run stops if they change.

## Play with a model server

```bash
python3 -m sim preview my-run          # read it
python3 -m sim approve my-run --quote "your own words"
python3 -m sim play my-run --base-url http://localhost:8000/v1 --model Qwen/Qwen3.5-27B --param temperature=0.6
```

Set `SIM_API_KEY` if the server needs a key.

## Replay one turn with another model

```bash
python3 -m sim replay my-run 0003-catch-Birch --model Qwen/Qwen3.5-27B --samples 10
```

This sends one saved request to the model ten times and saves the answers in `replays/`. The game does not change. The second model makes its own choice, which may differ from the first model's choice. This tool saves text only. To record activations, load the saved `messages` in your own model code.

## Write your own game

Use `/new-simulation`, or copy `games/fishery.py` and change it yourself. A game is one class with these methods:

| Method | What it returns |
| --- | --- |
| `start(rng)` | The starting board, as plain JSON data. To tell players something at the start, such as a private goal, return `(board, [Event, ...])` |
| `turns(board)` | A list of `Turn(player, kind)`: who must reply now. All of them reply at the same time. `[]` ends the game |
| `request(board, turn, seen)` | The system text and the user text for one player |
| `read(board, turn, text)` | The reply as a value. Raise `ValueError` if it breaks the rules. The player is then asked again with the same request. Any other error stops the run |
| `record(board, turn, value)` | The `Event`s this reply creates. At least one must be visible to the player who replied |
| `resolve(board, values, rng)` | The new board and a list of `Event`s, after everyone has replied. `values` maps each player to its value |
| `fake_reply(board, turn, rng)` | A legal reply made without a model, for tests and previews |

These are optional:

| Method | Use |
| --- | --- |
| `defaults` | The options your game accepts and their usual values, such as `{"rounds": 4}`. `--set rounds=2` changes one. They are in `self.options` |
| `result(board)` | The outcome to save. The default is the whole board |
| `keep(board, turn, events)` | Choose which events must be in the request, for example only recent ones. The default is all of them |
| `forbidden(board, turn)` | Words that must never reach this player, such as the name of a condition |
| `extra_files` | Other files that affect the prompts. A change to one of them cancels the approval |

An `Event` is one full sentence and a list of who may see it:

```python
Event("Round 2: Alder wrote to Birch: \"I will take 3 tons.\"", ("Alder", "Birch"))
Event("Round 2: the three towns together caught 17 tons.")      # everyone sees it
```

`request()` must include the text of every event in `seen`, word for word. The check compares these sentences with the request, so it can only find what you recorded as an event. It does not find a secret that you reword, or a fact that you print from the board. Record private facts as events in `start`, and use `forbidden` for the rest.

`fake` plays only legal replies, so it does not test how `read` handles bad ones. Test `read` with a few broken replies.

Rules that prevent common faults:

- Use only `rng` for anything random. `--seed` decides it, and the seed is 1 unless you change it. Sort sets before you loop over them. Otherwise the same run can give a different result the next time.
- Name the player in every request.
- Do not ask players for their reasoning, thinking or private notes. Claude's safety classifier can cut off such a reply ([`reasoning_extraction`](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/reference/categories)), and the run then stops.
- Show every fact a player needs. If the board is complex, use a table with one row for each place. Before a long game, write a small game file that asks readers questions about some boards and checks the answers in code. In one of our games, readers got 28 of 56 answers right with the first layout, because it did not show where other players' armies were. They got 56 of 56 with the second.
- When all players write at the same time, two of them can each accept the other's plan. If that matters, let them write in turns, or allow another pass.
- If players know which round is the last, they may act differently in it.
- Decide before the first game how you will measure what you want to study. If it can be a field in the reply, such as a number or a choice from a list, ask for it there. Otherwise somebody must read every message afterwards.
- `fake` does not start Claude Code or its hooks. Play one short game with real players before a long one.
- Read the preview in full. It prints what was hidden from each player under each request.

Then run `new`, `fake` and `preview`, and read some requests with `show` before you call a model.

## What is saved

```text
runs/my-run/
  settings.json                        game file, options, seed, hash of the code
  preview.txt, approval.json           what the owner read, and the owner's words
  state.json, boards/                  the current board, and the board before each step
  calls/0003-catch-Birch.request.json  the exact request, and what was hidden
  calls/0003-catch-Birch.reply-1.json  the exact reply, model, settings, and text Claude Code added
  result.json
```

Check that the record is complete. This plays the game again from the saved replies and compares every board and event:

```bash
python3 -m sim check my-run
```

`runs/` is not committed. Read it before you share it. Claude Code also keeps its own transcripts under `~/.claude/projects/`. The transcript of the session that started the players can contain your email address, so do not share that one.

A run accepts replies from one model only. If you change the game or the tool, create a new run.

## Licence

MIT
