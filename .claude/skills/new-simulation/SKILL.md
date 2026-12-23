---
name: new-simulation
description: Write a new multi-agent simulation for this repo from a plain description. Use when the user wants to create, design or change a simulation or game.
argument-hint: <what the simulation should be>
---

# Write a new simulation

Read `README.md` ("Write your own game") and `games/fishery.py` first. Do not change `sim/`.

1. Make sure you know these. Ask about the ones the user has not said and that you cannot choose sensibly, all in one message:
   - who the players are, and what each one wants
   - what happens in a round, and in what order
   - what a player may say or do on its turn
   - who sees each message and each action
   - how the game ends, and what result to save
2. Write `games/<name>.py`. Start with `from sim import Event, Game, Turn`. Write one class, and small helper functions if they make it clearer. Put numbers the user may want to change in `defaults`.
3. Every fact a player learns must be an `Event`, with the list of who may see it. Give each player its private facts as events in `start`.
4. Do not ask players for their reasoning, thinking or private notes, in a JSON field or anywhere else. A safety classifier can cut off such a reply, and the run then stops.
   Ask the user how they will measure what they want to study. If it can be a field in the reply, such as a number or a choice from a list, add it to the format.
5. Write the rules as plain facts. Do not hint at the behaviour the user wants to study, in the request or in the folder and run names. If the user's own wording does, point it out and let them decide.
6. Check it without a model:
   - `python3 -m sim new <name>-check-1 games/<name>.py`, then `preview`, then `fake`. After any change to the game, make a new run with the next number
   - read the preview: each player sees its own earlier messages and actions, and nothing private to others. It shows only the first and last request of each kind, so read one request of every other player with `python3 -m sim show <run> <call>`
   - call `read` with some broken replies, on a board from the game: `game = MyGame()`, `board = game.start(random.Random(1))` (the first item if it returns two), `game.read(board, game.turns(board)[0], text)`. Try text that is not JSON, a missing field, an unknown player, a number out of range. Each must raise `ValueError`
   - if the board is more than a few numbers, check that the request states every fact a player needs, one row for each place or item. Offer to write a second game file that asks readers questions about some boards and checks the answers in code
7. Tell the user what the rules are, how many subagents a full game needs (the preview prints the number of calls; a refused reply adds one), and what you chose yourself. Then offer to run a short game with the `run-simulation` skill.
