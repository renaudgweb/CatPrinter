import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import PIL.Image
from telegram import Update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "telegram_bot"))
import bot  # noqa: E402
import paper_wallet  # noqa: E402


def message(text):
    return SimpleNamespace(message=SimpleNamespace(text=text))


def telegram_update(user_id, edited=False):
    content = {
        "message_id": 1,
        "date": 0,
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id, "is_bot": False, "first_name": "cat"},
        "text": "/feed",
    }
    return Update.de_json({"update_id": 1, "edited_message" if edited else "message": content}, None)


class AccessTest(unittest.TestCase):
    def test_unknown_user_is_refused(self):
        stranger = max(bot.ALLOWED_USER_IDS, default=0) + 1
        update = telegram_update(stranger)
        self.assertFalse(bot.AUTHORIZED.check_update(update))
        self.assertTrue(bot.UNAUTHORIZED.check_update(update))

    def test_edited_messages_are_ignored(self):
        update = telegram_update(1, edited=True)
        self.assertFalse(bot.AUTHORIZED.check_update(update))
        self.assertFalse(bot.UNAUTHORIZED.check_update(update))


class ParsingTest(unittest.TestCase):
    def test_command_text(self):
        self.assertEqual(bot.command_text(message("/qr a\nb")), "a\nb")
        self.assertEqual(bot.command_text(message("/qr@CatBot  hello")), "hello")
        self.assertEqual(bot.command_text(message("/qr")), "")


class FontTest(unittest.TestCase):
    def test_fonts_are_picked_by_number(self):
        fonts = bot.font_files()
        self.assertEqual(len(fonts), 28)
        for number, name in enumerate(fonts, 1):
            self.assertEqual(bot.pick_font(str(number)), name)
        for wrong in ("0", str(len(fonts) + 1), "abc", "-1", "1.5", ""):
            self.assertIsNone(bot.pick_font(wrong), wrong)

    def test_font_label(self):
        number = bot.font_files().index("le-murmure.ttf") + 1
        self.assertEqual(bot.font_label("le-murmure.ttf"), f"{number}. le-murmure")
        self.assertEqual(bot.font_label("gone.ttf"), "gone")

    def test_font_sheet_is_a_paper_wide_png(self):
        sheet = PIL.Image.open(io.BytesIO(bot.font_sheet()))
        self.assertEqual(sheet.format, "PNG")
        self.assertEqual(sheet.width, bot.PAPER_WIDTH)
        self.assertGreater(sheet.height, 28 * 50)


class JobsTest(unittest.TestCase):
    def test_paper_wallet_qr_codes_hold_one_value_each(self):
        fake = (lambda: ("PRIVATEKEY", "ADDRESS"),) + bot.WALLETS["btc"][1:]
        jobs = []
        with mock.patch.dict(bot.WALLETS, {"btc": fake}), mock.patch.object(
            bot, "post_to_printer", lambda **job: jobs.append(job)
        ):
            bot.print_paper_wallet("btc")
        images = [job["image"] for job in jobs if "image" in job]
        self.assertEqual(images[:3], [
            paper_wallet.qr_png("PRIVATEKEY"),
            paper_wallet.qr_png(bot.WALLETS["btc"][1].format("ADDRESS")),
            paper_wallet.qr_png("ADDRESS"),
        ])
        self.assertEqual(len(jobs), 12)

    def test_crypto_skips_missing_coins(self):
        prices = {
            coin: {"eur": 1, "usd": 2, "last_updated_at": 0}
            for coin, _ in bot.COINS if coin != "terra-luna"
        }
        jobs = []
        with mock.patch.object(bot, "get_json", lambda *a, **k: prices), mock.patch.object(
            bot, "post_to_printer", lambda **job: jobs.append(job)
        ):
            bot.print_crypto()
        text = jobs[0]["text"]
        self.assertTrue(text.startswith("Coingecko.com "))
        self.assertIn("Bitcoin (BTC):\n1 EUR\n2 USD\n", text)
        self.assertNotIn("Terra-Luna", text)
        self.assertTrue(text.endswith("-" * 20))


if __name__ == "__main__":
    unittest.main()
