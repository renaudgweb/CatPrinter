#!/usr/bin/env python3
"""Telegram bot driving the cat printer through print_server.py (localhost:5000)."""
import asyncio
import base64
import logging
import re
import subprocess
import tempfile
from configparser import ConfigParser
from datetime import datetime
from io import BytesIO
from pathlib import Path

import qrcode
import requests
from openai import OpenAI
from PIL import Image, ImageDraw, ImageFont
from qrcode.image.styledpil import StyledPilImage
from qrcode.image.styles.colormasks import SquareGradiantColorMask
from qrcode.image.styles.moduledrawers.pil import CircleModuleDrawer
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, PicklePersistence, filters

import paper_wallet

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PRINTER_URL = "http://localhost:5000"
PAPER_WIDTH = 384  # printer dots per line (PrinterWidth in print_server.py)
FONT_DIR = ROOT / "fonts"
MESSAGE_FONT = "VG5000-Regular_web.ttf"  # until /font picks another one
FONT_SAMPLE = "Où êtes-vous ?\nÀ 20°C ça va. 0123"  # accents show the fonts lacking them
USER_AGENT = "CatPrinter-bot/1.0"  # Nominatim refuses generic library user agents

config = ConfigParser(interpolation=None)
config.read(HERE.parent / "config" / "config.ini")


def setting(section, key, default=""):
    return config.get(section, key, fallback=default).strip()


TOKEN = setting("Telegram_api", "TELEGRAM_BOT_TOKEN")
ALLOWED_USER_IDS = [int(i) for i in re.split(r"[,\s]+", setting("Telegram_api", "ALLOWED_USER_IDS")) if i]
OPENAI_API_KEY = setting("OpenAI_api", "OPENAI_API_KEY")
OPENAI_CHAT_MODEL = setting("OpenAI_api", "OPENAI_CHAT_MODEL", "gpt-5-mini")
OPENAI_IMAGE_MODEL = setting("OpenAI_api", "OPENAI_IMAGE_MODEL", "gpt-image-2")
OPENWEATHER_API_KEY = setting("Openweather_api", "OPENWEATHER_API_KEY")

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines contain the bot token
logger = logging.getLogger(__name__)

DONE = '✅️ Meow! 😻️ /help'
FAILED = '❌️ Meow? 😼️ /help'
URL_RE = re.compile(r"https?://\S+")
# New messages only (edits are ignored), from allowed users only.
AUTHORIZED = filters.UpdateType.MESSAGE & filters.User(user_id=ALLOWED_USER_IDS)
UNAUTHORIZED = filters.UpdateType.MESSAGE & ~filters.User(user_id=ALLOWED_USER_IDS)


# --- helpers -----------------------------------------------------------------

def post_to_printer(text=None, image=None, font=None, size=None, feed=0):
    """Queue text and/or an image (bytes) on the print server."""
    data = {"feed": feed}
    if text is not None:
        data["text"] = text
    if font:
        data["font"] = font
    if size:
        data["size"] = size
    files = {"image": ("image", image)} if image is not None else None
    response = requests.post(PRINTER_URL, data=data, files=files, timeout=60)
    if not response.ok:
        raise RuntimeError(f"print server answered {response.status_code}: {response.text.strip()}")


def get_json(url, **kwargs):
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30, **kwargs)
    response.raise_for_status()
    return response.json()


