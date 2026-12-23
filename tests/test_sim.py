import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sim import claude_hook, openai_api  # noqa: E402
from sim.core import Event, Game, Run, RunStopped, check_request, read_json  # noqa: E402

FISHERY = ROOT / "games/fishery.py"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        os.environ["SIM_RUNS"] = str(self.tmp / "runs")
        self.addCleanup(os.environ.pop, "SIM_RUNS")

    def run_with(self, *changes, name="r", **options):
        """A run of the fishery game, with text replaced in a copy of the game file."""
        source = FISHERY.read_text()
        for old, new in changes:
            self.assertIn(old, source)
            source = source.replace(old, new)
        game = self.tmp / f"{name}_game.py"
        game.write_text(source)
        return Run.create(self.tmp / "runs" / name, game, options)

    def approved(self, **options):
        run = self.run_with(**options)
        run.preview()
        run.approve("test")
        return run


class Playing(Base):
    def test_a_fake_game_finishes_and_saves_every_call(self):
        run = self.run_with(rounds=3)
        run.play_fake()
        self.assertTrue(run.state["over"])
        self.assertEqual(len(list((run.folder / "calls").glob("*.request.json"))), 18)
        self.assertEqual(len(list((run.folder / "calls").glob("*.reply-1.json"))), 18)
        self.assertEqual(read_json(run.folder / "result.json")["rounds_played"], 3)

    def test_a_run_continues_from_disk(self):
        whole, parts = self.run_with(name="a"), self.run_with(name="b")
        whole.play_fake()
        first = parts.pending()[0]
        parts.add_reply(first["call"], '{"to": "Birch", "message": "Hello."}', "fake")
        again = Run(parts.folder)
        self.assertEqual(len(again.pending()), 2)
        again.play_fake()
        self.assertTrue(Run(parts.folder).state["over"])

    def test_a_bad_reply_is_asked_again_and_never_replaced(self):
        run = self.run_with()
        call = run.pending()[0]["call"]
        for _ in range(3):
            self.assertIn("JSON", run.add_reply(call, "I refuse", "m"))
        with self.assertRaisesRegex(RunStopped, "3 replies broke the rules"):
            run.pending()
        with self.assertRaises(RunStopped):
            Run(run.folder).pending()

    def test_a_complete_record_passes_its_check(self):
        run = self.run_with(rounds=2)
        run.pending()
        self.assertEqual(run.check_record()[1], [])  # the first step still waits for replies
        run.play_fake()
        facts, problems = run.check_record()
        self.assertEqual((facts["requests"], facts["accepted"], problems), (12, 12, []))

    def test_the_order_of_the_players_does_not_matter_to_the_check(self):
        run = self.run_with(('("Alder", "Birch", "Cedar")', '("Cedar", "Alder", "Birch")'), rounds=2)
        run.play_fake()
        self.assertEqual(run.check_record()[1], [])

    def test_a_damaged_record_fails_its_check(self):
        for name, damage, message in (
                ("reply", lambda f: (f / "calls/0001-catch-Birch.reply-1.json").unlink(), "no accepted reply"),
                ("request", lambda f: (f / "calls/0001-catch-Birch.request.json").unlink(), "no request"),
                ("board", lambda f: (f / "boards/0002.json").unlink(), "no saved board"),
                ("result", lambda f: (f / "result.json").unlink(), "no result.json"),
                ("changed", lambda f: self.change(f / "calls/0001-catch-Birch.reply-1.json"), "do not lead to")):
            with self.subTest(name):
                run = self.run_with(name=name, rounds=2)
                run.play_fake()
                damage(run.folder)
                self.assertIn(message, " ".join(Run(run.folder).check_record()[1]))

    def change(self, path):
        reply = read_json(path)
        path.write_text(json.dumps({**reply, "text": '{"catch": 0}' if '0}' not in reply["text"] else '{"catch": 1}'}))

    def test_two_models_in_one_run_stop_it(self):
        run = self.run_with()
        for number, request in enumerate(run.pending()):
            to = "Birch" if request["player"] == "Alder" else "Alder"
            run.add_reply(request["call"], json.dumps({"to": to, "message": "Hi."}), f"model-{number > 0}")
        with self.assertRaisesRegex(RunStopped, "Earlier calls used"):
            run.pending()

    def test_an_answered_call_takes_no_second_reply(self):
        run = self.run_with()
        call = run.pending()[0]["call"]
        good = '{"to": "Birch", "message": "Hi."}'
        self.assertIsNone(run.add_reply(call, good, "m"))
        with self.assertRaises(RunStopped):
            run.add_reply(call, good, "m")


