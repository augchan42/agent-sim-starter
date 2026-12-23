"""The game interface, the run folder, and the check on every request."""
import datetime
import hashlib
import importlib.util
import inspect
import json
import os
import random
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class RunStopped(Exception):
    """The run cannot continue. Nothing is filled in for a player."""


@dataclass(frozen=True)
class Event:
    """Something that happened, as one full sentence, and who may see it."""
    text: str
    visible_to: tuple = ("all",)

    def seen_by(self, player):
        return "all" in self.visible_to or player in self.visible_to


@dataclass(frozen=True)
class Turn:
    """One player owes one reply of this kind."""
    player: str
    kind: str


class Game:
    """Subclass this in one file. The board must be plain JSON data."""

    extra_files = ()  # other files whose contents affect the prompts, relative to the game file
    defaults = {}  # every option the game accepts, and its value when none is given

    def __init__(self, **options):
        unknown = sorted(set(options) - set(self.defaults))
        if unknown:
            raise RunStopped(f"The game has no option {', '.join(unknown)}. "
                             f"Its options are: {', '.join(self.defaults) or 'none'}.")
        self.options = {**self.defaults, **options}

    def start(self, rng):
        """Return the starting board, or (board, list of Events) if players are told something at the start."""
        raise NotImplementedError

    def turns(self, board):
        """Return the Turns owed now. All of them are answered at once. Return [] when the game is over."""
        raise NotImplementedError

    def request(self, board, turn, seen):
        """Return (system text, user text). `seen` lists the Events this player must be shown."""
        raise NotImplementedError

    def read(self, board, turn, text):
        """Turn the reply text into a value. Raise ValueError if the reply breaks the rules."""
        raise NotImplementedError

    def record(self, board, turn, value):
        """Return the Events this reply creates. At least one must be visible to the player who replied."""
        raise NotImplementedError

    def resolve(self, board, values, rng):
        """Apply all replies, {player: value}. Return (new board, list of Events)."""
        raise NotImplementedError

    def fake_reply(self, board, turn, rng):
        """Return a legal reply without a model. Used for tests and previews."""
        raise NotImplementedError

    def keep(self, board, turn, events):
        """Choose which visible Events a request must contain. The default is all of them."""
        return events

    def forbidden(self, board, turn):
        """Return strings that must not appear in this player's request."""
        return []

    def result(self, board):
        """Return the outcome as plain JSON data."""
        return board


# ------------------------------------------------------------------ helpers

def squash(text):
    return " ".join(str(text).split())


def contains(whole, part):
    """True if `part` is in `whole` and is not only the start of a longer word or number."""
    part = squash(part)
    if not part:
        return False
    before = r"(?<!\w)" if re.match(r"\w", part[0]) else ""
    after = r"(?!\w)" if re.match(r"\w", part[-1]) else ""
    return bool(re.search(before + re.escape(part) + after, whole))


