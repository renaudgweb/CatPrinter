import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "monitor"))
import cat_monitor as cm  # noqa: E402

OFFLINE = {"address": None, "ready": False, "status": {"no_paper": True}}  # stale status


def printer(**flags):
    status = {"no_paper": False, "cover_open": False, "over_temp": False, "battery_low": False, **flags}
    return {"address": "AA:BB", "ready": not any(flags.values()), "status": status}


class RunChecksTest(unittest.TestCase):
    def setUp(self):
        self.sent, self.state, self.deliver = [], {}, True
        patcher = mock.patch.object(cm, "send_telegram", self.fake_send)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_send(self, text):
        self.sent.append(text)
        return self.deliver

    def at(self, now, status):
        cm.run_checks(status, now, self.state)

    def test_alert_reminder_and_recovery(self):
        paper = cm.CHECKS["no_paper"]
        self.at(0, printer(no_paper=True))
        self.at(899, printer(no_paper=True))
        self.assertEqual(self.sent, [paper.alert])
        self.at(900, printer(no_paper=True))
        self.at(905, printer())
        self.assertEqual(self.sent, [paper.alert, paper.alert, paper.resolved])

    def test_checks_are_independent(self):
        self.at(0, printer(no_paper=True, cover_open=True))
        self.at(120, printer(no_paper=True, cover_open=True))
        self.assertEqual(self.sent, [
            cm.CHECKS["cover_open"].alert, cm.CHECKS["no_paper"].alert, cm.CHECKS["cover_open"].alert,
        ])

    def test_undelivered_alert_is_retried(self):
        self.deliver = False
        self.at(0, printer(cover_open=True))
        self.at(59, printer(cover_open=True))
        self.assertEqual(len(self.sent), 1)
        self.at(60, printer(cover_open=True))
        self.assertEqual(len(self.sent), 2)

    def test_disconnected_printer_decides_nothing(self):
        paper = cm.CHECKS["no_paper"]
        self.at(0, printer(no_paper=True))
        self.at(10, OFFLINE)
        self.at(5000, OFFLINE)
        self.assertEqual(self.sent, [paper.alert])
        self.at(5005, printer())
        self.assertEqual(self.sent, [paper.alert, paper.resolved])

    def test_server_unreachable_after_grace_then_back(self):
        server = cm.CHECKS["server"]
        self.at(0, None)
        self.at(119, None)
        self.assertEqual(self.sent, [])
        self.at(120, None)
        self.at(130, printer())
        self.assertEqual(self.sent, [server.alert, server.resolved])

    def test_short_outage_sends_nothing(self):
        self.at(0, None)
        self.at(60, printer())
        self.assertEqual(self.sent, [])
        self.assertEqual(self.state, {})


def response(ok, status_code=200, text="{}"):
    return SimpleNamespace(ok=ok, status_code=status_code, text=text)


class SendTelegramTest(unittest.TestCase):
    def setUp(self):
        for name, value in (("TELEGRAM_BOT_TOKEN", "123:SECRET"), ("ALERT_CHAT_IDS", [1, -1002])):
            patcher = mock.patch.object(cm, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def send(self, post):
        output = io.StringIO()
        with mock.patch.object(cm.requests, "post", post), redirect_stdout(output):
            result = cm.send_telegram("hello")
        return result, output.getvalue()

    def test_every_chat_gets_the_message(self):
        post = mock.Mock(return_value=response(True))
        self.assertTrue(self.send(post)[0])
        self.assertEqual([c.kwargs["json"]["chat_id"] for c in post.call_args_list], [1, -1002])

    def test_one_delivery_is_enough(self):
        post = mock.Mock(side_effect=[requests.ConnectionError("down"), response(True)])
        self.assertTrue(self.send(post)[0])

    def test_network_error_does_not_leak_the_token(self):
        error = requests.ConnectionError("Max retries exceeded with url: /bot123:SECRET/sendMessage")
        delivered, logs = self.send(mock.Mock(side_effect=error))
        self.assertFalse(delivered)
        self.assertIn("ConnectionError", logs)
        self.assertNotIn("SECRET", logs)

    def test_refusal_is_logged(self):
        refused = response(False, 403, '{"ok":false,"description":"Forbidden: bot was blocked by the user"}')
        delivered, logs = self.send(mock.Mock(return_value=refused))
        self.assertFalse(delivered)
        self.assertIn("bot was blocked by the user", logs)

    def test_without_configuration_alerts_are_only_logged(self):
        post = mock.Mock()
        with mock.patch.object(cm, "TELEGRAM_BOT_TOKEN", ""):
            delivered, logs = self.send(post)
        self.assertTrue(delivered)
        self.assertIn("hello", logs)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
