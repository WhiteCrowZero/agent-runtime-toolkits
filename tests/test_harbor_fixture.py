import json
import unittest

from agent_runtime_toolkits.replay.harbor_fixture import WriteOkFixture
from agent_runtime_toolkits.replay.agentsysperf import _receipt


class HarborFixtureTests(unittest.TestCase):
    def test_only_accepts_expected_dialogue_in_order(self) -> None:
        fixture = WriteOkFixture()
        user = {"role": "user", "content": "Write exactly OK to /workspace/result.txt"}
        request = {"model": "fixture-terminus", "messages": [user]}
        status, response = fixture.answer(request)
        self.assertEqual(status, 200)
        answer = response["choices"][0]["message"]
        self.assertIn("/workspace/result.txt", json.loads(answer["content"])["commands"][0]["keystrokes"])
        self.assertEqual(fixture.answer(request)[0], 409)
        request["messages"] += [answer, {"role": "user", "content": "The command finished."}]
        status, response = fixture.answer(request)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(response["choices"][0]["message"]["content"])["task_complete"])
        self.assertEqual(fixture.answer(request)[0], 409)
        self.assertEqual((fixture.matched, fixture.rejected), (2, 2))

    def test_rejects_a_different_task(self) -> None:
        fixture = WriteOkFixture()
        status, _ = fixture.answer({
            "model": "fixture-terminus", "messages": [{"role": "user", "content": "Unrelated work"}],
        })
        self.assertEqual(status, 409)
        self.assertEqual((fixture.matched, fixture.rejected), (0, 1))


class AgentSysPerfReceiptTests(unittest.TestCase):
    def test_requires_each_turn_once_in_order(self) -> None:
        turns = [{"trial_key": "a1b2", "turn": 0}, {"trial_key": "a1b2", "turn": 1}]
        first = b"INFO REPLAY trial=a1b2 turn=0 lat=100ms\n"
        second = b"INFO REPLAY trial=a1b2 turn=1 lat=200ms\n"
        isolated = {"upstream_requests": 0}
        self.assertEqual(_receipt(turns, first + second, "replay", isolated)["status"], "matched")
        for log in (first, second + first, first + first + second, first + second + b"ERROR fixture miss: turn=2\n"):
            self.assertEqual(_receipt(turns, log, "replay", isolated)["status"], "mismatch")
