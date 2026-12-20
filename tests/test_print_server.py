import asyncio
import io
import random
import shutil
import sys
import unittest
from pathlib import Path

import PIL.Image
import PIL.ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import print_server as ps  # noqa: E402

PS_DOC = (
    b"\x1b%-12345X@PJL JOB\n"
    b"%!PS-Adobe-3.0\n"
    b"/Helvetica findfont 48 scalefont setfont 72 720 moveto (Hello) show showpage\n"
    b"\x1b%-12345X"
)


def reference_bitmap(image):
    """The original per-pixel packing, kept to check the fast one."""
    rows = []
    for y in range(image.height):
        bmp, bit = [], 0
        for x in range(image.width):
            if bit % 8 == 0:
                bmp += [0x00]
            bmp[bit // 8] >>= 1
            if not image.getpixel((x, y)):
                bmp[bit // 8] |= 0x80
            bit += 1
        rows.append(bmp)
    return rows


def drain_queue():
    jobs = []
    while not ps.print_queue.empty():
        jobs.append(ps.print_queue.get_nowait())
    return jobs


class ProtocolTest(unittest.TestCase):
    def test_status_request_frame(self):
        self.assertEqual(ps.formatMessage(ps.GetDevState, [0x00]).hex(), "5178a30001000000ff")

    def test_bitmap_packing_matches_reference(self):
        rnd = random.Random(1)
        image = PIL.Image.new("1", (ps.PrinterWidth, 7))
        image.putdata([rnd.choice((0, 255)) for _ in range(ps.PrinterWidth * 7)])
        job = bytes(ps.drawTestPattern(image))
        expected = b"".join(ps.formatMessage(ps.DrawBitmap, row) for row in reference_bitmap(image.rotate(180)))
        self.assertIn(expected, job)

    def test_feed_and_retract(self):
        self.assertIn(ps.formatMessage(ps.FeedPaper, [100, 0]), bytes(ps.drawTestPattern(None, 100)))
        self.assertIn(ps.formatMessage(ps.RetractPaper, [100, 0]), bytes(ps.drawTestPattern(None, -100)))


class TextTest(unittest.TestCase):
    font = PIL.ImageFont.truetype(str(ps.FONT_DIR / ps.DEFAULT_FONT), 20)

    def test_short_text_is_unchanged(self):
        self.assertEqual(ps.get_wrapped_text("hello world", self.font, ps.PrinterWidth), "hello world")

    def test_long_words_are_split_to_fit(self):
        text = "short " + "x" * 200 + " end"
        wrapped = ps.get_wrapped_text(text, self.font, ps.PrinterWidth)
        self.assertEqual(wrapped.replace("\n", "").replace(" ", ""), text.replace(" ", ""))
        self.assertTrue(all(self.font.getlength(line) <= ps.PrinterWidth for line in wrapped.split("\n")))

    def test_every_font_draws_letters_and_digits(self):
        def drawn(text, path):
            image = ps.create_text(text, str(path), 24)  # None when nothing was drawn
            return image.tobytes() if image else b""

        for path in ps.FONT_DIR.glob("*.ttf"):
            with self.subTest(font=path.name):
                # U+FFFF is in no font: it is drawn as the "missing" glyph (a box, or nothing)
                self.assertNotEqual(drawn("AZ09", path), drawn("\uffff" * 4, path))

    def test_fit_size_fills_the_paper_with_the_longest_word(self):
        path = str(ps.FONT_DIR / "Peignot.ttf")
        size = ps.fit_size("Joyeux anniversaire Marie", path)
        width = lambda s: PIL.ImageFont.truetype(path, s).getlength("anniversaire")  # noqa: E731
        self.assertLessEqual(width(size), ps.PrinterWidth)
        self.assertGreater(width(size + 1), ps.PrinterWidth)
        self.assertEqual(ps.fit_size("i", path), 400)  # capped
        self.assertEqual(ps.fit_size("   ", path), 20)

    def test_long_text_is_not_truncated(self):
        image = ps.create_text("line\n" * 400, str(ps.FONT_DIR / ps.DEFAULT_FONT), 20)
        self.assertGreater(image.height, 5000)


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.client = ps.app.test_client()
        drain_queue()

    def test_status_without_printer(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get_json()["address"])

    def test_text_and_feed_are_queued(self):
        response = self.client.post("/", data={"text": "hello", "font": "Peignot.ttf", "feed": "100"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(drain_queue()), 2)

    def test_fit_size_text_is_queued(self):
        response = self.client.post("/", data={"text": "Miaou", "font": "Peignot.ttf", "size": "fit"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(drain_queue()), 2)

    def test_transparent_image_is_queued(self):
        buffer = io.BytesIO()
        PIL.Image.new("RGBA", (500, 50), (0, 0, 0, 0)).save(buffer, "PNG")
        response = self.client.post("/", data={"image": (io.BytesIO(buffer.getvalue()), "x.png")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(drain_queue()), 2)

    def test_bad_requests_queue_nothing(self):
        for data in (
            {"feed": "abc"},
            {"energy": "70000"},
            {"text": "x", "size": "0"},
            {"text": "x", "size": "abc"},
            {"text": "x", "font": "../../etc/passwd"},
            {"text": "x", "font": "missing.ttf"},
            {"image": (io.BytesIO(b"not an image"), "x.png")},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.client.post("/", data=data).status_code, 400)
                self.assertEqual(drain_queue(), [])


class FakeClient:
    is_connected = True

    def __init__(self):
        self.writes = []

    async def write_gatt_char(self, char, data, response):
        self.writes.append((bytes(data), response))


class SenderTest(unittest.TestCase):
    def test_job_is_sent_in_packets_without_response(self):
        drain_queue()
        ps.print_queue.put(list(range(250)))
        ps.ready = True
        client = FakeClient()

        async def scenario():
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(ps.send_jobs(client), 0.5)

        try:
            asyncio.run(scenario())
        finally:
            ps.ready = False
        self.assertEqual(client.writes[0], (ps.StatusRequest, False))
        self.assertEqual([len(data) for data, _ in client.writes[1:]], [100, 100, 50])
        self.assertTrue(all(response is False for _, response in client.writes))


@unittest.skipUnless(shutil.which("gs"), "ghostscript is not installed")
class PostscriptTest(unittest.TestCase):
    def test_server_turns_postscript_into_a_job(self):
        drain_queue()

        async def scenario():
            server = await asyncio.start_server(ps.handle_client, "localhost", 0)
            port = server.sockets[0].getsockname()[1]
            _, writer = await asyncio.open_connection("localhost", port)
            writer.write(PS_DOC)
            await writer.drain()
            writer.close()
            for _ in range(100):
                if not ps.print_queue.empty():
                    break
                await asyncio.sleep(0.1)
            server.close()

        asyncio.run(scenario())
        jobs = drain_queue()
        self.assertEqual(len(jobs), 1)
        self.assertIn(bytes([0x51, 0x78, ps.DrawBitmap]), bytes(jobs[0]))


if __name__ == "__main__":
    unittest.main()
