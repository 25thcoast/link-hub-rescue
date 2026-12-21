# How LINK Hub Rescue works (byte level)

This page is for reviewers. Labels: **EVIDENCED** means the exact bytes were seen on real hardware (a cited capture or run). **INFERRED** means reasoning only. **UNVERIFIED** means not evidenced; the program refuses to do it.

## Verification status

| Route | What has been verified | On real hardware? |
|---|---|---|
| **3.x (old layout)**: azurionte's 6-byte patched 3.4.587 through the primary loader 0.3.12, factory reset, official 3.4.587 back | The same frames and the same patched image (SHA-512 `YZMNhx…`) were run on real hubs by azurionte (corsair-link-recovery, 2026-11-05), by PFalko (issue #1, 2026-12-09) and by the author of this program (2026-12-20, starting from 3.2.571) | **Yes**: three hubs, all 3.x / primary 0.3.12 / hardware revision 1 |
| **4.x (new layout)**: fail-safe 4.1.656 (10 patches) through the secondary loader 1.2.27, factory reset, official 4.1.656 back | The fail-safe image: CRC reproduction, disassembly of every patch, and unicorn emulation of the hub's real store / file / list code (9 corrupt-list cases boot on the fail-safe image, the reset formats the store, the official image then boots cleanly). The transfer frames: the azurionte kit wrote the **official** 4.1.656 through the secondary loader with exactly these frames and APPLY was acknowledged (`evidence/Contraste-escritura-Corsair-4.1.656.txt`). An independent review of the 4.x patch set has not been done yet | **No**: this program has not yet run the 4.x route on a real hub. The fail-safe 4.x image has never been flashed |

What the emulation did **not** cover (4.x): the flash driver, RTOS timing, the LINK device bus, USB, the start-up data copy, stored files other than the device list (cooling, lighting, config).

## Transport

- Interface: USB `1B1C:0C3F`, HID usage page `FF42`, usage `0001`. Same interface in the application and in both loaders.
- Report length (read with `HidP_GetCaps`): **513** in the application, **129** in either loader. Every write is the full report length; a short write aborts.
- Out frame: `[0]=00 report id, [1]=00, [2]=01 device, [3]=command, [4..]=arguments`, zero padded.
- In (Windows strips the report id): `[0]=00 [1]=busy [2]=command echo [3]=status [4..]=payload`. The program aligns by **length** (never by the echo byte, because status can equal the command, e.g. SET refused with `01`), then requires busy `00`, echo = command and an allowed status. Anything else stops.
- Status codes: `00` ok, `01` invalid argument, `02` end of data, `03` invalid state, `04` not supported, `05` property not supported, `07` hardware error, `0A` invalid firmware file.

## Stage 0: diagnosis (read-only)

Application mode only:

```
02 11 00 | 02 12 00          GET VID, PID            -> 1C 1B / 3F 0C
02 13 00                     GET application          -> 03 02 3B 02 (3.2.571), 03 04 4B 02 (3.4.587), 04 01 90 02 (4.1.656)
02 14 00                     GET primary loader       -> 00 03 0C 00 (0.3.12) required
02 0A 01                     GET secondary loader     -> status 05 = none (3.x layout); 01 02 1B 00 = 1.2.27 (4.x layout)
02 03 00                     GET operating mode       -> 1 or 2
02 65 00 | 02 36 00 | 02 3D 00 | 02 3E 00             exceptional state, children bitmap, storage (recorded only)
05 01 01                     UNBIND buffer 1
0D 01 27 00                  OPEN resource 0x27 (start-up log ring) on buffer 1
08 01        (<= 64 times)   READ buffer 1; ASCII from payload offset 0; ends on status 02 or an all-zero payload
05 01 01                     UNBIND buffer 1
02 03 00                     GET mode again (must be unchanged)
```

On a hub in a loader (129-byte reports) only `GET 0003` (and, in the primary loader, `GET 0011 / 0012 / 0014`; in the secondary loader `GET 0011 / 0012`) is sent. **OPEN is never sent during diagnosis in a loader**, because opening the firmware file there can erase the application.

The verdict uses only the most recent boot in the log (text after the last `Start watchdog task`):

| Verdict | Condition | Writes allowed |
|---|---|---|
| repairable | supported layout (below) **and** `State FAULT entered, reason -18 (FAILED_TO_READ_EXPECTED_DEVICES)` | yes, after confirmation |
| healthy | `State POWER_UP to SELF_OPERATION` | no |
| other problem | any other FAULT reason, unexpected mode, identity mismatch | no |
| inconclusive | only `-122 ILLEGAL_STATE` lines (ring overwritten) or no start-up lines | no |
| unsupported | anything outside the supported combinations | no |

Supported combinations (anything else is refused):