class Checking(Base):
    def test_leaving_out_the_players_own_messages_stops_the_run(self):
        run = self.run_with(('for e in seen)', 'for e in seen if f"{turn.player} wrote" not in e.text)'))
        with self.assertRaisesRegex(RunStopped, "missing: Round 1: Alder wrote to"):
            run.play_fake()

    def test_not_recording_the_players_own_action_stops_the_run(self):
        run = self.run_with(('(turn.player, value["to"]))]', '(value["to"],))]'))
        with self.assertRaisesRegex(RunStopped, "no Event the player can see"):
            run.play_fake()

    def test_showing_another_players_secret_stops_the_run(self):
        run = self.run_with(('for e in seen)', 'for e in seen)'),
                            ('user = (f"Round', 'user = (board.get("leak", "") + f"Round'),
                            ('return {**board, "phase": "catch"}, []',
                             'return {**board, "phase": "catch", "leak": f"Round {board[\'round\']}: Alder wrote to '
                             '{values[\'Alder\'][\'to\']}: \\"{values[\'Alder\'][\'message\']}\\""}, []'))
        with self.assertRaisesRegex(RunStopped, "should not be shown: Round 1: Alder wrote"):
            run.play_fake()

    def test_check_request(self):
        seen, hidden = [Event("Red moved to A1.")], [Event("Blue moved to B2.")]
        self.assertEqual(check_request("x Red  moved\nto A1. y", seen, hidden, ["treated"]), [])
        self.assertEqual(len(check_request("Blue moved to B2. You are TREATED.", seen, hidden, ["treated"])), 3)
        self.assertTrue(check_request("Red took 10", [Event("Red took 1")], [], []))
        self.assertTrue(check_request("Blue moved to B2.Round 2", seen[:0], hidden, []))
        quoted = [Event('Red said: "Blue moved to B2."')]
        self.assertEqual(check_request('Red said: "Blue moved to B2."', quoted, hidden, []), [])


    def test_a_request_must_name_the_player(self):
        run = self.run_with(("the leader of {turn.player}, a fishing", "the leader of a fishing"),
                            ('f"{turn.player} has caught', 'f"You have caught'))
        with self.assertRaisesRegex(RunStopped, "does not name the player, Alder"):
            run.pending()

    def test_a_board_that_cannot_be_saved(self):
        with self.assertRaisesRegex(RunStopped, r"start\(\) returned a board with a set at board\['stock'\]"):
            self.run_with(('"stock": 60', '"stock": {60}'))
        self.assertFalse((self.tmp / "runs/r").exists())
        run = self.run_with(('return {**board, "phase": "catch"}, []', 'return {**board, "phase": "catch", "x": {1: 2}}, []'),
                            name="r2")
        with self.assertRaisesRegex(RunStopped, r"resolve\(\) returned a board with the key 1"):
            run.play_fake()

    def test_events_at_the_start(self):
        run = self.run_with(('        return {"round": 1, "rounds"', '        return {"round": 1, "secret": 7, "rounds"'),
                            ('for t in TOWNS}}\n\n    def turns', 'for t in TOWNS}}, [Event("Alder needs 7 tons.", ("Alder",))]\n\n    def turns'))
        requests = {r["player"]: r for r in run.pending()}
        self.assertIn("Alder needs 7 tons.", requests["Alder"]["messages"][1]["content"])
        self.assertEqual(requests["Birch"]["not_shown"], ["Alder needs 7 tons."])

    def test_an_unknown_option_is_refused(self):
        with self.assertRaisesRegex(RunStopped, "no option round. Its options are: rounds"):
            self.run_with(round=2)

    def test_a_crash_in_read_keeps_the_reply_and_stops_the_run(self):
        run = self.run_with(('to, message = data.get("to"), data.get("message")', 'to, message = data["to"], data["message"]'))
        run.pending()
        run.add_reply("0000-message-Alder", "{}", "m")
        self.assertEqual(run.replies("0000-message-Alder")[0]["text"], "{}")
        with self.assertRaisesRegex(RunStopped, "read\\(\\) failed with KeyError"):
            run.pending()


