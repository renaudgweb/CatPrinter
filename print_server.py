#!/usr/bin/env python3
# based on https://github.com/amber-sixel/PythonCatPrinter.git
# can be used as a raw postscript printer (a4, one page only) on localhost:9100 (needs ghostscript)
#
# status : curl localhost:5000
#
# curl -X POST localhost:5000 \
#   -F image=@/image.jpg \           # optional
#   --form-string text="hello" \     # optional
#   -F size=48 \                     # optional (text size, default 20, fit = longest word fills the paper)
#   -F font=Peignot.ttf \            # optional (a font file of fonts/)
#   -F feed=100 \                    # optional (negative = retract)
#   -F energy=12000                  # optional (1-65535, default 17500)
import asyncio
import logging
import queue
import re
import threading
import traceback
from io import BytesIO
from pathlib import Path

import PIL.Image
import PIL.ImageChops
import PIL.ImageDraw
import PIL.ImageFont
from bleak import BleakClient, BleakScanner
from flask import Flask, abort, jsonify, request

FONT_DIR = Path(__file__).resolve().parent / "fonts"
DEFAULT_FONT = "Lucida_Console_Regular.ttf"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
# the monitor polls the status every 5 s: keep those requests out of the journal
logging.getLogger("werkzeug").addFilter(lambda record: '"GET / ' not in record.getMessage())

# CRC8 table extracted from APK, pretty standard though
crc8_table = [
    0x00, 0x07, 0x0e, 0x09, 0x1c, 0x1b, 0x12, 0x15, 0x38, 0x3f, 0x36, 0x31,
    0x24, 0x23, 0x2a, 0x2d, 0x70, 0x77, 0x7e, 0x79, 0x6c, 0x6b, 0x62, 0x65,
    0x48, 0x4f, 0x46, 0x41, 0x54, 0x53, 0x5a, 0x5d, 0xe0, 0xe7, 0xee, 0xe9,
    0xfc, 0xfb, 0xf2, 0xf5, 0xd8, 0xdf, 0xd6, 0xd1, 0xc4, 0xc3, 0xca, 0xcd,
    0x90, 0x97, 0x9e, 0x99, 0x8c, 0x8b, 0x82, 0x85, 0xa8, 0xaf, 0xa6, 0xa1,
    0xb4, 0xb3, 0xba, 0xbd, 0xc7, 0xc0, 0xc9, 0xce, 0xdb, 0xdc, 0xd5, 0xd2,
    0xff, 0xf8, 0xf1, 0xf6, 0xe3, 0xe4, 0xed, 0xea, 0xb7, 0xb0, 0xb9, 0xbe,
    0xab, 0xac, 0xa5, 0xa2, 0x8f, 0x88, 0x81, 0x86, 0x93, 0x94, 0x9d, 0x9a,
    0x27, 0x20, 0x29, 0x2e, 0x3b, 0x3c, 0x35, 0x32, 0x1f, 0x18, 0x11, 0x16,
    0x03, 0x04, 0x0d, 0x0a, 0x57, 0x50, 0x59, 0x5e, 0x4b, 0x4c, 0x45, 0x42,
    0x6f, 0x68, 0x61, 0x66, 0x73, 0x74, 0x7d, 0x7a, 0x89, 0x8e, 0x87, 0x80,
    0x95, 0x92, 0x9b, 0x9c, 0xb1, 0xb6, 0xbf, 0xb8, 0xad, 0xaa, 0xa3, 0xa4,
    0xf9, 0xfe, 0xf7, 0xf0, 0xe5, 0xe2, 0xeb, 0xec, 0xc1, 0xc6, 0xcf, 0xc8,
    0xdd, 0xda, 0xd3, 0xd4, 0x69, 0x6e, 0x67, 0x60, 0x75, 0x72, 0x7b, 0x7c,
    0x51, 0x56, 0x5f, 0x58, 0x4d, 0x4a, 0x43, 0x44, 0x19, 0x1e, 0x17, 0x10,
    0x05, 0x02, 0x0b, 0x0c, 0x21, 0x26, 0x2f, 0x28, 0x3d, 0x3a, 0x33, 0x34,
    0x4e, 0x49, 0x40, 0x47, 0x52, 0x55, 0x5c, 0x5b, 0x76, 0x71, 0x78, 0x7f,
    0x6a, 0x6d, 0x64, 0x63, 0x3e, 0x39, 0x30, 0x37, 0x22, 0x25, 0x2c, 0x2b,
    0x06, 0x01, 0x08, 0x0f, 0x1a, 0x1d, 0x14, 0x13, 0xae, 0xa9, 0xa0, 0xa7,
    0xb2, 0xb5, 0xbc, 0xbb, 0x96, 0x91, 0x98, 0x9f, 0x8a, 0x8d, 0x84, 0x83,
    0xde, 0xd9, 0xd0, 0xd7, 0xc2, 0xc5, 0xcc, 0xcb, 0xe6, 0xe1, 0xe8, 0xef,
    0xfa, 0xfd, 0xf4, 0xf3
]

