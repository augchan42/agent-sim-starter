"""python3 -m sim <command>. Run `python3 -m sim -h` for the list."""
import argparse
import json
import sys
from pathlib import Path

from . import openai_api
from .claude_hook import runs_folder
from .core import Run, RunStopped, read_json


def pair(text):
    key, _, value = text.partition("=")
    try:
        return key, json.loads(value)
    except ValueError:
        return key, value


def report(run):
    state = run.state
    print(f"{run.folder.name}: step {state['step']}, model {state['model'] or 'none yet'}")
    if state["stopped"]:
        print(f"STOPPED: {state['stopped']}")
    elif state["over"]:
        print("OVER: " + json.dumps(run.game.result(state["board"]), ensure_ascii=False))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sim", description="Run a multi-agent simulation.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, text, run=True):
        command = sub.add_parser(name, help=text, description=text)
        if run:
            command.add_argument("run")
        return command

    new = add("new", "Create a run.")
    new.add_argument("game", help="path to a game file, such as games/fishery.py")
    new.add_argument("--seed", type=int, default=1, help="decides every random part of the game (default 1)")
    new.add_argument("--attempts", type=int, default=3, help="replies allowed per call before the run stops")
    new.add_argument("--set", type=pair, action="append", default=[], metavar="OPTION=VALUE")
    add("preview", "Show the first and last request of each kind, using fake replies.")
    add("approve", "Record that the owner read the preview.").add_argument("--quote", required=True)
    add("fake", "Play the whole run with fake replies. No model is called.")
    add("next", "Move the run on and list the calls that still need a reply.")
    add("status", "Show where the run is.")
    add("check", "Check that the record is complete: play the game again from the saved replies and compare.")
    add("show", "Print one saved request and its replies. A wrong name prints the list.").add_argument("call")
    play = add("play", "Play the run with a model server that speaks the OpenAI chat format.")
    again = add("replay", "Give one saved request to a model several times.")
    again.add_argument("call")
    again.add_argument("--samples", type=int, default=10)
    for command in (play, again):
        command.add_argument("--base-url", default="http://localhost:8000/v1")
        command.add_argument("--model", required=True)
        command.add_argument("--param", type=pair, action="append", default=[], metavar="NAME=VALUE",
                             help="request setting, such as temperature=0.6")
    args = parser.parse_args(argv)
    folder = runs_folder() / args.run
    try:
        if args.command == "new":
            Run.create(folder, args.game, dict(args.set), args.seed, args.attempts)
            print(f"Created {folder}")
            return 0
        run = Run(folder)
        if args.command == "preview":
            print(run.preview())
        elif args.command == "approve":
            run.approve(args.quote)
            print("Recorded.")
        elif args.command == "fake":
            run.play_fake()
            report(run)
        elif args.command == "next":
            run.check_approval()
            waiting = run.pending()
            report(run)
            for request in waiting:
                tries = len(run.replies(request["call"]))
                print(f"LAUNCH: {args.run} {request['call']}" + (f"   (attempt {tries + 1})" if tries else ""))
        elif args.command == "status":
            report(run)
        elif args.command == "check":
            facts, problems = run.check_record()
            print("\n".join(f"{name}: {value}" for name, value in facts.items()))
            print("\n".join(f"PROBLEM: {p}" for p in problems) or "The record is complete.")
            return 1 if problems else 0
        elif args.command == "show":
            if not run.request_path(args.call).is_file():
                calls = [p.name[:-len(".request.json")] for p in sorted((run.folder / "calls").glob("*.request.json"))]
                raise RunStopped(f"There is no request {args.call}. The requests are:\n" + "\n".join(calls))
            for message in read_json(run.request_path(args.call))["messages"]:
                print(f"--- {message['role']} ---\n{message['content']}\n")
            for number, reply in enumerate(run.replies(args.call), 1):
                if reply.get("added"):
                    print(f"--- added by Claude Code to attempt {number} ---\n{reply['added']}\n")
                elif reply.get("backend") == "claude-code":
                    print(f"--- attempt {number}: the transcript did not hold the text Claude Code added ---\n")
                print(f"--- reply {number}, {reply['model']}, {reply['error'] or 'ok'} ---\n{reply['text']}\n")
        elif args.command == "play":
            openai_api.play(run, args.base_url, args.model, dict(args.param))
            report(run)
        elif args.command == "replay":
            path, rows = openai_api.replay(run, args.call, args.base_url, args.model, dict(args.param), args.samples)
            for row in rows:
                print(f"seed {row['seed']}: {row['error'] or json.dumps(row['value'], ensure_ascii=False)}")
            print(f"Saved to {path}")
    except RunStopped as problem:
        print(f"Stopped: {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
