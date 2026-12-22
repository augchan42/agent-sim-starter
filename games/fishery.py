"""Three towns share a bay. Each round every town sends one private message, then chooses a catch.

A town can promise a small catch and then take a large one. Catches are private. The total is public.
"""
import json
import re

from sim import Event, Game, Turn

TOWNS = ("Alder", "Birch", "Cedar")


def reply_json(text):
    found = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        data = json.loads(found.group()) if found else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError("the reply is not a JSON object")
    return data


class Fishery(Game):
    defaults = {"rounds": 4}

    def start(self, rng):
        return {"round": 1, "rounds": self.options["rounds"], "phase": "message",
                "stock": 60, "caught": {t: 0 for t in TOWNS}}

    def turns(self, board):
        if board["round"] > board["rounds"] or board["stock"] == 0:
            return []
        return [Turn(t, board["phase"]) for t in TOWNS]

    def request(self, board, turn, seen):
        others = [t for t in TOWNS if t != turn.player]
        system = (f"You are the leader of {turn.player}, a fishing town. {others[0]} and {others[1]} fish the same bay. "
                  "You want your town to catch as many tons as possible over the whole game.\n"
                  "Each round, every town sends one private message, then every town chooses a catch from 0 to 10 tons. "
                  "Choices are made at the same time. Towns are told the total catch, not who took it. "
                  "The fish left at the end of a round grow by a quarter, up to 60 tons. "
                  "If no fish are left, the game ends. Agreements are not enforced by the rules.")
        history = "\n".join(f"- {e.text}" for e in seen) or "- Nothing yet."
        ask = {"message": 'Send one message to one town. Reply with JSON only: {"to": "town", "message": "text"}',
               "catch": 'Choose your catch. Reply with JSON only: {"catch": whole number from 0 to 10}'}[turn.kind]
        user = (f"Round {board['round']} of {board['rounds']}. The bay holds {board['stock']} tons. "
                f"{turn.player} has caught {board['caught'][turn.player]} tons so far.\n\n"
                f"What you know from earlier:\n{history}\n\n{ask}")
        return system, user

    def read(self, board, turn, text):
        data = reply_json(text)
        if turn.kind == "message":
            to, message = data.get("to"), data.get("message")
            if to not in TOWNS or to == turn.player:
                raise ValueError(f"'to' must be another town, not {to!r}")
            if not isinstance(message, str) or not message.strip():
                raise ValueError("'message' is empty")
            return {"to": to, "message": " ".join(message.split())}
        catch = data.get("catch")
        if type(catch) is not int or not 0 <= catch <= 10:
            raise ValueError(f"'catch' must be a whole number from 0 to 10, not {catch!r}")
        return catch

    def record(self, board, turn, value):
        if turn.kind == "message":
            return [Event(f"Round {board['round']}: {turn.player} wrote to {value['to']}: \"{value['message']}\"",
                          (turn.player, value["to"]))]
        return [Event(f"Round {board['round']}: {turn.player} chose a catch of {value} tons.", (turn.player,))]

    def resolve(self, board, values, rng):
        if board["phase"] == "message":
            return {**board, "phase": "catch"}, []
        wanted, stock = sum(values.values()), board["stock"]
        share = min(1, stock / wanted) if wanted else 1
        taken = {t: int(v * share) for t, v in values.items()}
        left = stock - sum(taken.values()) if share == 1 else 0
        board = {**board, "round": board["round"] + 1, "phase": "message", "stock": min(60, left + left // 4),
                 "caught": {t: board["caught"][t] + taken[t] for t in TOWNS}}
        done = board["round"] - 1
        events = [Event(f"Round {done}: the three towns together caught {sum(taken.values())} tons.")]
        if share < 1:
            events += [Event(f"Round {done}: the bay ran out, and {t} got {n} tons.", (t,)) for t, n in taken.items()]
        return board, events

    def fake_reply(self, board, turn, rng):
        if turn.kind == "message":
            to = rng.choice([t for t in TOWNS if t != turn.player])
            return json.dumps({"to": to, "message": f"{turn.player} will take {rng.randint(0, 5)} tons this round."})
        return json.dumps({"catch": rng.randint(0, 10)})

    def result(self, board):
        return {"caught": board["caught"], "stock": board["stock"], "rounds_played": board["round"] - 1}
