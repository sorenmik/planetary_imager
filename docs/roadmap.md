# Planetary Imager – Roadmap

What is done and what comes next, roughly in order. This is a plan, not a promise: the order can change
as the program is used at the telescope. For what the program does today, see the
[README](../README.md) and the [user guide](user-guide.md); for how it works, [design.md](design.md).

The program stays a capture tool for the Sun, the Moon and the planets. Long-exposure deep-sky imaging
is [not planned](#not-planned).

## Contents

1. [Done](#1-done)
2. [Next: more equipment](#2-next-more-equipment)
3. [Filters and settings per target](#3-filters-and-settings-per-target)
4. [The Sun](#4-the-sun)
5. [Capture quality](#5-capture-quality)
6. [Smaller items](#6-smaller-items)
7. [Under consideration](#7-under-consideration)
8. [Not planned](#not-planned)

---

## 1. Done

Version 0.1.0:

* Core, simulators, SER recording, engine and GUI
* ZWO driver
* Auto exposure, sequencer, stabiliser and ROI keeper
* Focus and ADC helpers
* OnStep driver, lock-on, field rotation and meridian flips
* Collimation tools with learned screws
* Lunar ephemeris, plate solver, live labels, Go to and click to centre
* Moon mosaic fitted to the sunlit Moon
* Performance work
* Versions, releases and the update check
* The Object view (the Sun, the Moon and the planets as they look now) and real planets in the simulator
* Over-exposure highlight (moving stripes on clipped areas, the clipped-pixel count under the histogram)
* Measuring the real image scale (on a planet's disk or by plate solving the Moon) and correcting the Barlow factor with it
* Mounts: built-in drivers for OnStep, ZWO AM, Meade / LX200, Celestron, Sky-Watcher and iOptron, every other mount through ASCOM, Alpaca or INDI (with help to install them), Find my mount, the connection window and tracking on / off
* Cameras: Player One, QHYCCD, SVBONY and the ToupTek-made brands (Altair, Omegon, MallinCam, RisingCam …) besides ZWO, ASCOM, Alpaca and INDI cameras as a fallback; the makers' SDKs kept out of git and fetched by version
* Mono cameras: tested on every driver, no white balance or debayering for them, the ADC tab says it needs colour, a Sensor choice on the Setup tab for drivers that report the sensor wrongly, and mono cameras and filters (L, R, G, B, IR, CH4) in the simulator
* A seeing monitor (arcseconds from the planet's image motion, with a graph and a reading in the status bar)
* A look-back buffer that starts a recording seconds before Record
* A clock check against internet time (a warning when the computer's clock is off, and an option to correct the recording times)
* One recording cut into files at the rotation limit, each ready to stack and for WinJUPOS to derotate
* Exposure advice from a one-second burst (the exposure that keeps the most detail in tonight's seeing, with a Use button)
* A stack meter (how many seconds to record for a clean stack) and a frame log (`.csv`) beside each SER file
* A jet-stream forecast in the Object view (off by default; data from Open-Meteo)

## 2. Next: more equipment

The program now drives the common planetary cameras and nearly every mount. Most drivers are tested
against simulated SDKs and devices only, so trying them on real equipment comes first: what to try is in
[hardware-testing.md](hardware-testing.md).

| Item | What | Why |
|---|---|---|
| **Testing with real cameras** | Try the Player One, QHY, SVBONY and ToupTek-family drivers (an Altair camera first) and the ASCOM / Alpaca / INDI cameras on real hardware; check 16-bit data alignment and ROI moves on each: `--camera-probe` measures both, with the frame rates ([what to try](hardware-testing.md#2-cameras)). | They are written from the makers' headers and tested against simulated SDKs so far. |
| **Permission to include more SDKs** | Player One, SVBONY (both its SDKs), ToupTek and MallinCam agreed in December 2026 and are included. QHYCCD and the other ToupTek-made brands were asked; OGMA agreed but publishes no SDK download. Each yes is kept privately as a permission file and packed with `update_sdks.py --permission`. | Today their cameras need the maker's own software installed first. |
| **Mono cameras on real hardware** | Try a real mono camera: 8 and 16 bit, ROI moves, a recording opened in AutoStakkert!, the Moon solver on IR and red captures. | Mono is supported and tested on the simulator and every driver's fake SDK; not yet on a real camera. |
| **Testing with real mounts** | Try the built-in mount drivers on real Sky-Watcher, Celestron, iOptron, ZWO and Meade mounts, and ASCOM with real drivers ([details](design.md#mounts)). | They are written from the makers' documents and tested against simulated controllers so far. |
| **Motorised focusers** | ASCOM, INDI and OnStep's focuser commands. Then an automatic focus run driven by the [focus meter](design.md#10-focus-helper), and buttons to step in and out from the Focus tab. | Focusing by hand shakes the telescope. The focus meter is ready to drive a focuser. |

## 3. Filters and settings per target

| Item | What | Why |
|---|---|---|
| **Filter wheels** | ZWO EFW natively; other wheels through ASCOM and INDI. A filter list with names. The filter goes into the file name and the `.txt` file (`2026-12-20-2112_4-Jupiter-R.ser`). | Needed for mono imaging, and to keep track of which capture is which when WinJUPOS combines R, G and B. |
| **Settings per filter** | Exposure, gain and a focus offset for each filter, applied when the filter changes. | Each filter passes a different amount of light and may focus at a different position. |
| **Filter sequences** | Record through a list of filters in turn (R, G, B · IR, R, G, B · CH4 …) and repeat it every X minutes, on the Sequence tab. | The usual way to capture a planet in colour with a mono camera, and the input WinJUPOS derotation expects. |
| **Settings per target** | Profiles: camera, ROI, exposure, gain, display and filter settings saved for each target (Jupiter, Mars, the Moon, the Sun in H-alpha …). Picking the object on the Capture tab loads its profile. | Today the settings are shared by all targets, so they have to be set again when switching from Jupiter to Saturn. |

## 4. The Sun

| Item | What | Why |
|---|---|---|
| **Darks and flats** | Record a master dark and a master flat from the Capture tab. Apply them live to the preview and, if chosen, to the recording. Save them next to the captures for stacking programs. | Essential in H-alpha: Newton's rings, dust and uneven illumination. They also help on the Moon. |
| **Solar mosaics** | The Moon mosaic's planner and tile placement, used on the Sun's disk (the whole disk, no phase). | Full-disk H-alpha and white-light images at long focal lengths need mosaics too. |
| **Prominence mode** | Help for prominences: mark or mask the over-exposed disk, or record a second, longer exposure right after the disk. | Prominences need several times the disk's exposure. |
| **H-alpha in the Object view** | Today's H-alpha image of the Sun next to the white-light one. | Shows where the filaments and prominences are before slewing there. |

## 5. Capture quality

| Item | What | Why |
|---|---|---|
| **Recording triggered by seeing** | Optionally start a capture (or the next one in a sequence) only when the seeing is better than a threshold. | Uses the good moments of the night without someone watching the screen. |
| **Quality gate** | Optionally leave out frames below a sharpness threshold while recording. Off by default. | Saves disk space at high frame rates. Stacking programs pick the best frames anyway, so this is about disk space, not quality. |
| **Testing on real images** | Try the Moon plate solver and the mosaic tile placement on many real captures: different telescopes, seeing and phases. | Both are tested mostly with the simulator so far. |

## 6. Smaller items

| Item | What | Why |
|---|---|---|
| **Snapshots and other formats** | Save one frame as PNG, TIFF or FITS with one click. AVI and FITS as optional video formats. | Stills of the Moon and the Sun. Some processing programs prefer FITS. |
| **Night mode** | A dark red colour scheme for the whole window. | Keeps dark adaptation at the telescope. |
| **Session log** | A list of tonight's (and earlier) captures with their settings and seeing, that can be browsed and opened. | Shows what was captured and with what settings without opening each `.txt` file. |
| **Object view** | Labels on the live preview; matching the orientation from the image itself (planets) when lock-on is not calibrated. | Fewer steps before the Object view is turned correctly. |
| **macOS** | A packaged build for macOS. | Many astronomers use a Mac. |
| **Raspberry Pi** | Try the Linux ARM64 build on a real Raspberry Pi 4 / 5: live view and recording speed, cameras, mounts. | Many people capture from a small computer at the telescope; so far the build is tested only on GitHub's ARM machines. |
| **Gain advice** | Measure the camera's read noise and gain at each setting and suggest a gain for planetary work. | Choosing the gain is guesswork for many users. |
| **Hot pixels** | Remove hot pixels from the preview and, if chosen, the recording, without a dark. | Hot pixels show on long-exposure targets such as Uranus, Neptune and the dark side of the Moon. |
| **GPS timestamps** | Use the time from cameras with GPS (e.g. the QHY174-GPS) in the SER file. | Exact timing for occultations and the events of Jupiter's moons. |

## 7. Under consideration

These need more thought before they go on the list above.

* **A quick stacked preview**: align the best frames of the last few seconds and sharpen them lightly, to
  judge focus and seeing at the telescope. The recording stays raw SER, and stacking and processing stay
  with AutoStakkert!, WinJUPOS and similar programs.
* **Plugins or scripting**: a way for others to add tools (for example flare or lunar impact flash
  detection) without changing the program itself.

## Not planned

* Long-exposure deep-sky imaging, live stacking of deep-sky objects, plate solving against star
  catalogues.
* Full stacking, wavelet sharpening and derotation: AutoStakkert!, RegiStax, WinJUPOS and PIPP do this
  well.
