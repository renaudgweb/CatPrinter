import sys
import unittest
from pathlib import Path

from ecdsa import SECP256k1, SigningKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "telegram_bot"))
import paper_wallet  # noqa: E402

KEY_ONE = SigningKey.from_secret_exponent(1, curve=SECP256k1)


class PaperWalletTest(unittest.TestCase):
    def test_btc_known_vector(self):
        self.assertEqual(
            paper_wallet.btc_wallet(KEY_ONE),
            ("5HpHagT65TZzG1PH3CSu63k8DbpvD8s5ip4nEB3kEsreAnchuDf", "1EHNa6Q4Jz2uvNExL497mE43ikXhwF6kZm"),
        )

    def test_eth_known_vector(self):
        self.assertEqual(
            paper_wallet.eth_wallet(KEY_ONE),
            ("0" * 63 + "1", "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"),
        )

    def test_new_keys_are_random(self):
        self.assertNotEqual(paper_wallet.btc_wallet(), paper_wallet.btc_wallet())
        self.assertNotEqual(paper_wallet.eth_wallet(), paper_wallet.eth_wallet())

    def test_base58check_keeps_leading_zeros(self):
        self.assertTrue(paper_wallet.base58check(b"\0\0\1").startswith("11"))

    def test_qr_is_a_png_depending_only_on_its_data(self):
        png = paper_wallet.qr_png("abc")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(png, paper_wallet.qr_png("abc"))
        self.assertNotEqual(png, paper_wallet.qr_png("abd"))


if __name__ == "__main__":
    unittest.main()