def crc8(data):
    crc = 0
    for byte in data:
        crc = crc8_table[(crc ^ byte) & 0xFF]
    return crc & 0xFF

# General message format:
# Magic number: 2 bytes 0x51, 0x78
# Command: 1 byte
# 0x00
# Data length: 1 byte
# 0x00
# Data: Data Length bytes
# CRC8 of Data: 1 byte
# 0xFF
def formatMessage(command, data):
    data = [ 0x51, 0x78 ] + [command] + [0x00] + [len(data)] + [0x00] + data + [crc8(data)] + [0xFF]
    return bytes(data)

# Commands
RetractPaper = 0xA0     # Data: Number of steps to go back
FeedPaper = 0xA1       # Data: Number of steps to go forward
DrawBitmap = 0xA2       # Data: Line to draw. 0 bit -> don't draw pixel, 1 bit -> draw pixel
GetDevState = 0xA3      # Data: 0
ControlLattice = 0xA6   # Data: Eleven bytes, all constants. One set used before printing, one after.
GetDevInfo = 0xA8       # Data: 0
OtherFeedPaper = 0xBD   # Data: one byte, set to a device-specific "Speed" value before printing and to 0x19 before feeding blank paper
DrawingMode = 0xBE      # Data: 1 for Text, 0 for Images
SetEnergy = 0xAF        # Data: 1 - 0xFFFF
SetQuality = 0xA4       # Data: 0x31 - 0x35. APK always sets 0x33 for GB01

PrintLattice = [ 0xAA, 0x55, 0x17, 0x38, 0x44, 0x5F, 0x5F, 0x5F, 0x44, 0x38, 0x2C ]
FinishLattice = [ 0xAA, 0x55, 0x17, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x17 ]
XOff = ( 0x51, 0x78, 0xAE, 0x01, 0x01, 0x00, 0x10, 0x70, 0xFF )
XOn = ( 0x51, 0x78, 0xAE, 0x01, 0x01, 0x00, 0x00, 0x00, 0xFF )
StatusRequest = formatMessage(GetDevState, [0x00]) + formatMessage(ControlLattice, FinishLattice)

PrinterWidth = 384
#ImgPrintSpeed = [ 0x23 ]
#BlankSpeed = [ 0x19 ]

ImgPrintSpeed = [ 0x19 ]
BlankSpeed = [ 0x05 ]

PacketLength = 100   # This is the first value I tried; it might be too low
# Pause after each packet. A slower stream gave the GT01 an even black on long text lines
# (0.06 s per packet with rbaron/catprinter): raise it if long lines print grey.
PacketDelay = 0.002
StatusInterval = 5   # seconds between two printer status requests

PrinterName = "GT01"
PrinterCharacteristic = "0000AE01-0000-1000-8000-00805F9B34FB"
NotifyCharacteristic = "0000AE02-0000-1000-8000-00805F9B34FB"
device = None

