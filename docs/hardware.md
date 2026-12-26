# Planetary Imager – Supported hardware

What the program supports, and what has been tried on real equipment so far.

* **Tested inside the house**: a real camera or mount on a computer, without the sky.
* **Tested under the stars**: on a telescope, aimed at the Moon, a planet or the Sun.
* **–**: not tried on real equipment yet. All of it is tested with simulated cameras and mounts.

| Supported | How it connects | Tested inside the house | Tested under the stars |
|---|---|---|---|
| **Cameras** | | | |
| ZWO ASI | USB | ✅ ASI178MC, on Windows ([details](#zwo-asi178mc-inside-the-house))<br>✅ ASI120MM Mini, on Windows ([details](#zwo-asi120mm-mini-inside-the-house))<br>✅ ASI120MC, on Windows, best in 8 bit ([details](#zwo-asi120mc-inside-the-house))<br>✅ ASI533MC Pro, on Windows ([details](#zwo-asi533mc-pro-inside-the-house)) | – |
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
| Sky-Watcher alt-az mounts: AZ-GTi (also on a wedge, as an equatorial mount), Virtuoso, the GoTo Dobsons | USB, EQDIR cable, hand controller in PC-direct mode, or WiFi | ✅ AZ-GTi, over WiFi ([details](#sky-watcher-az-gti-inside-the-house)) | – |
| Celestron with a NexStar or StarSense hand controller | The hand controller's USB or serial port | – | – |
| iOptron CEM26 to CEM120, GEM28, GEM45 | USB or WiFi | – | – |
| Meade LX200, Autostar and compatibles | Serial port, or a serial-to-network adapter | – | – |
| Any other mount | ASCOM (Windows), ASCOM Alpaca or INDI | – | – |

What to install for each of them is in the [user guide](user-guide.md#14-connecting-your-own-equipment).

## ZWO ASI178MC, inside the house

26 December 2026, the cooled ASI178MC on Windows 11, without a lens. The tests ran the program's camera driver and its
recorder from scripts, and `--camera-probe`, not the program's window.

| Tested | Result |
|---|---|
| Pictures in 8 and 16 bit, and with binning 1 to 4 | ✅ |
| Exposure, 40 to 320 ms | ✅ The brightness follows exactly |
| Exposure of 2 s | ✅ Stopping halfway takes 0.05 s |
| Gain, offset, white balance, USB bandwidth, high speed | ✅ |
| Moving the region of interest while streaming | ✅ It lands where the program says |
| Recording the full sensor (3096 × 2080) for 4 s on USB 3 | ✅ No frame lost, in 8 bit: 24 a second, and 48 with high speed |
| Stop and start | ✅ |

* On a USB 2 connection the full sensor gives 5 frames a second.
* High speed with the USB bandwidth at 100 % loses frames. At 80 % it is as fast and loses none.
* The program has no control for the cooler.

Not tried yet: a picture through a lens or telescope, auto exposure, pulling the cable, the window with this camera,
and Linux.

## ZWO ASI120MM Mini, inside the house

26 December 2026, a mono USB 2 camera on Windows 11, without a lens. Tested in the same way as the ASI178MC.

| Tested | Result |
|---|---|
| Pictures in 8 and 16 bit, and with binning 1 and 2 | ✅ |
| Exposure, 1 to 8 ms | ✅ The brightness follows within 3 % (at 0.25 ms it is 9 % too dark) |
| Gain, over its whole range | ✅ 35.7 dB, where the program assumes 36 |
| Offset, USB bandwidth, temperature | ✅ |
| Moving the region of interest while streaming | ✅ It lands where the program says |
| **Auto once**, from a burnt-out and from a black picture | ✅ Done in 0.3 to 1.5 s |
| Recording for 4 s | ✅ No frame lost: 30 a second with the full sensor (1280 × 960), 58 at 640 × 480 |
| Stop and start | ✅ |

* During a long exposure, changing the picture's size or disconnecting waits until the exposure has ended: ZWO's
  library stops this camera only then.

Not tried yet: a picture through a lens or telescope, dim light, pulling the cable, the window with this camera, and
Linux.

## ZWO ASI120MC, inside the house

26 December 2026, the first ASI120 for colour, a USB 2 camera, on Windows 11 and with a lens. Tested in the same way as
the ASI178MC.

| Tested | Result |
|---|---|
| Pictures in 8 and 16 bit, and with binning 1 and 2 | ✅ In 16 bit not at every size, see below |
| Colours, through the lens | ✅ |
| Exposure, 5 to 80 ms | ✅ The brightness follows within 3 % |
| Gain, over its whole range | ✅ 30.4 dB, less per step near the top. The program knows it |
| Offset, white balance, USB bandwidth, high speed | ✅ |
| Moving the region of interest while streaming | ✅ It lands where the program says, compared in the picture itself |
| **Auto once**, from a burnt-out and from a black picture | ✅ Done in 1 to 3 s |
| Keeping an object in the middle | ✅ It found a lit globe in the room and centred it |
| Recording for 4 s | ✅ No frame lost: 14 a second with the full sensor (1280 × 960), 45 at 640 × 480 (23 in 16 bit) |
| Quick changes of exposure and size, up to 50 ms | ✅ 76 rounds |

* **Long exposures can lock the camera up**: with 0.5 s running, the exposure changed twice at once and then a new
  size, and it sent no more pictures. Only unplugging it helped. Between 50 ms and 0.5 s is not measured.
* **In 16 bit it loses many pictures** at 320 × 240, most of them at 12 to 40 ms, and with the full sensor from 100 ms.
  At 640 × 480 and 400 × 320 it loses none, and in 8 bit none at any size tried.
* At 320 × 240 and 16 ms (in 16 bit also 18 ms) ZWO's library hangs. The program starts the pictures again by itself
  after about 2 s, with a slightly longer exposure, and says so.
* High speed with the USB bandwidth at 80 % gives 91 frames a second at 640 × 480 and 27 with the full sensor. At 90 %
  or more it loses frames.
* With another cable in another USB port, Windows did not recognise this camera at all.

Not tried yet: a telescope, pulling the cable, the window with this camera, and Linux.

## ZWO ASI533MC Pro, inside the house

26 December 2026, a cooled USB 3 camera on Windows 11, without a lens and behind a narrowband filter, so in dim light.
Tested in the same way as the ASI178MC.

| Tested | Result |
|---|---|
| Pictures in 8 and 16 bit, and with binning 1 to 4 | ✅ |
| Exposure, 100 to 400 ms | ✅ The brightness follows within 1 % |
| Gain, from 0 to 500 (50 dB) | ✅ 49.5 dB measured |
| Offset, white balance, temperature | ✅ |
| Moving the region of interest while streaming | ✅ It lands where the program says |
| **Auto once**, from a black picture and from the longest exposure | ✅ Done in 2 to 3 s |
| Recording for 4 s | ✅ No frame lost: 20 a second with the full sensor (3008 × 3008), 117 at 640 × 480 |
| Stop and start | ✅ Stopping during a 2 s exposure takes 0.5 s |

* The sensor is read from multiples of 16 pixels across, and ZWO's library does not tell. The program knows it.
* The program has no control for the cooler.

Not tried yet: a picture through a lens or telescope, bright light, pulling the cable, the window with this camera, and
Linux.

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

## Sky-Watcher AZ-GTi, inside the house

26 December 2026, motor controller 3.40, over the mount's own WiFi. It stood on a tripod, level and pointing north,
without a telescope. The tests ran the program's Sky-Watcher drivers from scripts, not from its window, and went by the
position the mount reports.

| Tested | Alt-az | Equatorial |
|---|---|---|
| Connect, right after switching the mount on | ✅ | ✅ |
| Slow and fast moves in all four directions | ✅ | ✅ |
| Holding its place in the sky after every stop | ✅ | ✅ |
| Following the sky | ✅ Never more than 2.2″ off in 40 s, at 35° altitude | ✅ 1.3″ in 5 s |
| Guide pulses in all four directions | ✅ Within 2″ | ✅ Within 1″ |
| GoTo, up to 3° | ✅ Ends within about 3″, in 3 s | ✅ Ends within about 4″, in 3 s (with the driver as it was before the last changes) |
| A long GoTo: 130° round and 35° up | ✅ In about 35 s | – |
| Stop a GoTo halfway | ✅ | ✅ (as above) |
| Disconnect during a slow move | ✅ The mount stops | ✅ The move stops, and it goes on following the sky |

* The mount does not say how it stands. **Type** on the Mount tab decides which of the two the program uses.
* In alt-az mode the program steers both motors itself, so the mount follows the sky only while the program is connected.
* It counts from where it stood when it was switched on. If it was turned by hand since, calibrate with the object in
  the picture, or switch it off and on again, level and pointing north.

Not tried yet: a wedge (the equatorial tests ran on the level tripod), a cable, the window with this mount, and
calibration and lock-on, which need a camera.

## Have you tried yours?

[Testing with real hardware](hardware-testing.md) lists what to try, and [how to report it](hardware-testing.md#5-reporting).
A report that something works helps as much as one that it does not.
