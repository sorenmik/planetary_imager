# Planetary Imager

**Capture software for imaging the Moon and the planets.** Live preview with helpers for focus, the ADC
and collimation, a mount that keeps the target centred, the names of the craters in view on the live
video, and automatic Moon mosaics. For Windows and Linux.

![Planetary Imager on the Moon around Copernicus: the live video with the names of the features in view](docs/media/hero.png)

It records SER videos (raw Bayer or mono, WinJUPOS-style file names) for stacking in AutoStakkert!, PIPP and
similar programs, and leaves processing to them. Every device has a simulator, so you can try all of it
without a telescope.

**[Install](#install)** · **[User guide](docs/user-guide.md)** · **[How it works](docs/design.md)** ·
**[Supported hardware](#supported-hardware)** · **[Releases](#releases)** · **[Roadmap](docs/roadmap.md)**

---

## Contents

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
* [Install](#install)
* [Run](#run)
* [Build and release](#build-and-release)
* [Licence](#licence)

---

## Features

### Focus

Turn the focuser and watch the sharpness curve rise, peak and fall, then come back until the reading
is close to 100 % of the best. The seeing makes single frames jump, so the green line shows the 90th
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

![Auto exposure and advice on Jupiter under a fast jet stream: 30 ms is set, the burst advises about 7 ms for about 30 % more signal-to-noise in the fine detail, with a button to fix it](docs/media/exposure_advice.png)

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

Pick the planet, the Moon or the Sun on the Capture tab. A small window in the corner of the live view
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

![A whole Moon mosaic in the simulator: the GoTo calibration, the exposure set on the brightest tile, then 15 tiles, with the feature names following the field and the map filling in](docs/media/mosaic_run.webp)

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

More: [user guide](docs/user-guide.md#12-simulator) · [how it works](docs/design.md#5-simulators)

### And also

* **Auto exposure for planets:** the shortest exposure that reaches the target level, then just enough gain;
  or, with the exposure fixed, only the gain. ([user guide](docs/user-guide.md#4-capture-exposure-region-of-interest-stabilising), [how it works](docs/design.md#8-auto-exposure-planetary-style))
* **Stabilising:** a software crop around the planet, a region of interest that follows it on the sensor,
  and a *Surface* mode that does the same on the Moon or the Sun. ([user guide](docs/user-guide.md#4-capture-exposure-region-of-interest-stabilising), [how it works](docs/design.md#7-keeping-the-object-centred-three-layers))
* **Sequences:** N frames or T seconds, repeated every X minutes for timelapses. ([user guide](docs/user-guide.md#5-sequence-recording), [how it works](docs/design.md#9-sequencer))
* **WinJUPOS-ready files:** `2026-12-20-2112_4-Jupiter.ser` (midpoint UTC) with a `.txt` file of the settings. ([how it works](docs/design.md#file-naming-works-with-winjupos))
* **Your optics:** telescope, Barlow or reducer, and camera give the image scale that everything uses.
  **Measure** checks it on the live image (a planet's disk or a Moon plate solve) and corrects the
  Barlow factor ([user guide](docs/user-guide.md#3-setup-your-telescope-and-camera), [how it works](docs/design.md#measuring-the-image-scale)).
* **Detachable tabs:** keep the Focus graph or the Simulator open in its own window.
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
| **Cameras** | ZWO ASI (its SDK comes with the app) · Player One · QHYCCD · SVBONY · ToupTek-made cameras (ToupTek, Altair, Omegon, MallinCam, RisingCam, OGMA, Bresser, Orion, TS, Meade, SVBONY SV605 …) with the maker's own software installed · any other camera through ASCOM (Windows), ASCOM Alpaca or INDI, at a few frames a second. Only ZWO cameras are tested on hardware so far | |
| **Mounts** | Built in, nothing to install (USB or WiFi): OnStep / OnStepX · ZWO AM3 / AM5 / AM7 · Sky-Watcher equatorial mounts (EQ3 to EQ8, HEQ5, AZ-EQ5/6, Star Adventurer GTi) · Celestron (NexStar / StarSense hand controller) · iOptron (CEM26 to CEM120, GEM28/45) · Meade LX200 and compatibles. Any other mount: ASCOM (Windows), ASCOM Alpaca (network) or INDI (Linux, or an INDI server elsewhere). **Find my mount** looks for it | Celestron's WiFi (SkyPortal) without ASCOM · Sky-Watcher alt-az mounts without ASCOM / INDI |
| **Focusers** | focus by hand, with the focus meter | motorised focusers |
| **Computer** | Windows 10/11 (x64), Linux (x64; the included camera libraries also for ARM64 / ARMv7) | |

More detail (protocols, commands, what a new driver needs): [docs/design.md](docs/design.md#4-hardware-support).

---

## Releases

| Version | Date | What is new |
|---|---|---|
| 0.1.0 | unreleased | First release: capture, auto exposure, centring and lock-on, focus / ADC / collimation helpers, Moon names and plate solving, Moon mosaics, mounts (OnStep, ZWO AM, Sky-Watcher, Celestron, iOptron, Meade built in; ASCOM, Alpaca, INDI; Find my mount), simulator, update check |

Details: [CHANGELOG.md](CHANGELOG.md). Downloads: [GitHub releases](https://github.com/sorenmik/planetary_imager/releases)
(`planetary-imager-<version>-windows-x64.zip`, `…-linux-x64.tar.gz`).

---

## Install

You need Python 3.11 or newer.

```bash
uv venv && uv pip install -e ".[gui,dev]"      # or: python -m venv .venv && pip install -e ".[gui,dev]"
```

**Cameras.** The libraries of the makers whose licence allows it come with the app: so far ZWO (MIT;
Player One has been asked to confirm its licence). They are not in this repository: `python scripts/fetch_sdks.py` downloads the pinned versions from
[planetary_imager_sdks](https://github.com/sorenmik/planetary_imager_sdks) and checks them (`scripts/run.sh`
and the build do it for you). Player One, QHY, SVBONY and the ToupTek-made brands (Altair, Omegon …) use the library
their own capture software or driver package installs; Camera setup (⚙ next to the camera list) shows
what was found and lets you choose the file. Each maker's licence is in `src/planetary_imager/sdk/<maker>/`
and in the release archive's `THIRD-PARTY-NOTICES.txt`.

* **Windows:** install the maker's camera driver (ZWO: zwoastro.com → Software → Camera Driver).
* **Linux:** to use the camera without root, install the maker's udev rules once, then reconnect the
  camera: `sudo install src/planetary_imager/sdk/zwo/linux-x64/*.rules /etc/udev/rules.d/` (other makers'
  software installs its own).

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

## Run

```bash
scripts/run.sh                   # asks: simulation or hardware (creates .venv on first run)
scripts/run.sh sim               # straight into the simulator
scripts/run.sh hardware          # the first real camera, the last real mount preselected
```

or directly:

```bash
planetary-imager --sim           # simulated camera and mount, connected
planetary-imager --hardware      # connects the first real camera
planetary-imager                 # connect devices yourself
planetary-imager --camera-probe zwo   # test a camera (zwo, playerone, qhy, altaircam …): frame rates,
                                      # 16-bit data, ROI moves; see docs/hardware-testing.md
planetary-imager --fake-mount onstep 9999   # a simulated mount controller for other software (also zwo,
                                             # meade, celestron, skywatcher, ioptron, alpaca, indi)
pytest                           # all tests run against the simulators
```

New here? The **[user guide](docs/user-guide.md)** walks through every tab, starting with the simulator.

## Build and release

```bash
scripts/make_executable.sh             # PyInstaller build for this OS -> dist/planetary-imager-<ver>-<os>-<arch>.zip|.tar.gz
scripts/make_release.sh 0.2.0          # set version, test, tag v0.2.0, push; GitHub builds a draft release
scripts/make_release.sh 0.2.0 --upload-only   # by hand: build here, add it to the draft (needs gh)
```

The version lives in one place, `__version__` in `src/planetary_imager/__init__.py`. From there it
reaches the window title, the Setup tab, each recording's `.txt` file, the archive and folder names, the
Windows file properties of `planetary-imager.exe` and the git tag `v<version>`. To release:

1. Write what is new under `## 0.2.0 — unreleased` in [CHANGELOG.md](CHANGELOG.md) and add a row
   `| 0.2.0 | unreleased | … |` to the [Releases](#releases) table above.
2. `scripts/make_release.sh 0.2.0`: sets the version, runs the tests, puts today's date in both places,
   commits, tags `v0.2.0` and pushes.
3. The tag starts [GitHub Actions](https://github.com/sorenmik/planetary_imager/actions), which tests and
   builds on Windows and Linux and puts both archives in a **draft** release, with the changelog section as
   its text. Only people with write access to the repository see a draft.
4. Try both archives from the draft on the
   [releases page](https://github.com/sorenmik/planetary_imager/releases), then press *Edit* and *Publish
   release*. Nothing publishes it for you. Running copies of the program then find it with their daily
   update check.

If the draft is no good, delete it and its tag (`git push --delete origin v0.2.0 && git tag -d v0.2.0`), fix
the problem and run step 2 again. After publishing, fix it in a new version instead.

To try the builds without a release: *Actions → Release → Run workflow*; the archives are at the bottom of
the run's page for 7 days.

PyInstaller cannot cross-compile, so each archive is built on its own system. The Linux one is built on
Ubuntu 22.04 and needs a system at least as new (glibc 2.35). Without GitHub Actions: on each system,
`git checkout v0.2.0 && scripts/make_release.sh 0.2.0 --upload-only`. The included camera libraries (those
in the manifest: ZWO) for that platform go into both, with their licences.

The screenshots and animations above are made by the program itself, with the simulator:
`python tools/docs/make_media.py` ([tools/docs](tools/docs/make_media.py)).

## Licence

MIT, see [LICENSE](LICENSE). Free to use, change and share; no warranty.

Moon data: NASA's Scientific Visualization Studio, "CGI Moon Kit" (LROC WAC mosaic, NASA/GSFC/Arizona
State University; LOLA elevation, NASA/GSFC), and the IAU/USGS Gazetteer of Planetary Nomenclature for
the feature names. All public domain.
