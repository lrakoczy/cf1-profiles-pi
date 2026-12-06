# CF1 Profiles for Raspberry Pi

Switches a CYCplus F1 smart fan between riders: it pairs the rider's heart-rate strap and sets the rider's power and heart-rate ranges, the way the CYCplus app would. It runs as a Linux service with a web page on a Raspberry Pi left on near the trainer (tested on a Pi 3 Model B with Raspberry Pi OS Lite 64-bit, Trixie).

Python 3.9+, with [bleak](https://github.com/hbldh/bleak) on BlueZ for Bluetooth and [aiohttp](https://docs.aiohttp.org/) for the web page. The fan's Bluetooth protocol is described in [docs/PROTOCOL.md](docs/PROTOCOL.md), with captures of the CYCplus app's traffic in [docs/captures/](docs/captures/).

It is the Raspberry Pi counterpart of [CF1 Profiles for macOS](https://github.com/lrakoczy/cf1-profiles), a menu bar app with the same logic. The two projects share no code.

What it does:

- **Detect rider now** (and the automatic switch) keeps a strap the fan is connected to. Otherwise it searches and pairs the strap of a known rider that is transmitting, then sets the rider's power and heart-rate ranges.
- **Switch to …** pairs that rider's strap even when another strap is connected. The fan accepts only a strap it can hear, so the strap must be worn; otherwise the previous strap is restored.
- **Find straps** lists the straps the fan hears. It drops the fan's current strap for about 15 s.
- **Switch automatically** checks the fan when a known strap is put on or taken off and when the fan is turned on. With it off, turning the fan on only reads which rider is set.

Profiles are stored as JSON with the keys `id`, `name`, `antID`, `powerMin`, `powerMax`, `hrMin` and `hrMax` (the same as the macOS app's).

## Web page

`http://rpi.local:8080` from any phone or computer on the home network. There is no login: keep the port off the internet.

The page shows whether the fan is on, which rider is set on it and whether the ranges match, the straps the Pi hears, and the rider editor. It is in Polish or English, following the browser's language.

JSON API, for scripts and shortcuts:

| | |
|---|---|
| `GET /api/state` | fan, last check, straps heard, profiles, settings |
| `POST /api/detect` | automatic switch now |
| `POST /api/switch/{profile id}` | switch to that rider |
| `POST /api/scan` | straps the fan hears (waits for the result, up to 90 s) |
| `PUT /api/profiles` | replace the riders (JSON list) |
| `PUT /api/settings` | `{"autoSwitch": true}` |

`sudo systemctl kill -s USR1 cf1-profiles` also runs the automatic switch.

## Installing

On the Pi (Raspberry Pi OS with Bluetooth on; the user must be in the `bluetooth` group):

```bash
sudo apt install -y python3-venv
git clone https://github.com/lrakoczy/cf1-profiles-pi.git
cd cf1-profiles-pi
sudo sh deploy/install.sh
```

`install.sh` copies the code to `/opt/cf1-profiles`, makes a venv there, installs `requirements.txt`, and installs and starts the `cf1-profiles` systemd service (it runs as `lukasz`; set `SERVICE_USER=…` for another user). Run it again after `git pull` to update. Riders and settings are kept in `/var/lib/cf1-profiles/state.json`, which an update leaves alone.

Logs:

```bash
journalctl -u cf1-profiles -f
```

The Pi should stand near the trainer. Its radio is weak:

- A strap heard at about -90 dBm comes and goes, which looks like it being put on and taken off. With *Switch automatically* on, each of those starts a check of the fan.
- At about -80 dBm, a third or more of the connections to the fan fail at once (Bluetooth reason 0x3e, "Connection Failed to be Established"). The service tries again until a session's 45 s connect window runs out. Turning the Pi's Wi-Fi off (it shares the chip with Bluetooth) helped a little in a short test; distance matters more.
- After a disconnect, the fan takes a while to accept a new connection. The service waits until it advertises again before reconnecting.

### Alongside the macOS app

The Pi and Macs running the macOS app can all run at once: the fan accepts one connection at a time, and whoever comes second finds the strap already connected. Each event then occupies the fan once per controller, though. Once the Pi works, turn off *Switch Automatically* on the Macs, or quit the app.

## Development

```bash
python3 -m unittest discover -s tests
```

The tests run the session and controller against a simulated fan (no Bluetooth needed); GitHub Actions runs them on every push. `python3 -m cf1pi.app` runs the service in the foreground (`CF1_STATE`, `CF1_PORT` and `CF1_LOG` set the state file, the port and the log level).

```
cf1pi/
  protocol.py     frames, checksum, decoding the fan's messages
  session.py      one connect → read → search → pair → ranges → disconnect run
  controller.py   one session at a time, retries, merged requests, strap and fan triggers
  presence.py     which straps are transmitting, whether the fan is on
  ble.py          bleak: listening to advertisements, the fan's Nordic UART connection
  profiles.py     riders and settings in a JSON file
  web.py          web page and JSON API
  app.py          service entry point
  static/         the web page
deploy/           systemd unit and install script
tests/            logic tests against a simulated fan
docs/             the fan's protocol and captures of the CYCplus app
```

## License

Public domain ([The Unlicense](LICENSE)).