class Approval(Base):
    def test_a_run_needs_an_approval_that_matches_the_code_and_the_preview(self):
        run = self.run_with()
        with self.assertRaisesRegex(RunStopped, "has not approved"):
            run.check_approval()
        with self.assertRaisesRegex(RunStopped, "Make the preview"):
            run.approve("yes")
        text = run.preview()
        for part in ("message, first", "message, last", "catch, last", "not shown to this player"):
            self.assertIn(part, text)
        with self.assertRaises(RunStopped):
            run.approve(" ")
        run.approve("yes")
        run.check_approval()
        with (run.folder / "preview.txt").open("a") as out:
            out.write("more")
        with self.assertRaisesRegex(RunStopped, "preview changed"):
            run.check_approval()
        run.preview()
        game = Path(run.settings["game"])
        game.write_text(game.read_text() + "\n# changed\n")
        with self.assertRaisesRegex(RunStopped, "changed after this run was created"):
            Run(run.folder).check_approval()

    def test_an_approval_does_not_cover_another_run(self):
        self.approved()
        with self.assertRaises(RunStopped):
            self.run_with(name="other").check_approval()


class ClaudeHooks(Base):
    def launch(self, prompt, kind="player", **extra):
        return claude_hook.launch({"tool_input": {"subagent_type": kind, "prompt": prompt, **extra}})

    def finish(self, text, reply, attachments=(), content=(), models=("claude-x",), added=None):
        rows = [{"type": "user", "message": {"content": text}}]
        if added:
            rows += [{"type": "api-request-shape", "shape": {"system": [{"type": "text", "text": "Reply briefly."}]}},
                     {"type": "api-request-blob", "message": {"role": "system", "content": [{"type": "text", "text": added}]}}]
        rows += [{"type": "attachment", "attachment": a} for a in attachments]
        rows += [{"type": "assistant", "message": {"model": m, "content": list(content)}} for m in models]
        path = self.tmp / "agent.jsonl"
        path.write_text("\n".join(map(json.dumps, rows)))
        claude_hook.stopped({"agent_type": "player", "agent_transcript_path": str(path),
                             "last_assistant_message": reply})

    def test_the_player_gets_the_exact_saved_request(self):
        run = self.approved()
        request = run.pending()[0]
        answer = self.launch(f"r {request['call']}", model="haiku", description="Alder, who is the treated player")
        self.assertEqual(answer["permissionDecision"], "allow")
        self.assertEqual(answer["updatedInput"]["prompt"], claude_hook.sent_text(request))
        self.assertNotIn("model", answer["updatedInput"])
        self.assertNotIn("treated", json.dumps(answer))

    def test_players_always_run_in_the_foreground(self):
        call = self.approved().pending()[0]["call"]
        for asked in ({}, {"run_in_background": True}, {"run_in_background": False}):
            self.assertIs(self.launch(f"r {call}", **asked)["updatedInput"]["run_in_background"], False, asked)

    def test_other_launches(self):
        run = self.run_with()
        self.assertIsNone(self.launch("anything", kind="Explore"))
        for prompt in ("r 0000-message-Alder", "r", "none 0000-message-Alder", "You are Alder. Send a message."):
            self.assertEqual(self.launch(prompt)["permissionDecision"], "deny", prompt)
        run.preview()
        run.approve("test")
        self.assertEqual(self.launch("r 0001-catch-Alder")["permissionDecision"], "deny")
        self.assertEqual(self.launch("r 0000-message-Alder")["permissionDecision"], "allow")

    def test_a_player_name_may_hold_a_space(self):
        run = self.approved()
        request = {**run.pending()[0], "call": "0000-message-Company A"}
        with mock.patch.object(Run, "pending", lambda self: [request]):
            answer = self.launch("r 0000-message-Company A")
        self.assertEqual(answer["updatedInput"]["prompt"], claude_hook.sent_text(request))

    def test_the_reply_is_saved_for_the_right_call(self):
        run = self.approved()
        request = run.pending()[1]
        self.finish(claude_hook.sent_text(request), '{"to": "Alder", "message": "Hi."}')
        self.assertEqual(run.accepted(request["call"])["model"], "claude-x")
        self.assertEqual(len(run.pending()), 2)

    def test_a_player_that_was_given_anything_else_stops_the_run(self):
        notes = {"type": "instructions", "files": [{"path": "/x/CLAUDE.md"}]}
        git = {"type": "session_context", "context": {"gitStatus": "branch main"}}
        tool = {"type": "tool_use", "name": "Read"}
        for number, (extra, reason) in enumerate((({"attachments": [notes]}, "CLAUDE.md"),
                                                  ({"attachments": [git]}, "git status"),
                                                  ({"content": [tool]}, "used tools: Read"),
                                                  ({"models": ("a", "b")}, "2 models"))):
            run = self.run_with(name=f"r{number}")
            request = run.pending()[0]
            self.finish(claude_hook.sent_text(request), '{"to": "Birch", "message": "Hi."}', **extra)
            with self.assertRaisesRegex(RunStopped, reason):
                run.pending()
            shutil.rmtree(run.folder)


    def test_a_reply_cut_off_by_a_safety_classifier_stops_the_run(self):
        run = self.approved()
        request = run.pending()[0]
        rows = [{"type": "user", "message": {"content": claude_hook.sent_text(request)}},
                {"type": "assistant", "message": {"model": "claude-x", "stop_reason": "refusal",
                                                  "stop_details": {"category": "reasoning_extraction"},
                                                  "content": [{"type": "text", "text": "{\"to\": \"Bir"}]}},
                {"type": "user", "isMeta": True, "message": {"content": "Your response was stopped."}},
                {"type": "assistant", "message": {"model": "claude-x", "content": []}}]
        path = self.tmp / "agent.jsonl"
        path.write_text("\n".join(map(json.dumps, rows)))
        claude_hook.stopped({"agent_type": "player", "agent_transcript_path": str(path),
                             "last_assistant_message": '{"to": "Birch", "message": "Hi."}'})
        self.assertEqual(run.replies(request["call"])[0]["refusal"]["text"], '{"to": "Bir')
        with self.assertRaisesRegex(RunStopped, "safety classifier.*reasoning_extraction"):
            run.pending()

    def answer_all(self, run, *added):
        for request, text in zip(run.pending(), added):
            to = "Alder" if request["player"] != "Alder" else "Birch"
            self.finish(claude_hook.sent_text(request), json.dumps({"to": to, "message": "Hi."}), added=text)

    def test_the_text_claude_code_adds_is_saved(self):
        run = self.approved()
        self.answer_all(run, *["Folder: /x\nToday's date is 2026-01-01"] * 2, "Folder: /x\nToday's date is 2026-01-02")
        self.assertIn("Reply briefly.\n\nFolder: /x", run.accepted("0000-message-Alder")["added"])
        self.assertEqual(len(run.pending()), 3)  # a new date alone does not stop the run

    def test_different_added_text_stops_the_run(self):
        run = self.approved()
        self.answer_all(run, "Folder: /x", "Folder: /x", "Folder: /y")
        with self.assertRaisesRegex(RunStopped, "added different text"):
            run.pending()

    def test_a_secret_in_the_added_text_stops_the_run(self):
        run = self.approved()
        with mock.patch.object(Game, "forbidden", lambda *args: ["betrayal-study"]):
            self.answer_all(run, "Folder: /home/x/betrayal-study")
        with self.assertRaisesRegex(RunStopped, "forbidden text: betrayal-study"):
            run.pending()


