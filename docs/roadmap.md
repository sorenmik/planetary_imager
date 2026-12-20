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

Version 0.1.0: core, simulators, SER recording, engine and GUI · ZWO driver · auto exposure, sequencer,
stabiliser and ROI keeper · focus and ADC helpers · OnStep driver, lock-on, field rotation and meridian
flips · collimation tools with learned screws · lunar ephemeris, plate solver, live labels, Go to and
click to centre · Moon mosaic fitted to the sunlit Moon · performance work · versions, releases and the
update check · the Object view (the Sun, the Moon and the planets as they look now) and real planets in
the simulator.

## 2. Next: more equipment

Today the program works with ZWO colour cameras and OnStep mounts. Most of what makes it useful (lock-on,
Go to, the mosaic) needs a mount it can talk to, so more hardware comes first.

| Item | What | Why |
|---|---|---|
| **ASCOM and INDI mounts** | ASCOM Telescope and Alpaca (Windows, Alpaca also from Linux), INDI (Linux, Raspberry Pi). Then the classic LX200 protocol and Sky-Watcher EQMOD / SynScan ([details](design.md#mounts)). | ASCOM and INDI reach nearly every mount for the least code. Lock-on, Go to and the mosaic then work for most users, not only OnStep owners. |
| **More cameras** | Native drivers for QHYCCD, Player One, the ToupTek family (ToupTek, Altair, Omegon, RisingCam …) and SVBONY; ASCOM and INDI cameras as a fallback ([details](design.md#cameras)). | Other capture programs support a dozen or more brands. Many planetary imagers do not use ZWO. |
| **Mono cameras** | Test and support mono cameras fully: capture, display, auto exposure, stabilising, the Moon solver. | Serious planetary imaging is mostly done with a mono camera and filters (R, G, B, IR, CH4). Mono should already capture with ZWO, but it is untested. |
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
| **Measure the real image scale** | Measure the image scale from the planet's diameter in pixels (compared with its size tonight) or from a Moon plate solve, and offer to correct the Barlow factor on the Setup tab. | The real Barlow factor depends on the distance to the sensor. A wrong factor is the most common reason the Moon solve fails. |
| **Seeing monitor** | A seeing reading from how the sharpness and image motion change over time, with a graph and a reading in the status bar. | Shows when it is worth recording. The focus meter already measures most of what is needed. |
| **Recording triggered by seeing** | Optionally start a capture (or the next one in a sequence) only when the seeing is better than a threshold. | Uses the good moments of the night without someone watching the screen. |
| **Quality gate** | Optionally leave out frames below a sharpness threshold while recording. Off by default. | Saves disk space at high frame rates. Stacking programs pick the best frames anyway, so this is about disk space, not quality. |
| **Over-exposure highlight** | Mark clipped pixels on the live view (a colour or stripes) as well as the readout. | Clipping is easier to see on the image than in a percentage. |
| **Testing on real images** | Try the Moon plate solver and the mosaic tile placement on many real captures: different telescopes, seeing and phases. | Both are tested mostly with the simulator so far. |

## 6. Smaller items

| Item | What | Why |
|---|---|---|
| **Snapshots and other formats** | Save one frame as PNG, TIFF or FITS with one click. AVI and FITS as optional video formats. | Stills of the Moon and the Sun. Some processing programs prefer FITS. |
| **Night mode** | A dark red colour scheme for the whole window. | Keeps dark adaptation at the telescope. |
| **Session log** | A list of tonight's (and earlier) captures with their settings and seeing, that can be browsed and opened. | Shows what was captured and with what settings without opening each `.txt` file. |
| **Object view** | Labels on the live preview; matching the orientation from the image itself (planets) when lock-on is not calibrated. | Fewer steps before the Object view is turned correctly. |
| **macOS and Raspberry Pi** | Packaged builds for macOS and for Linux on ARM64 (Raspberry Pi). | The ZWO libraries for ARM are already included. Many people capture from a small computer at the telescope. |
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