| Layout | Application | Primary | Secondary | Hardware revision in the log |
|---|---|---|---|---|
| 3.x | 3.2.571 or 3.4.587 | 0.3.12 | none (status 05) | 1 or not shown |
| 4.x | 4.1.656 | 0.3.12 | 1.2.27 | 1 or not shown |

## Firmware

Downloaded at run time from Corsair's public CDN (never bundled):

| Layout | Package | Entry | Size | Official SHA-512 (base64) | Internal CRC @0x200 | Transport CRC |
|---|---|---|---|---|---|---|
| 3.x | `https://www3.corsair.com/software/CUE_V5/public/fw/LINKSYSTEMHUB.zip` | `KellyCC_App_v3.4.587.bin` | 225 800 | `G/U/4fAaDzd8YW/BVDZ04c+4ZETy3Diz59gZEauhAsM4ibAVTcnBEca9v4aayFEt9fg2PRHdAgcnreC4tceP2g==` | `F0F1F2EC` | `3A1A3CA5` |
| 4.x | `https://www3.corsair.com/software/CUE_V5/public/fw/LINKSYSTEMHUB_App.zip` | `KellyCC_App_v4.1.656.bin` | 255 444 | `J16cA4r+ZfSXYdo318JihwYVCaFtdtPCRzQsNxFQGFgo0te5tIBa226xvzm1OFQGVyMYAV7k43eFtGji1btssQ==` | `F55EE560` | `57C004CA` |

The **image** is pinned, not the zip: Corsair re-published `LINKSYSTEMHUB.zip` on 2026-11-27 with a byte-identical `.bin`, so the zip no longer matches the server index checksum.

CRC-32/MPEG-2: init `FFFFFFFF`, polynomial `04C11DB7`, not reflected, no final xor. The internal CRC covers `[0, 0x200) + [0x204, end)` and is stored little-endian at `0x200`; the transport CRC covers the whole file and is sent in APPLY.

### Repair images (built in memory, never saved)