# global flag for flow control signaling, because I don't know the right way to do this
transmit = True
ready = False
status = {}

# Print jobs (bytes), filled by the HTTP and postscript servers, emptied by the BLE sender.
print_queue = queue.Queue()

# Mode "1" image bytes (8 px per byte, leftmost pixel = MSB, 1 = white) -> printer bytes
# (leftmost pixel = LSB, 1 = black): invert then reverse the bits of each byte.
PackTable = bytes(int(f"{~b & 0xFF:08b}"[::-1], 2) for b in range(256))


def notification_handler(sender, data):
    global transmit
    global status
    global ready
    if tuple(data) == XOff:
        print("Pausing transmission.")
        transmit = False
        return
    if tuple(data) == XOn:
        print("Resuming transmission.")
        transmit = True
        return
    if len(data) > 6 and data[2] == GetDevState:
        new_status = {
            "no_paper": bool(data[6] & 0b00000001),
            "cover_open": bool(data[6] & 0b00000010),
            "over_temp": bool(data[6] & 0b00000100),
            "battery_low": bool(data[6] & 0b00001000),
        }
        if new_status != status:
            print("printer status byte: {:08b}".format(data[6]))
        status = new_status
        ready = data[6] == 0b00000000
        # xxxxxxx1 no_paper ("No paper.")
        # xxxxxx10 paper_positions_open ("Warehouse.")
        # xxxxx100 too_hot ("Too hot, please let me take a break.")
        # xxxx1000 no_power_please_charge ("I have no electricity, please charge")
        # I don't know if multiple status bits can be on at once, but if they are, then iPrint won't detect them.
        # In any case, I think the low battery flag is the only one the GB01 uses.
        return
    print("received notification: [ {} ]".format(" ".join("{:02X}".format(x) for x in data)))


async def send_jobs(client):
    """Send queued jobs to a connected printer, forever (returns only by raising)."""
    loop = asyncio.get_running_loop()
    last_status = 0.0
    while True:
        while not ready:
            await client.write_gatt_char(PrinterCharacteristic, StatusRequest, response=False)
            await asyncio.sleep(0.5)
        if loop.time() - last_status >= StatusInterval:
            await client.write_gatt_char(PrinterCharacteristic, StatusRequest, response=False)
            last_status = loop.time()
        try:
            data = print_queue.get_nowait()
        except queue.Empty:
            await asyncio.sleep(0.1)
            continue
        print(f"sending job to printer ({len(data)} bytes)")
        # Cut the command stream up into pieces small enough for the printer to handle
        for i in range(0, len(data), PacketLength):
            while not transmit and client.is_connected:
                # Pause transmission per printer request.
                # Note: doing it this way does not appear to actually work.
                await asyncio.sleep(0.01)
            await client.write_gatt_char(PrinterCharacteristic, bytes(data[i:i + PacketLength]), response=False)
            await asyncio.sleep(PacketDelay)


async def connect_and_send():
    global device, ready
    searching = False  # log a missing printer once, not every 5 s
    while True:
        try:
            device = await BleakScanner.find_device_by_name(PrinterName, timeout=5)
            if device is None:
                if not searching:
                    print(f"No device named {PrinterName} could be found, still searching...")
                searching = True
                continue
            searching = False
            print("connecting printer...")
            async with BleakClient(device) as client:
                # Set up callback to handle messages from the printer
                await client.start_notify(NotifyCharacteristic, notification_handler)
                print("printer ready !")
                await send_jobs(client)
        except Exception:
            traceback.print_exc()
        ready = False
        await asyncio.sleep(5)


