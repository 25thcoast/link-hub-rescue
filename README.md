# LINK Hub Rescue

> **Flashing firmware can permanently damage a hub. Use at your own risk. Not affiliated with Corsair.**

A small Windows program that finds Corsair iCUE LINK System Hubs (USB `1B1C:0C3F`), tells you whether a hub has one specific, known fault, and if it does, repairs it with a guided, step-by-step flow.

![Main window](docs/screenshot-main.png)
*The main window in simulation mode (`--simulate`): a simulated hub with the known fault.*

## Is this your problem?

Search terms people use for it: *bricked iCUE LINK System Hub*, *iCUE hub not detected*, *iCUE LINK hub stuck in standalone mode*, *iCUE LINK hub HardwareError 7*, *CL-9011110 not working*, *"Cco set host controled -122"*, *"FAILED_TO_READ_EXPECTED_DEVICES"*, *iCUE LINK hub factory reset fails*, *iCUE LINK hub firmware update fails*.

If iCUE shows the hub as "Standalone" or keeps saying it cannot take control, and the fans and pump only run at their defaults, read on: the diagnosis below is read-only and tells you in a minute whether this is the fault.

## What it fixes

One fault only: the hub fails during its own start-up with

```
State FAULT entered, reason -18 (FAILED_TO_READ_EXPECTED_DEVICES)
```

You usually notice it as:
- iCUE (or SignalRGB, OpenRGB, ...) cannot take control of the hub: `SetProperty OperatingMode: HardwareError (7)` every few seconds;
- the hub stays in "standalone" mode, fans and pump on their defaults, no lighting control;
- iCUE's factory reset and firmware update do not help.

The cause is a corrupted list of "expected devices" stored inside the hub. Re-flashing the normal firmware does not clear it, and the hub refuses the factory reset while it is in the fault state. The program reads the hub's own start-up log first and only offers a repair if that log shows exactly this fault.

Supported hubs (anything else is refused):

| Hub firmware | Bootloaders |
|---|---|
| 3.2.571 or 3.4.587 (older hubs) | primary 0.3.12, no secondary |
| 4.1.656 (current) | primary 0.3.12 + secondary 1.2.27 |

## What it does NOT fix

- Any other fault reason, or a hub that starts up normally but misbehaves.
- Hubs with other firmware or bootloader versions.
- Dead hardware, damaged cables, missing SATA power, broken fans or pumps.
- LINK fans, pumps or AIOs themselves (it never writes to them).
- Problems caused by two programs fighting over the hub (close one of them instead).

For all of these the program shows "this program does not fix that; contact Corsair" and writes nothing.

## How it works

1. **Diagnose (read-only).** Reads the hub's versions and its start-up log. Nothing is written.
2. **Repair** (only if the log shows fault -18), one guided flow, about 2 minutes:
   1. asks the hub to enter its own loader (the part of the hub that installs firmware);
   2. writes a temporary repair firmware: Corsair's official firmware with a few bytes changed so that a broken device list no longer stops the start-up;
   3. checks that the hub now starts up normally;
   4. resets the hub's stored settings to factory defaults (this wipes the broken list);
   5. writes Corsair's **official, unmodified** firmware back and checks that the hub starts up and accepts software control.

The firmware is **not** included in this program. It is downloaded from Corsair's own public server when you click "Download from Corsair" (or you pick the file if you already have it), and it is accepted only if its SHA-512 checksum matches Corsair's official file exactly. The temporary repair image is built in memory and must reproduce published checksums byte for byte.

Byte-level details, the verification status of each route and the evidence: [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md).

## Risks

- **Flashing firmware can permanently damage a hub.** If power or USB is lost while firmware is being written, the hub can be left without working firmware. The program never writes the hub's bootloaders, so in the normal failure case the hub waits in its loader and "Restore official firmware now" writes the official firmware again. That is the expected behaviour, not a guarantee.
- **Cooling:** while firmware is written (about 20 s, twice), the fans and pump on that hub may pause. If the hub runs your CPU cooler, keep the PC idle (no games, no renders) during the repair.
- Your hub's stored lighting and cooling settings are reset to factory defaults.
- Using this program may void your warranty. If your hub is under warranty, an RMA through Corsair is the zero-risk option.

## Before you start

