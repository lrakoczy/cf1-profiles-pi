# CYCplus F1 Bluetooth protocol

Reverse engineered from the CYCplus app (macOS version) with Apple PacketLogger. Nothing here is documented by CYCplus; it may change with a fan firmware update.

The fan's traffic from both captures is in [`docs/captures/`](captures/): `cycplus-hr-switching.txt` (switching the HR strap) and `cycplus-ranges.txt` (changing the power and heart rate ranges). The raw `.pklg` files stay out of the repository, because PacketLogger records all Bluetooth traffic of the Mac, other devices included. The parser that dumped them (`tools/pklg_att.py`) is part of the [macOS project](https://github.com/lrakoczy/cf1-profiles).

## Connection

- The fan advertises as `F1_xxxx` (here `F1_E2C6`), with the 16-bit service UUID `0x0001` in the advertisement. It advertises only while it is on and nothing is connected to it.
- It accepts **one** Bluetooth connection at a time: while the CYCplus app (phone, tablet or Mac) is connected, nobody else can connect.
- Heart rate straps and other sensors connect to the fan over **ANT+** only. Bluetooth is only for the app.
- Service: Nordic UART Service `6E400001-B5A3-F393-E0A9-E50E24DCCA9E`
  - `6E400002-…` app → fan, Write Without Response (handle 0x0010 in the capture)
  - `6E400003-…` fan → app, Notify (handle 0x0012, CCCD 0x0013)
- Other services: Generic Access, Generic Attribute, Device Information (`180A`), `FE59` (Nordic DFU).
- As soon as notifications are enabled, the fan sends its settings block and the state of each sensor without being asked.

## Frame

```
header | len | cmd | seq | data[len] | checksum (2 bytes, big-endian)
```

| Field | Meaning |
|---|---|
| header | `55 A5` app → fan, `AA 5A` fan → app |
| len | number of data bytes (without `cmd` and `seq`) |
| cmd | command |
| seq | sender's frame counter, starting at 1; each side counts separately |
| checksum | `~(len + cmd + seq + sum(data)) & 0xFFFF` |

Every frame is acknowledged by the other side with `cmd = 0xFF`, `len = 0` and the `seq` of the frame being acknowledged. Example: the app acknowledges fan frame 5 with `55 A5 00 FF 05 FE FB`.

## ANT+ device numbers

Three bytes, little-endian. The CYCplus app shows them as `ANT-204518`.

| Strap | Decimal | Bytes |
|---|---|---|
| Łukasz | 204518 = 0x031EE6 | `E6 1E 03` |
| wife | 227435 = 0x03786B | `6B 78 03` |

## App → fan

| cmd | data | Meaning |
|---|---|---|
| `0x09` | `02` | search for sensors of type `02` (heart rate). The fan drops its current HR strap while searching |
| `0x07` | `00 <id: 3 B> 00` | pair the HR strap with this ANT+ ID. The meaning of the two `00` bytes is unknown; they are sent as the app sends them |
| `0x04` | `<max: 2 B> <min: 2 B>` | set the power range, watts, little-endian. The app sends both values even when only one changes |
| `0x03` | `<max: 1 B> <min: 1 B>` | set the heart rate range, bpm |
| `0xFF` | – | acknowledgement |

## Fan → app

| cmd | data | Meaning |
|---|---|---|
| `0x10` | 18 bytes | settings block, sent on connect (see below) |
| `0x06` | `<type> 00 <state> <id: 3 B>` | sensor state. Type `02` = heart rate; state `00` = not connected / connecting, `01` = connected |
| `0x07` | `<type> 00 <id: 3 B> <rssi>` | sensor found while searching; RSSI is a signed byte (`0xC9` = −55 dBm) |
| `0x0A` | `02 01` | result of pairing the HR strap (`01` = accepted, `00` = rejected). The fan rejects a strap it does not hear: on 6 Dec 2026, pairing 204518 and 227435 while neither was worn (the search had found nothing) was answered with `02 00` about 1 s later. |
| `0x04` | `<max: 2 B> <min: 2 B>` | the power range now in effect, sent after `0x04` from the app |
| `0x03` | `<max: 1 B> <min: 1 B>` | the heart rate range now in effect, sent after `0x03` from the app |
| `0x13` | `00 01` | unknown, sent on connect |
| `0xFF` | – | acknowledgement |