| Layout | Changes | Internal CRC | Transport CRC | SHA-512 (base64) | Bytes differing |
|---|---|---|---|---|---|
| 3.x | file offset `0xD796`: `01 F0 49 FC 00 28` (BL 0x1B02C; CMP r0,#0) -> `00 23 03 70 00 20` (MOVS r3,#0; STRB r3,[r0]; MOVS r0,#0) | `54644B7E` | `83B8A99F` | `YZMNhxMz3j5rmFpkY3fhlpTpR1RjT5zGFTAKQb3e7b8omQLgNNgMPjeOnlnhXytE4WIGrlz49FsWEu2LNg1qSQ==` | 9 |
| 4.x | 10 patches P1a-f, P2, P3a-c (below); optional P4 is **not** applied | `7A94CB34` | `2B07707B` | `+MoZacRbCYcBcO0A5fNmoEoeaCc6k/6ukH8JFUwvK5wPjKTc3L0D5gdmfRVhoLFZtTqRVnEXCMyua2yHDbWUFQ==` | 53 |

4.x patches (address = file offset + 0x18000):

| Id | Address | Before | After | Effect |
|---|---|---|---|---|
| P1a | 0x2B380 | `002808bf6ff007042046` | `14b10098002404700020` | any error reading the saved device list (file 0x36) returns an empty list instead of an error |
| P1b | 0x2B39A | `6ff00204` | `002400bf` | file missing and not creatable -> 0 |
| P1c | 0x2B3BC | `6ff00304` | `002400bf` | file not openable -> 0 |
| P1d | 0x2B3B6 | `6ff00404` | `002400bf` | file shorter than its header -> 0 |
| P1e | 0x2B3D8 | `6ff00604` | `002400bf` | header read short -> 0 |
| P1f | 0x2B3F0 | `6ff04704` | `002400bf` | bad header magic -> 0 |
| P2 | 0x29A98 | `40f0c580` | `aff30080` | a failed rewrite of the list no longer latches FAULT (-25) |
| P3a | 0x2C7D0 | `0aa801f0cdf80028` | `00238df8d832d2e7` | the factory reset no longer aborts on a bad list; it formats the store |
| P3b | 0x2C75A | `6ff00205` | `14e000bf` | reset: missing list file -> format |
| P3c | 0x2C7BA | `6ff00305` | `e4e700bf` | reset: unopenable list file -> format |

Every "before" is checked, the result must reproduce all pins above, and the bytes differing from the official image must be exactly the patch sites plus the CRC field. Any mismatch stops before USB is touched.

## Stages 1-4 (the guided repair)

Before stage 1: rivals closed (process list, fails closed), Corsair's `Global\CorsairLinkReadWriteGuardMutex` held for the whole run, exactly one `0C3F` interface on USB with the selected serial, and a fresh stage 0 that is still "repairable" for the same layout.

### Stage 1: enter the loader (application, 513 bytes)

```
3.x: 01 03 00 03 00 00   SET OperatingMode = 3 -> primary loader      (EVIDENCED: kit + author)
4.x: 01 03 00 09 00 00   SET OperatingMode = 9 -> secondary loader    (EVIDENCED: kit, INFORME-ES §4; iCUE log 2026-12-15)
```

A status reply (`07`, `03`, `01`, ...) means the hub refuses: stop, nothing written. Otherwise wait up to 20 s for one 129-byte interface, then `GET 0011`, `GET 0012`, `GET 0003` (must be 3 resp. 9), and in the primary loader `GET 0014` (must be 0.3.12). Mode 8 (primary loader on a 4.x hub) is **never** sent.

### Stage 2 and stage 4 flash (loader, 129 bytes)

```
0D 01 03 00                         OPEN file 0x03 (application slot) on buffer 1   (MAY ERASE THE APPLICATION)
09 01                               CHECK buffer 1
06 01 <len LE32> <first 120 bytes>  WRITE_BEGIN       3.x len 08 72 03 00, 4.x len D4 E5 03 00
   wait 1 s
07 01 <next 124 bytes>              WRITE x 1820 (3.x) / x 2060 (4.x, last carries 8 bytes); every reply checked
05 01 01                            UNBIND
   wait 0.5 s
16 00 01 03 00 01 01 <crc LE32>     APPLY_FIRMWARE_EXTENDED, 8 s timeout
                                     3.x repair 9F A9 B8 83, 3.x official A5 3C 1A 3A
                                     4.x repair 7B 70 07 2B, 4.x official CA 04 C0 57
```

Then the hub restarts into the new application by itself (wait up to 60 s, then 9 s for start-up).

- The 3.x frames: EVIDENCED (kit `Retroceso-primario-Corsair-3.4.587.txt`, 1821 packets, APPLY `16-00`; the author's run).
- The 4.x frames: EVIDENCED for the official image only (kit `Contraste-escritura-Corsair-4.1.656.txt`: secondary loader reports mode 09, CHECK reply `00-0D-00-34-06`, 2061 packets, APPLY `16-00`).
- iCUE's own updater uses ApplyFirmware `0x10` with a body whose field meanings are only INFERRED from a decompile. **This program does not send `0x10`**; it uses `0x16` exactly as the kit did.
- **UNVERIFIED, so refused:** OPEN of any file other than `0x03` in a loader (file `0x04` is a bootloader), SET or RESET in a loader, GET `0014` / `010A` in the secondary loader, APPLY with any CRC other than the step's pinned one, and writing in the **primary** loader of a hub whose layout this program did not record itself (on a 4.x hub that would overwrite the secondary loader at 0xC000).

If any reply in the flash is unexpected: UNBIND, stop, "do NOT power off", and offer **Restore official firmware now**, which repeats the flash with the official image from the loader the hub is in.

### Boot check (application, 513 bytes)

`GET 0013` must equal the flashed version, then the stage-0 log read. Continue only on `State POWER_UP to SELF_OPERATION`. If the log says `Detected 0 devices`, the reset is skipped and the official image restored, because with no LINK device attached the device list is not rebuilt (azurionte addendum; emulation for 3.x).

### Stage 3: factory reset (application, 513 bytes)

```
01 03 00 02 00 00     SET host mode 2   (refused -> no reset, go to stage 4)
02 03 00              GET mode == 2
0F                    RESET_TO_DEFAULTS with NO arguments, 8 s timeout   (EVIDENCED: kit CorsairHubReset.cs, reply 0F-00)
   new handle after 2 s
01 03 00 01 00 00     SET self-operated mode 1
02 03 00              GET mode == 1
```

`0F 02 00 00` (with an argument) is a different command and is blocked by the allow-list.

### Stage 4: official firmware back

Stage 1 again (SET 3 / SET 9, application version must equal the repair image's version), the flash above with the **official** image, the boot check, then a host-mode test: `SET 2` -> `GET 3 == 2` -> `SET 1` -> `GET 3 == 1`. Recovered = official firmware boots to SELF_OPERATION and accepts host mode.

## Safety allow-list (`hubrescue/protocol.py: Policy`)

Every frame is checked before it reaches USB. Application: GET of the ten listed properties, UNBIND `01 01`, OPEN only `01 27 00`, READ `01`, SET only OperatingMode with the step's modes, RESET only with no arguments and only in the reset step. Loader: GET of the evidenced properties, and only during a flash step: OPEN `01 03 00`, CHECK `01`, WRITE_BEGIN with the pinned length, WRITE, UNBIND `01 01`, APPLY with the pinned CRC. Everything else raises before sending.

## Files written

- `LINK-Hub-Rescue-data\logs\session-*.log`: every frame out and in (trailing zeros trimmed, original length shown), every decision.
- `LINK-Hub-Rescue-data\firmware\`: the verified official images.
- `LINK-Hub-Rescue-data\journal.json`: the last step started (used after a crash, and to allow a primary-loader restore only for a hub this program put there).