def drawTestPattern(image_data, feed_amount=0, energy=0x2EE0):
        cmdqueue = []
        # Ask the printer how it's doing
        cmdqueue += formatMessage(GetDevState, [0x00])
        # Set quality to standard
        cmdqueue += formatMessage(SetQuality, [0x33])
        # start and/or set up the lattice, whatever that is
        cmdqueue += formatMessage(ControlLattice, PrintLattice)
        # Set energy used to a moderate level
        cmdqueue += formatMessage(SetEnergy, list(energy.to_bytes(2, 'little')))
        # Set mode to image mode
        cmdqueue += formatMessage(DrawingMode, [0])
        # not entirely sure what this does
        cmdqueue += formatMessage(OtherFeedPaper, ImgPrintSpeed)
        if image_data:
            if isinstance(image_data, PIL.Image.Image):
                image = image_data
            else:
                image = PIL.Image.open(BytesIO(image_data)).convert("RGBA")
                # remove transparency and replace with white
                background = PIL.Image.new("RGBA", image.size, "WHITE")
                background.alpha_composite(image)
                image = background
            if image.width > PrinterWidth:
                # image is wider than printer resolution; scale it down proportionately
                height = int(image.height * (PrinterWidth / image.width))
                image = image.resize((PrinterWidth, height))
            # convert image to black-and-white 1bpp color format
            image = image.convert("1")
            if image.width < PrinterWidth:
                # image is narrower than printer resolution; pad it out with white pixels
                padded_image = PIL.Image.new("1", (PrinterWidth, image.height), 1)
                padded_image.paste(image)
                image = padded_image
            image = image.rotate(180) #print it so it looks right when spewing out of the mouth
            # pack image data into 8 pixels per byte, one DrawBitmap message per line
            bitmap = image.tobytes().translate(PackTable)
            row = PrinterWidth // 8
            for y in range(0, len(bitmap), row):
                cmdqueue += formatMessage(DrawBitmap, list(bitmap[y:y + row]))

        # Feed extra paper for image to be visible
        cmdqueue += formatMessage(OtherFeedPaper, BlankSpeed)
        if feed_amount > 0:
            cmdqueue += formatMessage(FeedPaper, list(feed_amount.to_bytes(2, 'little')))
        else:
            cmdqueue += formatMessage(RetractPaper, list(abs(feed_amount).to_bytes(2, 'little')))

        # iPrint sends another GetDevState request at this point, but we're not staying long enough for an answer

        # finish the lattice, whatever that means
        cmdqueue += formatMessage(ControlLattice, FinishLattice)

        return cmdqueue


def render_postscript(ps):
    """Turn a raw postscript job (as sent by CUPS) into a print job. Needs ghostscript."""
    start = ps.find(b"%!PS")
    if start > 0:
        ps = ps[start:]  # drop PJL header
    if b"%%BoundingBox" not in ps:
        ps = ps.replace(b"\n", b"\n%%BoundingBox: 0 0 595 842\n",1) # hack in bounding box if not found
    ps = re.sub(b"\x1b.*?\x0a", b"", ps)
    ps = re.sub(b"@PJL.*?\x0a", b"", ps)
    ps = re.sub(b"\x1b.*?$", b"", ps)
    return drawTestPattern(ps)


async def handle_client(reader, writer):
    print("postscript client connected")
    try:
        ps = await asyncio.wait_for(reader.read(), timeout=60)  # until the client closes
    except TimeoutError:
        print("postscript client timed out")
        return
    finally:
        writer.close()
    try:
        job = await asyncio.to_thread(render_postscript, ps)
    except Exception:
        traceback.print_exc()
        return
    print("adding postscript job to queue")
    print_queue.put(job)


async def run_server():
    server = await asyncio.start_server(handle_client, "localhost", 9100)
    print("postscript server ready on localhost:9100")
    async with server:
        await server.serve_forever()


async def main():
    await asyncio.gather(
        run_server(),
        connect_and_send(),
    )


def get_wrapped_text(text: str, font: PIL.ImageFont.FreeTypeFont, line_length: int):
        lines = ['']
        for word in text.split():
            line = f'{lines[-1]} {word}'.strip()
            if font.getlength(line) <= line_length:
                lines[-1] = line
                continue
            if lines[-1]:
                lines.append('')
            # hard-break words wider than the paper (URLs, keys...)
            while font.getlength(word) > line_length:
                lo, hi = 1, len(word) - 1  # longest prefix that fits
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.getlength(word[:mid]) <= line_length:
                        lo = mid
                    else:
                        hi = mid - 1
                lines[-1] = word[:lo]
                lines.append('')
                word = word[lo:]
            lines[-1] = word
        return '\n'.join(lines)