`0x06` is also sent for other sensor types (`00`, `03`), which the app ignores.

### Settings block (`0x10`)

Captured with a 200–370 W power range and a 135–165 bpm heart rate range:

```
C8 77 64 04 14 64 00 A5 87 72 01 C8 00 14 28 3C 50 64
                     │  │  └─┬─┘ └─┬─┘
                     │  │  power max 370 W, power min 200 W (2 B each, little-endian)
                     │  HR min 135 bpm
                     HR max 165 bpm
```

| Bytes | Meaning |
|---|---|
| 7 | HR range maximum (bpm) |
| 8 | HR range minimum (bpm) |
| 9–10 | power range maximum (W, little-endian) |
| 11–12 | power range minimum (W, little-endian) |

Bytes 7–12 have exactly the layout of the `0x03` and `0x04` commands, and the ranges were confirmed by changing them (`docs/captures/cycplus-ranges.txt`). The rest is unknown; `14 28 3C 50 64` look like 20/40/60/80/100 % speed steps.

## Switching the HR strap, as the app does it

Captured on 6 Dec 2026, 11:17 (`docs/captures/cycplus-hr-switching.txt`):

```
11:17:14  app  55 A5 01 09 01 02 FF F2            search for HR straps
11:17:15  fan  AA 5A 00 FF 01 FE FF               ack
11:17:17  fan  AA 5A 06 07 07 02 00 E6 1E 03 C9…  found 204518, −55 dBm
11:17:20  fan  AA 5A 06 06 08 02 00 00 E6 1E 03…  HR 204518 not connected (search dropped it)
11:17:27  fan  AA 5A 06 07 09 02 00 6B 78 03 D3…  found 227435, −45 dBm
11:17:30  app  55 A5 05 07 02 00 6B 78 03 00 FF 0B  pair 227435
11:17:31  fan  AA 5A 02 0A 0A 02 01 FF E6         pairing accepted
11:17:31  fan  AA 5A 06 06 0B 02 00 00 6B 78 03…  HR 227435 connecting
11:17:33  fan  AA 5A 06 06 0C 02 00 01 6B 78 03…  HR 227435 connected
```

(The app's acknowledgements are left out.)

## Changing the ranges, as the app does it

Captured on 6 Dec 2026, 11:52 (`docs/captures/cycplus-ranges.txt`). The fan acknowledges each command and then reports the range now in effect:

```
11:52:34  app  55 A5 04 04 01 72 01 64 00 FF 1F   power max 370, min 100
11:52:35  fan  AA 5A 04 04 06 72 01 64 00 FF 1A   power range now 100–370
11:52:43  app  55 A5 04 04 02 C8 00 64 00 FE C9   power 100–200
11:52:52  app  55 A5 04 04 03 C8 00 C8 00 FE 64   power 200–200
11:53:01  app  55 A5 04 04 04 72 01 C8 00 FE B8   power 200–370
11:53:10  app  55 A5 02 03 05 A5 8C FE C4         HR max 165, min 140
11:53:11  fan  AA 5A 02 03 0A A5 8C FE BF         HR range now 140–165
11:53:18  app  55 A5 02 03 06 AA 8C FE BE         HR 140–170
11:53:29  app  55 A5 02 03 07 AA 87 FE C2         HR 135–170
11:53:37  app  55 A5 02 03 08 8C 87 FE DF         HR 135–140
```

(The fan's acknowledgements and the other range reports are left out.)

CF1 Profiles sends a range only when the fan's settings block shows a different one, and waits up to 3 s for the fan to report it back.

## Not decoded yet

- The two `00` bytes around the ANT+ ID in the pair command.
- The rest of the settings block, `0x13` and the sensor types `00` and `03`.