- Close Prism, iCUE, SignalRGB, OpenRGB, HWiNFO, FanControl, Nexus and ASUS Armoury Crate / LightingService, and stop Corsair services. The program checks this and refuses to start otherwise.
- Make sure the hub has its SATA (or Molex) power cable connected, not only USB.
- **Attach at least one LINK fan or pump to the hub you are repairing.** Without a device, the hub cannot rebuild its device list and the repair will not finish (the program detects this, restores the official firmware and tells you).
- If you have more than one LINK hub: unplug the **USB** lead of the others for the repair (keep their SATA power so their fans keep running). The program refuses to repair while two hubs are on USB, because a hub in its loader cannot be told apart from another one.

### How to attach a fan

LINK devices connect with the short LINK cable (the flat cable with identical plugs at both ends). Plug one end into port A or B of the hub and the other end into any LINK fan, the pump, or the first fan of an existing chain. One working LINK device is enough. Power the PC off at the PSU before you change cables.

## Using it

1. Download `LINK-Hub-Rescue.exe` from the Releases page (or build it, below) and run it. Windows SmartScreen may warn about an unsigned program.
2. The list shows every hub with its serial, firmware, loader versions, mode and verdict. Select the hub.
3. Click **Diagnose (read-only)**.
4. If the verdict is "FAULT -18: repairable": click **Download from Corsair**, then **Repair…**, tick every box, type the phrase shown, and click Start. Do not switch anything off until it says finished.
5. Afterwards: shut down, switch the PSU off for 10 s, start again, and check fans, pump and lighting before trusting the hub with cooling.

![Repair dialog](docs/screenshot-repair.png)
*The main window in simulation mode (`--simulate`): a simulated hub with the known fault.*

**Save report…** writes the full log (every byte sent and received) to a text file you can send to the maintainer.

## Troubleshooting

| What you see | What to do |
|---|---|
| "close these programs first: …" | Close them (also from the tray), stop Corsair services in services.msc, click Refresh. |
| Verdict "inconclusive" | The hub's start-up lines were overwritten by software retrying. Shut down, PSU off 10 s, start Windows **without** iCUE/SignalRGB/OpenRGB starting, and Diagnose within 3 minutes. |
| Verdict "other problem" or "unsupported" | This program cannot help. Contact Corsair. Nothing was written. |
| "the hub refused to enter its loader" | Nothing was written. The USB repair route is closed for this hub: contact Corsair. |
| "The firmware write stopped" | **Do not switch off or unplug anything.** Click Refresh; the hub shows "in its loader". Click **Restore official firmware now**. |
| "NOT recovered … no LINK device was attached" | Attach a fan or pump (above) and run the repair again. |
| "NOT recovered" otherwise | Save the report and open an issue. The hub runs the official firmware again. |
| Hub not listed | Check its USB lead (internal USB 2.0 header) and SATA power, then Refresh. |
| "expected exactly one LINK System Hub on USB" | Unplug the USB lead of every other LINK hub for the repair. |

## Building the .exe (Windows)

Needs Python 3.9+ from python.org.

```
git clone <this repo>
cd hub-rescue
build.bat              (or: powershell -ExecutionPolicy Bypass -File .\build.ps1)
```

This creates a virtual environment, installs the pinned `hidapi` and `pyinstaller`, runs the tests, builds `dist\LINK-Hub-Rescue.exe` (one file, no console window) and runs its `--self-test`. The tests that need Corsair's firmware are skipped unless you put `LINKSYSTEMHUB.zip` and `LINKSYSTEMHUB_App.zip` (downloaded from the URLs in docs/HOW_IT_WORKS.md) in `fw_cache_dev\`.

Development without a hub: `python -m hubrescue --simulate` (scenarios: `fault18`, `fault18_4x`, `write_fail`, `two_hubs`, … see `hubrescue/simulator.py`). Tests: `python -m pytest -q`.

## Credits

- **azurionte** and the [corsair-link-recovery](https://github.com/azurionte/corsair-link-recovery) project (MIT): diagnosis of the -18 fault, the 6-byte patch for 3.4.587, the loader transfer and reset sequence, and the captured evidence this program is checked against.
- **PFalko** ([issue #1](https://github.com/azurionte/corsair-link-recovery/issues/1)): the second independent recovery, the log reader and the reproduction of every checksum.

## License

MIT, see [LICENSE](LICENSE). Not affiliated with, endorsed by or supported by Corsair. Corsair, iCUE and iCUE LINK are trademarks of Corsair Gaming, Inc. Corsair's firmware is not distributed with this program.
