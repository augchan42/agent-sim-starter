"""Send saved requests to a server that speaks the OpenAI chat format, such as vLLM."""
import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .core import RunStopped, Turn, read_json, write_json


def ask(base_url, model, messages, settings, tries=4, wait=2.0):
    body = json.dumps({"model": model, "messages": messages, **settings}).encode()
    headers = {"Content-Type": "application/json"}
    if os.environ.get("SIM_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["SIM_API_KEY"]
    for number in range(1, tries + 1):
        try:
            post = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", body, headers)
            with urllib.request.urlopen(post, timeout=3600) as answer:
                data = json.load(answer)
            break
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            if error.code not in (408, 429) and error.code < 500 or number == tries:
                raise RunStopped(f"The server answered {error.code}: {detail}") from None
        except (OSError, ValueError) as error:
            if number == tries:
                raise RunStopped(f"No answer from {base_url}: {error}") from None
        time.sleep(wait * number)
    try:
        choice = data["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError):
        raise RunStopped(f"Unexpected answer from the server: {str(data)[:300]}") from None
    return {"text": message.get("content") or "", "model": data.get("model") or model,
            "reasoning": message.get("reasoning_content") or message.get("reasoning"),
            "finish_reason": choice.get("finish_reason"), "usage": data.get("usage")}


def play(run, base_url, model, settings, workers=8, say=print):
    run.check_approval()
    while True:
        waiting = run.pending()
        if not waiting:
            return
        with ThreadPoolExecutor(workers) as pool:
            jobs = [(r["call"], pool.submit(ask, base_url, model, r["messages"], settings)) for r in waiting]
        failed = None
        for call, job in jobs:  # save every answer that arrived before reporting a failure
            try:
                answer = job.result()
            except RunStopped as problem:
                failed = failed or problem
                continue
            error = run.add_reply(call, answer.pop("text"), answer.pop("model"), backend="openai",
                                  settings=settings, **answer)
            say(f"{call}: {error or 'ok'}")
        if failed:
            raise failed


def replay(run, call, base_url, model, settings, samples=10, workers=8):
    """Give one saved request to another model several times. The game itself is not changed."""
    if not run.request_path(call).is_file():
        raise RunStopped(f"There is no request {call}.")
    request = read_json(run.request_path(call))
    turn = Turn(request["player"], request["kind"])

    def one(number):
        answer = ask(base_url, model, request["messages"], {**settings, "seed": number})
        try:
            value, error = run.game.read(board_at(run, request["step"]), turn, answer["text"]), None
        except ValueError as problem:
            value, error = None, str(problem)
        return {"seed": number, "value": value, "error": error, **answer}

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, range(1, samples + 1)))
    folder = run.folder / "replays"
    folder.mkdir(exist_ok=True)
    name = "".join(c if c.isalnum() or c in ".-" else "_" for c in model)
    path = folder / f"{call}.{name}.json"
    if path.exists():
        raise RunStopped(f"{path} already exists. Move it before replaying again.")
    write_json(path, {"call": call, "model": model, "settings": settings,
                      "messages": request["messages"], "samples": rows})
    return path, rows


def board_at(run, step):
    path = run.folder / "boards" / f"{step:04d}.json"
    return read_json(path)
