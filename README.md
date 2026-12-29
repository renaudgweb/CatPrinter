<p align="center">
  <img src="catprinter.jpg" alt="Thermal Cat printer" width="400"/>
</p>

# CatPrinter
Driver, Telegram bot &amp; apps for the thermal "cat printer" (GT01, Bluetooth Low Energy).

- `print_server.py`: BLE driver + HTTP API on `localhost:5000` + raw PostScript printer on `localhost:9100`.
- `app/telegram_bot/bot.py`: Telegram bot printing messages, pictures, web pages, weather, QR codes, paper wallets...
- `app/monitor/cat_monitor.py`: printer alerts on Telegram (no paper, cover open, low battery, too hot,
  print server unreachable), with reminders while the problem lasts and a message once it is solved.


## Install

Raspberry Pi OS / Debian (Bookworm or newer, Python ≥ 3.11) with Bluetooth.

**You need API keys from: Telegram Bot, OpenWeather and OpenAI** (only the Telegram token is mandatory).

> `sudo ./install.sh`

- **[D]efault**: system packages, Python virtualenv (`.venv`), configuration (`app/config/config.ini`)
  and 3 systemd services started at boot: `catprinter-server`, `catprinter-bot`, `catprinter-monitor`.
- **[W]eb**: Apache + PHP page showing the services logs (`http://<pi-address>/catlog/`).
- **[S]tart** (optional): plays `Sound/start.wav` on the headphone jack at boot (`catprinter-sound` service).
  Turn it off with `sudo systemctl disable catprinter-sound`.

`wkhtmltopdf` (web pages printing) and `weather-util` (`/weather`) are optional. Debian 13 no longer ships
`wkhtmltopdf`: `install.sh` then installs its last upstream package (arm64 / amd64, checksum verified).

Services:

> `systemctl status catprinter-server catprinter-bot catprinter-monitor`

> `journalctl -u catprinter-bot -f`


## Configuration

`app/config/config.ini` (see `app/config/config.example.ini`, never committed). After a change:

> `sudo systemctl restart catprinter-bot catprinter-monitor`

- `ALLOWED_USER_IDS`: comma separated Telegram user ids allowed to use the bot. **Empty = nobody.**
  Send any message to your bot: it answers with your id, add it to this list.
- `ALERT_CHAT_IDS`: comma separated chat ids receiving the printer alerts, users or groups
  (`/start` in a chat shows its id; add the bot to a group first). **Empty = the `ALLOWED_USER_IDS` users.**
  Every recipient must have started a conversation with the bot. Check the setup with:

  > `.venv/bin/python app/monitor/cat_monitor.py --test`
- `OPENAI_CHAT_MODEL` / `OPENAI_IMAGE_MODEL`: models used by `/gpt` and `/dalle`.


## Upgrade from a previous version (cron + config.php)

```bash
cp app/config/config.ini ~/config.ini.bak
git checkout -- app/config && git pull
cp ~/config.ini.bak app/config/config.ini
```
Then add the new settings of `config.example.ini` to `config.ini` (`ALLOWED_USER_IDS`, `ALERT_CHAT_IDS`,
OpenAI models) and run `sudo ./install.sh` → **[D]efault** → keep the config:
the old cron lines are replaced by the systemd services.
If you had the startup sound, also run **[S]tart** again: `start_catprinterbot.sh` no longer exists.
Alerts no longer use Nextcloud Talk: `config.php` and any `[Nextcloud_Talk_api]` section can be deleted.


## HTTP API (localhost:5000)

Use `--form-string` for text: with `--form`, a text starting with `@` or `<` would be read from a file.

Send image:
> `curl -X POST -F image=@/home/your/path/catprinter/test.png -F feed=100 localhost:5000`

Send text (`font` is a font file of the `fonts/` folder, like `Peignot.ttf`):
> `curl -X POST --form-string 'text=Lorem ipsum.' -F font=Peignot.ttf -F size=48 -F feed=100 localhost:5000`

Banner: `size=fit` picks the biggest size at which the longest word still fits the paper:
> `curl -X POST --form-string 'text=Joyeux anniversaire' -F font=le-murmure.ttf -F size=fit -F feed=100 localhost:5000`

Feed paper (negative values retract it):
> `curl -X POST -F feed=100 localhost:5000`

Printer status:
> `curl localhost:5000`

Optional `energy` (1-65535, default 17500) sets the print darkness. Invalid values are refused with HTTP 400.

HTML to image:
> `wkhtmltoimage --width 384 https://example.com /home/your/path/catprinter/test.png`

> `wkhtmltoimage --width 384 --height 500 https://example.com /home/your/path/catprinter/test.png`


## Telegram bot

Send a message, a picture or a web page URL to print it. `/help` lists the commands:
`/feed`, `/fonts`, `/font <number> [text]`, `/banner <text>`, `/qr <text>`, `/meteo <city>`, `/weather <ICAO>`, `/geo <lat> <lon>`, `/iss`, `/crypto`,
`/btc`, `/eth` (paper wallets), `/gpt <prompt>`, `/dalle <prompt>`, `/reboot`, `/shutdown`.

`/fonts` sends a numbered sheet of every font (nothing is printed). `/font <number>` sets the font of your
messages and banners, kept across restarts in `app/config/bot_data.pickle`; `/font <number> <text>` prints
once with it. `/banner <text>` prints the text as big as the paper allows.

`/reboot` and `/shutdown` need passwordless `sudo` for the user running the services.

Paper wallets are generated in memory and never written to disk. The Bitcoin private key is printed
in WIF format (importable in Electrum, Bitcoin Core, Sparrow...).


## Other tools

- `app/message/message_cli.sh`, `app/web_print/web.sh`: interactive (whiptail) message / web page printing.
- `app/stream_data/std_in.py`, `app/stream_data/serial_usb.py`: print standard input / a USB serial port line by line.
- `app/meteo+/app.sh`: print `acars.txt`.

Run Python tools with the project virtualenv: `.venv/bin/python app/stream_data/std_in.py file.txt`.


## Troubleshooting (GT01)

**Long text lines print grey, short ones black**: the more black dots a row has, the more the head voltage drops.
Neither the energy nor the image threshold helps: slow down the BLE stream instead, `PacketDelay` in
`print_server.py` (even black seen at 0.06 s per packet with the rbaron/catprinter driver), then
`sudo systemctl restart catprinter-server`.

**Energy test**: one ticket per value, compare them on paper:
> `for e in 8192 24576 40960 65535; do curl -X POST --form-string "text=ENERGY $e ████████" -F energy=$e -F size=22 -F feed=50 localhost:5000; done`

**Only a ghost print, even a full black block, whatever the energy** (seen on 2026-09-09):
- paper: thermal side up (a lighter flame blackens it);
- battery: USB charging is slow and the head draws on the battery while printing, charge it fully;
- thermal protection: let it cool down after a dozen prints;
- dirty head: clean it with a cotton swab and isopropyl alcohol.


## Tests

> `.venv/bin/python -m unittest discover tests -v`


### Credits
[amber-sixel gb01print](https://github.com/amber-sixel/gb01print)

[xssfox print_server](https://gist.github.com/xssfox/b911e0781a763d258d21262c5fdd2dec)
