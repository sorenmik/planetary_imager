# Planetary Imager – Supported hardware

What the program supports, and what has been tried on real equipment so far.

* **Tested inside the house**: a real camera or mount on a computer, without the sky.
* **Tested under the stars**: on a telescope, aimed at the Moon, a planet or the Sun.
* **–**: not tried on real equipment yet. All of it is tested with simulated cameras and mounts.

| Supported | How it connects | Tested inside the house | Tested under the stars |
|---|---|---|---|
| **Cameras** | | | |
| ZWO ASI | USB | – | – |
| Player One | USB | – | – |
| QHYCCD | USB | – | – |
| SVBONY | USB | – | – |
| ToupTek, MallinCam | USB | – | – |
| Altair, Omegon, RisingCam, OGMA, Bresser, Orion, TS, Meade | USB, with the maker's own software installed | – | – |
| Any other camera, at a few frames a second | ASCOM (Windows), ASCOM Alpaca or INDI | – | – |
| **Mounts** | | | |
| OnStep / OnStepX | USB or WiFi | ✅ OnStep in alt-az mode, over USB ([details](#onstep-inside-the-house)) | – |
| ZWO AM3, AM5, AM7 | USB or WiFi | – | – |
| Sky-Watcher equatorial mounts: EQ3 to EQ8, HEQ5, AZ-EQ5/6, Star Adventurer GTi | USB, EQDIR cable, hand controller in PC-direct mode, or WiFi | – | – |
| Celestron with a NexStar or StarSense hand controller | The hand controller's USB or serial port | – | – |
| iOptron CEM26 to CEM120, GEM28, GEM45 | USB or WiFi | – | – |
| Meade LX200, Autostar and compatibles | Serial port, or a serial-to-network adapter | – | – |
| Any other mount | ASCOM (Windows), ASCOM Alpaca or INDI | – | – |

What to install for each of them is in the [user guide](user-guide.md#14-connecting-your-own-equipment).

## OnStep, inside the house

26 December 2026, an alt-az mount with OnStep firmware 5.1v, over USB. The tests ran the program's OnStep driver from
scripts, not from its window, and went by the position the mount reports.

| Tested | Result |
|---|---|
| Connect, read the position and the site | ✅ |
| Slow and fast moves in all four directions | ✅ Stands still after every stop |
| Tracking on and off, at the rates for the stars, the Moon and the Sun | ✅ |
| GoTo, up to 3° | ✅ Ends within about 40″ |
| Stop a GoTo halfway | ✅ |
| Guide pulses in all four directions | ✅ They go where the program expects |
| Disconnect during a slow move | ✅ The mount stops |

Not tried yet: WiFi, an equatorial OnStep, OnStepX, and calibration and lock-on, which need a camera.

## Have you tried yours?

[Testing with real hardware](hardware-testing.md) lists what to try, and [how to report it](hardware-testing.md#5-reporting).
A report that something works helps as much as one that it does not.