def trim(im):
    bg = PIL.Image.new(im.mode, im.size, (255,255,255))
    diff = PIL.ImageChops.difference(im, bg)
    diff = PIL.ImageChops.add(diff, diff, 2.0)
    bbox = diff.getbbox()
    if bbox:
        return im.crop((bbox[0],bbox[1],bbox[2],bbox[3]+10)) # don't cut off the end of the image

def create_text(text, font_name=str(FONT_DIR / DEFAULT_FONT), font_size=12):
    font = PIL.ImageFont.truetype(font_name, font_size)
    lines = "\n".join(get_wrapped_text(line, font, PrinterWidth) for line in text.splitlines())
    height = PIL.ImageDraw.Draw(PIL.Image.new('RGB', (1, 1))).multiline_textbbox((0, 0), lines, font=font)[3]
    img = PIL.Image.new('RGB', (PrinterWidth, height + 10), color = (255, 255, 255))
    PIL.ImageDraw.Draw(img).text((0,0), lines, fill=(0,0,0), font=font)
    return trim(img)


def fit_size(text, font_name, low=8, high=400):
    """Biggest size at which the longest word fits the paper: a banner, one big word per line if need be."""
    words = text.split()
    if not words:
        return 20

    def widest(size):
        font = PIL.ImageFont.truetype(font_name, size)
        return max(font.getlength(word) for word in words)

    # width grows with the size: guess from size 100, then adjust (hinting, kerning)
    size = max(low, min(high, int(100 * PrinterWidth / max(widest(100), 1))))
    while size > low and widest(size) > PrinterWidth:
        size -= 1
    while size < high and widest(size + 1) <= PrinterWidth:
        size += 1
    return size


def form_int(name, default, low, high):
    value = request.form.get(name, "").strip()
    if not value:
        return default
    try:
        number = int(value)
    except ValueError:
        abort(400, f"{name} must be an integer")
    if not low <= number <= high:
        abort(400, f"{name} must be between {low} and {high}")
    return number


def resolve_font(name):
    """Only font files of fonts/, whatever the client sends."""
    path = FONT_DIR / Path(name).name
    if path.suffix.lower() not in (".ttf", ".otf") or not path.is_file():
        abort(400, f"unknown font: {name}")
    return str(path)


@app.errorhandler(400)
def bad_request(error):
    return f"{error.description}\n", 400


@app.route("/", methods=['GET', 'POST'])
def http_server_upload():
    if request.method == 'GET':
        return jsonify({
            "transmit": transmit,
            "ready": ready,
            "address": device.address if device else None,
            "status": status
        })

    energy = form_int("energy", 17500, 1, 0xFFFF)
    feed = form_int("feed", 0, -0xFFFF, 0xFFFF)  # feed amount
    jobs = []  # build everything first: a bad request queues nothing
    if 'image' in request.files:
        try:
            jobs.append(drawTestPattern(request.files['image'].read(), 0, energy))
        except (OSError, ValueError, PIL.Image.DecompressionBombError) as e:
            abort(400, f"invalid image: {e}")
    if 'text' in request.form:
        font = resolve_font(request.form.get("font") or DEFAULT_FONT)
        if request.form.get("size", "").strip() == "fit":
            size = fit_size(request.form['text'], font)
        else:
            size = form_int("size", 20, 1, 1000)
        jobs.append(drawTestPattern(create_text(request.form['text'], font, size), 0, energy))
    jobs.append(drawTestPattern(None, feed)) # just feed
    for job in jobs:
        print_queue.put(job)
    return "Sent to printer queue\n"


if __name__ == "__main__":
    threading.Thread(target=app.run, daemon=True).start()
    asyncio.run(main())