def play_sound(name):
    """Play Sound/<name>.wav without waiting for it."""
    try:
        subprocess.Popen(
            ["aplay", "-D", "plughw:Headphones", "-q", str(ROOT / "Sound" / f"{name}.wav")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as e:
        logger.warning("Cannot play sound %s: %s", name, e)


def font_files():
    """Font file names in /fonts order: a font's number is its position + 1."""
    return sorted((p.name for p in FONT_DIR.glob("*.ttf")), key=str.lower)


def pick_font(number):
    """Font file name of a /fonts number ("1", "2"...), None if there is no such font."""
    fonts = font_files()
    return fonts[int(number) - 1] if number.isdecimal() and 1 <= int(number) <= len(fonts) else None


def font_label(name):
    """'8. le-murmure': what /fonts and /font show."""
    fonts = font_files()
    stem = Path(name).stem
    return f"{fonts.index(name) + 1}. {stem}" if name in fonts else stem


def font_sheet():
    """PNG of every font writing FONT_SAMPLE, at the paper width."""
    label = ImageFont.truetype(str(FONT_DIR / "Lucida_Console_Regular.ttf"), 16)
    measure = ImageDraw.Draw(Image.new("L", (1, 1)))
    rows = []
    for number, name in enumerate(font_files(), 1):
        font = ImageFont.truetype(str(FONT_DIR / name), 24)
        height = measure.multiline_textbbox((0, 0), FONT_SAMPLE, font=font)[3] + 34
        rows.append((f"{number}. {Path(name).stem}", font, height))
    sheet = Image.new("L", (PAPER_WIDTH, sum(height for *_, height in rows)), 255)
    draw = ImageDraw.Draw(sheet)
    y = 0
    for title, font, height in rows:
        draw.line((0, y, PAPER_WIDTH, y), fill=0)
        draw.text((2, y + 4), title, font=label, fill=0)
        draw.multiline_text((2, y + 24), FONT_SAMPLE, font=font, fill=0)
        y += height
    png = BytesIO()
    sheet.save(png, "PNG")
    return png.getvalue()


def command_text(update):
    """What follows the command, newlines included: '/qr a\\nb' -> 'a\\nb'."""
    parts = update.message.text.split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


async def run_job(update, start_message, sound, job, after=None):
    """Announce, play a sound, run the blocking job in a thread, then report.
    A job returning bytes gets them sent back as a photo."""
    await update.message.reply_text(start_message)
    play_sound(sound)
    try:
        result = await asyncio.to_thread(job)
    except Exception:
        logger.exception("Job failed for %r", update.message.text)
        await update.message.reply_text(FAILED)
        return
    if isinstance(result, bytes):
        await update.message.reply_photo(result)
    await update.message.reply_text(DONE)
    if after:
        await update.message.reply_text(after)


# --- jobs (blocking, run in a thread) ----------------------------------------

def print_metar(icao):
    report = subprocess.run(["weather", icao, "-qmv"], capture_output=True, text=True, timeout=60, check=True).stdout
    post_to_printer(text=report, font="ocr_b.ttf", size=22, feed=100)


def print_meteo(city):
    response = get_json(
        "https://api.openweathermap.org/data/2.5/weather",
        params={"q": city, "lang": "fr", "units": "metric", "appid": OPENWEATHER_API_KEY},
    )
    main, wind = response['main'], response['wind']
    date = datetime.fromtimestamp(response['dt']).strftime("%a %d %b %Y, %H:%M:%S")
    sunrise = datetime.fromtimestamp(response['sys']['sunrise']).strftime("%H:%M")
    sunset = datetime.fromtimestamp(response['sys']['sunset']).strftime("%H:%M")
    post_to_printer(
        text=(
            f"Ciel: {response['weather'][0]['description']}\n"
            f"Température: {main['temp']}°c\n"
            f"Ressentie: {main['feels_like']}°c\n"
            f"Minimale: {main['temp_min']}°c\n"
            f"Maximale: {main['temp_max']}°c\n"
            f"Pression: {main['pressure']}hPa\n"
            f"Humidité: {main['humidity']}%\n"
            f"Visibilité: {response.get('visibility', '?')}m\n"
            f"Vent: {wind['speed']}m/s, {wind.get('deg', '?')}°\n"
            f"Nuages: {response['clouds']['all']}%\n"
            f"Levé: {sunrise}\n"
            f"Couché: {sunset}\n\n"
            f"Ville: {response['name']}\n"
            f"{date}"
        ),
        font="Lucida_Console_Regular.ttf",
        size=22,
        feed=100,
    )
    icon = requests.get(f"https://openweathermap.org/img/wn/{response['weather'][0]['icon']}@4x.png", timeout=30)
    icon.raise_for_status()
    post_to_printer(image=icon.content)


def print_web_page(url):
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "page.png"
        # wkhtmltoimage often exits with 1 on minor load errors while still rendering the page
        subprocess.run(
            ["wkhtmltoimage", "--quiet", "--width", "384", "--disable-local-file-access", url, str(output)],
            timeout=120,
        )
        if not output.is_file() or output.stat().st_size == 0:
            raise RuntimeError(f"wkhtmltoimage could not render {url}")
        post_to_printer(image=output.read_bytes())


def print_iss():
    astros = get_json("http://api.open-notify.org/astros.json")
    people = "".join(f'{d["name"]} ({d["craft"]})\n' for d in astros['people'])
    post_to_printer(text=f"There are currently {astros['number']} astronauts in orbit:\n{people}", size=24, feed=100)


def print_address(lat, lon):
    location = get_json(
        "https://nominatim.openstreetmap.org/reverse",
        params={"lat": lat, "lon": lon, "format": "json"},
    )['display_name']
    post_to_printer(text=location, size=24, feed=100)


def print_qr(code):
    """Print a plain QR code and its text, return a fancy one for Telegram."""
    qr = qrcode.QRCode(version=4, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(code)
    fancy = BytesIO()
    qr.make_image(
        image_factory=StyledPilImage,
        module_drawer=CircleModuleDrawer(),
        color_mask=SquareGradiantColorMask(),
    ).save(fancy)
    post_to_printer(image=paper_wallet.qr_png(code))
    post_to_printer(text=code, size=24, feed=100)
    return fancy.getvalue()


COINS = [
    ("bitcoin", "Bitcoin (BTC)"),
    ("ethereum", "Ethereum (ETH)"),
    ("basic-attention-token", "Basic Attention Token (BAT)"),
    ("solana", "Solana (SOL)"),
    ("cardano", "Cardano (ADA)"),
    ("terra-luna", "Terra-Luna (LUNA)"),
    ("avalanche-2", "Avalanche (AVAX)"),
    ("polkadot", "Polkadot (DOT)"),
    ("aave", "Aave (AAVE)"),
    ("swissborg", "SwissBorg (CHSB)"),
]


def print_crypto():
    prices = get_json(
        "https://api.coingecko.com/api/v3/simple/price",
        params={
            'ids': ",".join(coin for coin, _ in COINS),
            'vs_currencies': 'eur,usd',
            'include_last_updated_at': 'true',
        },
    )
    blocks = []
    for coin, label in COINS:
        if coin not in prices:  # delisted or renamed on CoinGecko
            logger.warning("CoinGecko has no price for %s", coin)
            continue
        price = prices[coin]
        time = datetime.fromtimestamp(price['last_updated_at']).strftime("%H:%M:%S")
        blocks.append(f"{label}:\n{price['eur']} EUR\n{price['usd']} USD\n{time}\n")
    separator = "-" * 20
    date = datetime.now().strftime("%d/%m/%y")
    text = f"Coingecko.com {date}\n\n{separator}\n" + f"{separator}\n".join(blocks) + separator
    post_to_printer(text=text, size=24, feed=100)


WALLETS = {
    "btc": (paper_wallet.btc_wallet, "https://mempool.space/address/{}", "mempool.space", "btc_logo.png"),
    "eth": (paper_wallet.eth_wallet, "https://etherscan.io/address/{}", "etherscan.io", "eth_logo.png"),
}


def print_paper_wallet(coin):
    generate, explorer_url, explorer, logo = WALLETS[coin]
    private_key, address = generate()

    def spaced(s):
        return " ".join(s[i:i + 30] for i in range(0, len(s), 30))

    separator = "-" * 30
    # Printed upside down: the last job comes out on top.
    for job in (
        {"text": "DO NOT LOSE OR SHARE THIS PRIVATE KEY !"},
        {"image": paper_wallet.qr_png(private_key)},
        {"text": spaced(private_key)},
        {"text": "PRIVATE KEY:"},
        {"text": separator, "feed": 100},
        {"image": paper_wallet.qr_png(explorer_url.format(address))},
        {"text": f"Balance & transactions: ({explorer})", "feed": 100},
        {"text": separator, "feed": 100},
        {"image": paper_wallet.qr_png(address)},
        {"text": spaced(address)},
        {"text": "PUBLIC KEY:", "feed": 100},
        {"image": (HERE / logo).read_bytes(), "feed": 100},
    ):
        post_to_printer(**job)


def openai_client():
    return OpenAI(api_key=OPENAI_API_KEY)


def print_gpt(prompt):
    response = openai_client().chat.completions.create(
        model=OPENAI_CHAT_MODEL,
        messages=[
            {"role": "system", "content": "I'm a kitty helpful assistant."},
            {"role": "user", "content": prompt},
        ],
    )
    post_to_printer(text=response.choices[0].message.content, font="VG5000-Regular_web.ttf", size=30, feed=100)


def print_dalle(prompt):
    response = openai_client().images.generate(model=OPENAI_IMAGE_MODEL, prompt=prompt, size="1024x1024")
    image = base64.b64decode(response.data[0].b64_json)
    post_to_printer(image=image, feed=100)
    return image


# --- Telegram handlers -------------------------------------------------------

async def start(update, context):
    play_sound("start")
    await update.message.reply_text(
        '🏁️ 😻 MeowwWelcome!\n\nYou can send /help to know what I can do\n\n'
        f'(chat id for ALERT_CHAT_IDS: {update.effective_chat.id})'
    )


async def help_command(update, context):
    play_sound("help")
    await update.message.reply_text(
        '📃️ Write me a message.\n\n'
        '🔤 /fonts - to see the fonts, /font [number] - to pick one.\n\n'
        '🪧 /banner [text] - to print it as big as possible.\n\n'
        '🖼️ 📷️ Send me a picture.\n\n'
        '💻️ Send me an URL to print web page.\n\n'
        '₿ /btc - to print a Bitcoin paper wallet.\n\n'
        'Ξ /eth - to print a Ethereum paper wallet.\n\n'
        '📉️📈️ /crypto - to print current prices.\n\n'
        '🚀️ /iss - to know peoples in space.\n\n'
        '🔳️ /qr [text] - to get & print QR-Code.\n\n'
        '🌤️ /meteo [city] - to print weather.\n\n'
        '🛬️🛫️ /weather [ICAO] - to print METAR weather.\n\n'
        '🗺️ /geo [45.12345 4.12345] - to print address.\n\n'
        '🤖️ /gpt [prompt] - to have a response from OpenAI GPT to the given prompt.\n\n'
        '🤖️ /dalle [prompt] - to have an image from OpenAI to the given prompt.\n\n'
        '⬆️ /feed - to roll out some paper.\n\n'
        'I take care of the 🖨️ 😽️'
    )


async def reboot(update, context):
    await update.message.reply_text('🔃 I reboot the system... 🐈')
    subprocess.run(["sudo", "reboot"])


async def shutdown(update, context):
    await update.message.reply_text('🔌 I shutdown the system... 😿')
    subprocess.run(["sudo", "halt"])


async def feed(update, context):
    await run_job(update, "⬆️ I roll out some paper... 😺️", "feed", lambda: post_to_printer(feed=100))


async def weather(update, context):
    icao = command_text(update).upper()
    if not re.fullmatch(r"[A-Z0-9]{3,4}", icao):
        await update.message.reply_text("Usage: /weather <ICAO>, e.g. /weather LFLL")
        return
    await run_job(update, '🛬️🛫️ I print the airport weather... 😺️', "weather", lambda: print_metar(icao))


async def meteo(update, context):
    city = command_text(update)
    if not city:
        await update.message.reply_text("Usage: /meteo <city>")
        return
    await run_job(update, '🌤️ I print the city weather... 😺️', "meteo", lambda: print_meteo(city))


async def text(update, context):
    message = update.message.text
    font = context.chat_data.get("font", MESSAGE_FONT)
    await run_job(
        update, "📃️ I print what you wrote... 😺️", "message",
        lambda: post_to_printer(text=message, font=font, size=26, feed=100),
    )


async def fonts(update, context):
    sheet = await asyncio.to_thread(font_sheet)
    # a document keeps every pixel: Telegram shrinks a tall photo until it is unreadable
    await update.message.reply_document(sheet, filename="fonts.png", caption="/font <number> to pick one")


async def font(update, context):
    args = command_text(update).split(None, 1)
    current = context.chat_data.get("font", MESSAGE_FONT)
    if not args:
        await update.message.reply_text(
            f"🔤 Current font: {font_label(current)}\n\n"
            "/fonts - to see them all, numbered.\n"
            "/font [number] - for your messages and banners.\n"
            "/font [number] [text] - to print once with it."
        )
        return
    chosen = pick_font(args[0])
    if chosen is None:
        await update.message.reply_text(f"Pick a font number from 1 to {len(font_files())}: /fonts")
        return
    if len(args) == 1:
        context.chat_data["font"] = chosen  # the file name: new fonts may shift the numbers
        await update.message.reply_text(f"🔤 Font set: {font_label(chosen)} 😺️")
        return
    message = args[1]
    await run_job(
        update, "📃️ I print it with this font... 😺️", "message",
        lambda: post_to_printer(text=message, font=chosen, size=26, feed=100),
    )


async def banner(update, context):
    message = command_text(update)
    if not message:
        await update.message.reply_text("Usage: /banner <text>")
        return
    font = context.chat_data.get("font", MESSAGE_FONT)
    await run_job(
        update, "🪧 I print it as big as I can... 😺️", "message",
        lambda: post_to_printer(text=message, font=font, size="fit", feed=100),
    )


async def image(update, context):
    file = await update.message.photo[-1].get_file()
    data = bytes(await file.download_as_bytearray())
    await run_job(update, "🖼️📷️ I print it right away... 😺️", "photo", lambda: post_to_printer(image=data))


async def url(update, context):
    link = URL_RE.search(update.message.text).group()
    await run_job(update, '💻️ I print this page right away... 😺️', "url", lambda: print_web_page(link))


async def iss(update, context):
    await run_job(update, '🚀️ I print astronauts names right away... 😺️', "iss", print_iss)


async def geo(update, context):
    try:
        lat, lon = (float(x) for x in re.split(r"[,\s]+", command_text(update)))
    except ValueError:
        await update.message.reply_text("Usage: /geo <latitude> <longitude>, e.g. /geo 45.12345 4.12345")
        return
    await run_job(update, '🗺️ I print the address right away... 😺️', "geo", lambda: print_address(lat, lon))


async def qr(update, context):
    code = command_text(update)
    if not code:
        await update.message.reply_text("Usage: /qr <text>")
        return
    await run_job(update, '🔳️ I print the QR-Code right away... 😺️', "qrcode", lambda: print_qr(code))


async def crypto(update, context):
    await run_job(
        update, '📉️📈️ I print current prices right away... 😺️', "btc", print_crypto,
        after='🚀️🌙️ TO THE MOON ! 😻️',
    )


async def btc(update, context):
    await run_job(
        update, 'I print the ₿ paper wallet right away... 😺️', "btc", lambda: print_paper_wallet("btc"),
        after='⚠️⚠️ DO NOT LOSE OR SHARE YOUR PRIVATE KEY ! ⚠️⚠️',
    )


async def eth(update, context):
    await run_job(
        update, 'I print the Ξ paper wallet right away... 😺️', "btc", lambda: print_paper_wallet("eth"),
        after='⚠️⚠️ DO NOT LOSE OR SHARE YOUR PRIVATE KEY ! ⚠️⚠️',
    )


async def gpt(update, context):
    prompt = command_text(update)
    if not prompt:
        await update.message.reply_text("Usage: /gpt <prompt>")
        return
    await run_job(update, '🤖️💬️ I print the response... 😺️', "message", lambda: print_gpt(prompt))


async def dalle(update, context):
    prompt = command_text(update)
    if not prompt:
        await update.message.reply_text("Usage: /dalle <prompt>")
        return
    await run_job(update, '🤖️🖼️ I print the image... 😺️', "photo", lambda: print_dalle(prompt))


async def unknown_command(update, context):
    await update.message.reply_text(FAILED)


async def refuse(update, context):
    user = update.effective_user
    if user is None:
        return
    logger.warning("Refused Telegram user %s", user.id)
    await update.message.reply_text(
        f"⛔️ Access denied. Your Telegram id is {user.id}: "
        "add it to ALLOWED_USER_IDS in app/config/config.ini, then restart the bot."
    )


async def error(update, context):
    """Log errors caused by updates."""
    logger.error("Error while handling an update", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(FAILED)


COMMANDS = {
    "start": start,
    "help": help_command,
    "feed": feed,
    "fonts": fonts,
    "font": font,
    "banner": banner,
    "reboot": reboot,
    "shutdown": shutdown,
    "weather": weather,
    "meteo": meteo,
    "iss": iss,
    "geo": geo,
    "qr": qr,
    "btc": btc,
    "eth": eth,
    "crypto": crypto,
    "gpt": gpt,
    "dalle": dalle,
}


def main():
    """Start the bot."""
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing in app/config/config.ini")
    if not ALLOWED_USER_IDS:
        logger.warning("ALLOWED_USER_IDS is empty: every request will be refused")
    persistence = PicklePersistence(HERE.parent / "config" / "bot_data.pickle")  # keeps each chat's /font
    application = Application.builder().token(TOKEN).persistence(persistence).build()
    for name, callback in COMMANDS.items():
        application.add_handler(CommandHandler(name, callback, filters=AUTHORIZED))
    application.add_handler(MessageHandler(AUTHORIZED & filters.COMMAND, unknown_command))
    application.add_handler(MessageHandler(AUTHORIZED & filters.Regex(URL_RE), url))
    application.add_handler(MessageHandler(AUTHORIZED & filters.TEXT, text))
    application.add_handler(MessageHandler(AUTHORIZED & filters.PHOTO, image))
    application.add_handler(MessageHandler(UNAUTHORIZED, refuse))
    application.add_error_handler(error)
    application.run_polling()


if __name__ == '__main__':
    main()
