"""Claude Code hooks for the `player` subagent.

PreToolUse on Agent: the launch prompt must be `RUN CALL`. It is replaced with the saved request.
SubagentStop: the reply is saved, after checking in the transcript what the player was given.
"""
import json
import os
import sys
from pathlib import Path

from .core import Event, Run, RunStopped, Turn, check_request

AGENT = "player"


def runs_folder():
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parent.parent)
    return Path(os.environ.get("SIM_RUNS") or root / "runs")


def sent_text(request):
    return "\n\n".join(m["content"] for m in request["messages"])


def launch(payload):
    given = payload.get("tool_input") or {}
    if given.get("subagent_type") != AGENT:
        return None
    try:
        words = str(given.get("prompt", "")).strip().split(" ", 1)  # a player name may hold spaces
        if len(words) != 2:
            raise RunStopped("The prompt for a player must be exactly: RUN CALL")
        run = Run(runs_folder() / words[0])
        run.check_approval()
        request = next((r for r in run.pending() if r["call"] == words[1]), None)
        if request is None:
            raise RunStopped(f"{words[1]} is not waiting for a reply. Run `python3 -m sim next {words[0]}`.")
    except RunStopped as problem:
        return {"permissionDecision": "deny", "permissionDecisionReason": str(problem)}
    # In the foreground, all replies come back together. A session that waits for background players can miss the
    # notice that one has finished, and then it ends before the run is over.
    return {"permissionDecision": "allow",
            "updatedInput": {"subagent_type": AGENT, "run_in_background": False, "description": "One player turn",
                             "prompt": sent_text(request)}}


def read_rows(path):
    return [json.loads(line) for line in Path(path).expanduser().read_text(encoding="utf-8").splitlines()]


def added_text(rows):
    """The text Claude Code sent to the model beside the saved request. None if the transcript does not hold it."""
    shapes = [r["shape"] for r in rows if r.get("type") == "api-request-shape" and r.get("shape")]
    blobs = [r["message"] for r in rows if r.get("type") == "api-request-blob" and r.get("message")]
    if not shapes:
        return None
    parts = list(shapes[-1].get("system") or [])
    for message in blobs:
        content = message.get("content")
        parts += content if isinstance(content, list) else [{"text": str(content or "")}]
    return "\n\n".join(p["text"] for p in parts if isinstance(p, dict) and p.get("text"))


def request_settings(rows):
    sent = next((r for r in rows if r.get("type") == "api-request"), {})
    params = sent.get("params") or {}
    return {"claude_code": sent.get("version"), "max_tokens": params.get("max_tokens"),
            "thinking": params.get("thinking"), "output_config": params.get("output_config")}


def read_transcript(rows):
    """What the player was given: its messages, anything loaded beside them, tools used, and the model."""
    given, extra, models, tools = [], [], set(), []
    for row in rows:
        message, attachment = row.get("message") or {}, row.get("attachment") or {}
        if row.get("type") == "user":
            content = message.get("content")
            if isinstance(content, list):
                content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
            given.append(content or "")
        elif row.get("type") == "assistant":
            models.add(message.get("model"))
            tools += [c.get("name") for c in message.get("content") or []
                      if isinstance(c, dict) and c.get("type") == "tool_use"]
        elif attachment.get("type") == "instructions":
            extra += [f.get("path", "a notes file") for f in attachment.get("files") or []]
        elif attachment.get("type") == "session_context" and (attachment.get("context") or {}).get("gitStatus"):
            extra.append("the git status")
    return given, extra, models, tools


def refusal(rows):
    """If a safety classifier cut off the player's reply: the category, and the text up to that point."""
    cut = [r["message"] for r in rows if r.get("type") == "assistant"
           and (r.get("message") or {}).get("stop_reason") == "refusal"]
    if not cut:
        return None
    text = "".join(c.get("text", "") for m in cut for c in m.get("content") or [] if isinstance(c, dict))
    category = next((d["category"] for d in (m.get("stop_details") or {} for m in cut) if d.get("category")), None)
    return {"category": category or "no category given", "text": text}


def find_request(text):
    for settings in sorted(runs_folder().glob("*/settings.json")):
        try:
            run = Run(settings.parent)
        except (RunStopped, OSError, ValueError):
            continue
        for request in run.current():
            if sent_text(request) == text and not run.accepted(request["call"]):
                return run, request
    return None, None


def stopped(payload):
    if payload.get("agent_type") != AGENT:
        return
    rows = read_rows(payload["agent_transcript_path"])
    given, extra, models, tools = read_transcript(rows)
    run, request = find_request(given[0] if given else "")
    if run is None:
        return
    added = added_text(rows)
    turn = Turn(request["player"], request["kind"])
    leaks = check_request(added or "", [], [Event(t) for t in request["not_shown"]],
                          run.game.forbidden(run.state["board"], turn))
    problem, cut = None, refusal(rows)
    if cut:
        problem = f"a safety classifier stopped the player's reply ({cut['category']})"
        if cut["category"] == "reasoning_extraction":
            problem += ". Do not ask players for their reasoning or private notes"
    elif leaks:
        problem = "the text Claude Code added: " + "; ".join(leaks)
    elif extra:
        problem = "the player was also given " + ", ".join(extra)
    elif len(given) != 1:
        problem = f"the player was sent {len(given)} messages instead of one"
    elif tools:
        problem = "the player used tools: " + ", ".join(map(str, tools))
    elif len(models) != 1:
        problem = f"the reply came from {len(models)} models"
    run.add_reply(request["call"], payload.get("last_assistant_message") or "", "/".join(sorted(map(str, models))),
                  stop=problem, backend="claude-code", agent_id=payload.get("agent_id"),
                  added=added, refusal=cut, settings=request_settings(rows))


def main():
    payload = json.load(sys.stdin)
    if payload.get("hook_event_name") == "PreToolUse":
        decision = launch(payload)
        if decision:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}))
    elif payload.get("hook_event_name") == "SubagentStop":
        stopped(payload)


if __name__ == "__main__":
    try:
        main()
    except Exception as problem:  # exit 2 on a launch blocks it
        print(f"sim hook failed: {type(problem).__name__}: {problem}", file=sys.stderr)
        sys.exit(2 if "PreToolUse" in sys.argv else 1)