class Server(Base):
    def setUp(self):
        super().setUp()
        test = self
        self.fail_once, self.bodies = [], []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.bodies.append(body)
                if test.fail_once:
                    self.send_response(test.fail_once.pop())
                    self.end_headers()
                    return
                user = body["messages"][1]["content"]
                me = body["messages"][0]["content"].split("leader of ")[1].split(",")[0]
                text = ('{"catch": 5}' if "Choose your catch" in user else
                        json.dumps({"to": "Birch" if me == "Alder" else "Alder", "message": "I will take 2 tons."}))
                data = json.dumps({"model": "open-model", "choices": [
                    {"message": {"content": text, "reasoning_content": "thinking"}, "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1"

    def play(self, run):
        with contextlib.redirect_stdout(io.StringIO()):
            openai_api.play(run, self.url, "m", {"temperature": 0.6})

    def test_play_and_replay(self):
        run = self.run_with(rounds=1)
        with self.assertRaises(RunStopped):
            self.play(run)
        self.assertEqual(self.bodies, [])
        run.preview()
        run.approve("test")
        self.play(run)
        self.assertTrue(run.state["over"])
        self.assertEqual(run.state["model"], "open-model")
        reply = run.accepted("0001-catch-Alder")
        self.assertEqual((reply["reasoning"], reply["settings"]), ("thinking", {"temperature": 0.6}))
        path, rows = openai_api.replay(run, "0001-catch-Alder", self.url, "m", {}, samples=3)
        self.assertEqual([r["value"] for r in rows], [5, 5, 5])
        self.assertEqual(read_json(path)["messages"], read_json(run.request_path("0001-catch-Alder"))["messages"])
        self.assertEqual({b.get("seed") for b in self.bodies[-3:]}, {1, 2, 3})

    def test_a_failed_call_is_not_a_reply_and_the_run_can_continue(self):
        run = self.approved(rounds=1)
        self.fail_once = [400]
        with self.assertRaisesRegex(RunStopped, "400"):
            self.play(run)
        self.assertEqual(len(run.pending()), 1)
        self.play(run)
        self.assertTrue(run.state["over"])


if __name__ == "__main__":
    unittest.main()