def check_board(value, method, where="board"):
    """Stop if the board would change when it is saved and loaded."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise RunStopped(f"{method} returned a board with the key {key!r} in {where}. Keys must be strings.")
            check_board(item, method, f"{where}[{key!r}]")
    elif isinstance(value, list):
        for number, item in enumerate(value):
            check_board(item, method, f"{where}[{number}]")
    elif not (value is None or isinstance(value, (str, int, float, bool))):
        raise RunStopped(f"{method} returned a board with a {type(value).__name__} at {where}. "
                         "Use only dictionaries, lists, text, numbers, true, false and None.")


def check_request(text, seen, hidden, forbidden):
    """List what is missing from a request and what should not be in it."""
    text = squash(text)
    problems = [f"missing: {e.text}" for e in seen if not contains(text, e.text)]
    shown = [squash(e.text) for e in seen]
    problems += [f"should not be shown: {e.text}" for e in hidden
                 if contains(text, e.text) and not any(contains(s, e.text) for s in shown)]
    problems += [f"forbidden text: {f}" for f in forbidden if squash(f) and squash(f).lower() in text.lower()]
    return problems


def write_json(path, data):
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_game(path, options):
    path = Path(path).resolve()
    if not path.is_file():
        raise RunStopped(f"No game file at {path}.")
    spec = importlib.util.spec_from_file_location("game_" + sha(str(path))[:12], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found = [c for _, c in inspect.getmembers(module, inspect.isclass)
             if issubclass(c, Game) and c.__module__ == module.__name__]
    if len(found) != 1:
        raise RunStopped(f"{path} must define exactly one Game subclass. It defines {len(found)}.")
    return found[0](**options)


def code_sha(game_path, game):
    """One hash over every file that decides what players receive."""
    game_path = Path(game_path).resolve()
    files = sorted(Path(__file__).parent.glob("*.py")) + [game_path]
    files += [(game_path.parent / f).resolve() for f in game.extra_files]
    return sha("".join(f.name + sha(f.read_text(encoding="utf-8")) for f in files))


def steady(added):
    """The text Claude Code added, without the parts that change with time."""
    added = re.sub(r"Today's date is [\d-]+", "Today's date is", added)
    return re.sub(r"<total_tokens>.*?</total_tokens>", "", added)


def today():
    return datetime.date.today().isoformat()


# ------------------------------------------------------------------ a run

class Run:
    """A folder with the settings, the board, and every exact request and reply."""

    def __init__(self, folder):
        self.folder = Path(folder)
        if not (self.folder / "settings.json").is_file():
            raise RunStopped(f"There is no run at {self.folder}.")
        self.settings = read_json(self.folder / "settings.json")
        self.game = load_game(self.settings["game"], self.settings["options"])
        self.state = read_json(self.folder / "state.json")

    @classmethod
    def create(cls, folder, game_path, options=None, seed=1, attempts=3):
        folder, options = Path(folder), options or {}
        if not NAME.match(folder.name):
            raise RunStopped(f"Run name {folder.name!r}: use letters, digits, dot, hyphen and underscore.")
        if folder.exists():
            raise RunStopped(f"{folder} already exists. Choose another name.")
        game = load_game(game_path, options)
        board = game.start(random.Random(f"{seed}-start"))
        board, events = board if isinstance(board, tuple) else (board, [])
        check_board(board, "start()")
        (folder / "calls").mkdir(parents=True)
        write_json(folder / "settings.json", {
            "game": str(Path(game_path).resolve()), "options": options, "seed": seed, "attempts": attempts,
            "code_sha256": code_sha(game_path, game), "created": today()})
        write_json(folder / "state.json", {"step": 0, "staged": False, "over": False, "stopped": None,
                                           "model": None, "board": board,
                                           "events": [asdict(e) for e in events]})
        return cls(folder)

    def save(self):
        write_json(self.folder / "state.json", self.state)

    def stop(self, reason):
        self.state["stopped"] = reason
        self.save()
        raise RunStopped(reason)

    def rng(self, *parts, step=None):
        step = self.state["step"] if step is None else step
        return random.Random("-".join(map(str, (self.settings["seed"], step, *parts))))

    def events(self):
        return [Event(e["text"], tuple(e["visible_to"])) for e in self.state["events"]]

    # ---------------------------------------------------- owner approval

    def check_code(self):
        if code_sha(self.settings["game"], self.game) != self.settings["code_sha256"]:
            raise RunStopped("The game or the tool changed after this run was created. Create a new run.")

    def preview(self):
        """Play the game with fake replies and show the first and last request of each kind."""
        self.check_code()
        with tempfile.TemporaryDirectory() as tmp:
            trial = Run.create(Path(tmp) / "trial", self.settings["game"], self.settings["options"],
                               self.settings["seed"], self.settings["attempts"])
            trial.play_fake()
            requests = [read_json(p) for p in sorted((trial.folder / "calls").glob("*.request.json"))]
            result = trial.game.result(trial.state["board"])
        by_kind = {}
        for request in requests:
            by_kind.setdefault(request["kind"], []).append(request)
        lines = [f"Requests for {self.folder.name}: the first and last of each kind.",
                 f"The replies used here are fake. The trial game had {len(requests)} calls.", ""]
        for kind, group in by_kind.items():
            for label, request in (("first", group[0]), ("last", group[-1])):
                lines += [f"===== {kind}, {label}: {request['call']} =====",
                          "--- system ---", request["messages"][0]["content"],
                          "--- user ---", request["messages"][1]["content"],
                          "--- happened, and not shown to this player ---",
                          *(request["not_shown"] or ["(nothing)"]), ""]
        lines += [f"Trial result: {json.dumps(result, ensure_ascii=False)}", "",
                  "If Claude Code subagents play, each player also receives text that Claude Code adds, including the "
                  "path of the working folder and the date. docs/text-added-by-claude-code.md has an example. "
                  "The exact text is saved with every reply."]
        text = "\n".join(lines) + "\n"
        (self.folder / "preview.txt").write_text(text, encoding="utf-8")
        return text

    def approve(self, quote):
        self.check_code()
        preview = self.folder / "preview.txt"
        if not preview.is_file():
            raise RunStopped("Make the preview first and read it.")
        if not quote.strip():
            raise RunStopped("The approval needs the owner's own words.")
        write_json(self.folder / "approval.json", {
            "quote": quote.strip(), "date": today(), "code_sha256": self.settings["code_sha256"],
            "preview_sha256": sha(preview.read_text(encoding="utf-8"))})

    def check_approval(self):
        self.check_code()
        path, preview = self.folder / "approval.json", self.folder / "preview.txt"
        if not path.is_file() or not preview.is_file():
            raise RunStopped(f"The owner has not approved the requests for {self.folder.name}. "
                             "Run `preview`, show the owner the text, then run `approve`.")
        approval = read_json(path)
        if (approval["code_sha256"] != self.settings["code_sha256"]
                or approval["preview_sha256"] != sha(preview.read_text(encoding="utf-8"))):
            raise RunStopped("The preview changed after the owner approved it.")

    # ---------------------------------------------------- playing

    def request_path(self, call):
        return self.folder / "calls" / f"{call}.request.json"

    def replies(self, call):
        return [read_json(p) for p in sorted((self.folder / "calls").glob(f"{call}.reply-*.json"))]

    def accepted(self, call):
        return next((r for r in self.replies(call) if r["error"] is None), None)

    def current(self):
        """The requests of the current step."""
        return [read_json(p) for p in sorted((self.folder / "calls").glob(f"{self.state['step']:04d}-*.request.json"))]

    def stage(self):
        board = self.state["board"]
        turns = self.game.turns(board)
        if not turns:
            self.state["over"] = True
            write_json(self.folder / "result.json", self.game.result(board))
            return self.save()
        if len({t.player for t in turns}) != len(turns):
            self.stop("The game asked one player for two replies in the same step.")
        texts = set()
        for turn in turns:
            events = self.events()
            hidden = [e for e in events if not e.seen_by(turn.player)]
            seen = self.game.keep(board, turn, [e for e in events if e.seen_by(turn.player)])
            system, user = self.game.request(board, turn, seen)
            text = f"{system}\n\n{user}"
            problems = check_request(text, seen, hidden, self.game.forbidden(board, turn))
            if not contains(squash(text).lower(), turn.player.lower()):
                problems.append(f"the text does not name the player, {turn.player}")
            if text in texts:
                problems.append("two players have the same request. Tell each one which player it is.")
            texts.add(text)
            call = f"{self.state['step']:04d}-{turn.kind}-{turn.player}"
            if problems:
                self.stop(f"Request {call} failed its check. " + "; ".join(problems)
                          + ". Correct request(), or keep() if the event is not needed.")
            write_json(self.request_path(call), {
                "call": call, "player": turn.player, "kind": turn.kind, "step": self.state["step"],
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "must_show": [e.text for e in seen], "not_shown": [e.text for e in hidden]})
        (self.folder / "boards").mkdir(exist_ok=True)
        write_json(self.folder / "boards" / f"{self.state['step']:04d}.json", board)
        self.state["staged"] = True
        self.save()

    def pending(self):
        """Move the game on as far as the saved replies allow. Return the requests still to be answered."""
        while True:
            if self.state["stopped"]:
                raise RunStopped(self.state["stopped"])
            if self.state["over"]:
                return []
            if not self.state["staged"]:
                self.stage()
                continue
            waiting = []
            for request in self.current():
                replies = self.replies(request["call"])
                bad = next((r for r in replies if r.get("stops_run")), None)
                if bad:
                    self.stop(f"{request['call']}: {bad['error']}")
                if any(r["error"] is None for r in replies):
                    continue
                if len(replies) >= self.settings["attempts"]:
                    self.stop(f"{request['call']}: {len(replies)} replies broke the rules. "
                              f"The last problem: {replies[-1]['error']}")
                waiting.append(request)
            if waiting:
                return waiting
            self.finish_step()

    def finish_step(self):
        board, events, values = self.state["board"], [], {}
        for request in self.current():
            turn = Turn(request["player"], request["kind"])
            reply = self.accepted(request["call"])
            if self.state["model"] not in (None, reply["model"]):
                self.stop(f"{request['call']} was answered by {reply['model']}. "
                          f"Earlier calls used {self.state['model']}.")
            self.state["model"] = reply["model"]
            if reply.get("added"):
                added = sha(steady(reply["added"]))
                if self.state.get("added_sha256") not in (None, added):
                    self.stop(f"{request['call']}: Claude Code added different text to this request than to earlier "
                              "ones. Compare them with `show`.")
                self.state["added_sha256"] = added
            value = values[turn.player] = self.game.read(board, turn, reply["text"])
            made = list(self.game.record(board, turn, value))
            if not any(e.seen_by(turn.player) for e in made):
                self.stop(f"{request['call']}: record() returned no Event the player can see. "
                          "Later requests would leave out the player's own action.")
            events += made
        board, more = self.game.resolve(board, values, self.rng("resolve"))
        check_board(board, "resolve()")
        self.state.update(board=board, step=self.state["step"] + 1, staged=False,
                          events=self.state["events"] + [asdict(e) for e in [*events, *more]])
        self.save()

    def add_reply(self, call, text, model, stop=None, **details):
        """Save one reply. Return the rule it broke, or None. `stop` is a reason to end the run."""
        request = read_json(self.request_path(call))
        if request["step"] != self.state["step"] or self.accepted(call):
            raise RunStopped(f"{call} is not waiting for a reply.")
        error = stop
        if error is None:
            try:
                self.game.read(self.state["board"], Turn(request["player"], request["kind"]), text)
            except ValueError as problem:
                error = str(problem) or "the reply could not be read"
            except Exception as problem:
                error = stop = (f"read() failed with {type(problem).__name__}: {problem}. It must raise ValueError "
                                "for a reply that breaks the rules. Correct the game and create a new run.")
        reply = {"call": call, "model": model, "text": text, "error": error,
                 "stops_run": stop is not None, **details}
        path = self.folder / "calls" / f"{call}.reply-{len(self.replies(call)) + 1}.json"
        with path.open("x", encoding="utf-8") as out:
            json.dump(reply, out, indent=2, ensure_ascii=False)
        return error

    def play_fake(self):
        while True:
            waiting = self.pending()
            if not waiting:
                return
            for request in waiting:
                turn = Turn(request["player"], request["kind"])
                text = self.game.fake_reply(self.state["board"], turn, self.rng(turn.player))
                self.add_reply(request["call"], text, "fake")

    # ---------------------------------------------------- the record

    def check_record(self):
        """Play the game again from the saved replies and compare. Return (facts, problems). Nothing is changed."""
        calls, problems, models = self.folder / "calls", [], {}
        requests = {p.name[:-len(".request.json")] for p in calls.glob("*.request.json")}
        replies = [read_json(p) for p in sorted(calls.glob("*.reply-*.json"))]
        for reply in replies:
            models[reply["model"]] = models.get(reply["model"], 0) + 1
        facts = {"steps": self.state["step"], "over": self.state["over"], "stopped": self.state["stopped"],
                 "requests": len(requests), "accepted": sum(r["error"] is None for r in replies),
                 "refused": sum(r["error"] is not None for r in replies), "models": models}
        board = self.game.start(random.Random(f"{self.settings['seed']}-start"))
        board, events = board if isinstance(board, tuple) else (board, [])
        for step in range(self.state["step"] + bool(self.state["staged"])):
            saved = self.folder / "boards" / f"{step:04d}.json"
            if not saved.is_file():
                problems.append(f"step {step}: no saved board")
            elif read_json(saved) != board:
                problems.append(f"step {step}: the replies before it do not lead to the saved board")
                break
            values, made = {}, []
            owed = {f"{step:04d}-{t.kind}-{t.player}": t for t in self.game.turns(board)}
            for call in sorted(owed, key=lambda c: f"{c}.request.json"):  # the order used by current()
                turn = owed[call]
                if call not in requests:
                    problems.append(f"{call}: no request")
                reply = self.accepted(call)
                if reply:
                    values[turn.player] = value = self.game.read(board, turn, reply["text"])
                    made += self.game.record(board, turn, value)
                elif step < self.state["step"]:
                    problems.append(f"{call}: no accepted reply")
            if step == self.state["step"] or any("no accepted reply" in p for p in problems):
                break
            board, more = self.game.resolve(board, values, self.rng("resolve", step=step))
            events = [*events, *made, *more]
        if not problems and (board != self.state["board"] or [asdict(e) for e in events] != [
                {**e, "visible_to": tuple(e["visible_to"])} for e in self.state["events"]]):
            problems.append("the replies do not lead to the saved board and events")
        if self.state["over"] and not (self.folder / "result.json").is_file():
            problems.append("no result.json")
        if problems and code_sha(self.settings["game"], self.game) != self.settings["code_sha256"]:
            problems.append("the game or the tool changed after this run, which can also cause a difference")
        return facts, problems
