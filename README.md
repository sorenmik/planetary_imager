# Planetary Imager

**Capture software for imaging the Moon and the planets.** Live preview with helpers for focus, the ADC
and collimation, a mount that keeps the target centred, the names of the craters in view on the live
video, and automatic Moon mosaics. For Windows and Linux.

![Planetary Imager on the Moon around Copernicus: the live video with the names of the features in view](docs/media/hero.png)

It records SER videos (raw Bayer or mono, WinJUPOS-style file names) and leaves processing to other programs:
[Planetary Stacker](https://github.com/sorenmik/planetary_stacker), which goes with it, AutoStakkert!, PIPP and
similar ones. Every device has a simulator, so you can try all of it without a telescope.

**[Download](#download)** · **[User guide](docs/user-guide.md)** · **[How it works](docs/design.md)** ·
**[Supported hardware](#supported-hardware)** · **[Releases](#releases)** · **[Roadmap](docs/roadmap.md)**

---

## Download

**[⬇ Download Planetary Imager](https://github.com/sorenmik/planetary_imager/releases)**: open the newest
release and pick the file for your computer under *Assets*. There is nothing to install or build, and you do
not need Python.

| Your computer | File | Start it |
|---|---|---|
| **Windows** 10 / 11 | `planetary-imager-<version>-windows-x64.zip` | Right-click the file → *Extract All*, then open `planetary-imager.exe` in the new folder |
| **Linux** (x64, Ubuntu 22.04 or newer) | `planetary-imager-<version>-linux-x64.tar.gz` | `tar -xzf planetary-imager-*.tar.gz`, then run `./planetary-imager` in the new folder |
| **Linux on ARM** (64-bit: Raspberry Pi 4 / 5 and similar, with Raspberry Pi OS 13 *Trixie*, Ubuntu 24.04 or newer) | `planetary-imager-<version>-linux-arm64.tar.gz` | The same as Linux above. New, and not yet tried on a real Raspberry Pi |

* Put the folder wherever you like. Settings and recordings are kept elsewhere
  ([where](docs/user-guide.md#15-files-and-settings)), so a new version finds them, and an old folder can be
  deleted.
* Windows may say it *protected your PC*, because the program is not signed: *More info* → *Run anyway*.
* No telescope at hand? Press **Try it with the simulator** when the program has started.

Something wrong, missing or confusing? **Report a problem**, at the bottom right of the window, or an
[issue](https://github.com/sorenmik/planetary_imager/issues).

Then [connect your camera and mount](#connect-your-camera-and-mount). The
**[user guide](docs/user-guide.md)** walks through every tab, starting with the simulator. It is also in the program,
without internet: press **Help**, at the right end of the toolbar.

---

## Contents

* [Download](#download)
* [Features](#features)
  * [Focus](#focus)
  * [Exposure advice from a short burst](#exposure-advice-from-a-short-burst)
  * [Atmospheric dispersion (ADC)](#atmospheric-dispersion-adc)
  * [Collimation](#collimation)
  * [Lock-on: the mount keeps the target centred](#lock-on-the-mount-keeps-the-target-centred)
  * [Names on the Moon](#names-on-the-moon)
  * [Click to centre, or go to a feature by name](#click-to-centre-or-go-to-a-feature-by-name)
  * [What you are looking at, turned like your camera sees it](#what-you-are-looking-at-turned-like-your-camera-sees-it)
  * [Moon mosaics](#moon-mosaics)
  * [A simulator for everything](#a-simulator-for-everything)
  * [And also](#and-also)
* [Supported hardware](#supported-hardware)
* [Releases](#releases)
* [Connect your camera and mount](#connect-your-camera-and-mount)
* [Licence](#licence)

---

## Features

### Focus

Turn the focuser and watch the sharpness curve rise, peak and fall, then come back until the reading
is green (about 85 % of the best or more). The seeing makes single frames jump, so the green line shows the 90th
percentile over 1.5 s.

![Turning the focuser through focus: the sharpness curve rises, peaks and falls](docs/media/focus.webp)

More: [user guide](docs/user-guide.md#6-focus) · [how it works](docs/design.md#10-focus-helper)

### Exposure advice from a short burst

How short should the exposure be tonight? Too long and the moving air smears the detail; too short and
read noise eats it. Where the balance lies depends on how fast the air changes and how bright the
target is. Press **Measure best exposure**: the camera records a few seconds of short exposures, and
the program works out how much fine detail the stack would keep at each exposure. It gives the best one
and how much it gains over the exposure set now. **Fix** keeps that exposure: from then on auto
exposure changes only the gain, so the brightness follows haze and the planet's height while the
exposure stays where tonight's air wants it.

![Auto exposure and advice on Jupiter under a fast jet stream: 30 ms is set, the burst advises about 4 ms for about 40 % more signal-to-noise in the fine detail, with a button to fix it](docs/media/exposure_advice.png)

More: [user guide](docs/user-guide.md#exposure-advice) · how it works: [auto exposure](docs/design.md#8-auto-exposure-planetary-style), [the advice](docs/design.md#exposure-advice-imagingdetailpy-imagingexposure_advicepy)

### Atmospheric dispersion (ADC)

The program measures how far the blue image of the planet is shifted from the red one and draws it as
an arrow (20× longer). Spread the ADC prisms until the arrow and the graph get down to zero.

![Spreading the ADC prisms: the dispersion arrow shrinks and the graph falls toward zero](docs/media/adc.webp)

More: [user guide](docs/user-guide.md#7-adc) · [how it works](docs/design.md#11-adc-helper)

### Collimation

Use a defocused star (the "donut"), an in-focus star or a planet's limb. Let the tab learn your three
collimation screws once (1/8 turn each). After that it tells you which screws to turn, which way and
how far, and the dot on the target walks into the green.

![Following the collimation advice: the error dot moves into the green zone](docs/media/collimation.webp)

More: [user guide](docs/user-guide.md#8-collimation) · [how it works](docs/design.md#16-collimation-helper)

### Lock-on: the mount keeps the target centred

Calibrate once with a few guide pulses, then press **Lock**. The mount holds the planet's disk where
you want it. On the Moon it holds the whole field. This also works on alt-az mounts (field rotation)
and after a meridian flip.

![The planet is off centre and drifting; after Lock the mount brings it to the centre and holds it](docs/media/lock.webp)

More: [user guide](docs/user-guide.md#9-mount-lock-on-and-click-to-centre) · [how it works](docs/design.md#12-mount-lock-on)

### Names on the Moon

The live video is plate solved against NASA's maps of the Moon as it looks tonight, with tonight's
libration and lighting. Maria, craters, mountains, rilles and landing sites are labelled on the preview,
and the labels stay on the surface as the image moves. Right-click any spot to see its latitude and
longitude, the height of the Sun there and the named features at that point.

![Feature names, crater outlines and a latitude/longitude grid on the Moon; a right-click shows what is at a spot](docs/media/moon_labels.png)

More: [user guide](docs/user-guide.md#10-moon-feature-names) · [how it works](docs/design.md#13-the-real-moon-plate-solving-and-feature-names)

### Click to centre, or go to a feature by name

Click a crater in the live view and the mount brings it to the centre (and keeps it there with Lock on).
You can also type a name such as *Plato* and press **Go to**.

![Clicking the crater Stadius: the mount brings it to the centre while the labels stay on the surface](docs/media/moon_goto.webp)

More: user guide: [click to centre](docs/user-guide.md#9-mount-lock-on-and-click-to-centre), [go to a feature](docs/user-guide.md#10-moon-feature-names) · [how it works](docs/design.md#12-mount-lock-on)

### What you are looking at, turned like your camera sees it

Pick the planet, the Moon or the Sun at the top left. A small window in the corner of the live view
shows it as it looks now: its phase and tilt, Jupiter's Great Red Spot and moons, Saturn's rings, Mars'
markings and polar cap, today's sunspots (NASA SDO, with NOAA's numbers). It is turned and mirrored like
your camera's image, with the rotation axis and an arrow for the way it turns. Below: its size, altitude,
the best time tonight, central meridian, the Great Red Spot's next transit, the moons' transits and
shadows, and the **longest capture** before the rotation smears detail at your resolution, with a quiet
warning when the planned capture is longer.

![The Object view: Jupiter as it is now, turned like the camera's image, with its axis, rotation and moons](docs/media/object_view.webp)

More: [user guide](docs/user-guide.md#the-object-view) · [how it works](docs/design.md#15-the-planets-the-sun-and-the-object-view)

### Moon mosaics

Point at any part of the Moon and press **Start mosaic**. The tiles are fitted to the sunlit part of
tonight's Moon, so none is wasted on the night side. During the run, the exposure is set once on the
brightest tile, each tile is placed by matching lunar features, and the map shows the live field of view.
Below, a whole run in the simulator with the feature names on: they follow the field from tile to tile.

![A whole Moon mosaic in the simulator: the GoTo calibration, the exposure set on the brightest tile, then tile after tile, with the feature names following the field and the map filling in](docs/media/mosaic_run.webp)

The plan adapts as the focal length changes:

![The mosaic plan following the focal length: fewer, larger tiles at short focal lengths](docs/media/mosaic_plan.webp)

More: [user guide](docs/user-guide.md#11-moon-mosaic) · [how it works](docs/design.md#14-moon-mosaic)

### A simulator for everything

The simulator shows the Sun, the Moon and every planet as they really look at any date and time: Jupiter
turning with its moons and their shadows, Saturn's rings at the right tilt, the real Moon from NASA's
maps, today's sunspots, and a star for collimation. Seeing, focus, dispersion, collimation error, drift,
camera rotation, mount type, meridian flips and GoTo speed can all be changed, so every feature can be
practised (and tested) at your desk.

![The simulator's scenes: Jupiter with changing seeing, Saturn, Mars, the Sun, the Moon and a defocused star](docs/media/simulator.webp)

More: [user guide](docs/user-guide.md#13-simulator) · [how it works](docs/design.md#5-simulators)

### And also

* **Auto exposure for planets:** the shortest exposure that reaches the target level, then just enough gain;
  or, with the exposure fixed, only the gain. ([user guide](docs/user-guide.md#4-capture-exposure-region-of-interest-stabilising), [how it works](docs/design.md#8-auto-exposure-planetary-style))
* **Stabilising:** a software crop around the planet, a region of interest that follows it on the sensor,
  and a *Surface* mode that does the same on the Moon or the Sun. ([user guide](docs/user-guide.md#4-capture-exposure-region-of-interest-stabilising), [how it works](docs/design.md#7-keeping-the-object-centred-three-layers))
* **Sequences:** N frames or T seconds, repeated every X minutes for timelapses, or each started by itself when the seeing is good. ([user guide](docs/user-guide.md#5-sequence-recording), [how it works](docs/design.md#9-sequencer))
* **WinJUPOS-ready files:** `2026-12-20-2112_4-Jupiter.ser` (midpoint UTC) with a `.txt` file of the settings. ([how it works](docs/design.md#file-naming-works-with-winjupos))
* **Exposure always in view:** the histogram, the peak in %, exposure, gain and an Auto button are under the picture on every tab.
* **Snapshots:** one key (S) saves the picture as a PNG file with the camera's own 8 or 16 bits, also while recording.
* **Flats and darks**, if you want them: for the Moon and the Sun, recorded with the settings of your last recording, with the flat's
  exposure found by itself. Your stacking program applies them. ([user guide](docs/user-guide.md#12-flats-and-darks), [how it works](docs/design.md#flats-and-darks))
* **The next step:** a button opens the folder of your last recording in
  [Planetary Stacker](https://github.com/sorenmik/planetary_stacker), which aligns, stacks, derotates and sharpens it.
  ([user guide](docs/user-guide.md#4-capture-exposure-region-of-interest-stabilising))
* **Your optics:** telescope, Barlow or reducer, and camera give the image scale that everything uses.
  **Measure** checks it on the live image (a planet's disk or a Moon plate solve) and corrects the
  Barlow factor ([user guide](docs/user-guide.md#3-setup-your-telescope-and-camera), [how it works](docs/design.md#measuring-the-image-scale)).
* **Detachable tabs:** keep the Focus graph or the Simulator open in its own window.
* **Night mode:** every window in red, so that your eyes stay used to the dark; the live picture is dimmed, and red too if you like.
* **New versions:** once a day it asks GitHub whether a newer version is out and says so in a small bar
  (never during a recording; turn it off on the Setup tab). Nothing about you or your computer is sent
  ([how it works](docs/design.md#versions-and-releases)).
* **Jet stream forecast** (if you turn it on): the wind high above your site from Open-Meteo, now and
  its calmest hour tonight. The request carries your position rounded to about 10 km
  ([user guide](docs/user-guide.md#3-setup-your-telescope-and-camera)).
* **Fast:** the analysis keeps up with high frame rates on an ordinary laptop
  ([benchmarks](docs/design.md#17-performance-how-it-is-made-fast)).

---

## Supported hardware

| | Supported now | Planned |
|---|---|---|
| **Cameras** | ZWO ASI, Player One, QHYCCD, SVBONY (also its ToupTek-made SC571CC / SC715C), ToupTek and MallinCam (their SDKs come with the app) · the other ToupTek-made cameras (Altair, Omegon, RisingCam, OGMA, Bresser, Orion, TS, Meade …) with the maker's own software installed · any other camera through ASCOM (Windows), ASCOM Alpaca or INDI, at a few frames a second | |
| **Mounts** | Built in, nothing to install (USB or WiFi): OnStep / OnStepX · ZWO AM3 / AM5 / AM7 · Sky-Watcher equatorial mounts (EQ3 to EQ8, HEQ5, AZ-EQ5/6, Star Adventurer GTi) and alt-az mounts (AZ-GTi, Virtuoso, GoTo Dobsons) · Celestron (NexStar / StarSense hand controller) · iOptron (CEM26 to CEM120, GEM28/45) · Meade LX200 and compatibles. Any other mount: ASCOM (Windows), ASCOM Alpaca (network) or INDI (Linux, or an INDI server elsewhere). **Find my mount** looks for it | Celestron's WiFi (SkyPortal) without ASCOM · Sky-Watcher alt-az mounts without ASCOM / INDI |
| **Focusers** | focus by hand, with the focus meter | motorised focusers |
| **Computer** | Windows 10/11 (x64), Linux (x64, and ARM64 such as a Raspberry Pi 4 / 5) | |

**Beta:** all of it is tested with simulated cameras and mounts, made from the makers' documents, but hardly any of it on
real equipment yet: see [what has been tested](docs/hardware.md). Try a mount with a hand on its power switch, and please
[tell us](docs/hardware-testing.md) what works and what does not.

More detail (protocols, commands, what a new driver needs): [docs/design.md](docs/design.md#4-hardware-support).

---

## Releases

| Version | Date | What is new |
|---|---|---|
| 0.1.2 | unreleased | Collimation: all three methods show the error on the same side |
| 0.1.1 | 2026-12-30 | Works better with Planetary Stacker: opens the whole night, the filter and a meridian flip are written down, a recording broken off by a crash keeps its settings and times; Auto once waits for the object |
| 0.1.0 | 2026-12-28 | First release: capture, auto exposure, centring and lock-on, focus / ADC / collimation helpers, Moon names and plate solving, Moon mosaics, mounts (OnStep, ZWO AM, Sky-Watcher, Celestron, iOptron, Meade built in; ASCOM, Alpaca, INDI; Find my mount), simulator, update check |

Details: [CHANGELOG.md](CHANGELOG.md). To get it: [Download](#download).

---

## Connect your camera and mount

**Cameras.** ZWO, Player One, QHYCCD, SVBONY, ToupTek and MallinCam cameras work with the libraries that come
with the program. The other ToupTek-made brands (Altair, Omegon …) use the library their own capture software or
driver package installs; Camera setup (⚙ next to the camera list) shows what was found and lets you choose the
file.

* **Windows:** install the maker's camera driver (ZWO: zwoastro.com → Software → Camera Driver; QHYCCD:
  qhyccd.com → Download → the system driver).
* **Linux:** to use the cameras without root, run `sudo ./install-udev.sh` once in the program's folder, then
  reconnect the cameras. It installs the makers' udev rules, and for QHY cameras QHYCCD's firmware and its
  firmware loader (`/sbin/fxload`), which a QHY camera needs before it shows up at all (the same as QHYCCD's
  own installer does).

**Mounts.** OnStep, ZWO AM, Sky-Watcher, Celestron, iOptron and Meade/LX200 mounts need nothing
installed: plug in the USB cable (or join the mount's WiFi) and press ⟳ next to the mount list (Find my
mount); the mount joins the list. Over USB on Linux your user must be in the `dialout` group (the port is usually
`/dev/ttyACM0` or `/dev/ttyUSB0`; on Windows a `COMx` port).

Other mounts go through their maker's driver, which you install:

* **Windows, ASCOM:** the ASCOM Platform (Mount setup, ⚙, can download and start its installer) and the
  mount's ASCOM driver from its maker ([ASCOM's list](https://ascom-standards.org/Downloads/ScopeDrivers.htm)).
* **Linux, INDI:** INDI (`sudo apt install indi-bin`; Mount setup shows the command for your system and
  can run it). The app starts and stops the INDI server with your mount's driver itself.
* **Alpaca:** nothing on this computer; the mount (or a program on another computer) serves it.

## Licence

MIT, see [LICENSE](LICENSE). Free to use, change and share; no warranty. The download also holds the camera
makers' libraries, Qt (under the LGPL v3), Python, OpenCV, NumPy and others, unchanged: their licences are in its
`THIRD-PARTY-NOTICES.txt` and in the program under *Help*, *About*.

Moon data: NASA's Scientific Visualization Studio, "CGI Moon Kit" (LROC WAC mosaic, NASA/GSFC/Arizona
State University; LOLA elevation, NASA/GSFC), and the IAU/USGS Gazetteer of Planetary Nomenclature for
the feature names. All public domain.

For developers, and others who want to do more than just use the program:
[install from the source code](docs/development.md).
