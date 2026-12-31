# Planetary Imager – Design

How the program works inside: architecture, hardware drivers, the image analysis, the lunar plate
solver, the Moon mosaic and the work that makes it fast. For how to *use* it, see the
[user guide](user-guide.md); for a quick overview, the [README](../README.md).

The program is a focused capture tool for lunar and planetary imaging with any telescope: it captures
SER videos and leaves stacking and processing to Planetary Stacker (its companion, a program of its own),
AutoStakkert!, WinJUPOS and similar tools. Every
hardware device has a simulator, so the whole program runs and is tested with no hardware attached.
It runs on Windows (x64) and Linux (x64 and ARM64).

## Contents

1. [Scope](#1-scope)
2. [Technology](#2-technology)
3. [Architecture](#3-architecture)
   [Package layout](#package-layout) · [Threads](#threads)
4. [Hardware support](#4-hardware-support)
   [Cameras](#cameras) · [Mounts](#mounts) · [Camera interface](#camera-interface) ·
   [Mount interface](#mount-interface) · [LX200 family](#lx200-family-onstep-zwo-am-meade) ·
   [Celestron](#celestron-driver) · [Sky-Watcher](#sky-watcher-driver) · [iOptron](#ioptron-driver) ·
   [ASCOM and Alpaca](#ascom-and-alpaca) · [INDI](#indi) ·
   [Connections and Find my mount](#connections-and-find-my-mount) · [Transports](#transports) ·
   [Adding a driver](#adding-a-driver)
5. [Simulators](#5-simulators)
6. [Capture pipeline](#6-capture-pipeline)
   [SER format](#ser-format) · [File naming](#file-naming-works-with-winjupos)
7. [Keeping the object centred: three layers](#7-keeping-the-object-centred-three-layers)
8. [Auto exposure](#8-auto-exposure-planetary-style)
9. [Sequencer](#9-sequencer)
10. [Focus helper](#10-focus-helper)
11. [ADC helper](#11-adc-helper)
12. [Mount lock-on](#12-mount-lock-on)
    [What is tracked](#what-is-tracked) · [Calibration](#calibration) · [Closed loop](#closed-loop) ·
    [Field rotation and meridian flips](#mount-type-field-rotation-and-meridian-flips)
13. [The real Moon: plate solving and feature names](#13-the-real-moon-plate-solving-and-feature-names)
    [Ephemeris and maps](#ephemeris-maps-and-rendering) · [Plate solver](#plate-solver) ·
    [Live labels](#live-labels-the-moon-tracker) · [Feature names](#feature-names)
14. [Moon mosaic](#14-moon-mosaic)
    [Planning](#planning) · [Running](#running-a-mosaic) · [Registration](#registration-on-lunar-features)
15. [The planets, the Sun and the Object view](#15-the-planets-the-sun-and-the-object-view)
    [The rotation limit](#the-rotation-limit) · [Measuring the image scale](#measuring-the-image-scale)
16. [Collimation helper](#16-collimation-helper)
17. [Performance: how it is made fast](#17-performance-how-it-is-made-fast)
    [Budget](#where-the-time-goes) · [Principles](#the-principles) · [Per feature](#feature-by-feature) ·
    [Benchmarks](#benchmarks) · [Keeping results identical](#keeping-the-results-the-same)
18. [GUI](#18-gui)
19. [Threading and safety](#19-threading-and-safety)
20. [Testing and tools](#20-testing-and-tools)
    [Versions and releases](#versions-and-releases)
21. [Roadmap](#21-roadmap)

---

## 1. Scope

| In scope | Not in scope |
|---|---|
| Video cameras for planetary work (ZWO ASI now; more [planned](#4-hardware-support)) | Long-exposure deep-sky imaging |
| Live view, region of interest (ROI), exposure, gain, offset, white balance, 8/16-bit, binning | Stacking, wavelets, derotation (a button opens the recordings in Planetary Stacker) |
| Auto exposure designed for planetary work | GoTo by object name (outside the Moon) |
| SER recording, raw Bayer (default) or debayered RGB | Plate solving against star catalogues |
| Flats and darks, recorded to match a recording | Applying them: the stacking program does |
| Sequences: N frames or T seconds, repeated every X minutes | Motorised focuser control (planned; the focus meter is ready for it) |
| Keeping the object centred: software crop, hardware ROI move, mount lock-on | Filter wheels (planned, see the [roadmap](roadmap.md)) |
| Focus helper (sharpness over time) | |
| ADC helper (blue-red dispersion vector) | |
| Collimation helper: defocused star, in-focus star, planet-limb hint, learned screws | |
| Lunar plate solving, live feature names, click to centre, GoTo by feature name | |
| Moon mosaic: planner fitted to the sunlit Moon, automatic slews, registration on lunar features | |
| Field rotation (alt-az mounts) and meridian flips | |
| Mounts: OnStep, ZWO AM, Meade/LX200, Celestron, Sky-Watcher, iOptron built in; others through ASCOM, Alpaca or INDI | |
| Simulators: camera, mount (in-process and behind each mount protocol), sky and optics | |

### Image scale

Everything that converts pixels to arcseconds uses one image scale:

`scale ["/px] = 206.265 × pixel_µm × bin / (focal_mm × barlow)`

The focal length, the Barlow or reducer and the aperture come from the Setup tab
(`Settings.effective_focal_mm`); the defaults (2500 mm, 1×, 254 mm) are only a starting point. A real
camera's pixel size and sensor come from its driver (optionally overridden on the Setup tab). The
simulator renders with the same focal length and aperture (`MainWindow.apply_optics` pushes them into
`SimSky.optics`), so the simulated image has the scale the app assumes. Changing the scale restarts the
Moon tracker (its last solve has the old scale) and replans the mosaic. The lock-on calibration is in
pixels and is not rescaled: after swapping a Barlow, calibrate again.

A Barlow's real factor depends on the distance to the sensor, so the Setup tab can measure the real scale
on the live image and correct the Barlow factor with it ([measuring the image scale](#measuring-the-image-scale)).

Simulated camera models, with the scale at 2500 mm as an example:

| Camera | Sensor | Pixel | Scale at 2500 mm | Full field of view |
|---|---|---|---|---|
| ASI178MC | 3096 × 2080 | 2.4 µm | 0.198 "/px | 10.2′ × 6.9′ |
| ASI120MC | 1280 × 960 | 3.75 µm | 0.309 "/px | 6.6′ × 4.9′ |
| ASI533MC | 3008 × 3008 | 3.76 µm | 0.310 "/px | 15.5′ × 15.5′ |
| Custom | any (Setup tab) | any | | |

---

## 2. Technology

* **Python ≥ 3.11**, **PySide6** (Qt 6) for the GUI and **pyqtgraph** for the plots.
* **NumPy + OpenCV** for all image work (debayering, resizing, moments, phase correlation, template
  matching, warping, FFT).
* **ctypes** bindings of the camera makers' SDK libraries (ZWO, Player One, QHYCCD, SVBONY, ToupTek and the
  brands it builds for). Those whose licence or written permission allows it (ZWO, Player One, SVBONY,
  ToupTek, MallinCam) come with the app, fetched by
  version from a release repository rather than kept in git; the others are loaded from the maker's own
  software, or a file chosen in Camera setup ([details](#camera-drivers-and-the-makers-libraries)).
* **pyserial** for mounts over USB/serial, and plain sockets for mounts over WiFi (TCP, UDP) and for
  INDI (TCP) and Alpaca (HTTP, `urllib`). **pywin32** (Windows only) for ASCOM drivers (COM).
* The **core has no Qt dependency**. The capture engine, analysis, guiding, sequencer, mosaic and lunar
  code are plain Python with threads. The GUI is a thin layer that reads engine state on timers, so
  every feature can be tested headless against the simulators.

---

## 3. Architecture

```mermaid
flowchart LR
    subgraph HW["hardware (abstract interfaces)"]
        CamIF[Camera]
        MountIF[Mount]
    end
    subgraph Drivers
        ZWO[ZwoCamera<br/>ctypes ASICamera2]
        SimCam[SimCamera]
        Native[Native mount drivers<br/>OnStep, ZWO AM, Meade, Celestron,<br/>Sky-Watcher, iOptron: serial/TCP/UDP]
        Std[ASCOM · Alpaca · INDI<br/>the maker's driver]
        SimMount[SimMount]
        FakeOS[Fake mount devices<br/>one per protocol, use SimMount]
    end
    Sky[(SimSky<br/>shared scene + pointing)]

    ZWO --> CamIF
    SimCam --> CamIF
    Native --> MountIF
    Std --> MountIF
    SimMount --> MountIF
    SimCam <--> Sky
    SimMount <--> Sky
    FakeOS --> SimMount
    Native -. "in tests" .-> FakeOS
    Std -. "Alpaca, INDI in tests" .-> FakeOS

    subgraph Core
        Engine[CaptureEngine<br/>acquire thread]
        Writer[SER writer thread]
        Stab[Stabilizer<br/>crop + ROI keeper]
        Taps[Frame taps]
        Seq[Sequencer]
        AE[AutoExposure]
    end
    subgraph Analysis
        Focus[FocusAssistant]
        ADC[AdcAssistant]
        Coll[Collimation]
        Track[Trackers<br/>disk / surface]
    end
    subgraph Lunar
        Solver[Plate solver]
        MT[MoonTracker<br/>labels]
    end
    subgraph Control
        Guide[LockOn guider<br/>+ calibration]
        Mosaic[Moon mosaic<br/>planner + runner]
        Field[SkyAngle<br/>field rotation]
    end
    GUI[Qt GUI]

    CamIF --> Engine
    Engine --> Stab --> Writer
    Engine --> Taps
    Taps --> Guide & Mosaic
    Guide --> MountIF
    Mosaic --> MountIF
    Mosaic --> Solver
    MT --> Solver
    Seq --> Engine
    Field --> Guide & Mosaic
    GUI --> Engine
    GUI --> Focus & ADC & Coll & AE & MT
    Track --> Stab & Guide
```

### Package layout

```
src/planetary_imager/
  notices.py              one line for the message list, from any module and any thread
  report.py               the log file, uncaught errors, the text of a problem report
  config.py               settings dataclass + JSON persistence (config/settings.json), the folders written to
  clock.py                the computer clock's error against an internet time server (SNTP)
  update.py               is there a newer version on GitHub? Its version numbers
  stacker.py              Planetary Stacker, the next step: where it is, which folder to open, starting it
  weather.py              the jet stream forecast (Open-Meteo, opt-in: the request carries the site's position)
  credits.py              the About window's content: the included camera SDKs (maker, version, licence), the
                          data sources, the libraries it is built with, the licence texts
  sdk/manifest.json       the camera SDKs the app includes (version, zips, SHA-256); the libraries themselves
                          are fetched into sdk/<vendor>/<platform>/ (not in git)
  hardware/
    camera.py             Camera ABC, CameraInfo, Frame, Roi, ControlRange (gain units), FrameQueue
    native.py             finding and loading the makers' libraries (LibSpec, platform tags)
    sdk_store.py          the SDKs the app includes: manifest, download, hash check, unpack
    mount.py              Mount ABC (goto_offset, wait_idle, slew speeds), PulseTimer, local sidereal time
    transport.py          SerialTransport / TcpTransport / UdpTransport (byte links to a mount)
    lx200.py              Lx200Mount (the LX200 family) + ZwoAmMount, MeadeMount; RA/Dec text formats
    onstep.py             OnStepMount(Lx200Mount)
    nexstar.py            CelestronMount (NexStar hand-controller protocol)
    synscan.py            SkyWatcherMount (motor-controller protocol, EQMOD's pointing model)
    synscan_altaz.py      SkyWatcherAltAzMount: the same protocol, azimuth and altitude, steered along the sky from here
    ioptron.py            IoptronMount (iOptron command language v3)
    ascom_common.py       AscomLikeMount: the ITelescope interface, shared by ASCOM and Alpaca
    ascom.py              AscomMount (COM, its own thread), Chooser, installed drivers, Platform installer
    alpaca.py             AlpacaMount (HTTP), discovery, device list
    indi.py               IndiClient (XML over TCP), IndiMount, IndiServer, install hints
    connections.py        the kinds of mount, their settings, make_mount(), settings migration
    detect.py             Find my mount: serial ports, WiFi addresses, Alpaca, INDI
    cameras/registry.py   the kinds of camera (backends), scan, open, settings migration, library status
    cameras/common.py     PullVideoCamera (SDKs with a video stream), ExposureLoopCamera (single exposures),
                          Align16 (16-bit data to the top bits)
    cameras/simulated.py  the simulator backend
    cameras/zwo/          sdk.py (ctypes bindings of ASICamera2) + driver.py (ZwoCamera)
    cameras/playerone/    sdk.py (PlayerOneCamera) + driver.py (PlayerOneCamera)
    cameras/qhy/          sdk.py (qhyccd) + driver.py (QhyCamera, live mode)
    cameras/svbony/       sdk.py (SVBCameraSDK) + driver.py (SvbonyCamera)
    cameras/touptek/      sdk.py (one binding for every ToupTek-made brand) + driver.py (ToupCamera)
    cameras/ascom_like.py AscomLikeCamera: the ICameraV3 interface, shared by ASCOM and Alpaca
    cameras/ascom_camera.py, alpaca_camera.py, indi_camera.py   the fallbacks; fits.py reads INDI's images
    sim/sky.py            SimSky: scenes, pointing, seeing, optics model
    sim/scenes.py         the planets and the Sun as at a moment (bodies.render), the Moon, a star
    sim/camera.py         SimCamera(Camera) and the simulated camera models
    sim/fake_sdks.py      stand-ins for the makers' SDK bindings (ZWO, Player One, QHY, SVBONY, ToupTek)
    sim/camera_servers.py fake Alpaca and INDI cameras, a stand-in ASCOM camera object
    sim/mount.py          SimMount(Mount)
    sim/onstep_server.py  fake LX200 controllers over TCP: OnStep, ZWO AM, Meade
    sim/nexstar_server.py fake Celestron hand controller
    sim/synscan_server.py fake Sky-Watcher motor controller (UDP), with its own axes
    sim/ioptron_server.py fake iOptron mount
    sim/alpaca_server.py  fake Alpaca telescope (HTTP + discovery)
    sim/indi_server.py    fake INDI server with one telescope
  imaging/
    ser.py                SER writer/reader
    debayer.py            Bayer helpers: debayer, bin2_luma, shrink, luma
    metrics.py            sharpness metrics, FocusAssistant
    tracking.py           disk finder, small copies, phase correlation
    autoexpose.py         planetary auto exposure
    detail.py             fine detail and noise of a raw frame, free of noise bias (the 2 × 2 cell's pixel pairs)
    exposure_advice.py    the burst, its blur curve and the best exposure
    stack_meter.py        the S/N of the fine detail in a stack of the running recording
    seeing.py             seeing in arcsec from the planet's image motion (G-tilt), its time scale
    adc.py                dispersion vector, AdcAssistant
    collimation.py        donut, in-focus star, planet limb, screw model
    moon.py               Moon phase, sky orientation, lit mask
  capture/
    engine.py             CaptureEngine: acquisition, taps, stabiliser hook, look-back, start and stop of a recording
    recording.py          Recording: its queue, limits and writer thread; RecordingFile: one SER file with .csv and .txt
    unfinished.py         recordings that were broken off: found at the start, and finished
    flat_dark.py          a flat or a dark that matches a recording: the camera set for it, the exposure found, the cover awaited
    snapshot.py           one frame as a PNG file
    planet_watch.py       is the planet cut off at the edge of the picture, or gone? Is it the planet, or only a moon?
    stabilizer.py         software crop + hardware ROI recentring (planet / surface)
    sequencer.py          N frames / T seconds, repeats
    object_memory.py      what each object was last recorded with, per camera and telescope
    naming.py             WinJUPOS-style file names + sidecar text file
  control/
    guiding.py            calibration, position sources, LockOn closed loop
    mosaic.py             planner, canvas, registration, runner
    field.py              field rotation (alt-az) and meridian flips
    sun.py                how near the Sun the mount points, or comes on a relative GoTo
  lunar/                  the real Moon
    ephemeris.py          Moon / Sun, libration, axis angle, topocentric (Meeus)
    maps.py               NASA LRO maps of the near side: with the program, or downloaded once
    render.py             the Moon lit and turned as at a given moment
    frame.py              MoonFrame: image px <-> sky <-> selenographic
    solver.py             lunar plate solving
    live.py               LiveSolver: solve the newest frame over and over in a thread
    tracker.py            MoonTracker: the Moon in the live preview (solve + follow)
    features.py           IAU feature names in an image (label overlay backend)
    grid.py               latitude / longitude lines
    data/moon_features.csv
  bodies/                 the Sun, the Moon and the planets as they look now (the Object view)
    catalog.py            sizes, IAU poles and rotation, Jupiter's Systems I and II, names
    ephemeris.py          positions, distance, phase, axis on the sky, central meridians (BodyView)
    moons.py              the planets' bright moons (fitted orbits), transits, shadows, events
    textures.py           drawn maps: Jupiter's belts and Great Red Spot, Saturn, Mars, the others
    render.py             ray-traced globe, rings, shadows; the Sun from today's SDO image
    sun_data.py           NASA SDO image + NOAA sunspot groups: download hourly, cache, offline
    grs_online.py         the Great Red Spot's longitude and drift: IMCCE JGRS, else Sky & Telescope
    info.py               the facts and the rotation limit
    data/satellites.json  fitted orbits (scripts/fit_satellite_orbits.py, from JPL Horizons)
  gui/                    PySide6: main window, live view, Object view, Moon map, collimation target, setup
                          windows, theme
    widgets.py            what the tabs and the other windows share: tooltips, number boxes, graphs, Panel
    tab_rows.py           the tabs beside the live view, in two rows
    exposure_bar.py       the strip under the live view: the histogram, the peak, exposure, gain and Auto
    record_bar.py         the bar below it: the look-back buffer, and how far a recording is
    shortcuts.py          the keyboard shortcuts: the keys, what they do, and when they do not
    doc_view.py           a document of docs/ in the Help window: the user guide, and this one
    night.py              night mode: a layer on every window that makes it red, but for the live view
    collector.py          Python's garbage collection, on the window's thread only
    tabs/                 the tabs beside the live view, one file each: capture.py, mount.py, moon.py ...
tools/
  perf/                   result + speed check for optimisation work (section 17)
  docs/make_media.py      the README's screenshots and animations, made with the simulator
```

### Threads

| Thread | Owns | Talks to |
|---|---|---|
| GUI (Qt main) | widgets, preview conversion, analysis of the shown frame (focus, ADC, collimation), Moon labels | engine (thread-safe getters/setters) |
| Acquire | `Camera.read_frame`, stabiliser | queue, taps, `move_roi` |
| Writer | SER file | — |
| Guider / centring | mount pulses | tap, mount (locked) |
| Moon tracker | plate solves every ~10 s, following at 8 Hz | newest frame, solver |
| Mosaic (+ its live solver) | mount GoTos, recording of tiles | tap, mount, engine, solver |
| Sequencer | start/stop recording | engine |
| Moon maps | come with the program; from source a one-time download | — |
| Object view | draws the picture every 2 s; Jupiter's moon events every 10 min of the time shown | GUI (`Bridge.call`) |
| Sun data | NASA SDO image and NOAA regions, at most hourly, only while the Sun is picked | cache file |
| Simulator scene | draws the planet again when it has turned (about every minute for Jupiter) | `SimSky` (lock) |
| Update check | one request to GitHub, at most once a day | GUI (`Bridge.call`) |
| Planetary Stacker | looks for it and for the last recording on the disk, starts it and waits for its end (to tell when it ended at once) | GUI (`Bridge.post`) |
| Mount connect | connecting a real mount (seconds: INDI starts a server, serial speeds are tried) | GUI (`Bridge.call`) |
| Mount disconnect | the mount has been told to stop: waits until it stands still and tracks, and closes the link. Closing the program waits for it | GUI (`Bridge.call`) |
| Mount position | the Mount tab's RA/Dec and tracking state, every half second | the panel reads the last answer |
| Mount drivers | ASCOM: one thread owns the COM object; Sky-Watcher: GoTo legs, timed pulse ends, and for alt-az ones the steering twice a second; INDI: the reader | the driver |
| Find my mount | one probe per serial port and address, at once (only when asked) | Mount setup, or the toolbar's ⟳ (signal) |
| Great Red Spot | one request to IMCCE (or Sky & Telescope), at most once a day | GUI (`Bridge.call`) |

**Garbage is collected on the GUI thread only** (`gui/collector.py`). Python runs its collector in whatever thread needs
it, and a Qt object deleted on another thread can end the program without a word. The camera drivers made that likely:
each picture left some garbage, so the collector ran on the acquire thread. They no longer do (`common.pointer`), the
collector is switched off, and a timer of the GUI thread runs it by Python's own limits.

---

## 4. Hardware support

The program talks to hardware through two small interfaces (`Camera`, `Mount`). Each driver implements
one of them; everything above (engine, guiding, mosaic, GUI) works with any driver.

Status: ✅ supported · 🔜 planned · — not planned. Supported means written from the maker's documents and tested
against simulated devices; what has been tried on real equipment is listed in
[hardware-testing.md](hardware-testing.md#6-what-has-been-tested).

### Cameras

| Vendor | Connection | Status | Notes |
|---|---|---|---|
| **ZWO ASI** (USB 2 and USB 3 cameras) | ZWO's `ASICamera2` SDK; included (MIT) | ✅ untested on hardware | Video mode (`ASIStartVideoCapture` / `ASIGetVideoData`), ROI moves while streaming (`ASISetStartPos`), 8/16 bit, serial numbers. Gain in 0.1 dB. |
| **Player One** | `PlayerOneCamera` SDK; **included** (Player One's written permission) | ✅ untested on hardware | Continuous exposure mode (`POAStartExposure(…, false)` / `POAGetImageData`). ROI width a multiple of 4. |
| **QHYCCD** | `qhyccd` SDK, live mode; **included** (QHYCCD's written permission); on Linux with QHYCCD's firmware and firmware loader (fxload, GPL), which `install-udev.sh` installs with the udev rules | ✅ untested on hardware | `BeginQHYCCDLive` / `GetQHYCCDLiveFrame` (polled). The ROI moves with the stream stopped. Gain has no stated unit. |
| **ToupTek family**: ToupTek, Altair, Omegon, MallinCam, RisingCam, OGMA, Bresser, Orion, TS, Meade, SVBONY's ToupTek-made cameras (SC571CC, SC715C) | the brand's own copy of ToupTek's SDK (`altaircam`, `omegonprocam` …); ToupTek's `toupcam`, MallinCam's `mallincam` and SVBONY's `svbonycam` **included** (their written permission); the others **not included** (no licence): the brand's capture software installs it | ✅ untested on hardware | One binding for every brand (library name and function prefix per brand). Pull mode with the SDK's event callback, RAW mode, gain in percent, black level as offset, digital binning. |
| **SVBONY** (SV105, SV205, SV305, SV405 …) | `SVBCameraSDK`; **included** (SVBONY's written answer; the Windows DLL needs Microsoft's `vcomp140.dll`: PySide6 brings it, and the build puts a copy next to the DLL, `scripts/check_windows_dlls.py`) | ✅ untested on hardware | ZWO-like video API; the ROI moves with the stream stopped. The camera keeps what another program set (gamma, sharpness, flip …: they change the raw data): its defaults are restored on connect, except the cooler's settings. |
| **ASCOM** cameras (Windows), **ASCOM Alpaca** (network), **INDI** (any system) | COM, HTTP, INDI XML | ✅ | Fallbacks for any other camera: single exposures one after the other, so a few frames a second at best. Alpaca images as ImageBytes when offered; INDI images as FITS. |

#### Camera drivers and the makers' libraries

Every kind of camera is a **backend** in `cameras/registry.py`: a module with `scan()` (the cameras that can
be opened now) and `open_camera()`. The toolbar's list scans every backend at once in threads, so a slow or
missing SDK only affects its own cameras; a backend's trouble (no library, no server) is reported, never
fatal. A camera is remembered by `backend:serial` (or `backend:model` when it has no serial), with its model next to it
(`camera_choice`, `camera_model`): ZWO's and ToupTek's scans name the model only, the serial number is known once
the camera is open. `registry.remembered` finds it again: the very one if its serial is known, else its model. The
list shows it as soon as the scan at the start finds it; until then, a simulated camera stands there.

Two base classes do the common work. `PullVideoCamera` is for SDKs that hand over the next video frame
when asked (ZWO, Player One, SVBONY, QHY, ToupTek): a driver maps a handful of `_sdk_*` calls (open,
format, start position, start, stop, read) and gets controls, ROI changes and moves (with a restart where
the SDK needs one) from the base class. `ExposureLoopCamera` is for the single-exposure interfaces
(ASCOM, Alpaca, INDI): a thread exposes with the ROI of the moment and queues the frames.

Gain units differ: ZWO's gain is in 0.1 dB, ToupTek's in percent (100 = unity), the others have no stated
unit. `ControlRange.unit` says which, and auto exposure steps the gain in decibels whatever the unit
(an unknown unit is taken to span 36 dB; one measured on a camera has a curve, `ControlRange.curve_db`: the ASI120MC
spans 30.4 dB, and its last quarter gives 4 of them). Saved gain, offset and white balance values are applied only to
a camera of the same family. 16-bit frames always carry the ADC's bits at the top; `Align16` detects
SDKs that send them right-aligned (some ToupTek versions, SVBONY's RAW12).

**Which libraries the app includes.** Only those whose licence clearly allows it, ZWO (MIT), and those
whose maker has given written permission: Player One, SVBONY (`svbony`, and `svbonycam` for its ToupTek-made
SC571CC / SC715C; the SV605 and SV705 use `svbony`), ToupTek (`toupcam`), MallinCam (`mallincam`) and QHYCCD
(`qhy`), all December 2026. A QHY camera on Linux shows up only after QHYCCD's udev rules have loaded its
firmware into it, with QHYCCD's `fxload` (GPL); so the Linux QHY zips also hold the firmware (`firmware/qhy/`),
`fxload` and its source (`fxload/`), unchanged. The build leaves such folders out of the program, which loads
only the library, and puts them next to the udev rules in the Linux download (`udev/qhy/`), whose
`install-udev.sh` installs rules, firmware and `/sbin/fxload` with one sudo, as QHYCCD's own installer does. SVBONY emails its SDK's download link, so its download is given to the script by hand
(`VendorSpec.manual`). svbonycam has no SDK download at all: its Linux builds come from INDI at a pinned commit
(`url#name` names each file), where SVBONY maintains them under CC BY 3.0, and its Windows library, another
version, from SVBONY's ASCOM driver installer, unpacked without running it (`VendorSpec.by_hand`, packed with
`--platform windows-x64`). A platform can therefore pin its own version, release, licence and source in the
manifest (`sdk_store.for_platform`). They are not kept in git: each version is a release of
[planetary_imager_sdks](https://github.com/sorenmik/planetary_imager_sdks) with one zip per platform
(library, licence, udev rules), pinned with its SHA-256 in `sdk/manifest.json`.
`scripts/fetch_sdks.py` downloads and checks them (the build and `scripts/run.sh` call it);
`scripts/update_sdks.py` makes the zips from the maker's download. It packs a maker without more only when a
person has read its licence and found that it allows redistribution (`VendorSpec.redistributable`: ZWO);
every other maker needs a permission file, the maker's answer with its date, sender and covered SDK versions
and its own words quoted. The permission file is **private**: the makers' emails are never published (it is kept
in `docs/permissions/`, ignored by git). The script checks the file and refuses an SDK version it does not
cover; every zip gets a short notice made from it instead (`LICENSE-<VENDOR>-PERMISSION.txt`: the maker, the
date, the versions, any notice the maker asked for; no email text), the release notes name only the maker and
the date, and the manifest records the maker, date, versions and the file's hash (`permission`).
A ToupTek-made brand's spec is one line (`_touptek_spec`: the same layout as ToupTek's download,
the version read from the brand's header with `VendorSpec.version_in`, since the file names carry only a
date).
The About tab (*Help*, `credits.py`) credits every maker whose SDK is included, with the SDK's version from the
manifest: ToupTek asks for that, and every included maker is credited the same way (`credits.MAKERS`: the
brand, its SDK, the company, and ToupTek as the maker of the brands' copies; a test checks that every maker
the packing script knows has an entry).
The other makers' libraries come from their own software; `hardware/native.py` looks in this order: the
file chosen in Camera setup (⚙ next to the camera list, `sdk_paths`), the maker's environment variable
(`QHY_LIB`, `ALTAIRCAM_LIB` …), the included copy, the maker's install folders, next to the executable,
the system's search. SVBONY's x64 library for Linux calls `libusb` but does not name it as needed, so Linux refuses
to load it alone; `LibSpec.linux_needs` names what is loaded before a library. The smoke test of a build loads every
included library (`registry.try_libraries`) and stops the build when one does not load.

**Testing.** `sim/fake_sdks.py` stands in for each maker's binding and renders a simulated sky, and
`sim/camera_servers.py` serves fake Alpaca and INDI cameras; `tests/camera_contract.py` runs the same
checks on every driver (controls, gain in dB, ROI rules, 8 and 16 bit, Bayer phase after a move).
`tests/test_native_sdks.py` checks each binding against the real library where it is installed, and
`pytest --camera=<backend>` runs the contract on a real camera. What to try by hand on real cameras and
mounts is in [hardware-testing.md](hardware-testing.md).

### Mounts

Two ways in. **Native drivers** talk to the most common mounts directly, over USB or WiFi, with nothing to
install, on Windows and Linux alike. **ASCOM, Alpaca and INDI** reach every other mount through its
maker's driver, which the user installs (the connection window helps).

| Protocol | Typical mounts | Link | Status | Notes |
|---|---|---|---|---|
| **OnStep / OnStepX** (LX200 dialect with extensions) | OnStep and OnStepX controllers, DIY and commercial | USB (9600) or WiFi (TCP 9999, 192.168.0.1) | ✅ | `onstep.py`. Position, GoTo, pulse guiding (`:Mg`), manual moves, tracking rates and on/off, GoTo speed, sidereal time, site, pier side. |
| **ZWO AM** (LX200 dialect) | AM3, AM5, AM7 | USB (9600) or WiFi (TCP 4030, 192.168.4.1) | ✅ | `lx200.py ZwoAmMount`. As OnStep, with ZWO's rates (`:R0#`–`:R9#`), status (`:GU#`), park state (`:Gps#`), guide rate (`:Ggr#`) and error codes (`e<n>#`); guide pulses only while tracking. |
| **Meade LX200** (classic / Autostar) | Meade LX200, LX90, Autostar handsets, LX200-compatible controllers | serial (9600), or a serial-to-network adapter | ✅ | `lx200.py MeadeMount`. Classic commands only: ACK for the alignment mode, `:U#` to high precision, guide pulses as timed `:Mn#`/`:Qn#` moves at the guide rate. No pier side. |
| **Celestron NexStar** hand-controller protocol | NexStar / NexStar+ / StarSense hand controllers: AVX, CGEM, CGX, CPC, SE, Evolution … | the hand controller's USB or serial port (9600) | ✅ | `nexstar.py`. Binary replies (read by length). Timed guide pulses in the motor controllers (firmware ≥ 6.12), else slow fixed-rate moves. Celestron's WiFi (SkyPortal: an internal protocol) and CPWI go through ASCOM. |
| **Sky-Watcher motor controller** (EQMOD's protocol) | Sky-Watcher / Orion equatorial mounts: EQ3–EQ8, HEQ5, EQ6-R, AZ-EQ5/6, Star Adventurer GTi; alt-az: AZ-GTi, Virtuoso, GoTo Dobsons | the mount's USB port (115200) or EQDIR cable (9600), PC-direct hand controller, WiFi (UDP 11880) | ✅ | `synscan.py`. The driver keeps EQMOD's pointing model, times pulses itself and runs GoTos in legs. Alt-az models refused (ASCOM / INDI). [Below](#sky-watcher-driver). |
| **iOptron** command language v3 | CEM26, GEM28, CEM40, GEM45, CEM70, CEM120 (and EC versions) | USB (115200) or WiFi (TCP 8899, 10.10.100.254) | ✅ | `ioptron.py`. Older iOptron mounts (v2 language) are recognised and sent to ASCOM / INDI. |
| **ASCOM** Telescope (ITelescope) | every mount with an ASCOM driver (Windows) | COM through `pywin32` | ✅ | `ascom.py`. `RightAscension`/`Declination`, `SlewToCoordinatesAsync`, `PulseGuide`, `MoveAxis`, `TrackingRate`, `Tracking`, `SideOfPier`, `SiderealTime`, `Site*`, `AlignmentMode`, `AxisRates`. |
| **ASCOM Alpaca** | OnStepX and WiFi mounts with Alpaca, ASCOM Remote, OpenAstro AlpacaBridge … | HTTP (any system); UDP 32227 discovery | ✅ | `alpaca.py`. The same interface as ASCOM, over the network. |
| **INDI** telescope | every mount with an INDI driver (Linux, Raspberry Pi, StellarMate …) | INDI XML over TCP (7624) | ✅ | `indi.py`. The app can start `indiserver` with the driver itself. |

Focusers: focusing is by hand with the [focus meter](#10-focus-helper); motorised focusers (ASCOM, INDI,
OnStep's focuser commands) are 🔜.

### Camera interface

```python
class Camera(ABC):
    info: CameraInfo                 # name, sensor size, pixel µm, is_color, bayer pattern, bit depth, binnings
    def open(); def close()
    def controls() -> dict[str, ControlRange]       # gain, exposure (µs), offset, wb_r, wb_b,
                                                     # bandwidth, high_speed, temperature ...
    def get_control(name) -> int; def set_control(name, value)
    def set_roi(Roi(x, y, w, h, bin), bit_depth)    # restarts the video stream if running
    def move_roi(x, y) -> Roi                        # moves the ROI while the stream runs
    def start(); def stop()
    def read_frame(timeout_ms) -> Frame | None
    def dropped_frames() -> int
    def override_sensor(kind)                        # "mono" / a Bayer pattern instead of the driver's; "" = its own
```

`Frame` holds: `data` (a 2-D uint8/uint16 array of raw Bayer or mono data), `roi`, `bayer` ("RGGB" and so
on, adjusted for the ROI's start position; `None` for mono), `timestamp` (UTC, as a float), `seq` (frame number),
`exposure_us`, `gain`, `bit_depth` and `meta` (a dict the pipeline uses to pass results along, e.g. the
planet's position and the shared small copy, section 17).

**Long exposures**: `read_frame` returns `None` after its timeout while the exposure goes on, and the engine
asks again every 100 ms (`READ_WAIT_MS`). What needs the acquire thread (a new ROI, Record, Disconnect) waits
that long at most, whatever the exposure.

**Frames on their way**: the makers' SDKs do not say which ROI and exposure a frame was taken with, and after a
change the frame being exposed and those waiting in the camera still have the old ones. `PullVideoCamera` labels
frames with the settings of the moment and marks the first 4 (`settle_frames`) after a change as unsure
(`Frame.roi_sure`, `Frame.exposure_sure`). The live view shows them. The ROI keeper, lock-on, the seeing reading and
the Moon tracker leave out frames with an unsure ROI; auto exposure, the exposure advice, the look-back and
recordings those with an unsure exposure; the mosaic both. Exposure and gain are locked while recording, and an ROI
move marks only the place, so a recording loses nothing once it runs. 4 is a guess on the safe side:
`--camera-probe` counts them on a real camera (*Delay*). Cameras that take single exposures, and the simulator,
know every frame's settings.

**No call under a read**: stopping an SDK's stream or closing its camera while another thread is inside its
"next frame" call can take the program down. `PullVideoCamera` holds `_read_lock` during a read; `stop`, `close`,
`set_roi` and `move_roi` tell a read to end and wait for it. When the SDK does not come back within 2.5 s
(`STOP_WAIT_S`: a bad cable, a hung driver) they raise a `CameraError` and leave the camera open.

**A read that hangs** (ZWO only): at 320 × 240 and 16 ms (in 16 bit also 18 ms), `ASIGetVideoData` never comes back on
an ASI120MC (measured 2026-12-26), although it is asked to wait 100 ms. The acquire thread was then inside it for good,
so not even "No pictures" was told. Here the rule above has an exception: when a read lasts longer than `hangs_after_s` (1.5 s), a
watcher thread stops the stream under it, which ended the read every time (over 20). The same exposure hangs again at once,
so the reading thread starts the stream with 1 % more (then 3 %, then 9 %), and tells the user when the pictures
come again. For other makers' libraries nobody has seen whether they stand such a stop: `hangs_after_s` is None.

ROI rules come from `CameraInfo` (`width_align`, `height_align`, `x_align`, `y_align`, `area_align`) and
are enforced in the base class: ZWO and SVBONY want widths in multiples of 8, Player One and QHY of 4, the
others of 2; heights are even, and the start x and y are **even**, so the Bayer phase never changes. The
ASI120 also needs `w*h % 1024 == 0`. The start goes to the nearest place that the rules allow.

ZWO's library rounds the start x down to 4 sensor pixels without an error (ASI178MC), and the driver asks it where the
ROI is: what `_sdk_start_pos` returns is the ROI that the frames are labelled with. But the library does not know
everything: the ASI533MC's sensor is read from multiples of 16, and the library still says 4. That showed only in the
pictures, by the sensor's own pattern. So `x_align` is 16 for every ZWO camera, which suits all three models measured.

**Mono and colour** are one field: each driver turns its SDK's answer (ZWO `IsColorCam`, Player One
`isColorCamera`, QHY `CAM_COLOR`, SVBONY `IsColorCam`, ToupTek `FLAG_MONO`, ASCOM / Alpaca `SensorType`,
INDI `CCD_CFA`) into `CameraInfo.bayer`, `None` meaning mono, and the base classes give every frame
`shift_bayer(info.bayer, x, y)`. Everything after the driver looks only at `frame.bayer`: the preview
(superpixel or grey), the analysis (2×2 means, which are luminance for both), the recording (SER ColorID 0
for mono; *debayered* is ignored for a mono frame), the ADC helper (needs colour), and the Capture tab (no
white balance row, no debayer choice for mono). So a new driver needs nothing for mono but that field.
`override_sensor` (the Setup tab's **Sensor**, kept per camera in `settings.sensor_override`) replaces
`info.is_color` / `info.bayer` after `open()` for drivers that report them wrongly; since the frames take
their pattern from `self.info`, it applies from the next frame. `reported_bayer` keeps the driver's own
answer.

`move_roi` moves the ROI while the stream runs where the SDK allows it (ZWO's `ASISetStartPos`, Player
One, ToupTek's `put_Roi`); otherwise (QHY, SVBONY, or a ZWO camera that refuses) it stops the stream,
moves the ROI and restarts.

### Mount interface

```python
class Mount(ABC):
    def connect(); def disconnect()
    def get_radec() -> (ra_hours, dec_deg)
    def pulse_guide(direction: 'N'|'S'|'E'|'W', ms)
    def is_pulse_guiding() -> bool
    def goto(ra_hours, dec_deg); def is_slewing() -> bool; def abort()
    def goto_offset(d_ra_arcsec, d_dec_arcsec)        # relative GoTo (base class: get_radec + goto)
    def wait_idle(timeout)                            # until no slew and no pulse
    def set_tracking_rate('sidereal'|'lunar'|'solar')
    def set_slew_speed(percent) -> bool               # GoTo speed, if the mount can
    def move(direction, rate) / stop(direction)       # manual jog buttons ('guide'|'center'|'find'|'slew')
    # optional (None when the mount cannot tell): for field rotation / meridian flips and the Moon's site
    def get_sidereal_time() -> hours; def get_latitude() -> deg; def get_longitude() -> deg
    def get_pier_side() -> 'E'|'W'|None
    def get_tracking() -> bool|None; def set_tracking(on)   # the Mount tab's "Tracking on"
    def get_alignment() -> 'eq'|'altaz'|None          # checked against the Mount tab's type on connect
    def aligned() -> bool|None                        # False: said on connect (it refuses GoTos)
    product: str; def describe() -> str               # what the mount calls itself, for the messages
```

Rules every driver keeps:

* **Pulses are in sky directions**: N raises Dec, E raises RA, on either side of the pier. Lock-on
  calibrates px per ms of pulse and turns the calibration 180° when the pier side changes. A driver that cannot be
  sure of this for Dec says so (`dec_follows_sky`: True, False, or None for "depends on the mount's firmware or
  driver"), see [meridian flips](#mount-type-field-rotation-and-meridian-flips).
* **`pulse_guide` returns at once.** Mounts that time pulses themselves get the command; the others get a
  start and a stop, timed by `PulseTimer` (one timer chain per axis; a new pulse replaces the old one).
  Pulses longer than the mount takes in one command are sent in pieces.
* **`goto` returns at once** and `is_slewing()` tells when it is done. The app only moves relative to where
  the mount points (`goto_offset`), so a mount's epoch (J2000 or JNow) or a constant offset in its RA/Dec
  does not matter.
* **All I/O is thread-safe**: one lock per connection (or one thread, for COM).
* **`abort` and `stop` leave the mount tracking**, and `abort` also ends a guide pulse (`PulseTimer.cancel`).

### LX200 family (OnStep, ZWO AM, Meade)

`Lx200Mount` holds the common commands; the dialects change what differs.

| Purpose | Command | Reply | Dialects |
|---|---|---|---|
| Identify | `:GVP#` | `On-Step#` / `OnStepX#`, `AM5#`, `Autostar#` … | Meade first sends ACK (`0x06` → `A` alt-az, `P` polar, `L` land) |
| Read RA / Dec | `:GR#`, `:GD#` | `HH:MM:SS#`, `sDD*MM:SS#` (low precision `HH:MM.T#`, `sDD*MM#` before `:U#`) | Meade's handsets send the byte `0xDF` for `*` (their display's degree sign) and `'` before the seconds, so replies are read as Latin-1 |
| Set target | `:SrHH:MM:SS#`, `:SdsDD*MM:SS#` | `1` / `0` (ZWO: `e<n>#`) | |
| GoTo | `:MS#` | `0` = OK; else a code (OnStep), `e<n>#` (ZWO), `1<message>#` (Meade) | |
| Slewing? | `:D#` (`:GU#` on OnStep and ZWO: no `N` while slewing; ZWO: `:Gps#` 2 = parked) | `#` when idle | OnStep answers `:D#` with "arrived" while it still catches up with the sky (4–5 s, measured on an alt-az mount with firmware 5.1), and refuses pulses, moves and GoTos until then |
| Pulse guide | `:Mg[nsew]DDDD#` | (none) | OnStep up to 16 s a command (in alt-az mode it turns the axes: see [Mount type](#mount-type-field-rotation-and-meridian-flips)), ZWO 9999 ms; Meade: `:RG#`, `:M[nsew]#`, wait, `:Q[nsew]#` |
| Move / stop | `:Mn# :Ms# :Me# :Mw#` / `:Qn#`… / `:Q#` | (none) | |
| Why not? | `:GE#`, right after a move or `:Te#` | two digits, `00` = it does it | OnStep only. It does not say that it refuses a move, and it refuses all of them from power-on until it has tracked once (17, standby). A refused GoTo gives the same number, less 14. A parked one answers 17 to a move too, but it refuses `:Te#` (9): after a 17 the driver looks for `P` in `:GU#` |
| Rate | `:RG# :RC# :RM# :RS#` | (none) | ZWO: `:R1#`, `:R4#`, `:R7#`, `:R9#` |
| GoTo speed | `:SX93,n#` (n = 1..5: 200, 150, 100, 75, 50 %) | `1` / `0` | OnStep only |
| Tracking rate | `:TQ#` sidereal, `:TL#` lunar, `:TS#` solar | (none) | |
| Tracking on / off | `:Te#` / `:Td#` | `1` | OnStep, ZWO; state from `:GU#` (`n` = not tracking) |
| Alignment | `:GU#` (OnStep `A`/`E`/`K`, ZWO `Z`/`G`), Meade's ACK | | |
| Sidereal time | `:GS#` | `HH:MM:SS#` | |
| Site | `:Gt#`, `:Gg#` | `sDD*MM#`, `sDDD*MM#` (west-positive; returned east-positive) | |
| Pier side | `:Gm#` | `E#`, `W#` or `N#` | not Meade |

### Celestron driver

The NexStar hand controller's serial protocol (Celestron's "NexStar Communication Protocol" and INDI's
driver). Replies are binary and end in `#`; they are read **by length**, because a data byte may be `#`.
A passthrough the motor controller does not answer comes back one byte longer.

| Purpose | Command | Reply |
|---|---|---|
| Echo, version, model | `Kx`, `V`, `m` | `x#`, 2 bytes + `#`, 1 byte + `#` (5, 6, 13, 14, 20, 23, 24: German mounts) |
| Aligned? GoTo running? Cancel | `J`, `L`, `M` | `1#`/`0#` (binary), `1#`/`0#` (ASCII), `#` |
| RA/Dec, GoTo | `e`, `r%08X,%08X` | `XXXXXXXX,YYYYYYYY#` (fractions of a turn × 2³²), `#` |
| Tracking mode | `t`, `T`+byte | 0 off, 1 alt-az, 2 EQ north, 3 EQ south |
| Site, pier side | `w`, `p` | 8 bytes (d, m, s, N/S, d, m, s, E/W); `E#`/`W#` (German mounts, firmware ≥ 4.15) |
| Fixed-rate move | `P` 2 axis 36/37 rate 0 0 0 | `#` (axis 16 = RA, 17 = Dec; rate 1..9, 0 stops) |
| Tracking rate | `P` 3 16 6/7 hi lo 0 0 | `#` (0xFFFF sidereal, 0xFFFE solar, 0xFFFD lunar) |
| Motor firmware | `P` 1 axis 254 0 0 0 2 | 2 bytes + `#` |
| Guide pulse | `P` 3 axis 0x26 rate centiseconds 0 0 | `#` (motor firmware ≥ 6.12; up to 2.55 s a command) |

West and north are the motors' positive directions; the Dec motor's turns over with the pier side.
`p`'s letter is the opposite of the side (INDI's mapping), and old hand controllers (to 5.24) have it
backwards in the south. Without timed pulses a pulse is a rate-1 move, which equatorial tracking keeps
running under. GoTo needs the hand controller's alignment; the message list says so on connect.

### Sky-Watcher driver

Sky-Watcher's motor controller protocol: `:` + command + axis (`1` RA, `2` Dec; an AZ-GTi refuses `3`, both) + hex data +
CR; reply `=` + data + CR or `!` + error code. Numbers are hex, **least significant byte first**
(0x123456 is sent as `563412`); axis positions are offset by 0x800000.

| Purpose | Command | |
|---|---|---|
| Firmware, mount code | `e1` | `AABBCC`: version AA.BB, mount code CC (≥ 0x80: made as an alt-az mount) |
| Features | `q1 010000` | 0x08: can be alt-az and equatorial (an AZ-GTi; without it, codes ≥ 0x80 are refused) |
| Gear | `a` counts per turn, `b1` timer frequency, `g` high-speed ratio | |
| Position, status | `j`, `f` (3 nibbles: tracking/GoTo, direction, fast; running; set up) | |
| Set up | `E` position, `F` done, each axis by itself | |
| Motion | `G` mode+direction, `I` step period, `H` GoTo steps, `M` brake steps, `J` start, `K` stop | |

* **Pointing model**: EQMOD's. At power-on the mount is at home (counterweight down, at the pole); a
  controller not yet set up is set up that way (RA 0x800000, Dec 0x800000 + a quarter turn) and starts
  sidereal tracking. RA = hour-angle model + local sidereal time (from the Mount tab's longitude); Dec and
  the side come from the Dec axis angle.
* **Turned by hand**: people switch the mount on, open the clutches and turn the telescope to the planet. The controller
  does not notice, so the model still stands at the pole. There RA and Dec cannot describe a small move (600″ to the
  north became 360″ to the south), so `goto_offset` moves the axes themselves. North or south is a guess then, but the
  same one for GoTos, pulses and buttons, so that lock-on and a click work. When the picked object is in the picture
  (after a calibration, before Lock, a click, Go to and a mosaic: `MountPanel.tell_position`), its position replaces the
  model's if they are more than 20° apart (`points_at`), with the pier side that is usual for its hour angle. If north
  turns round with that, so does tonight's calibration.
* **No pier side** is reported, as it is not known reliably; after a flip made elsewhere, calibrate again (the app asks
  for it when the object has crossed the meridian since the calibration).
* **North and south** (`_north`): the Dec motor turns the other way for north when the telescope is on the east side of
  the pier. The side comes from the model, so the buttons and the pulses go north on both sides, as the GoTos do. Within
  10° of the pole the last answer holds: the side changes there, and a mount just switched on stands on the border.
* **Speeds**: step period = sidereal day × timer frequency / counts per turn / rate; above 128× sidereal
  the high-speed mode, × the high-speed ratio.
* **Stopping** takes half a second after a fast move (240×: 900″ further). The status is wrong meanwhile: it says
  "tracking" and has lost the direction, and an axis that gets a new speed (`I`) then does not stop, but goes on the way it
  was going. Seen on an AZ-GTi, which tracked the wrong way after a fast move east. So the driver remembers which axes it
  told to stop, and waits until they stand still before anything else.
* **Pulses**: RA by changing the tracking period on the fly (1 ± guide rate), Dec by a slow move stopped
  after the pulse; the southern hemisphere turns RA round.
* **GoTo**: in axis steps from the model's slopes, low-speed below 640 s of sidereal motion (INDI's rule),
  then up to two short legs to make up for the sky that moved on; tracking resumes after it. A
  background thread runs the legs; `is_slewing()` is true while it runs.
* **Links**: serial tries 9600 then 115200 (EQDIR cables and hand controllers use the first, built-in USB
  ports the second); WiFi is UDP, one command per datagram, with one retry.

**Alt-az mounts** (`synscan_altaz.py`): the motor controller is the same one and only turns its axes, so the driver has to do
what the SynScan app does. An AZ-GTi can be both and cannot tell which: `make_mount` takes the class by the *Type* on the
Mount tab (`Mount.driven_as_type`), and a mount that does not fit is refused with the type to choose.

* **Axes**: azimuth from 0x800000 (north), counting up to the east; altitude from 0x800000 (level), counting up. A
  controller that was just switched on is set to both. RA and Dec come from there with the Mount tab's site and the
  computer's clock (no refraction, no model of a tilted tripod).
* **Following the sky** (`_steer`, twice a second in a thread): both axes get the speed of the sky at that place
  (`sky_rates`), and what they are off the aim is made up for in about 2 s. The aim is a place on the sky: after a pulse, a
  button or a stop it is where the telescope points then. A position more than 0.25° off means that somebody turned the
  telescope by hand (an AZ-GTi has encoders and notices that): it stays there. Below 0.02× an axis stands still.
* **Pulses and buttons turn the axes** (`pulses_turn_axes`): their speed comes on top of the sky's, and the other axis goes
  on. N is up, E is down in azimuth, as on an OnStep, so the calibration treats both alike.
* **The object in the picture** (`points_at`) replaces the position from 0.5° on (20° for the equatorial ones, which are
  only off when turned by hand): the speeds depend on it, 1° wrong is up to 16″ a minute. What the pulses do in the picture
  was measured and does not change with that, how the sky lies in it does (`MountPanel.tell_position`).
* **Disconnecting stops both axes**, which would otherwise go on at their last speed. When the mount does not answer, that
  is what they do; the thread goes on trying and catches up.

### iOptron driver

iOptron's "RS-232 Command Language" v3.10: `:MountInfo#` (4 digits, no `#`), `:GLS#` (site and status:
0 stopped, 1 tracking, 2 slewing, 3 guiding, 4 meridian flip, 5 tracking with PEC, 6 parked, 7 home),
`:GEP#` (RA/Dec in 0.01″, pier side, pointing state), `:SRA…#` / `:Sd…#` + `:MS1#` (normal) or `:MS2#`
(counterweight up: the driver keeps the current one, so a small move never flips), `:Q#`, `:ST1#`/`:ST0#`,
`:RT0..2#`, `:SRn#` + `:mn#` … `:qR#`/`:qD#` for moves (the document's directions: `:ms#` raises Dec),
`:ZS`/`:ZQ`/`:ZE`/`:ZC` + 5 digits for pulses (firmware from 2021; older firmware: `:Mn…#`), `:AG#` for the
guide rate. There is no sidereal-time command: it is computed from the site's longitude.

### ASCOM and Alpaca

`AscomLikeMount` maps the Mount API onto ITelescope; `AscomMount` (COM) and `AlpacaMount` (HTTP) only
supply "get a property", "set a property" and "call a method".

* **COM** objects belong to the thread that made them: one worker thread per driver creates it
  (`CoInitialize`), runs every call from a queue and pumps Windows messages in between. A 64-bit app can
  load only drivers built for 64-bit (AnyCPU); the error says so and points to Alpaca (ASCOM Remote).
* `PulseGuide` and a synchronous-only `SlewToCoordinates` run in the background, since some drivers only
  return when they are done; the pulse's end is timed locally as well.
* `MoveAxis` takes deg/s, capped by `AxisRates`; ASCOM leaves its sign to the driver (+ is taken as east
  and north), so manual buttons may be mirrored on some drivers. Lock-on does not use it.
* **Alpaca**: `GET/PUT /api/v1/telescope/{n}/{name}` with `ClientID` / `ClientTransactionID`; PUT
  parameters by their ASCOM names (`Direction`, `Duration`, `Axis`, `Rate`, `RightAscension` …);
  replies carry `Value`, `ErrorNumber`, `ErrorMessage`. Discovery: `alpacadiscovery1` to UDP 32227,
  answer `{"AlpacaPort": n}`; `/management/v1/configureddevices` lists the telescopes.
* **The Platform installer**: on the user's request, the newest `ASCOMPlatform*.exe` of the ASCOM
  Initiative's latest GitHub release is downloaded (its SHA-256 checked when GitHub gives one) and started
  with `os.startfile`, so Windows asks for permission. Installed drivers are read from the registry
  (`HKLM\SOFTWARE\ASCOM\Telescope Drivers`, 32-bit view); ASCOM's Chooser picks one.

### INDI

`IndiClient` speaks INDI's XML over TCP: `getProperties`, then `def…Vector` / `set…Vector` /
`delProperty` / messages, parsed incrementally (`XMLPullParser`, a made-up root element around the
stream), kept per device and property; numbers may be sexagesimal. The mount is the first device whose
`DRIVER_INFO` interface has the telescope bit (or that has coordinates). Properties used:
`CONNECTION`, `DEVICE_PORT`, `EQUATORIAL_EOD_COORD` (Busy while slewing), `ON_COORD_SET`,
`TELESCOPE_ABORT_MOTION`, `TELESCOPE_TIMED_GUIDE_NS/WE`, `TELESCOPE_MOTION_NS/WE`,
`TELESCOPE_SLEW_RATE` (by position: drivers name their rates differently), `TELESCOPE_TRACK_MODE`,
`TELESCOPE_TRACK_STATE`, `TELESCOPE_PIER_SIDE`, `GEOGRAPHIC_COORD` (longitude 0..360 east), `TIME_LST`,
`GUIDE_RATE`. A **GoTo** ends when the driver no longer says `Busy`. Drivers report the position all the time, with the
state in it, so a report that was on its way when the GoTo was sent says `Ok`: it counts only after the driver has said
`Busy` once (or not for `GOTO_ANSWER_S`), else the GoTo seemed to have ended before it began.
For a server on this computer the app starts `indiserver -p 7624 <driver>` and stops it on
disconnect; the driver list comes from INDI's XML files in `/usr/share/indi`. Install hints per
distribution come from `/etc/os-release` (`pkexec apt-get install indi-bin` on Debian-like systems).

### Connections and Find my mount

`connections.KINDS` lists the kinds (None, Simulator, the native ones, ASCOM, Alpaca, INDI), their links
and default settings; `make_mount()` builds the driver from a kind and its settings
(`Settings.mount_params[kind]`). Older settings (`"OnStep (USB serial)"`, the `onstep_*` fields) are
migrated on load. `Settings.mount_recent` holds the kinds set up or used, most recent first: the toolbar's
mount list shows None, Simulator, those (`short_label`: "OnStep · COM5") and what its ⟳ found, as the camera
list shows the cameras found. The toolbar's ⚙ opens Mount setup (`gui/mount_dialog.py`).

A **SynScan hand controller** (Sky-Watcher) answers Celestron's echo `Kx` too. The version tells them apart
(`nexstar.synscan_version`): a Celestron answers `V` with two bytes, a SynScan with six hex digits. It is listed as a
Sky-Watcher mount with the hint to switch it to PC Direct mode, and both drivers say so when it is not.

**Find my mount** (`detect.py`, only on request) asks, all at once in threads: every serial port except
Bluetooth ones (at 9600: Celestron `Kx`, Sky-Watcher `:e1`, LX200 `:GVP#` then ACK; at 115200: iOptron
`:MountInfo#`, Sky-Watcher), the mounts' own WiFi addresses (OnStep 192.168.0.1:9999, ZWO
192.168.4.1:4030, iOptron 10.10.100.254:8899, Sky-Watcher UDP 192.168.4.1:11880 and the SynScan app on
127.0.0.1), Alpaca discovery and an INDI server on this computer.

### Transports

Transports (`transport.py`): `SerialTransport(port, baud)`, `TcpTransport(host, port)` and
`UdpTransport(host, port)` (one command per datagram). Each driver sends everything through one
lock-protected `command()`, so the guider, the mosaic code and the GUI can share the connection safely.

### Adding a driver

* **Camera**: write `cameras/<maker>/sdk.py` (ctypes bindings with a `LibSpec`) and `driver.py`, usually a
  `PullVideoCamera` (or `ExposureLoopCamera` for single exposures) with `scan()` and `open_camera()`, and
  add a `Backend` to `registry.BACKENDS`. Add a fake of the binding to `sim/fake_sdks.py`, run
  `tests/camera_contract.py` on it, and a check of the real library to `tests/test_native_sdks.py`.
  `--camera-probe <backend>` tests a real camera from the command line. Include the library with the app
  (a spec in `scripts/update_sdks.py`) only if the maker's licence allows passing it on or the maker has
  given written permission (a permission file).
* **Mount**: subclass `Mount`. `get_radec`, `pulse_guide`, `goto` and `is_slewing` are enough for
  lock-on and the mosaic; the optional methods enable field-rotation compensation (sidereal time,
  latitude, pier side), `get_tracking`/`set_tracking` the Mount tab's switch. Keep the
  [rules](#mount-interface) on pulse directions and pier side.
* Add a kind to `connections.KINDS` (its links and default settings), build it in `make_mount()`, and
  teach `detect.py` how to recognise it, if it can be asked safely.
* Write a fake device on top of a SimMount (`hardware/sim/*_server.py`), add it to
  `connections.SIM_PROTOCOLS` and `--fake-mount`, and test the real driver against it, as the other
  drivers are.

---

## 5. Simulators

All simulators share **one `SimSky` object**, so a pulse sent to the SimMount really moves the image in
the SimCamera. This is what lets the guiding and mosaic code be tested end to end.

```mermaid
flowchart TB
    subgraph SimSky
        P["pointing offset (arcsec)<br/>mount position − target position"]
        D["target drift + periodic error<br/>(Moon vs sidereal, polar misalignment)"]
        S["scene: planet / Moon / star<br/>(RGB float image + arcsec/px)"]
        O["optics: focus offset, seeing,<br/>ADC dispersion, collimation error"]
    end
    SimMount -- "pulse / goto / move" --> P
    D --> P
    SimCamera -- "render(roi, t)" --> SimSky
    SimSky --> R["affine warp scene → sensor<br/>(rotation, scale, pointing, seeing tilt)"]
    R --> B[blur: seeing + defocus]
    B --> C["coma flare (collimation)<br/>R/B shift (dispersion)"]
    C --> N["photons × exposure × gain<br/>+ shot + read noise"]
    N --> M["filter (none, L, R, G, B, IR, CH4)<br/>Bayer mosaic or mono → uint8/16"]
```

* **The planets and the Sun** are drawn by the Object view's renderer
  ([section 15](#15-the-planets-the-sun-and-the-object-view)) as they look at the simulated date and
  time: the real phase, axis, central meridian, Great Red Spot, moons and their shadows, Saturn's ring
  tilt, and the Sun from today's SDO image (with a fixed granulation texture for focusing). A scene is about
  1100 px across (the Sun 3000 px); it is drawn again in a thread when the view's rounded key changes
  (Jupiter's central meridian by 0.5°, a moon by 0.05 radii, …), and the old one is shown meanwhile.
  Moons outside the scene image are drawn by the camera as small disks (`Scene.points`).
* **A star** shows the defocused donut of an obstructed telescope (the shadow of a 34 % secondary mirror)
  including a collimation offset.
* **The Moon** is the real Moon (section 13): the NASA maps rendered for the simulated date and time,
  seen from the simulated site, so the plate solver and the feature names can be tried end to end. The
  scene is redrawn when the libration or the light has moved on (about every half hour). Until the maps
  are downloaded a procedural Moon stands in.
* **Only the ROI is rendered**: one `cv2.warpAffine` from scene pixels to sensor pixels per frame and
  colour, so the Moon at full sensor size stays fast. The colours stay three separate 2-D planes, and the
  exposure is computed one Bayer site at a time (every 2nd pixel of every 2nd row: a quarter-size image of
  one colour), so the QE, gain and white balance are plain numbers.
* **A colour sensor's frame is drawn one Bayer site at a time** (`_render_sites`) when the blur is at least
  `SITE_MIN_SIGMA` (1.6 px, nearly always): each site is warped straight onto its own quarter-size grid with
  half the blur radius, and only in the box the planet covers. The sky around it is a stretch of ready-made
  noise (`_sky_noise`). It shows the same picture (blocks of 16 px differ by less than 1 of 255 levels). A full
  3096 × 2080 frame takes 3–50 ms (was 70–90 ms), a 640 × 480 one 0.4–2 ms (was 3–4 ms). A sharper picture
  and a mono sensor are drawn plane by plane as above.
* A **mono** sensor (`ASI462MM`, `ASI174MM`, or *Custom* with *Mono*) adds the three planes at every pixel
  (before the blur, so there is only one picture to blur) with its own QE (about three times a colour
  sensor's green pixels) and has no white balance.
* **Filters** (`Optics.filter`, the Simulator tab): a transmission for each of the scene's blue, green and
  red light, and a seeing factor (FWHM about λ^-0.2). The scenes have no infrared, so IR (685 nm long-pass)
  and CH4 (889 nm) pass a dimmer copy of the red. The camera's own sensor is unchanged: through R, a colour
  camera's green and blue pixels stay dark. A simulated filter wheel will set it.
* **Clouds** (`Optics.clouds_pct`, the Simulator tab) take away that share of all light.
* **Over the front** (`Optics.front`) puts an evenly lit cloth or the lid over the telescope: no sky, only light or
  noise. **Dust on the sensor** (`Optics.dust`) dims the corners by up to 30 % and adds round shadows that stay where they
  are on the sensor. Together they are there to practise and to test flats and darks. Neither is saved.
* **Noise**: shot and read noise are drawn as one Gaussian with their summed variance, taken as a stretch
  of a bank of normal values drawn once, starting at a random place each time (drawing 6 million values
  per frame took ~40 ms). Every pixel gets its own value in every frame and stacks average down as
  √N, but two frames' noise is the same pattern shifted by a large random amount: right for a simulator.
* **Seeing**: the image tilt follows an AR(1) random process, per axis Kolmogorov's for the aperture (σ² =
  0.17 (λ/D)² (D/r0)^(5/3), about 0.5″ RMS for 1.5″ seeing on 254 mm; `imaging.seeing.motion_from_seeing`), and the blur is a Gaussian
  whose full width at half maximum (FWHM) wanders around the seeing value.
* **The "focus knob"** (a slider) changes the defocus blur; it stands in for the user's hand on the
  focuser.
* **The "ADC" slider** changes the residual dispersion and its direction.
* **Collimation error** (magnitude and angle) offsets the secondary-mirror shadow in a defocused star, and
  adds a one-sided comatic flare to everything in focus, on the opposite side. Three hidden **collimation screws** (a
  direction and a gain per turn each) can be turned with buttons; turning one also moves the image
  (60″ per turn along the screw's direction), so the star has to be re-centred, as on a real telescope.
* **Real Barlow off by** (a slider, `Optics.barlow_error_pct`): the scene is rendered at a scale this
  many percent finer than the Setup tab's (`SimCamera.pixel_scale`), as with a Barlow further from the
  sensor than its label assumes. Everything else still uses the Setup tab's scale, so the Moon solves
  fail and the image scale measurement has something to find.
* **SimMount**: the camera is rotated by a configurable angle (default 23°) relative to RA/Dec, so
  calibration actually has something to find. Pulses move the pointing at guide-rate × 15.04 ″/s.
  GoTos speed up, cruise and slow down (top speed and acceleration on the Simulator tab, scaled by the
  GoTo speed % like OnStep, which speeds up over a fixed distance), so a mosaic tile step takes about a
  second, as on a real mount.
* **Mount type**: the simulated mount follows the type and latitude on the Mount tab. Equatorial: a
  *Meridian flip* button moves the telescope to the other side of the pier, which turns the image 180°.
  Alt-az: the image turns with the parallactic angle of the target, from the simulated date and time.
* **Fake mounts**: one fake device per protocol, each on top of a SimMount: LX200 over TCP in the OnStep,
  ZWO AM and Meade dialects, a Celestron hand controller, a Sky-Watcher motor controller (UDP, with its
  own axes and timers), an iOptron mount, an Alpaca telescope (HTTP and discovery) and an INDI server.
  The real drivers are tested against them. The Simulator's *protocol* setting in the connection window
  puts one between the app and the simulated sky, so the whole real driver is used while the image still
  comes from the simulator. Each can also be started on its own
  (`planetary-imager --fake-mount skywatcher 11880`; `--fake-onstep PORT` is the older form) to test
  other software.

---

## 6. Capture pipeline

```mermaid
flowchart LR
    Cam[Camera.read_frame] --> Acq{{"Acquire thread"}}
    Acq -->|every frame| Stab[Stabilizer<br/>track + crop]
    Stab --> Latest[(latest frame<br/>for preview)]
    Stab --> Taps[(frame taps<br/>guider, mosaic)]
    Stab -->|recording| Q[[bounded queue<br/>~1 GB]]
    Q --> W{{"Writer thread"}}
    W --> SER[(.ser file + timestamps)]
    W --> Side[(.txt sidecar)]
    Stab -. "object near edge" .-> ROI[Camera.move_roi]
    GUI[GUI 30 ms timer] --> Latest
```

* The **acquire thread** only reads, stabilises and hands frames on. ctypes releases the GIL during
  `ASIGetVideoData`, and OpenCV and NumPy release it for large operations.
* The **stabiliser** runs on every frame (section 7). It keeps the planet's position, the disk radius
  and the surface-match quality in the frame's `meta`, so the GUI and lock-on need not measure them again.
* The **writer thread** appends to the SER file. If the queue fills, frames are dropped and counted,
  never blocking acquisition.
* **Preview** is "latest wins": the GUI takes the newest frame on a 30 ms timer, converts it for display
  and runs the open tab's analysis on it at up to 15 Hz; its graph is drawn at most 6 times a second
  (`Panel.plot_due`: every measurement counts, but drawing is dear). While recording the preview drops to ~10 Hz
  and the analysis tabs pause, so the camera and the writer get the processor.
* **Clipped pixels** (`live_view.preview_bgr`): values at ≥ 98.5 % of full scale (`autoexpose.CLIP_LEVEL`,
  shared with auto exposure) are found on the 8-bit frame before the resize, stretch and gamma (one
  `minMaxLoc` when nothing is clipped). The mask is shrunk with the image by area averaging and every
  non-zero preview pixel is marked, so a lone clipped pixel survives. Marked pixels get diagonal stripes
  (a hot red, 4 px on, 4 px darkened) that crawl along with time, only inside the mask's bounding box.
  The strip under the live view counts the clipped values of the whole frame, beside its histogram.
* **Taps** are small bounded queues that background controllers (guider, mosaic) read frames from,
  without affecting acquisition.

### SER format

* A 178-byte header: `LUCAM-RECORDER`, ColorID (`0` for mono, `8..11` for Bayer RGGB/GRBG/GBRG/BGGR,
  `101` for BGR),
  little-endian pixel data, width, height, bit depth, frame count, observer, instrument and telescope
  strings, and the local and UTC start times.
* After the frames comes a trailer with one int64 UTC timestamp per frame, in .NET ticks (100 ns since
  0001-01-01). The frame count in the header is brought up to date once a second while recording
  (`HEADER_EVERY_S`) and when the file is closed, so a file the program never closed (a crash, a power cut)
  can still be read, only without the frame times. Those are in the frame log then.
* The file is written unbuffered. When a write fails (a full disk), `close()` cuts off the half frame and
  writes the header first: that needs no new space, so the whole frames before it are kept.
* The *LittleEndian* field is written as `0` with little-endian data. This is what FireCapture, SharpCap
  and AutoStakkert actually use; the original spec meant the opposite.
* **Raw Bayer is the default** (the best input for AutoStakkert). **Debayered** recording stores BGR
  with ColorID 101 and triples the file size.

### File naming (works with WinJUPOS)

`<out>/<Target>/<YYYY-MM-DD>/<YYYY-MM-DD-HHMM_T>-<Target>[-<tag>].ser`, where the time is the
**midpoint** of the capture (in UTC, T = tenths of a minute). Files are written under a temporary name
and renamed when they are closed. A `.txt` sidecar records the camera, ROI, exposure, gain, offset,
white balance, bit depth, frame count, frames per second, dropped frames and telescope, and how often the ROI moved on
the sensor (`ROIMoves`). The [user guide](user-guide.md#what-the-txt-file-tells-a-stacking-program) lists the lines for
stacking programs.

**Filter.** `RecordSpec.filter` goes into the file's name (`RecordSpec.ending`) and the `.txt`. It is what the user chose on the Capture tab;
the simulator sets it for its own camera (`CapturePanel.simulated_filter`), as a filter wheel will. It is not kept for the next
start: no filter in the files is honest, last week's is wrong.

**Scale and north.** `RecordSpec.focal_mm` with the camera's pixel size and the ROI's binning gives `ImageScale_arcsec_px`.
The rest is asked for in the writer thread when a file is finished, with the times of its first and last frame by the computer's clock
(`RecordSpec.setup`, `MainWindow.setup_lines`). The window's controls may not be read there, so the window keeps how the sky
lies on the picture (`note_orientation`: when a recording is set up, and twice a second while it records).
`control/field.py` (`north_lines`) turns that to both times with `SkyAngle.at`, the parallactic angle at another time, with the hour angle
the object had then. So neither the look-back seconds before Record nor a Moon solve from before the recording matters. On an
equatorial mount the camera turns with the sky and both are the same. A calibration from the other side of the meridian, on
a mount that does not tell its pier side, counts as `assumed`: the picture may be upside down. Tiles of a mosaic have these
lines too; flats and darks do not. The camera's serial number is left out, as recordings are passed on.

**Times.** Every time written (SER timestamps, the name, the `.txt`) is the frame's UTC time from the
computer's clock, plus `RecordSpec.time_correction_s`. `clock.py` measures the clock's error with SNTP
(RFC 4330): one 48-byte request to pool.ntp.org (then Cloudflare, Google), three exchanges, the one with
the shortest round trip kept; offset = ((t2 − t1) + (t3 − t4)) / 2, right to about half the round trip.
A reply must be mode 4, stratum 1–15, and echo the request's transmit time. The check runs in a thread
a few seconds after the start and every 2 hours (ten minutes' wait after a failure: offline, UDP 123
blocked). The `.txt` always gets `ClockError_s` (computer minus true time) with when and where it was
measured; with *Correct the recording times* the correction is minus that error, and `TimeCorrection_s`
records it. The app never sets the clock: that needs administrator rights.

### Flats and darks

They are recorded, never applied (`capture/flat_dark.py`, the Flats and darks tab). A stacking program applies them, can do it
again another way, and a wrong flat then spoils nothing. A correction written into the recording could not be taken out.

* **What must match.** Dust shadows, the glow and hot pixels stay in one place on the sensor. So the frames of the recording and
  those of the flat or dark must show the same pixels, with the same binning, bit depth, gain, offset and white balance, and a
  dark needs the same exposure. `Taken` holds all that for a recording; `CaptureEngine.last_light` keeps it for the last
  recording of an object (`RecordSpec.kind` "light").
* **When none fits.** The software crop cuts another part out of each frame, and the ROI keeper moves the ROI: either moves the
  dust in the recording. `Taken.moves` counts it, the tab warns, and the `.txt` has it. Holding the object with the mount
  avoids it, so the tab has one checkbox for both settings. They stay on by default: for planets they matter more than a
  flat.
* **A run** (`FlatDarkRun`, a thread of its own) turns the crop and the keeper off, sets the ROI, bit depth and controls of
  the recording, takes its frames through the normal recording, and puts everything back, also after an error or Stop.
  Lock-on lets go first: under a cloth there is nothing to follow.
* **A flat's exposure.** Four frames are averaged in 16 × 12 parts, for each colour. The brightest colour should be at 55 % of
  full scale on average, and its brightest part at 80 % at most. Up to 20 looks, at most 1 s of exposure (or the
  recording's own, if that is longer). It refuses light that is too weak or too strong, and a picture with a part darker than
  20 % of its brightest one: that is an object on a dark sky, not a lit surface. Two things it only says: detail left over after
  a smooth surface is taken out (more than 4 %: craters, or much dust, which it cannot tell apart), and light that changes by more
  than 2 % from frame to frame (a flickering lamp).
* **A dark** starts when the picture has been dark for a second: no part of it brighter than the others beyond what noise
  explains, after a median filter that takes hot pixels out. This cannot tell a covered telescope from an empty
  dark sky, and strong amplifier glow can keep it waiting. The button *It is covered: record now* is for the second case, and
  the tab asks for the lid.
* **Files.** Beside the recording, with the tag `flat` or `dark`; the `.txt` has `Kind` and `MadeFor`. They do not count as a
  recording of the object, so its remembered settings (section 8) stay.

---

## 7. Keeping the object centred: three layers

```mermaid
flowchart TB
    F[new frame] --> T["track object<br/>(planet: disk centroid,<br/>surface: phase correlation on a small copy)"]
    T --> L1{"software crop enabled?"}
    L1 -- yes --> C["crop output window (even offsets)<br/>centred on object → recorded frame"]
    L1 -- no --> P[frame unchanged]
    T --> L2{"object farther than 25 % of the<br/>margin from the capture ROI centre?"}
    L2 -- yes --> M["Camera.move_roi (even x, y,<br/>kept inside the sensor)"]
    T --> L3{"lock-on active?"}
    L3 -- yes --> G[guider: PI loop → mount pulses]
```

1. **Software crop**, every frame: capture an ROI that is slightly larger than the output (default
   margin 64 px) and record a window centred on the object. This fixes small drift and removes most image
   motion. Offsets are kept even, so the Bayer pattern is preserved. The output size is always the ROI
   size the user chose; the margin only changes how much is *read* (capture ROI = output + 2 × margin),
   so changing it never changes the saved frame or the image scale. Crop and margin are locked while
   recording, so a SER file never changes size.
2. **Hardware ROI move**: when the object moves too far for the margin to absorb, the capture ROI is
   moved on the sensor (at most every 0.5 s).
3. **The mount (lock-on)** keeps the object near the sensor centre, so steps 1 and 2 never run out of
   room.

The stabiliser has two modes, chosen with Follow on the Capture tab. It is not detected
automatically: at the Moon's limb a disk finder would find the lit patch and chase its centre, and
switching methods in the middle of a recording would make the frame jump.

* *Planet*: the disk centre is found in every frame (`locate_disk`, section 17).
* *Surface* (Moon, Sun): each frame is matched against a reference frame by phase correlation on a copy
  320 px wide, and the crop follows the measured shift. ROI moves of the keeper are included in the
  measured shift, so the reference stays valid. The peak of the match map is looked for after a light
  smoothing (`tracking.follow_shift`): the highest single pixel is a noise pixel in 4–24 % of the frames of a
  seeing-blurred Moon or Sun, while the true peak is a few pixels wide. A poor match (clouds, blur) keeps the last crop; 3 s
  without a good match takes a new reference. So does another exposure or gain unless the match is still solid
  (`SURFACE_GOOD_RESPONSE`): a burnt-out reference matches by chance. Another object restarts the tracking
  before the next frame is read (`CaptureEngine.new_object`). While the mount moves the field on purpose (calibration,
  centring a clicked spot, Go to) the surface stabiliser pauses and then holds the new field.

---

## 8. Auto exposure ("planetary" style)

The goal is **short exposures** that freeze the seeing, then **just enough gain** to bring the
histogram to the target level.

```mermaid
flowchart TB
    S[frame] --> H["level = bright percentile of the object<br/>clip = fraction of object pixels at maximum"]
    H --> F{"clip > 0.2 %?"}
    F -- yes --> K["factor = 0.6"]
    F -- no --> K2["factor = target (75 %) / level"]
    K & K2 --> C["clip factor to 0.2 … 5<br/>converged if |ln factor| < 0.06"]
    C --> D{"factor > 1?"}
    D -- "yes (too dark)" --> E1["raise exposure up to the limit<br/>(the user's maximum)"]
    E1 --> G1["anything left over → raise gain<br/>(+200·log10, i.e. 0.1 dB steps) up to max gain"]
    D -- "no (too bright)" --> G2["lower gain first, down to min gain"]
    G2 --> E2["anything left over → shorten exposure"]
    G1 & E2 --> W["damp (factor^0.7), apply,<br/>skip 2 frames, repeat"]
```

**The level is the object's** (`measure_level`), from a histogram of every pixel: a star or Uranus is a few
hundred of the six million pixels of a whole sensor, and a sample of the frame would miss it, read "too dark"
and go to the highest gain. On dark sky the object is what is brighter than the sky plus five times its noise;
of fewer than 20 000 such pixels, the ones without neighbours are hot pixels and do not count. When the
object fills the frame (the Moon, the Sun) it is the brighter part of it. 2–7 ms for a whole sensor.

**As far as the camera goes**: the shortest exposure is the camera's own (`ControlRange.min`). When a camera
stays where it was although a change was asked for twice in a row, Auto has converged there too: in daylight
it ends, and says that the picture stays too bright.

**Nothing in the picture** (`ExposureLevel.found`): a dark picture in which nothing but lone pixels stands out. Continuous
leaves the exposure and gain as they are when what it saw is gone (`AutoExposure.step(hold=True)`), and says so; it went
to the highest gain before. It looks again when it is back, another object is picked, or a value is set by hand. Once does
go up, as the object may only be too dark, and says so when it ends at the highest gain with nothing to see. From then on it looks
out (`CapturePanel._look_out`): something in three previews in a row starts it again, unless the exposure or gain was changed. A
recording that is started meanwhile gets a warning, as its settings stay as they are.

Modes: **Once** (converges, then stops; an exposure or gain set by hand stops it too) and **Continuous**
(preview only, never while recording). The Moon mosaic sets one exposure for all tiles itself (section 14).

**One file, one set of settings** (`CapturePanel.locked`): while a file is recorded, a Moon mosaic runs or
the best exposure is measured, exposure, gain, the other camera settings, the ROI and the stabilising
choices are greyed out and refused. Record itself waits while the best exposure is measured, because the
burst changes the exposure. Between the captures of a timelapse they are free again.

**The simulator's first picture** (`CapturePanel.first_picture`): when it is connected or shows another
object, the area read goes back to the middle of the sensor and *Once* runs by itself, as the objects differ
by a factor of thousands. Not when the object has just got the settings of its last recording (below). A real
camera keeps its settings: the telescope may not point at the object yet, and on empty sky auto exposure ends at
the highest gain.

**Each object's own settings** (`capture/object_memory.py`, Qt-free; `Settings.object_settings`): exposure, gain,
ROI size, binning and bit depth of its last recording, one memory per object, camera (`CameraRef.key`) and
telescope (effective focal length and aperture, the same up to a ratio of 1.10).
* *Written* by `CapturePanel._note_recording` when `CaptureEngine.recordings` has gone up (the slow tick, and before
  the object changes). The values are locked during the recording, so they are the file's. A recording is the sign
  that they were good; values used for finding or focusing never get in, nor those of a recording in which nothing
  was seen (clouds). A Moon mosaic's tiles count for the Moon, but not the full sensor it takes by itself.
* *Read* by `CapturePanel._recall` when the object changes, a camera connects, or the Setup tab's telescope has
  been left alone for a second and is another one. While something records or a sequence runs, another telescope waits for
  the end (`_busy`), and another object cannot be picked (`object_locked`; nor another scene of the simulator): the files
  are named after one. While a capture waits for good seeing it can, because that capture follows the object picked.
* Without a memory for this telescope, the newest one with this camera is the start when an object is picked. When
  only the telescope changed, the values set now stay. Both messages ask for *Auto once*.
* Using a measured Barlow factor loads nothing (`same_telescope`): the picture has not changed.

**Fixed exposure** (`AutoExposureSettings.fixed_exposure`; the Capture tab's *Exposure: Fixed*, set by
the exposure advice's **Fix**): the exposure is left as it is, also beyond the maximum, and the whole
factor goes to the gain. `AutoExposure.limited` says "top" or "bottom" when the level is off but the gain
(and, in Auto, the exposure) is at the end of its range; the tab shows it instead of "converged". The
mode is not saved, and picking another object returns to Auto.

### Exposure advice (`imaging/detail.py`, `imaging/exposure_advice.py`)

**Detail without noise bias.** Each 2 × 2 cell holds two pixels that sample the same picture with
independent noise: the greens of a colour sensor, a diagonal pair of a mono one. On the planet's box
(the stabiliser's disk, with a margin; the middle of the frame for the Moon and the Sun), the two
half-resolution grids are windowed and transformed. In a band of fine detail, 0.2–0.6 of the diffraction
cutoff D / (λ f) (λ = 0.55 µm; at most 0.42 cycles per half-resolution pixel), the cross-spectrum
A · conj(B), with the half-pixel offset between the grids turned back (exp(2πi f·Δ)), is the picture's
power free of noise on average; each grid's own power minus it is the noise. The other pair (red and blue,
the other diagonal) gives its power in the band with noise of its own: frames are chosen on that one and
measured on the first, so the noise that made a frame look good is not counted as its detail.

**The burst.** One second at the set exposure Tc (noise and clipping: more than 0.1 % of the box at full
scale is refused), then two seconds or 800 frames at T0 = min(Tc / 4, 2 ms), never shorter than the camera
allows. The frames are cut to the box as they arrive (a tap of 256 frames). Sums of k = 2, 3, 4, 6 … 64
neighbouring frames, starting every k/2 frames, stand for an exposure as long as their time span (gaps
between frames included); for each k the best quarter (by the other pair) gives the detail and its
standard error (√2 larger for overlapping sums). Points less than 3 standard errors above zero are not
used; with none, a burst at Tc / 2, then at Tc, is tried. The median frame interval must be under
max(6 ms, 2.5 T0).

**The advice** answers one question: recording for a given time and stacking, which exposure T gives the
stack the most signal-to-noise in the fine detail? Three things pull against each other: a long exposure
smears the moving air, a short one pays the read noise for little light, and below 1 / (the camera's frame
rate) a shorter one only throws light away. The figure of merit is built in four steps, all at the gain
of the burst:

1. *The smear, from the sums.* Without smear, a sum of k frames has k times the detail amplitude of one
   frame, so k² times its power. The measured power divided by k² (**detail per frame**) is therefore one
   burst frame's detail times the share that survives the air's motion over the sum's time span T.
2. *A real exposure T* collects T / T0 times the light of one burst frame: its detail power is
   (T / T0)² × detail per frame (T).
3. *Its noise power* is a + b T: read noise, once per frame, plus the light's own, growing with T. a and b
   come from the noise measured at T0 and at Tc (all photon noise if a would be negative, all read noise
   if b would).
4. *The stack.* N frames have N times the signal-to-noise squared of one, and a second gives
   min(fps the camera reached, 1 / T) of them.

Multiplied, the stack's signal-to-noise squared is proportional to

    min(fps the camera reached, 1 / T) × (T / T0)² × detail per frame (T) / (a + b T)

Its limits are the familiar rules. With photon noise only (a = 0) and no frame rate limit it is detail per
frame (T) / b: shorter is never worse. With read noise only it is T × detail per frame (T) / a: longer is
better until the smear takes more than the light gives. Below T = 1 / fps it rises with T.

It is worked out for every reliable point and for Tc (log-log between the points; beyond the last, the
last slope carried on, never rising). The highest is the advice, with its gain over Tc.

**Time.** Two and a half seconds of pictures, and up to 800 frames with 11 sums of them to measure. That took 8 s for Jupiter
and 14 s for the Moon. Now 2.5 and 4.5 s: OpenCV's Fourier transform instead of NumPy's (the same to 1e-7), boxes of a size it
is fast at (`detail._fast`), nothing measured twice, and up to four cores, each adding up its own frames.

**Ties.** The advice is the highest of a dozen noisy points, so the highest alone says too much. Each
point's signal-to-noise has the relative error se / (2 × power) (half the detail's: a square root). The
points around the best whose signal-to-noise is within one standard error of the difference
(√(e_best² + e²), the points taken as independent) are named as equally good (`Advice.tie_range_s`), and
Tc likewise (`Advice.current_tied`, with the error of the nearest point). Fix still uses the highest.

**What it leaves out.** a and b hold at the burst's gain, but a shorter exposure is run at a higher gain,
where most sensors have less read noise in electrons (and 8-bit data less rounding): short exposures are
somewhat better than worked out, so the advice leans long. Two seconds of air stand for the session, and
the stacker is taken to line the frames up equally well at every exposure.

**Fix** sets the advised exposure, moves the gain by 20 log10(Tc / T) dB (ControlRange.to_db / from_db)
within the camera's range, fixes the exposure (section 8) and runs auto exposure once, on the gain only.

**The simulator** blurs each frame by the seeing's motion during the exposure: the image motion and the
blur's log are Ornstein-Uhlenbeck processes with the correlation time *seeing time scale*; of the motion's
variance σ², the share 2/x (1 − (1 − e^(−x)) / x), x = T / τ, stays in the exposure's mean position and the
rest smears the frame, and the blur's spread shrinks by the same share. Summed short frames and one long
frame then lose detail alike.

---

## 9. Sequencer

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Recording: start
    Idle --> Seeing: start, with the seeing trigger
    Seeing --> Recording: good for long enough, or the trigger turned off
    Seeing --> Idle: stop
    Recording --> Recording: frame written
    Recording --> Closing: frames ≥ N or elapsed ≥ T or stop
    Closing --> Waiting: repeat left and interval set
    Closing --> Idle: done
    Waiting --> Recording: now ≥ last start + interval
    Waiting --> Seeing: the same, with the seeing trigger
    Waiting --> Idle: stop
```

`SequenceSpec(target, max_frames|None, max_seconds|None, repeat_count (0 = ∞), interval_s|None)`. If
both N and T are set, whichever is reached first ends the capture. The interval is measured **start to
start**, so timelapse frames are evenly spaced.

**Seeing trigger** (`SeeingTrigger`, `SequenceSpec.trigger`). Before each capture the sequencer's thread looks at the seeing
five times a second (state `seeing`), until it has been at the limit or better for `hold_s` seconds without a break; a
worse reading, or none, starts the count again. A reading is compared as it is shown, with one decimal: with 1.04″ on the
screen as "1.0″" a limit of 1.0″ is met. `limit`, `hold_s` and `on` may be changed while it waits, and the Sequence tab
sets them twice a second, together with the `RecordSpec` (`SequencePanel._follow_trigger`): an hour can pass, and the
object, the length or the folder may be another one by then. Choices:

* **It waits, it does not refuse.** Without any chance of a reading (Surface, no image scale) Record starts at once and
  says so, since a trigger left on from Jupiter would else keep the Moon from being recorded. Picking the Moon *while* it
  waits does not start anything; only turning the trigger off does.
* **The look-back buffer makes up for the delay.** A reading is the mean of 5 s (`seeing.WINDOW_S`) and must hold for
  `hold_s`, so the start comes up to `hold_s` + 5 s after the air calmed down. The capture takes that much from the buffer
  (`SeeingTrigger.before_s`), not the look back that is set for one's own Record, and `SequencePanel.keep_s` sets the
  engine's buffer to it. How late the reading is, from simulated motion on 254 mm with a limit of 1.5″ (median): 2.6 s from
  2 to 1″, 4.0 s from 3 to 1″, 4.2 s from 4 to 0.6″, 5.4 s when 2.5″ became 1″ over 4 s. So 5 s hardly ever loses
  good seeing, and leaves 0 to 3 s of the bad seeing before it in the file.
* **It does not end a capture** when the seeing gets worse: the stacking program sorts the frames by quality anyway, and
  a file cut short may be too short for a clean stack.
* A reading flagged as too good (a long exposure) counts: the limit is chosen from the graph, which has the same readings.
* The interval counts from the real start of the last capture; the next one waits for its time first, then for the seeing.

**The code** is in `capture/recording.py`. `Recording` has the queue between the two threads: `take` (acquisition
thread) queues a frame, marks a cut and ends the recording at its limit; `write` (writer thread) saves the frames until
then and returns the result. `RecordingFile` is one file from its `.part` name to its WinJUPOS name, frame log and `.txt`
file. Neither needs the engine or a running camera, so each step has its own test (`test_recording.py`).

**A recording always ends** with a `RecordResult`. An error in the writer thread stops the recording,
empties the queue and ends up in `RecordResult.error`, together with the frames saved until then; if not one
frame was saved, no file is left behind. A finished file that another program holds for a moment (a virus
scanner, a sync folder) is renamed again after `RENAME_WAITS_S`; if that never works it keeps its
`.recording-….ser.part` name and the error says so. A ROI move the camera refuses is logged, and the
recording goes on.

**When the program dies** while it records, three files are left: `.recording-….ser.part` with the frames, `.recording-….csv.part`
with their times (saved once a second, `SAVE_EVERY_S`; the longest row took 0.23 ms with it and 0.20 ms without) and
`.recording-….ser.txt` with the settings, which `RecordingFile.begin` writes at the first frame, with the line `Unfinished=True`. Planetary
Stacker finds them under these names. A file that is finished gets the usual `.txt` and this one is deleted.

`capture/unfinished.py` finds such recordings three seconds after the start of the program, and a bar above the live view offers to finish
them. Files that were written to in the last minute are left alone: another copy of the program may be recording. The frames' times
come from the frame log; those of its last second follow in the usual step. The file is renamed last, so that it is found again when
something goes wrong on the way. The `.txt` then has the line `BrokenOff=True`.

**Cutting a capture into files** (`RecordSpec.segment_s`, the Sequence tab's *Files*). The acquisition
thread marks the first frame at or past `segment_s` after the current file's first frame (not the capture's last one,
which would be alone in a file); the marker
travels with that frame through the write queue (a frame dropped because the queue is full passes it on
to the next one), and the writer closes the file just before it. So the cut happens in the order the
frames were taken and none is lost or repeated. Each file gets its own name (its mid time), its own
`.txt` (`Segment`, `SegmentLength_s`, its own frames and dropped frames, with those dropped while the file before it was
being closed) and lands in the folder of the capture's start date. `RecordResult.segments` lists the files; N and T count the whole capture, and a
cut capture may run without either. *Cut at the rotation limit* uses `bodies.info.rotation_limit_s`
when the capture starts, rounded down to a whole second (at least 10 s).

**Look-back buffer** (`CaptureEngine.lookback_s`, `RecordSpec.lookback_s`). While not recording, the
acquisition thread keeps the processed frames of the last `lookback_s` seconds in a deque, at most
`LOOKBACK_MAX_BYTES` (512 MB). Frames are fresh arrays from the drivers (the write queue holds them the same
way), so nothing is copied; a software crop is copied out of its sensor frame, and `_light` leaves the small
copy for the surface match out, so neither keeps the whole sensor frame in memory. `start_recording`
sets up the recording and then, through `call()` (in the acquisition thread, between two frames), moves the
buffered frames of the last `RecordSpec.lookback_s` seconds into the write queue, and opens the recording: the next frame read follows the last buffered one, so none is lost or written twice.
Until then `_enqueue` takes nothing. A change of image size, exposure or gain empties the buffer (one file, one setting:
`_taken_with`), so `lookback_status` is what a recording would get now. The capture's limits count the buffered frames, and
at most half of a capture is taken from them, the newest: a 5 s capture with a look-back of 10 s took the oldest 5 s and
ended at once, with nothing from after Record. `RecordResult.before_s` and the `.txt` (`LookBack_s`) tell how much it was. The mosaic records without it (its tiles start after a slew).

**Frame log** (`capture/frame_log.py`, `RecordSpec.frame_log`). The writer thread writes a `.csv.part` beside
each `.ser.part` and renames it with the SER file: per frame its number, time (as written to the SER file),
seconds from the first frame, sharpness (variance of the Laplacian over the mean squared, on a half-size copy
of the planet's box, or of the whole frame without a disk), the disk's centre, the box's mean level, the
ROI's corner on the sensor and at which edges the planet is cut off (`cut_text`: of what the camera read, or of the crop). When the write queue is more than half full the row keeps its time and place and leaves the measurements empty, so the log
never slows the recording. The `.txt` names it (`FrameLog`).

**Stack S/N** (`imaging/stack_meter.py`). While recording, the main window measures the preview frame (at most 10 a
second, raw Bayer or mono) with `detail.measure` on `detail.disk_box`, a square inside the disk (0.68 r
half side) so the limb's edge, which has a great deal of fine-scale power that is not surface detail,
stays out; the Moon and the Sun use the middle of the frame. A box with more than 0.1 % of its pixels
clipped is not measured. The best quarter of the samples since the start (by `rank`) give the detail
power s and noise power n per frame; a stack of N recorded frames has S/N = √(N / 4 × s / n) in the fine
detail. `RecordBar` shows it for the current file, and the writer thread asks for it
(`RecordSpec.measured`) when it closes a file, for the `.txt` (`StackSNR`). It has no aim: there was a box on the Sequence tab that said how many
frames S/N 10 takes, but nobody knows what to aim for, the 10 was never checked on real stacks, and it was reached after 30
frames of a bright planet or asked for 20 000 in bad seeing, where more frames do not help.

**Seeing monitor** (`imaging/seeing.py`, `CaptureEngine.seeing`). The acquisition thread passes every
frame's disk centre (binned sensor pixels, so ROI moves on the sensor do not show) to a `SeeingMonitor`
(locked: the GUI reads it). Each reading takes the last 5 s (at least 40 centres over 2 s), removes a
straight line per axis (the mount's drift and periodic error) and refuses a window with a jump (more than 8
standard deviations plus 3 px: a ROI change, a slew, a lost disk). `CaptureEngine.seeing_now` also gives none when the
newest centre is more than 1 s older than the newest frame, or no frames come: behind clouds the last reading stayed on
the screen for good. The variance per axis σ² gives, for
Kolmogorov turbulence and the centroid (G-)tilt, r0 = D (σ² / (0.17 (λ/D)²))^(−3/5) and the seeing FWHM
0.98 λ / r0 at λ = 500 nm (the motion itself does not depend on λ). The time scale is the lag at which the
residuals' autocorrelation falls to 1/e (only with frames under 20 ms apart). An exposure T keeps the share
2/x (1 − (1 − e^(−x)) / x), x = T / time scale, of the variance (exponentially forgetting motion); the
variance is divided by it, at most by 3, beyond which the reading is flagged as too good. The Sequence tab
reads it every half second and keeps a point every 2 s for a 15-minute graph. The graph's time axis has fixed widths (2, 5,
15 minutes) and the curve moves along it: with pyqtgraph's own range, which follows the curve, its numbers moved while the
curve stood still, and both jumped at each new point. Not corrected: the outer
scale (a large aperture reads a little too good), wind shake (reads as seeing), the disk finder's own
noise (small next to the motion). On the simulator the reading comes back within about 10 % of the seeing
set.

`detail.measure`'s `rank` is the other pair's own power in the band, not their cross-spectrum: red and blue
detail can be opposite (a red spot is bright in red and dark in blue), and on the simulated Jupiter the
red-blue cross-spectrum is negative and falls as frames get sharper, which picked the worst frames. The own
power carries the same noise in every frame, which does not change the order, and that noise is independent
of the measured pair's.

---

## 10. Focus helper

Focus is done by hand, so the tool is a **live meter with memory**:

* Metrics (selectable): **normalised Laplacian variance** (the default), **Brenner gradient**, and the
  **high-frequency FFT energy ratio**. All are computed on 2×2-binned luminance inside the object's
  bounding box and normalised by brightness, so a change in exposure doesn't look like a change in focus.
* Seeing makes single-frame values noisy, so the plot shows the raw values plus a **rolling 90th
  percentile over a 1.5 s window**, a **"best so far"** line and a "% of best" readout.
* Method: turn the focuser slowly one way while watching the curve rise, peak and fall. Then come back
  until the readout is green. "Reset best" starts a new pass.
* **Green from 85 % of the best** (`GOOD_FOCUS_PCT`; 90 % for Brenner, which changes less). In steady focus the seeing
  alone moves the curve: in simulated seeing of 2–2.5″ on Jupiter, Mars and a star it is above 95 % for 5–32 % of the time
  with the Laplacian, and above 85 % for about half.
* **Through focus** (`FocusAssistant.through_focus`): twice away from the best, with the best between. Away is the curve
  below 80 % of it for 1.5 s, or every single picture below 30 % for 0.7 s: a quick turn is over before the curve, a
  percentile over 1.5 s, has fallen. Before that the best is only the best so far, and the reading would be 100 % wherever
  the focuser stands. In
  poor seeing (2″ and more) the dips of steady focus can pass for it after some 20 s; by then the focus is right anyway. A
  value 25 % above that best starts the search again.
* **The best starts again** when the exposure changes by 15 %, the gain by 2 % of its range, or the size of the ROI: a
  shorter exposure smears less of the seeing, which alone raises the value.

How the measurement stays at 1–5 ms per frame even on a full 6 Mpx frame: [section 17](#focus).

---

## 11. ADC helper

* The planet is found on a small copy of the frame, a mask is made from the 2×2 means around it, and only
  the mask's box is demosaiced. Then each of the B and R channels' background-subtracted centroids is
  taken inside the mask: d = c_B − c_R is the first guess.
* **The outline decides** (`outline_shift`). The centroids are pulled by whatever is not equally bright in both
  colours: Mars' polar cap, and the terminator of Venus and Mars. The limb is a sharp edge at the same place in
  every colour. Across up to 360 points of the outline, the place of the steepest fall is found in blue and in red. The
  shift d that explains the differences all round (difference = d · outward direction + a constant for limb darkening) is
  fitted three times, each from the last. Edges that are not steep (the terminator) or do not fit count less or not
  at all. An object under 10 px (a star) keeps the centroids.

  | Error with a perfect ADC, simulated, seeing 1″ and 2.5″ | centroids | outline |
  |---|---|---|
  | Mars, 9″ and 14″, polar cap | 0.22–0.31″ | 0.08–0.14″ |
  | Mars, 5.5″, phase | 0.02–0.12″ | 0.12″ |
  | Venus, four phases | 0.07–0.21″ | 0.03–0.10″ |
  | Jupiter, Saturn | 0.02–0.06″ | 0.00–0.02″ |

* The result is the **dispersion vector** in pixels, with an exponential moving average to suppress seeing.
* The display shows an arrow on the live view (scaled ×20) starting at the planet's centre, its length
  in pixels and arcseconds, its angle, the trend (getting better or worse) and the minimum reached so far.
* Procedure for an ADC: (1) with the prisms at zero, turn the whole ADC so the arrow lines up with the
  horizon's vertical (the lever horizontal). (2) Then spread the prisms until |d| is at its minimum.

---

## 12. Mount lock-on

### What is tracked

Set by Follow (Capture tab):

* **Planet**: the disk centre (`DiskSource`), taken from what the stabiliser already measured.
* **Surface** (Moon, Sun): the whole field (`SurfaceSource`). Each frame is matched against a reference
  frame by phase correlation on a small copy, as the surface stabiliser does, so every crater in view
  contributes and no single feature can be lost. The source reports where one point of the surface is
  now: by default the reference frame's centre, so Lock holds the field where it is. A click in the live
  view re-aims the source at the clicked spot and sets the target to the frame centre. With Lock on, the
  spot is then held there; without, a one-off loop (`LockSettings.once`) moves it to the centre and lets
  go.

(An earlier version tracked one patch around a clicked crater. It was lost as soon as that crater left
the frame or blurred, and it needed an extra click.)

### Calibration

```mermaid
sequenceDiagram
    participant G as Guider
    participant M as Mount
    participant C as Camera (tap)
    G->>C: average object position → p0
    loop each axis (RA then Dec)
        G->>C: position again after 1 s → rough drift
        loop out: + pulses of 0.5 s, until moved ≥ 40 px (at most 15 s)
            G->>M: pulse
            G->>C: position
        end
        loop back: − pulses of 0.5 s, until it is back
            G->>M: pulse
            G->>C: position
        end
        Note over G: fit out = v·ms + drift·s and back = −v·ms + drift·s   [px/ms]
    end
    Note over G: J = [v_RA v_Dec] (2×2), refused when not at right angles<br/>camera angle = atan2(v_RA)
```

**Backlash and drift** (`calibrate`, `_steady`). The first pulses in a direction are lost while the gears turn round, and
one more in part. They are not counted, only the ones after them: with 15″ of Dec backlash (2 s of pulses) the simulated
mount's Dec speed used to come out at half the real one, and lock-on corrected twice too much. A drift goes on in one
direction while the pulses go out and back, so the two ways together tell them apart. What is found is said in the
messages: the backlash above 0.7 s of pulses, a drift above 15 % of the speed of the pulses. The way back goes on until
the object is back, also when backlash took some of it. It takes about 3 s longer than one step out and back.

**Refused**, with the reason: a drift of more than half the speed of the pulses (the mount does not track, or something
disturbed it), an object that does not come back, and axes more than 25° from a right angle.

**A planet that is cut off** at the edge of the picture is not measured (`PositionSource.cut`): the middle of the part that is
seen moves less than the planet does. Half a radius over the edge, Jupiter gave 22 px/s instead of 35 and a direction 18° off,
which is within what "not at right angles" allows.

The calibration is saved (in bin-1 pixels, with the sky angle it was made at) and restored when the
same camera and mount connect.

### Closed loop

```mermaid
flowchart LR
    A["average position over 1 s<br/>(smooths out seeing)"] --> E[e = target − position]
    E --> DB{"|e| < deadband (3 px)?"}
    DB -- yes --> A
    DB -- no --> PI["u = Kp·e + Ki·Σe<br/>(Kp 0.7, Ki 0.05)"]
    PI --> J["ms = J⁻¹ · u<br/>clip to ±2500 ms per axis"]
    J --> P["pulse_guide RA/Dec<br/>(sign → E/W, N/S)"]
    P --> W[wait for the pulse to finish] --> A
```

* The Mount tab plots the error of every frame (fast, thin lines) and of every loop step.
* While the object is lost, nothing is sent to the mount. After 5 s that is told, with a sound (`MountPanel._tell_lost`, at
  most once a minute), and also when it is seen again.
* **It lets go** (`LockOn._not_helping`) when the corrections push the object away: with a calibration from the other
  side of the pier, a camera turned since, or a mount that does not track. The rule: the error has grown 5 times in a
  row, by more than 3 deadbands, and the picture has not moved the way it was pushed. The last part matters. In a
  model of the loop, errors that merely grow come by chance several times an hour in poor seeing; with it, a good
  calibration lets go never in seeing up to 8 px, and about once in 7 hours in wind that swings the picture by 15 px.
  A reversed calibration is noticed after 5 corrections, one reversed axis after 6 or 7, one turned by 90° after 6
  (later when the object was far off). The message says why, and the button goes back to Lock.
* **Centring a clicked spot** (`MountPanel.picked`, `LockOn.aim`) uses the same loop with a 0.5 s interval. Pulses
  alone took 31 s for 200″ (at most 2.5 s per step, 19″). So when the way is longer than one such pulse, a GoTo comes
  first and the loop does the rest: 3 to 7 s for any distance in the simulator. The GoTo's direction comes from
  the calibration, its length from the image scale: the Moon tab's solve, or else the Setup tab's.
  Afterwards `SurfaceSource.jumped` matches only the part that both pictures should share (a quarter after a click
  in a corner, where matching the whole pictures fails) and takes the new picture as its reference. A match always
  finds some shift, and in a wrong field its response passes in up to 40 % of the tries, so the details of both
  pictures must agree there too (`tracking.alike`: at most 0.37 for wrong shifts, above 0.9 for nearly all right ones,
  about 0.6 in a dark and noisy picture; the limit is 0.45). If the spot is not found again within 6 s, the message
  says so and the centring (or the lock) ends.
* The messages of a click name the spot (`MoonPanel.place_of`: latitude, longitude and the smallest named feature it
  is in; only when this very picture is solved), the way there, and on arrival the time it took and the RA / Dec that
  the mount reports.
* Pulses go the whole way when the mount refuses the GoTo (said in the messages), and when `goto_may_flip`: an
  equatorial mount that has tracked the object to the meridian or past it changes sides of the pier at its next
  GoTo, however small. That is from 6 minutes before the meridian until the mount tells that it has changed sides,
  or for an hour when it does not tell. The Moon tab's Go to and the mosaic need the GoTo: they ask first
  (`MainWindow.may_move_at_meridian`), the mosaic also when the Moon gets there within half an hour. "Go on" counts for
  that object and side of the pier, for three hours.

### Tracking rate

`MountPanel.rate_for_object`: the object picked sets the mount's rate, solar for the Sun (it drifts by 2.5″ a minute at
the sidereal rate), lunar for the Moon, sidereal for the others. Once for each object, so a rate chosen by hand
stays, and also when the mount is connected after the object was picked. When that would be the sidereal rate, a mount just
connected is left as it is. Not during a mosaic, which sets the lunar rate and puts the old one back. Celestron mounts in
alt-az mode refuse it (`nexstar.py`): the command sets one axis to a fixed speed, and there both axes turn.

### Mount type: field rotation and meridian flips

`control/field.py`. A calibration is a snapshot of where the sky's east and north point on the sensor.
`SkyAngle` reads how the sky is turned against the camera, in degrees:

* **Equatorial**: 0, or 180 on the west side of the pier (`:Gm#`). Only a meridian flip changes it.
  Nothing (`None`) when the mount does not say on which side it is. It keeps when the telescope was found on the other side,
  so `at` knows the angle of a recording's first frame when it is asked after the last one, and `turned_over` tells of a flip
  in between: the window warns, and the `.txt` gets `TurnedOver_s`.
* **Alt-az**: the parallactic angle q (the position angle of the zenith seen from the object), from the
  mount's sidereal time, RA/Dec and latitude: `tan q = sin H / (tan φ cos δ − sin δ cos H)`. The latitude
  setting is used when the mount does not report one. The field turns at 15°/h × cos φ cos A / cos h,
  fastest high in the south.

The calibration stores the angle it was made at. Any matrix whose columns are what the sky's east and
north do on the sensor is brought up to date with `X · T(now − then)`, where T is a 2×2 rotation acting
on the sky side. This works whatever the camera's angle and mirroring, and it covers the lock-on axes
(J), the Mount tab orientation used by the mosaic plan and the Moon labels, and the saved calibration in
later sessions. GoTos are in sky directions on both mount types. Changing the mount type clears the calibration.

**An OnStep in alt-az mode turns its axes on a guide pulse**, not RA and Dec: N is up, E is down in azimuth (to the left).
Its source adds the guide rates to those of the axes, and it was measured with firmware 5.1: at q = 40°, N pulses of 8 s moved
it +90″ in RA and +94″ in Dec. The camera turns with the axes, so such a pulse moves the object the same way on the sensor at
any time; only in azimuth it does less the higher the object stands (cos h). For such a mount (`Mount.pulses_turn_axes`)
`Calibration.in_sky_directions` turns what the calibration measured by q and divides the azimuth by cos h. So J is in sky
directions, as with every other mount, for the Moon labels, the mosaic and GoTos, and `Calibration.for_pulses` goes back.
The program used to take the pulses for RA and Dec. Then the orientation of the picture was q off, and the corrections of
lock-on as far as the field had turned since the calibration. Of other alt-az mounts, and of an OnStep through ASCOM,
Alpaca or INDI, it is not known what their pulses do: they are taken for RA and Dec.

**North pulses after a flip** are north on some mounts and south on others. OnStep turns its Dec motor round on the west
side (its source, `Guide.ino`), and the Celestron driver does it itself. INDI's Celestron driver sends the same motor
command on both sides, and ASCOM's `PulseGuide` leaves it to each driver, so for iOptron, ZWO AM, ASCOM, Alpaca and INDI
it is not known beforehand (`Mount.dec_follows_sky` is None). When such a mount goes on turning its motor the same way,
the picture has turned with the telescope and the pulses' Dec axis has not: only RA turns round on the sensor
(`Calibration.for_pulses`). Turning both, as lock-on did for all mounts, pushed the object away in Dec. PHD2 has a switch
for this ("Reverse Dec output after meridian flip"); here it is learned:

* A calibration from the other side is not used while it is not known (`Calibration.flip_unknown`): Lock, a clicked spot
  and Go to ask for a new one, and a running lock lets go.
* Two calibrations from the two sides tell it (`Calibration.dec_follows`): RA must have turned round, else the camera was
  turned meanwhile, and Dec has or has not. It is kept per mount (`Settings.guide_dec_follows`), so later flips need no
  calibration. A wrong answer corrects itself: lock-on lets go, and the next calibration is compared again.
* The orientation of the picture (Moon labels, mosaic, Object view) turns by 180° in any case (`Calibration.at`).

**GoTos go north when the pulses do not.** A GoTo is always in sky directions, so on the side of the pier where such a
mount's north pulses go south, a GoTo worked out from the pulse calibration went the wrong way in Dec (a click, and the
Moon tab's Go to), and the first guess of the picture's orientation was mirrored. `Calibration.north_is_up` tells which it
is, from the first of these that knows:

1. The plate solve: which way north is in the picture. It counts only when RA lies as in the calibration (within 30°),
   so one from before a flip, or before the camera was turned, does not.
2. The mount itself: `calibrate` reads its Dec before the N pulses, after them and after the S pulses back
   (`Calibration.north`, saved with the calibration). Less than 2″ either way, or no turning back, tells nothing. This
   also works on the Sun, which has no plate solve, and it is what a GoTo goes by.

When neither knows, and the mount is not one that is known to follow the sky, a click uses pulses only: they always go
the right way. `Calibration.on_sky` gives the calibration with its Dec turned to north, for GoTos
(`px_per_arcsec`) and for the orientation; lock-on goes on using the pulses as they were measured. The mosaic measures its
own GoTos, and only its first guess came from here.

**A mount that does not tell its pier side** (Sky-Watcher, Meade, some ASCOM and INDI drivers): the calibration
cannot be turned, and one from the other side would push the wrong way. So it also stores on which side of the
**meridian** the object was (`SkyAngle.meridian`, from the mount's sidereal time and RA), as a German mount normally
looks east from one side of the pier and west from the other. When the object is on the other side now, Lock, a
clicked spot and the Moon tab's Go to ask for a new calibration (`MountPanel.calibration_fits`). A running lock goes
on: a mount that tracks past the meridian has not changed sides. This can ask once too often (such a mount, or a
fork, which never changes sides), and a calibration made just past the meridian can be wrong without being noticed.
Then lock-on lets go.

**One at a time**: a Moon mosaic, the Moon tab's Go to and a calibration each have the mount to themselves. Whatever
moves it by itself asks `MountPanel.free_for` first, and "not while the Moon mosaic runs" goes to Messages when it has
to wait. Lock-on and the centring of a clicked spot give way instead (`MountPanel.let_go`). The direction buttons are
never held back. A second Go to also waits for the new field to be solved, or it would start from the old one.
■ ends all of them, and a Go to that has arrived no longer centres its feature afterwards.

---

## 13. The real Moon: plate solving and feature names

`lunar/`. The same idea as the lunar plate solvers that appeared in late 2025 (Astronet's Lunar Image
Inspector, SkySolver's Moon mode, LunarAtlas): render the real Moon for the moment and match the image
against it. We know more than those tools (the time, the pixel scale, and usually the orientation and
mirroring from the mount calibration), so the search is small.

### Ephemeris, maps and rendering

* **Ephemeris** (`ephemeris.py`): the Moon from Meeus ch. 47 (60 + 60 terms, about 10″), the Sun
  (ch. 25), nutation (ch. 22, main terms), the topocentric place (ch. 40; the parallax changes the
  libration by up to 1°), the total libration, the position angle of the axis and the subsolar point
  (ch. 53). Checked against Meeus' worked examples 47.a and 53.a.
* **Maps** (`maps.py`): NASA SVS "CGI Moon Kit": LROC WAC colour mosaic at 8k (1.3 km/px) and LOLA
  elevation at 16 px/deg (1.9 km/px), reduced to longitudes ±100°: a 21 MB file with both as PNG (256 steps of
  brightness, 2 m of height). The downloaded program has it in `lunar/data/`, so the Moon works in the field
  without the internet; `scripts/make_moon_maps.py` makes it for the build (not in git). From source, the 115 MB
  are downloaded once and the file is kept in `data/lunar/`.
  Only a complete download and a complete file get their real names; a download that broke off or a damaged
  file is deleted and fetched again the next time the Moon is picked (`MainWindow.ensure_lunar_maps`, in the
  background). The Sun does not need them.
* **Rendering** (`render.py`): albedo × Lommel–Seeliger with terrain slopes from LOLA, lit by the real
  Sun, seen with the libration and axis angle of the moment. No cast shadows (near the terminator,
  craters show their sunlit and shaded walls but not the shadow they throw).
* **MoonFrame** (`frame.py`): the result of a solve: image px ↔ sky offset ↔ selenographic latitude /
  longitude, plus `shifted()` to follow the image between solves.
* **Perspective** (`near_to_far`, `far_to_near`; in the rendering and in MoonFrame): the middle of the disk is up to
  1738 km nearer than the Moon's centre and looks larger than the limb. Seen as if from infinitely far away, places
  between the two came out up to 2.5″ off. Five places against JPL Horizons: within 0.5″, and 0.25″ of each other.

### Plate solver

`solver.py`. Input: a small copy of the frame (≤ 800 px wide), the Moon of the moment, and the image's
px → sky matrix (scale, and the orientation if known).

```mermaid
flowchart TB
    IN["image (small copy) + px→sky + time"] --> WR["reduce to ~2 km/px (≤ 520 px)<br/>band-pass: difference of Gaussians (1 and 6 px)"]
    WR --> NEAR{"followed since the last solve<br/>and a whole-disk solve < 60 s ago?"}
    NEAR -- yes --> NS["search a window around the expected place<br/>3 angles (known, ±1°)"]
    NS --> OK1{"known angle best, well inside the window,<br/>score ≥ 0.25, beats the rest of the window<br/>and the last runner-up by 0.06?"}
    OK1 -- yes --> REF
    OK1 -- no --> WD
    NEAR -- no --> WD["whole disk: matchTemplate (TM_CCOEFF_NORMED)<br/>known orientation: −3…+3° in 1° steps (outward to ±15° while improving)<br/>unknown: every 4°, both mirrorings, half resolution, then ±3° around the best 3"]
    WD --> ACC{"score ≥ 0.25 and<br/>best − best elsewhere ≥ 0.06?<br/>(elsewhere: the image's middle, not the Moon's centre)"}
    ACC -- no --> REFUSE([refuse: no guess])
    ACC -- yes --> REF["refine the angle: parabola through the neighbours,<br/>then at 2× resolution a quarter step around it"]
    REF --> SC{"scale check: the match around the place found<br/>at scales 1 % apart (outward while improving, ±15 %)<br/>best at the scale given (± 0.4 %)?"}
    SC -- yes --> INS
    SC -- "no: a peak elsewhere" --> AGAIN["solve the whole disk again at that scale,<br/>confirm it there (best within ±1 %)"]
    AGAIN -- confirmed --> INS
    AGAIN -- no --> REFUSE
    SC -- "no peak within ±15 %" --> REFUSE
    INS{"inside the limb (≥ 12 px in)<br/>the match holds too: ≥ 0.3?"}
    INS -- yes --> OUT(["MoonFrame: image px ↔ sky ↔ lat/lon<br/>(at the measured scale)"])
    INS -- no --> REFUSE
    subgraph Cache["reference cache (last 4 renderings)"]
        RC["the Moon rendered pole-up, band-passed,<br/>in px per Moon radius; reused while the libration<br/>moves < 0.01° and the Sun < 0.1°"]
    end
    RC -. "cut out at each trial angle (one warpAffine)" .-> NS & WD & REF
```

* Faint fixed noise is added where the rendering is blank (sky, night side), so normalised correlation
  cannot "match" empty sky; a near-perfect score (> 0.995) can only come from a flat window and is
  thrown away.
* **Small fields**: "the best elsewhere" compares where the image's middle lies. By the Moon's centre (far outside
  a small image, and swinging away when it is turned) the right place competed with itself a degree on, and
  640×480 px at 5 m (116 × 87 km) solved 1 time in 4. Now, on the simulator: 90 % at 87 km along the shorter side,
  all from 140 km, and none wrong in 120 tries with the scale 2.5 or 8 % off, 4″ seeing, at the limb and with
  the orientation unknown. A refused image under 120 km says that a larger one helps (`SMALL_FIELD_KM`).
* Accuracy on simulated frames with exact truth: the image centre within **0.07 px** on average (max
  0.29 px), the angle within 0.004°. With the orientation 4–7° off, solves are refused rather than
  placed wrongly.
* Speed: see [benchmarks](#benchmarks). Not yet tried on many real images.
* **Scale check** (`solve(check_scale=True)`, the default). The search itself takes a scale that is a
  little off: a full frame at 2700 mm (9′ × 6′), 3 % off, was accepted almost everywhere but placed
  65–90 px (≈ 15″) wrong; at the limb even 10 % off was accepted, 250–300 px wrong, because the limb's
  curved edge matches at any scale. The match itself peaks sharply at the true scale (about 1 % wide;
  0.92–0.96 there against 0.1–0.5 at a scale 1.5–3 % off). So after a solve, the image is matched around
  the place found at scales 1 % apart (`_scale_peak`: the image is shrunk by the factor, so the cached
  rendering serves every trial). If the best is not the given scale, the whole disk is solved again at the
  best one and that scale confirmed there; `Solution.scale_factor` says by how much the scale was off. Then
  the disk inside the limb (12 working px in) has to match as well (`_inside_score`): 0.95–0.99 for right
  solves, 0.03–0.04 for the limb-only false matches. Measured on the simulated camera at 29 places: scale
  right, 29 of 29 solved, worst 10 px; 1.5 % or 3 % off, all solved within 13 px; 5–10 % off, the fields
  in the disk are refused (the search cannot take them), the ones at the limb solved right or refused,
  none wrong. A check costs ~0.1 s, a solve again ~0.5 s.
* **Scale search** (`measure_scale`, `refine_scale`, without the check): the search accepts only about
  ±3 % of scale error at its usual resolution, but ±5 % at 4 km/px. So to measure the image scale it first solves at 4 km/px at
  factors 1.05^j from 1.0 outward (0.6–1.6), keeps the best accepted score, then solves at the usual
  resolution at 1 % steps (±4) around it and takes the peak of a parabola in log(factor). On rendered
  frames the factor comes out within 0.1 %.

### Live labels: the Moon tracker

`tracker.py`, Moon tab. A `MoonTracker` thread keeps a MoonFrame in sensor px at all times:

```mermaid
sequenceDiagram
    participant T as Tracker thread (8 Hz)
    participant S as Solver
    participant G as GUI (every shown frame)
    T->>S: whole-disk solve of the newest frame (start, lost 0.5 s, moved ¼ frame, once a minute)
    S-->>T: MoonFrame + small copy of the solved frame (reference)
    loop 8 times a second
        T->>T: phase-correlate the newest frame's small copy against the reference → shift
    end
    T->>S: every ~10 s: solve near the followed place (~0.01–0.06 s)
    G->>G: frame_for(frame): its own shift against the reference (≈1–3 ms),<br/>so labels sit still on this very frame
    G->>G: features.labels(): names in view, biggest first, no overlaps
```

* Orientation for a solve: the last solve, else the mount calibration (only its turn and mirroring: it is
  measured with guide pulses and a little skewed, and the solver would keep that skew, so the names would
  be right at the centre and drift off toward the edges), else a blind search (all angles,
  both mirrorings, ~2–3 s, once).
* **Following** (`tracking.follow_shift`, the surface stabiliser's) is circular: a shift s cannot be told from s
  minus the frame's size. After a move of 80 % of the frame (a mosaic step) it can report −20 % with a response of
  up to 0.15; after 54 % −46 % with 0.38. Such a match once put the labels a whole frame off until the next
  solve. So a match counts only with a response ≥ 0.15, a shift of at most 40 % of the frame along each
  axis, and, below a response of 0.3, a shift within 15 % of the frame of the last one followed. A field
  followed more than ¼ of the frame from where it was solved is solved again at once. At 640×480 with high gain
  `phase_shift` (the highest single pixel) missed 22 to 34 % of the frames in 1.5 to 5″ seeing and the names
  jumped; now at most 2 %. At full frame both match every one.
* No match for 0.5 s: the field is lost, solved again at once (a slew loses it at once; after a mosaic
  move the new field has to be solved before the tile's recording starts). After failed solves the
  tracker waits 1, 2, 4 … s (up to 30 s: a featureless or dark field). Solves pause while recording
  (following goes on).
* The scale the solves measured (`scale_factor`) is kept for the next ones; when it is off the Setup
  tab's, the Moon tab says so and points to the measurement there.
* The labels run only in Surface mode. They are drawn only on a frame that itself matched the solved
  field (`frame_for(f, fallback=False)`): right after a slew the thread still counts as tracking for a
  moment, and the last field's labels would be drawn on the new one. Otherwise "lost the field, solving
  again". In a simulated 26-tile mosaic at 2700 mm (labels on, sampled 5× a second): no wrong labels in
  3 runs, worst 7 px; hidden only during the moves and until the new field was solved.
* **Go to** (Moon tab): the feature's position in the solved frame gives a GoTo offset
  (`Calibration.px_per_arcsec`). Which way comes from the mount calibration (and from the solve, whether its
  [north pulses go north](#mount-type-field-rotation-and-meridian-flips)), how far from the solve's image scale
  and the declination the mount reports (the Moon's own if that cannot be the Moon's), not from the mount's guide rate: OnStep and Meade do not tell theirs, and with a
  wrong one the GoTo went half or twice as far as it should. After the GoTo, once the new field is solved, the click-to-centre loop puts the feature
  exactly in the centre.

### Feature names

`features.py`: the IAU/USGS gazetteer (9,087 adopted names; lettered satellite craters left out by
default). `labels(frame, w, h)` gives the named features whose centre is in the image and that are big
enough to show, with their position, size on the image and whether the Sun is up there. `outline()`
gives a crater's rim (a circle on the sphere, an ellipse near the limb); `at(lat, lon)` the features
containing a point (the right-click callout). `grid.py` draws the latitude / longitude lines.

**Site**: the mount's site (`get_latitude` / `get_longitude`), else the latitude / longitude on the Mount tab.
The mount is asked when it connects and once a minute after, in the background (`read_mount_site`): the window
needs the site several times a second, and must not wait for a slow mount.

---

## 14. Moon mosaic

`control/mosaic.py`, Moon mosaic tab.

### Planning

* **Tile** = the full sensor at the current binning (the mosaic switches to it, and pauses software
  stabilising and ROI following, which would move the tiles). **Moon diameter** from tonight's distance
  (or entered). **Phase** from low-precision Sun and Moon positions (Meeus ch. 25 and 47): lit fraction,
  position angle of the bright limb, apparent size. **Orientation** of the sensor on the sky from the
  Mount tab calibration (or north up assumed); the run measures it and replans.
* The grid is laid out **in camera pixel axes**, centred on the Moon's centre, so tiles are aligned
  with the sensor and the overlaps are exact rectangles.

```mermaid
flowchart TB
    A["rows over the Moon's height<br/>(with Skip the night side: the sunlit height only)"] --> B["each row, from the middle outwards: the sunlit stretches in its band<br/>that the rows nearer the middle do not cover yet"]
    B --> C["fit the fewest tiles that keep the minimum overlap (20 %)<br/>+ 'past the limb' margin (10 % of a tile's shorter side)"]
    C --> D["pull the top and bottom rows in toward the light<br/>(as far as their own sunlit part allows)"]
    D --> E["drop tiles whose sunlit Moon the others cover (least sunlit first),<br/>unless the ones around it would no longer be joined"]
    E --> F["order: start nearest the centre, then always the nearest<br/>tile that overlaps one already taken"]
```

* **Neighbours are joined** (`_seams`): wherever the lit Moon goes on past the edge of a tile, it goes on in a tile that
  shares at least the minimum overlap with it, of its width *and* of its height, directly or through a third tile that lies
  at the same place. The tab offers 10–50 %, and `plan_mosaic` takes nothing below `MIN_OVERLAP` (10 %): over a narrower
  strip there are too few craters to join two tiles by, and a GoTo that misses by a few % leaves a gap. So a tile that
  holds no ground of its own can still be needed, between two that would else only touch (a dropped one used to leave as
  little as 5 px). Two tiles that merely meet at a corner, or that are next but one in a row, may share less: what is in that
  strip is in a tile that is joined to both. Where separate stretches of a row (the horns of a crescent) come close, they
  are moved apart, or a tile between them joins them (`_part`, `_bridge`). The plan line shows the smallest and the largest
  overlap of the plan as it is, after all of this.
* The tab shows a map of the Moon at the current phase (the simulated date and time in the simulator)
  with the tiles in capture order, where they overlap, the predicted brightest tile (☀), and an estimate:
  tiles, frames, SER files, disk space and duration at the frame rate expected for the full sensor.
* **Exposure**: one exposure and gain for every tile. With *Set the exposure on the brightest tile
  first*, each tile's peak brightness is predicted from the rendered Moon lit by tonight's Sun (the
  outer 3 % of the radius left out: the model is brighter at the limb than the real Moon), the mosaic
  goes to the brightest tile, runs auto exposure there and keeps that setting.

### Running a mosaic

```mermaid
flowchart TB
    S(["user points anywhere on the Moon, Start"]) --> TR["tracking rate: lunar; full sensor"]
    TR --> CAL["GoTo calibration: ± a quarter of the field per axis, there and back<br/>twice (8 GoTos, each measured by phase correlation), one fit"]
    CAL --> RP["replan with the measured orientation"]
    RP --> PS["plate solve the field → where it starts on the Moon, and the real image scale<br/>(scale off: plan again with it; 3 failures: stop)"]
    PS --> LIVE["live solver: the preview solved ~1×/s (not while recording)<br/>→ field of view and path on the map"]
    LIVE --> EXP["go to the brightest tile, auto exposure, keep it"]
    EXP --> T{next tile?}
    T -- no --> END(["back to the Moon's centre;<br/>save map PNG + tiles.json"])
    T -- yes --> GO["GoTo planned offset relative to the<br/>last measured position; settle 1.5 s"]
    GO --> AV["average 6 frames exposed after settling<br/>→ downsample to 1/8; turn back by the field rotation"]
    AV --> REG["register against the canvas (below)"]
    REG --> OK{"reliable match?"}
    OK -- no --> DR["dead reckoning: planned position,<br/>tile 'unverified'"]
    OK -- yes --> ERR{"error > 40 % of the overlap?"}
    ERR -- yes --> COR["correct with a small GoTo<br/>(≤ 2 times; confirmed by re-measuring)"] --> AV
    ERR -- no --> REC
    REC --> CL{"less than half as bright<br/>as the other tiles?"}
    CL -- yes --> MISS["clouds: tile 'missing',<br/>not on the canvas"] --> T
    DR --> REC["record the tile (N frames / T s)<br/>…-Moon-r{row}c{col}.ser"]
    CL -- no --> PASTE["paste onto the canvas at the measured position"]
    PASTE --> T
```

* **The start** is the one place the plate solver decides the mosaic's pointing: the tiles are matched to
  each other, not to the Moon, so a wrong start would shift the whole mosaic and nothing would notice.
  It is solved up to 3 times (fresh frames each); then the mosaic stops ("could not find where on the
  Moon the telescope points") rather than assume the Moon's centre. Only without the Moon maps (no
  solver at all) does it assume the centre, and says so. The solve's scale check also measures the
  image scale: when it is more than 0.4 % off the Setup tab's, the plan is made again with it (a scale
  10 % too coarse plans a Moon 10 % too small: the outer tiles would stop short of the limb).
* Moving to the next tile is **relative to the last measured tile**, so drift of the Moon against the
  stars doesn't build up across the mosaic.
* **GoTo calibration** moves a quarter of the field (not a fixed distance), so the features stay in view
  for any sensor and binning. Every GoTo lands some arcseconds off (8″ in the simulator), so all eight moves are
  measured and fitted together: the scale varied by up to 8 % with one measured move per axis, now by under 3 %.
  The matching is not the cause: without a GoTo error it is within 1 %, with `phase_shift` and `follow_shift` alike.
  It is **refined continuously**: every confidently registered move, including corrections, is added to the same
  least-squares fit of the coordinate → pixel matrix. The calibration's own moves stay in it: fitted from the
  tiles alone, a first row (all in one direction) left the other direction typically 100 % wrong. Four whole
  mosaics each, with GoTo errors of 20″: 0 to 22 % of the disk missing before, 0 to 0.4 % now; the message list
  says how far off the GoTos land.
* **Field rotation**: the tile positions are offsets on the sky, so the moves stay right as the field
  turns. Before a tile is matched and pasted, its preview is turned back by the field rotation since the
  calibration (alt-az, or 180° after a flip). Each tile's angle is saved in `tiles.json`
  (`rotation_deg`); the SER files themselves are not turned.
* `tiles.json` records each tile's planned and measured position, its score, status and file name, and
  the plate-solved path (`solved_track`), which comes only from plate solves, independent of the
  mosaic's own registration, so it checks it.
* **Clouds** (`_clearness`): a tile and the ones it overlaps show the same ground, so it must be equally bright there.
  The median ratio on the lit ground of the overlap is how much light came through against the first tile (`Tile.clear`,
  in `tiles.json`); a third canvas (`canvas_clear`) holds the tiles at the first one's brightness, so slow changes add up
  rather than hide. Under a clear sky the simulated tiles agree within 2 % (one, placed by dead reckoning, 10 %), so the
  limit is wide: below `CLOUDED` (half) of the clearest tiles it is `missing`. The brightness is also followed while
  the tile is recorded (once a second, the median counts). Beside missing tiles only, its brightest ground is compared
  with the canvas instead. The first tiles are judged again after each new one: clouds may have been there from the start.
  Neither the phase nor the Moon maps are needed, and night ground beside night ground is never taken for clouds.
* **A retake** (`MosaicRunner.retake`) runs the same loop over the missing tiles (and those a stopped run did not reach)
  with the plan, GoTo calibration, exposure and canvases of the run; only where the telescope points is solved again,
  with the picture as it lies now (the solver is told how far the field has turned: 180° after a meridian flip).
  A tile taken again takes the place of its first version on the canvas: the canvas keeps what was pasted by tile, and is
  put together again without the dim one (which would else show as a dark rim, where the new tile fades out).
* When it is done (or has failed) the mount returns to the Moon's centre. When it is stopped, with any of the Stop
  buttons, the mount stops where it is, also in the middle of a GoTo.

### Registration on lunar features

A downsampled **canvas** (1/8 scale) in Moon-centred pixel coordinates is built up as tiles are
captured. Each new tile is positioned by matching its overlap with tiles already on the canvas, so every
step is a local "plate solve" against real lunar features. Tuned against the simulator (see
`tests/test_control.py`):

* **Only frames exposed after the mount settled** are used: the frame tap filters on the start time of
  each exposure, because a single frame captured during the slew can produce a confident but wrong match.
* **Matching**: both images are high-pass filtered (σ = 3 canvas px), with the local mean normalised by
  the mask so mask edges don't create false structure. Then masked `TM_CCORR_NORMED` over a search window
  of ±48 canvas px (±384 sensor px).
  * The template mask keeps only **lit lunar surface**, leaving out the sky, the night side and a margin
    around the limb and terminator: those strong 1-D edges let matches slide along them.
  * Scores are weighted by √(fraction of the template that falls on real image data), with a minimum
    absolute overlap, and a mild prior penalises large shifts.
* **Acceptance** needs all three: score ≥ 0.25, **distinctiveness** ≥ 0.12 (the best peak minus the best
  peak more than 15 px away), and a peak that is not on the border of the search window. In the
  benchmark (σ = 80–150 px injected errors), distinctiveness was the measure that separated true matches
  from false ones.
* **Two canvases**: `canvas` holds verified tiles only and is the registration reference. `canvas_all`
  holds everything and is used for the preview and for "chained" registration when a tile has no
  verified neighbour. Dead-reckoned tiles never become a reference, so one bad tile can't spoil the rest.
* Simulator result when this was tuned (ASI178 binned 2×2, 24-tile plan, 10 runs): 21–23 of 23 tiles
  verified, worst position error 54 px (≈ 21″), with overlaps of 260 px vertically and 387 px
  horizontally.

## 15. The planets, the Sun and the Object view

`bodies/`. The object (toolbar, `Settings.target_body`) picks a body; the Object view
(`gui/object_view.py`) shows it in the corner of the live view, turned like the camera's image, with its
facts. The same renderer draws the simulator's planets.

* **Positions** (`ephemeris.py`): heliocentric positions from JPL's approximate Keplerian elements
  (Standish, table 1: a few arcminutes for Saturn, better for the others), light time, precession to the
  equator of date. Enough: what matters here is the orientation, not the place in the sky.
* **Orientation**: the IAU WGCCRE rotation elements (pole α0, δ0 and the prime meridian W, with Neptune's
  nutation term) give the body's rotation; `BodyView.to_sky` maps body axes to the sky (east, north,
  toward us). From it: the sub-Earth and sub-solar points (planetographic; west longitudes for prograde
  planets, east for Venus, Uranus, the Sun (Carrington) and the Moon), the north pole's position angle,
  phase and the bright limb. Jupiter's Systems I and II follow from their rates. Checked against JPL
  Horizons (`tests/test_bodies.py`): central meridian within 0.1°, axis angle within 0.03°.
* **Highest at** (`horizon`): the hour angle now gives the nearest meridian crossing. The Moon moves half a degree
  an hour meanwhile, so for it the crossing is worked out again from its place at that time, three times over:
  within a minute of JPL Horizons (without this up to half an hour and 3° of altitude off).
* **Moons** (`moons.py`): Jupiter's four large moons, Saturn's six, Uranus' four and Triton from Kepler
  orbits with precessing node and pericentre, fitted to JPL Horizons vectors over 2022–2034
  (`scripts/fit_satellite_orbits.py`, Levenberg–Marquardt in NumPy; Titan to 0.15″, Io 0.15″, Europa 0.5″,
  Ganymede 0.8″, Callisto 1.2″ at most). Io's and Europa's pericentres go round backwards in 487 days (their
  resonance), so the fit starts from that. For each moon: in front of the disk, behind it, in the planet's
  shadow, and where its shadow falls on the disk. `events()` looks through the next hours for transits, shadow
  transits, occultations and eclipses, and halves each step with a change down to seconds: typically 1–2 min
  from JPL's times, about 4 at most. The Object view searches again every 10 minutes of the time shown, and at
  once when the simulated time is changed.
* **Maps** (`textures.py`): drawn, not photographed: Jupiter's belts and zones with festoons, ovals and
  the Great Red Spot at its System II longitude; Saturn's bands and hexagon; Mars' classical albedo
  markings and a polar cap sized for the season (Ls); plain maps for the others. Deterministic.
* **Rendering** (`render.py`): each pixel's ray hits the flattened globe (an oblate ellipsoid); the hit
  point gives the map colour, lit by Minnaert's law (phase and limb darkening come out right). Saturn's
  rings have an optical depth profile, the globe's shadow on the rings and the rings' shadow on the
  globe; moons cast shadows. The Moon uses `lunar.render`. **The Sun** re-projects the latest SDO HMI
  continuum image: each visible point of the surface is turned back to where it was when the image was
  taken (the Sun turns about 13° a day), divided by the image's own radial profile, and darkened with
  our limb darkening; NOAA's region numbers sit at their Carrington longitude.
* **Turned like the camera** (`MainWindow.sky_orientation`): the Moon's plate solve, else the lock-on
  calibration turned with the sky since (`MoonPanel._orientation`, which follows alt-az field rotation
  and flips), else the north angle and mirroring set by hand (Setup tab, or by dragging the picture). Only
  the turn and the mirroring are used (`lunar.tracker.conformal`).
* **Drawn on top** (`object_view.picture`): the axis (dashed, through the poles), an arrow along the
  equator on the near side in the direction of rotation (computed in the body frame, so it is right for
  Venus and Uranus and whatever the mirroring), N and E, the moons (an arrow at the edge for those
  outside the picture), the Great Red Spot, Mars' markings, sunspot numbers.
* **Today's Sun** (`sun_data.py`): `latest_1024_HMIIF.jpg` from sdo.gsfc.nasa.gov (its time from the
  Last-Modified header) and `solar_regions.json` from NOAA SWPC, downloaded in a thread at most once an
  hour while the Sun is picked, kept in `data/sun/` (user's folder). Offline the last ones are used, with their age;
  without any, a plain limb-darkened disk.
* **The Great Red Spot's longitude** (`grs_online.py`): asked for once a day (an hour later after a
  failure) while "Update from the internet" is on. First IMCCE's JGRS web service
  (ssp.imcce.fr/webservices/vo-tools/jgrs: JUPOS measurements, interpolated, and extrapolated from the
  last four), for today and 60 days earlier in one request, which gives the longitude and the drift.
  If that fails, the sentence on Sky & Telescope's transit page ("…System II longitude 91° on June 1,
  2026, with a continued drift of 1.75° per month…"), which the magazine updates about once a year.
  Answers that do not parse, or drift faster than 10°/month, are refused. The values go into the
  settings (`grs_l2`, `grs_date`, `grs_drift`, `grs_source`); typing a value turns the updates off.
  Planetarium programs (Stellarium, SkySafari, Starry Night, Guide) keep a built-in value instead and
  leave the correcting to the user.
* **The jet stream** (`weather.py`, Qt-free): only while Settings `jet_forecast` is on (off by default,
  because the request carries the site's position). `GET api.open-meteo.com/v1/forecast` with the
  latitude and longitude rounded to 0.1°, `hourly=wind_speed_200hPa,…250hPa,…300hPa,
  wind_direction_250hPa`, `wind_speed_unit=ms`, two days, UTC; no key. Each hour's speed is the fastest of
  the three levels. Asked for in a thread a few seconds after it is turned on, every 3 hours, again when the
  site moves by 0.1°, half an hour after a failure. The Object view's *Jet stream* row gives the speed now
  (the hour nearest, within 90 minutes) with the rule of thumb (< 20 m/s light, ≥ 35 m/s strong) and the
  calmest hour in the next 12 when it is 3 m/s calmer; the data's licence (CC BY 4.0) is credited on the
  row and on the Setup tab. Tests use saved answers (a conftest fixture blocks the network).

### The rotation limit

A feature at the centre of the disk moves across the sky at v = ω · R · cos B (ω the rotation seen from
the Earth, from the change of the central meridian over an hour; R the equatorial radius; B the sub-Earth
latitude). The longest capture is the time to move by the finest detail recorded:

    t = blur / v = blur · P / (π · D · cos B)

This is the rule of thumb attributed to Paolo Tanga, usually written t = 1150 · P[h] · blur / D
(the same formula with P in hours and D, blur in arcseconds), and used, for example, in ALPO-Japan and
WinJUPOS discussions of derotation. *blur* is the telescope's resolution by Dawes' limit (116″ / aperture
in mm) or one pixel when a pixel is coarser (`info.blur_allowed`). Venus uses its clouds' 4-day
rotation (what is imaged, in UV), not the hidden surface's 243 days. Jupiter at 45″ with 254 mm: about
2 minutes. The Sequence tab and the Object view warn, quietly, when the planned capture is longer
(`info.capture_warning`); nothing is blocked, since derotation in WinJUPOS allows several times longer.

**The bar under the live view** (`gui/record_bar.py`, `RecordBar`) is seen from every tab, and asks five times a second what
to show; it is drawn again only when that has changed. `recording_state` makes it from the engine's `record_status`: the
limits are those of the running `RecordSpec`, not of the Sequence tab, which can be changed meanwhile; of two limits the one that
comes first counts; without one there is no percentage, except of the current file when the capture is cut. Look-back
seconds count in the time so far, as they do in the limits (`Recording.before_s`, the blue part). Between recordings
`buffer_state` tells what `lookback_status` holds, and `seeing_state` what a waiting capture waits for.

The line below the settings also gives the size (`SequencePanel.room_text`: the bytes of the newest frame, times three when
debayered, times the frame rate) and the free space (`FreeSpace`: asked in a thread every 10 s, since a network drive that
is gone answers late). Too little room is said, not refused: the size is an estimate.

The limit is also the default length of a capture (`SequencePanel.follow_limit`, *As long as the rotation allows*):
rounded down to 5 s, at most `LONGEST_AUTO_S` (5 min: Uranus and Neptune allow far more, and the files get
large), and `NO_LIMIT_S` (1 min) without a limit. It is set again when the object, the telescope or the image scale
changes, not while something records. A duration typed by hand turns it off. A capture that is cut into files has no
length then: the files keep to the limit. Settings with the old default (3000 frames) are taken as "nothing chosen".

### Measuring the image scale

`imaging/scale.py`, started by the Setup tab's **Measure** (in a thread; the tab polls its state every
500 ms). The result is a factor: the real focal length over the one set; **Use** sets the Barlow factor
to the one set times it (the focal length is left as typed).

**On a disk** (a planet, the Sun, the whole Moon): for 30 frames (4 s; up to 20 s until there are 5), fit the
limb's equatorial radius in pixels and compare the median with the body's apparent radius
(`BodyView.radius_arcsec`). Each frame (`fit_limb`):

1. **Find the body** (`find_body`): threshold at a quarter of the way from the sky (2nd percentile) to
   the brightest place, largest part. Unlike `locate_disk`, a small crescent in a whole sensor and the
   Sun filling most of the frame are both found. It must not touch the frame's edges.
2. **Edges along 360 rays** from the light's centre: the outermost place still above 25 % of the ray's
   brightest (dark belts and maria inside do not count), and the steepest fall within 15 % of the
   radius of it (sub-sample by a parabola).
3. **An ellipse of known axis ratio** (polar over equatorial diameter from the ephemeris; Jupiter is 7 %
   flatter) through the edges: its turn on the image is searched (every 4°, then a parabola); for each
   turn the points are stretched so the ellipse becomes a circle, fitted geometrically (Gauss-Newton on
   the distances, from the algebraic fit, which comes out small on a part of a circle).
4. **On a phase only the bright limb**: the edges within ±60° of its middle; the rest of the outline is
   the terminator, inside the limb. The middle is where the light's centre lies off the outline's centre
   (≥ 90 % lit), or, on a crescent or a half phase, where the smoothed edges are nearest the light's
   centre. Edges far off the ellipse (a moon beside the planet, noise) are dropped (4 × the robust
   spread). At least 110° of limb and 40 px across are needed.
5. **The limb itself** (`_limb`): a limb-darkened, blurred disk is steepest a little inside its limb (by
   about half the blur), and noise moves the steepest places found inward a little more. So the median
   profile across the limb (along the rays, from where the ellipse crosses each) is fitted (Levenberg-
   Marquardt) with a model: a disk darkened as μ^k, blurred by a Gaussian (σ), with the blur of a round
   disk (the 2-D Gaussian in polar coordinates: the 1-D kernel weighted by √(r′/r)(1 + σ²/8rr′), which
   moves a blurred limb inward by about σ²/2R). Then again, only within 6σ inside the limb, so Jupiter's
   belts do not bend the limb darkening fitted. The fitted edge moves the ellipse out.

Refused, with the reason: Saturn (the rings hide the limb), a crescent under 20 % lit, a blur over 7 %
of the radius (4 % on a phase: the edge model is too rough), more clipped pixels than 1 % of the lit
area. The stated uncertainty is the frames' spread (the MAD over √n) and the method's own accuracy
added in quadrature: 0.5 % on a full disk, 1.5 % on a phase.

**On a Moon close-up** (the disk is not wholly in the frame): the plate solver's
[scale search](#plate-solver) on the first frame (with the labels' last solve's orientation or the mount
calibration's; else every angle, slower), then only the 1 % steps around it on two more frames; the
median. 0.3 % accuracy.

How close it comes (noise-free renders, then the simulated camera with seeing and noise):

| Case | Error |
|---|---|
| Jupiter at opposition, Mars full, the Sun | ≤ 0.25 % (0.5 % on the camera), ≤ 0.3 %, 0.01 % |
| Venus crescent and half phase | ≤ 0.4 % |
| Mars gibbous, Jupiter 9° from opposition | up to −1.1 %, up to −1.4 % with more blur |
| The whole Moon | 0.1 % |
| A Moon close-up, plate solved | 0.1 % |

---

## 16. Collimation helper

For telescopes collimated with three screws whose defocused star shows a central obstruction
(Schmidt-Cassegrains, Ritchey-Chrétiens, Newtonians and others). The modern workflow combines the
classic star test with image analysis; tools such as SkyWave reconstruct the full wavefront from
defocused stars, which can show that a "perfect donut" still has residual coma. This program implements
three methods, from coarse to fine:

| Method | Target | What it measures |
|---|---|---|
| **1. Defocused donut** | bright star, strongly defocused | offset of the secondary-mirror shadow from the centre of the outer disk, as a fraction of R. Repeated at smaller defocus. Goal: < 2 % of R. |
| **2. In-focus star symmetry** | star near focus, high frame rate | ring asymmetry: brightness-weighted centroid of the 1.5–4 × FWHM ring relative to the core peak. The best 10 % of frames are used. A coma-like flare gives a consistent vector. |
| **3. Planet-limb hint** | in-focus Jupiter, Saturn, Mars (full phase) or the Moon's limb | see below |

**Which method** (`CollimationPanel.object_changed`, `_look`; *Choose by the object*, on by default): a planet picked at
the top left means the limb, anything else the star methods. The picture decides after that: every third frame `star_kind` says
"donut" (a ring with a hole near its middle: Saturn's gaps are at its sides), "star" (at most 4″ wide, or half
the planet's diameter) or neither, and six equal answers in a row change the method. So a star before the planet is recognised
with the planet already picked. Not while the screws are learned; picking a method by hand turns it off.

**The donut's edges** (`analyze_donut`): with a large error the thin side of the ring is several times dimmer than the
bright one, and one brightness level for the whole ring cut it away: 20 % read 11 %, 30 % read 8 %, and the screws were
learned the wrong way round. The ring is found at a low level first (12 % of the brightest, above the sky's noise). A plane is
laid through its brightness, and the edges are then taken at 40 % of what the ring has *there*. In the simulator the
reading is 0.8–0.95 × the true error, from 2 % to 30 %.

### Planet-limb collimation hint

```mermaid
flowchart LR
    F[frames] --> B["keep the sharpest 10 %<br/>(focus metric)"]
    B --> D["fit the disk: centroid + equivalent radius"]
    D --> R["36 radial profiles across the limb"]
    R --> W["outer fall-off width per angle<br/>(50 % → 10 % of the local edge brightness)"]
    W --> A["average per angle over frames"]
    A --> S["fit w(θ) = a + b·cos(θ − φ)"]
    S --> O["hint: coma direction φ,<br/>strength b/a, confidence = stability of φ<br/>across sub-batches"]
```

Seeing blurs the limb symmetrically and changes from frame to frame, while collimation error causes a
**consistent one-sided** softening or flare. Averaging over many sharp frames brings out the one-sided
part.

Coma moves part of the light toward one side. There the limb gets a faint outer **tail**; on the
opposite side a dimmer **shelf** appears just *inside* the edge (the light that moved inward). A plain
width measurement sees both and comes out nearly symmetric — the first version only worked on
overexposed planets, where saturation hid the shelf. Each radial profile is therefore **clipped at
0.35 × the disk's interior brightness** (median at 0.45–0.75 R) before measuring the fall-off from the
end of the clipped plateau (50 % → 10 %). That hides the shelf and keeps the tail, at any exposure.

**The flare b is what counts**, in radii of the Airy disk, and not b/a: seeing and defocus widen the whole limb (a), so out of
focus b/a read 0.06 without an error and 0.2 with one of 15 %. The fit leaves out places that do not belong to the limb
(Saturn's rings, a moon beside it). What it reads in the simulator, for seeing of 1 to 3″ in focus and out of it:

| Error | 0 | 3 % | 6 % | 15 % |
|---|---|---|---|---|
| Jupiter at opposition | 0.01–0.03 | 0.14–0.36 | 0.40–0.77 | 0.68–1.23 |
| Jupiter at a phase angle of 8°, the flare on its shadow side (softer by itself) | 0.20 | 0.30–0.50 | 0.50–0.86 | 0.84–1.31 |
| ... the flare on the other side | 0.20 | 0.08–0.25 | 0.34–0.68 | 0.51–1.07 |
| Mars, phase angle 3° and 33° | 0.08–0.16 | 0.30–0.54 | 0.65–1.05 | 0.63–1.25 |
| Saturn, phase angle 6° | 0.03–0.10 | 0.23–0.63 | 0.62–1.06 | 0.71–1.18 |

So below 0.25 it says nothing, and from 0.45 "likely miscollimated". The direction is right to about 15° then. It is only a
hint: the tab asks to check it on a star, and never to turn a screw because of it. A planet lit from more than 50° to the
side (Venus) is refused, as its shadow side reads 0.2 to 0.56 by itself.

### Display: target + history (all three methods)

Each method gives an **error vector** in the image frame: donut shadow offset (fraction of R), star
flare vector turned round (FWHM units), limb flare turned round (radii of the Airy disk). Turned round, because
coma throws the light to one side and leaves the shadow behind: in units of its size C, the light from the zone r of
the mirror (0 to 1) lies on a circle whose middle is 2 C r² off to the flare's side. So a defocused star's outer edge
(r = 1) moves further that way than the shadow's (r = the obstruction), and the shadow is off to the **opposite side of
the flare**, inside and outside of focus. All three methods therefore show the same error for the same telescope; the
arrow in the live image shows the flare as it is seen. The tab shows the error in two ways:

* **Target (bullseye)**, oriented like the live image: the averaged vector as a big dot, single
  measurements of the last 10 s as fading dots (their scatter shows whether the seeing allows a reliable
  reading) and green / yellow / red zones. After the screws are learned, dashed arrows show where one
  clockwise turn of each screw moves the error (not necessarily toward that screw: thread sense, pivot
  and a diagonal mirror all change it); the screw(s) to turn are highlighted with the turn written on
  the arrow.
* **History graph**, like Focus and ADC: single measurements + the average over time, the same zones as
  background bands and a goal line at 0. After each screw turn the line should step down. It scrolls
  over the last 5 minutes.

A change of exposure or gain restarts the running average but keeps the graph; a dotted vertical line
marks the change. The tab has its own one-shot **Auto exposure** button for use after refocusing
between the donut and the in-focus star.

| Method | green | yellow | target radius |
|---|---|---|---|
| donut | < 2 % of R | 2–5 % | 10 % |
| in-focus star | < 0.30 | 0.30–0.45 | 0.8 (approximate, tuned on the simulator) |
| planet limb | < 0.10 | 0.10–0.18 | 0.3 |

### Donut brightness cross-check

A second, independent donut measurement (the plane fit used in LSST donut checks): fit
I = a + b·x + c·y to the ring's brightness (x, y in units of R). With coma the pupil is mapped onto the
image non-uniformly: the ring is compressed on the side the shadow is offset toward, so it is **thinner
and brighter** there (slope ≈ 3 × the offset fraction before blur). The slope must therefore point the
same way as the shadow offset; the tab reports "agrees", "disagrees" or "too small to tell" (below
about 3 % slope). The simulator renders this effect.

### Learning the screws

Without a model the tab can only name the screw nearest the error direction. "Learn screws" measures
what each screw actually does:

```mermaid
flowchart LR
    S[measure donut<br/>20 samples, median] --> T["ask: turn screw #i<br/>clockwise by the learning turn (1/8)"]
    T --> N[user presses Next]
    N --> W[wait 1 s for frames in flight]
    W --> M[measure again]
    M --> D["response_i = Δ error / turn"]
    D -->|i < 3| T
    D -->|i = 3| C{"responses span the plane?<br/>(SVD ratio > 0.15)"}
    C -->|yes| K[save in settings]
    C -->|no| X[ask to repeat with a larger turn]
```

With the three responses, the correction for an error **e** is solved with **two** screws: for each
pair (i, j), solve [rᵢ rⱼ]·t = −e and take the pair with the least total turning. Two screws are always
enough for a 2-D error (CCD Inspector also uses two of the three to reduce the risk of loosening the
mirror). The tab then says e.g. "Turn #2 ⟲ 0.09 turn (32°) · #3 ⟳ 0.05 turn (17°)", and splits large
corrections ("do half, then re-measure"). Turns under 0.02 turn are left out. Learned responses are in
the image frame, so they must be relearned after rotating the camera. In the simulator a test learns the
three hidden screws through the GUI and then follows the advice until the error is in the green zone.

---

## 17. Performance: how it is made fast

Planetary cameras deliver 50–300 frames a second, and a full 6 Mpx frame is 6–12 MB. Everything that
looks at frames has to keep up without dropping any, on an ordinary laptop, in Python.

### Where the time goes

```mermaid
flowchart LR
    subgraph ACQ["Acquire thread — every frame (budget: 1 / fps, e.g. 5 ms at 200 fps)"]
        R[read_frame] --> ST["stabiliser<br/>planet: locate_disk · surface: phase correlation"]
    end
    subgraph GUI["GUI thread — the shown frame (≤ 30 Hz), analysis ≤ 15 Hz"]
        PV["preview: debayer + scale + stretch"]
        AN["open tab: focus / ADC / collimation"]
        LB["Moon labels: frame_for + labels"]
    end
    subgraph BG["Background threads"]
        FO["Moon tracker: follow, 8 Hz"]
        SO["plate solve: every ~10 s"]
        LK["lock-on: ~1 Hz"]
    end
    ST --> GUI
    ST --> BG
```

The acquisition thread is the hard limit (a slow stabiliser means dropped frames). The GUI thread decides
how smooth the preview feels. The background threads only have to finish before their next turn.

### The principles

1. **Work on the smallest image that answers the question.** A disk centre, a shift, a dispersion box or
   a plate solve doesn't need 6 Mpx. Find things on a small copy, then go back to full resolution only
   where it matters (the disk's box, the mask's box).
2. **Do the work once and share it.** Several consumers in different threads match the same frame; the
   small copy is made by the first one and kept with the frame (`frame.meta`). The stabiliser's planet
   position is reused by lock-on and the overlays.
3. **Search only where the answer can be.** The plate solver keeps its rendering of the Moon between
   solves and, while the image has been followed, only looks around the expected place.
4. **Let OpenCV do whole-frame passes.** NumPy's element-wise passes and strided reads (every other
   pixel of a Bayer frame) allocate temporaries and cost several times as much; OpenCV's fused
   functions release the GIL. It may use two threads (`cv2.setNumThreads(2)` in `__main__.py`), not one per
   core: the program has threads of its own, and splitting a small frame over every core costs more than it
   saves (640 × 480 used about twice the CPU).
5. **Don't sort when a rank will do.** Background, peak and noise levels only set thresholds: a grid
   sample and one `np.partition` replace `np.percentile` over a whole frame.
6. **Feed OpenCV the cases it is fast at.** An area resize by a whole-number factor is 4–10× faster than
   by a fractional one; FFTs are fast at "nice" sizes.
7. **Faster must not mean different.** Every change is measured on fixed frames against a recorded
   baseline, and kept only if no result gets worse ([below](#keeping-the-results-the-same)). Some changes
   made results *better*: exact per-axis scales took plate solves from 1.4 px to 0.07 px error.

8. **Don't work for nobody.** A minimised window gets no preview (auto exposure goes on), and the mosaic's
   plan is only kept up to date while its tab shows.

### Feature by feature

#### The shared small copy

```mermaid
flowchart LR
    F["frame (e.g. 3096×2080, Bayer)"] --> SL["frame_small_luma(frame, 320)<br/>made once, kept in frame.meta"]
    SL --> S1["surface stabiliser<br/>(acquire thread)"]
    SL --> S2["Moon labels: frame_for<br/>(GUI thread)"]
    SL --> S3["Moon tracker: follow<br/>(tracker thread)"]
    SL --> S4["lock-on SurfaceSource<br/>(its thread + the GUI marker)"]
```

Shrinking a full frame was the larger part of each match (1.3–1.4 ms against ~0.45 ms for the phase
correlation itself). The cache entry names the data it was made from, because a cropped frame shares the
`meta` of the frame it was cut from. The copy is only read, so no lock is needed; two threads asking at
the same moment at worst both make it.

#### `shrink()`: whole-number steps first

```mermaid
flowchart LR
    A["3096×2080"] -->|"k×k block means, k even<br/>(here 8×8, every Bayer colour equally)"| B["387×260"]
    B -->|"INTER_AREA by the small rest<br/>(fractional, but on a tiny image)"| C["320×215"]
```

`cv2.resize(INTER_AREA)` by a fractional factor is 4–10× slower than by a whole one. `shrink` first takes
even k×k block means (each block holds every Bayer colour equally often, so the result is luminance),
leaving a factor of at least 2 for the slow resize, which then only sees a small image. The up to k−1
rows and columns that don't fill a block are left out, and `shrink_cover` says exactly which part of the
frame the copy covers. Every user converts positions with the copy's **own scale along x and along y**
(a 2080-row frame becomes 215 rows, not 214.9), which is what made solves exact to a tenth of a pixel.

#### Planet position (`locate_disk`, every frame)

1. Shrink to a 128 px copy; find the disk there: threshold from the background / peak / noise levels
   (a grid sample of ≤ 65k px, one partial sort), connected components on **the mask's bounding box
   only** (labelling is the slow step), moments of the thresholded box. The object must stand 6 times the
   noise above the rest (`_contrast`), the noise taken from neighbouring pixels. Behind clouds at a high gain the
   darker half of the picture is all 0, so the older test took a patch of noise for the planet, and lock-on moved the
   mount after it. Noise reaches 2 to 3, a planet with 0.3 % of its light left 17 and more.
2. Refine the centre with moments on the full-resolution 2×2 means of the disk's box only.
3. Is it the planet (`capture/planet_watch.py`, `PlanetSize`)? When Jupiter has left the picture, one of its moons is often
   the brightest thing there, and the ROI and lock-on went after it. What is less than half as large as the planet was is
   not taken for it. A moon looks at most 0.17 as large; a limit on the brightness would refuse the planet behind clouds.
   The size is learned while the planet is whole in the picture. The size it should have at this image scale (`expect`) keeps
   a wrong one, from a lit cloud, from shutting the planet out for good. The limit goes along with the frame
   (`meta["least_size"]`), for lock-on, which looks closer than the stabiliser, and for auto exposure, which does not make
   the picture brighter for a moon. There is no limit for the Generic object, nor before the planet was seen.

Full frame: 7.3 → 1.6 ms; with the stabiliser around it, 6.9 → 1.3 ms (benchmarks below).

#### Focus

`bin2_luma` adds the Bayer row pairs **while converting to float** (`cv2.add(..., dtype=CV_32F)`), so
no full-size float copy of the frame is made (full frame 11.5 → 2.5 ms, bit-identical). The image is
then resized to ≤ 700 px, cropped to the planet's box, and measured. The FFT metric pads the windowed box
to the next fast FFT size (`cv2.getOptimalDFTSize`) and uses `cv2.dft` in float32, with the window and
the band weights cached per size (393×700: 7.6 → 1.6 ms).

#### ADC

```mermaid
flowchart LR
    F[frame] --> S["128 px copy → find the planet"]
    S --> B["box around it (even offsets)"]
    B --> M["2×2 means of the box → threshold → mask"]
    M --> D["demosaic only the mask's box<br/>(full resolution, so B and R share pixels)"]
    D --> C["B and R moments inside the mask,<br/>whole-number arithmetic"]
    C --> O["steepest fall across the outline in B and R<br/>(≤ 360 points, half size above 500 px)"]
```

60–100 ms → 6–11 ms on a full frame ([benchmarks](#benchmarks); 1.5–3.5 ms of it before the outline was measured): the planet's box is a few percent of the frame, and nothing outside
it is demosaiced or converted to float.

#### Preview (GUI thread, every shown frame)

* 16 → 8 bit with `cv2.convertScaleAbs` (an offset makes OpenCV's rounding equal `>> 8`).
* Superpixel debayer at half resolution: each row pair is read as a 2-channel image, so `cv2.split`
  separates the Bayer planes without strided NumPy reads; the two greens are averaged with
  `cv2.addWeighted`.
* Stretch percentiles from a 256-bin histogram instead of a sort, and stretch and gamma applied together
  as one lookup table (the stretch alone used to cost ~34 ms per frame).

Full 16-bit frame 15.9 → 7.3 ms (with Stretch 38–72 → 7–9 ms), 8-bit 11.5 → 6.3 ms; the GUI thread went
from 78 % to 55 % busy at 28 fps. The picture is bit-identical (a test compares it with the plain NumPy
version).

* **Clipping stripes**: the mask is one `cv2.inRange` (every channel below the clip level, inverted), and
  the stripes are drawn with OpenCV masks (`copyTo`, a lookup table for the darkening) from a stripe
  pattern made once, instead of NumPy boolean indexing. A mostly over-exposed Moon: preview 31 → 14 ms;
  a slightly clipped planet 10.4 → 8.6 ms. The clipped-value count beside the histogram is
  `cv2.countNonZero` of a `cv2.compare`: 3 → 1 ms. Both bit-identical.

#### Collimation (GUI thread, ≤ 15 Hz)

The donut and star analyses need a few percentiles of the whole image (background, peak, median).
`collimation._percentiles` gives exactly `np.percentile`'s numbers without sorting the image: a grid
sample brackets each rank, and only the pixels inside the bracket are sorted (the same arithmetic as
NumPy's interpolation, so the same float). After the ring is found, everything else (contours, the
shadow, moments, the brightness plane) works on the ring's bounding box only. On a full frame (the 900 px
analysis image): donut 9–12 → 3–4 ms, star 6 → 2 ms (16-bit); identical results. Taking the ring's edges at the local
brightness costs about 1 ms more.

#### Recording

The SER writer hands the frame's memory to the file (`memoryview`) instead of copying it with `tobytes()`
first: 0.9–1.8 → 0.1–0.2 ms per full frame in the writer thread.

#### Plate solving

* **The rendering is kept.** The Moon is rendered pole-up, in px per Moon radius, band-passed, and kept
  (the last four; a whole disk at 2 km/px is 12 MB). The image's orientation, the axis angle and the
  exact apparent size come in when a piece is cut out with one `warpAffine`, so one rendering serves
  every trial angle and the solves of several minutes (until the libration moves 0.01° or the Sun 0.1°).
  The refinement at twice the resolution renders only the surroundings of the field.
* **Search near the followed place.** When the tracker has followed the image since a solve, only a
  window around the expected place is searched, at the known angle and a step either side. The result is
  trusted only if it is as clear as a whole-disk match must be (else the whole disk is searched exactly
  as before). Whole-disk searches still run at the start, when the field was lost, after a move of a
  quarter frame, and once a minute.
* **Trials in parallel.** Whole-disk trials run a few at a time in threads (OpenCV releases the GIL),
  limited to ~250 MB of working memory.
* **Faster shading.** `render.shade` works in float32 with plain components instead of stacked vectors
  and repeated trigonometry, in 64-row chunks that stay in the processor's cache: 2.4–3.6× faster, the
  same picture (also the simulator's Moon).
* **NaN in place.** The correlation maps' NaN (flat windows) are replaced with `cv2.patchNaNs`, in place
  (`np.nan_to_num` also made several full-size passes for infinities): whole-disk solves ~5 % faster.

Result: a solve while following takes **~0.01–0.06 s** (was 0.25–1.5 s every time), a whole-disk solve
0.1–0.65 s, and a blind solve ~2.6 s instead of ~7 s.

### Benchmarks

Measured with `tools/perf/bench.py` on a standard laptop (AMD Ryzen AI 7 PRO 450, 64 GB RAM, Windows 11,
Python 3.14, OpenCV 5.1, NumPy 2.5), on simulator frames. "Before" is the code just before the
optimisation work (commit `8dce568`), "after" is the current code, same benchmark, same machine, same
day. Median per call.

**Planet (Jupiter), per frame, ms**

| Focal length, ROI | Stabiliser (crop) | Focus, laplacian | Focus, fft | ADC |
|---|---|---|---|---|
| 2500 mm, 640×480 | 0.6 → **0.2** | 1.4 → **0.5** | 2.3 → **0.5** | 4.9 → **5.6** |
| 2500 mm, 1920×1080 | 1.4 → **0.5** | 9.6 → **1.8** | 9.7 → **1.8** | 13.3 → **5.3** |
| 2500 mm, 3096×2080 (full) | 6.9 → **1.3** | 20.9 → **4.1** | 21.1 → **4.2** | 33.3 → **6.3** |
| 8000 mm, 1280×960 (large disk) | 2.5 → **0.9** | 7.2 → **2.8** | 11.4 → **3.3** | 33.9 → **10.1** |
| 8000 mm, 3096×2080 (full) | 8.6 → **1.9** | 21.0 → **4.4** | 21.7 → **4.5** | 64.0 → **11.0** |

The ADC column was measured again on 24 December 2026, when it began to measure the outline too, which takes 4–8 ms
(at most 15 times a second, and only while the ADC tab shows or its arrow is always on).

**Moon, per frame, ms** (full sensor, 3096×2080)

| Focal length | Stabiliser (surface) | Follow (tracker) | Labels for a shown frame | Focus, fft |
|---|---|---|---|---|
| 600 mm | 5.2 → **0.5** | 5.2 → **1.6** | 7.0 → **3.7** | 24.9 → **6.2** |
| 1200 mm | 5.1 → **0.5** | 5.0 → **1.7** | 6.1 → **3.3** | 24.3 → **6.0** |
| 2500 mm | 5.0 → **0.5** | 5.0 → **1.9** | 5.6 → **2.7** | 26.6 → **7.9** |
| 5000 mm | 5.0 → **0.5** | 5.1 → **1.8** | 5.9 → **2.4** | 22.2 → **6.0** |

**Moon plate solve, seconds** (whole disk, as at the start or after losing the field; the solve while
following, ~0.01–0.06 s, is not in this benchmark)

| Focal length, ROI | Known orientation | Orientation unknown (blind) |
|---|---|---|
| 600 mm, 3096×2080 | 0.24 → **0.09** | 0.9 → **0.3** |
| 1200 mm, 1280×960 | 1.38 → **0.48** | 6.7 → **2.4** |
| 2500 mm, 3096×2080 | 1.41 → **0.65** | 6.8 → **2.6** |
| 5000 mm, 1920×1080 | 0.94 → **0.22** | 4.5 → **1.3** |

What it means at the telescope: the stabiliser costs at most ~2 ms per full frame (it used to limit the
frame rate to ~140 fps on full frames, before the camera's USB did), the focus and ADC readouts keep up
at their 15 Hz without loading the GUI, and the Moon labels stay glued to the image at full frame rate.

Run it yourself:

```bash
python tools/perf/bench.py --part planet          # ~10 s
python tools/perf/bench.py --part moon --blind    # ~1 min (needs the Moon maps)
PYTHONPATH=<other checkout>/src python tools/perf/bench.py   # another version of the code
```

### Keeping the results the same

`tools/perf` ([README](../tools/perf/README.md)):

* `make_data.py` renders a fixed set of simulator frames with ground truth (~600 MB, not in git), so
  every code version is measured on the same pixels. The truth is each frame's exact rendered position
  (including its seeing tilt, at the render's own moment, in pixel-centre coordinates).
* `check.py --baseline` records what the reference code computes and how fast; `check.py` compares the
  changed code (this checkout, or another via `PYTHONPATH`) and exits with 1 on anything that got worse.
  Tolerances allow a faster method to differ by resampling noise, not to be worse. Plate solves and label
  matches are judged where the image centre lands on the sky (and by the angle), because the Moon's
  centre, often far outside the image, swings with the smallest angle error.
* An "app mirror" section calls the code exactly as the app does (engine thread, GUI panels, Moon
  tracker), so an optimisation that changes how the app calls something must change both.

---

## 18. GUI

![The main window](media/hero.png)

* **Toolbar**: the object first (`CapturePanel.body`: the first choice of the night, much follows from it). The
  camera and the mount are chosen the same way: `Camera [list] ⟳ ⚙ [Connect camera]
  Mount [list] ⟳ ⚙ [Connect mount]`, then ▶ Preview, ● Record, and Help at the right end. It fits a window
  1340 px wide; in a narrower one Help goes into the » menu first.
* **Snapshot** (`MainWindow.snapshot`, S; `capture/snapshot.py`): the engine's newest frame, cropped as a recording would
  save it, as a PNG file in the recordings' folder. PNG alone: it holds 8 and 16 bits and loses nothing, so TIFF would add
  nothing. A Bayer frame is debayered, or the picture would be a grey mosaic. Uncompressed: 3096×2080 in 16-bit colour
  takes 0.3 s and 39 MB, against 0.8 s and 25 MB with the fastest compression, and a recording may be running. One
  background thread writes them one after the other, so each finds a name of its own, and closing the program waits for it.
  The button is at the end of the bar under the live view, as the toolbar is full in a window of 1366 px.
* **Start screen** (`gui/start_view.py`): over the live view while no camera is connected, left of the Object view:
  *Try it with the simulator* (`MainWindow.start_simulator`, what `--sim` does too) and *Connect my camera* (a scan,
  then the only camera, the one used the last time, or the list; none: Camera setup). *User guide* opens it in the Help
  window.
* **One button records and stops** (`MainWindow.toggle_record`): ● Record starts what the Sequence tab says, and is
  ■ Stop while anything records, a Moon mosaic, a flat and a dark included. Its tooltip and the Sequence tab say when a recording ends
  by itself; without a limit it runs until Stop.
* **Tab order** (`MainWindow.tab_rows`), as a night goes: on top Setup, Mount, Collimation, Focus, ADC, Simulator; below
  Capture, Sequence, Moon, Moon mosaic, Flats and darks. The program opens on Capture.
* **Device lists**: each holds the devices that can be
  connected now (cameras: found and simulated; mounts: None, Simulator, the ones set up, the ones found),
  and ends with *Other camera…* / *Other mount…*, which opens the setup window and leaves the list as it
  was. ⟳ looks for devices: the camera scan (also at the start), or Find my mount in the background (only
  when pressed, and not while a mount is connected: it asks every port). A mount found and connected is
  kept as a mount set up. A real mount connects in the background (Connect mount reads "Connecting…");
  what it says about itself and any mismatch with the Mount tab's mount type go to Messages.
* **Setup windows** (`gui/device_dialog.py`, `DeviceDialog`, with `CameraDialog` and `MountDialog`): one
  layout for both. *Kind* (with a line on what it is), *Find my camera / mount* and its list, *Use this
  camera / mount*, the kind's page, OK / Cancel. Camera kinds: Simulator, each maker (the ToupTek-made
  brands on one page), ASCOM, Alpaca, INDI; a maker's page shows its library (comes with the app, found,
  chosen, not found; Choose… / Default), ASCOM's lists the camera drivers (Driver settings…), Alpaca's and
  INDI's their servers; Find scans with the window's values before OK, and Use picks the camera in the
  toolbar. Mount pages: serial port or WiFi address and port; the simulator's protocol; ASCOM: driver,
  Choose…, Driver settings…, Install ASCOM Platform…, the maker's driver page; Alpaca: address, port,
  device; INDI: host, port, driver, start the server here, install help with Copy / Install INDI; Use
  fills the page in. Each kind keeps its own settings.
* **Help** (`gui/about_dialog.py`, `MainWindow.toggle_help`) opens on *User guide*, and later as it was left; F1 opens and
  closes its *Shortcuts*. It is a `Tool` window like a detached tab and does not take the keyboard, so that the keys can be
  tried with the list open. Both open on the monitor the program is on (`MainWindow._put_beside`); a monitor to the left of
  the main one has negative coordinates.
  *User guide* and *How it works* (`gui/doc_view.py`, `DocView`) are `docs/user-guide.md` and this document, drawn by Qt's
  own Markdown when the tab is first seen. Added to it: the names GitHub gives the headings, so that links work, also
  from one document to the other; Back, Contents and Find; pictures scaled to the window as they are loaded (2.3 s → 0.2 s
  to open); and a link to GitHub in place of each Mermaid diagram, which Qt cannot draw. All of it is one edit block: with many
  separate changes Qt left paragraphs without a height, so they were missing until the next resize. The build packs both
  documents, with their pictures, into `planetary_imager/docs`; from source they are read from `docs/`.
  *About*: the version, the MIT licence, the author, the camera SDKs included (each
  maker, the SDK and its version, its licence or permission; a library chosen instead in Camera setup is
  noted), the data sources and the libraries the app is built with; a *Licences* tab with the app's licence,
  every included SDK's licence and permission files and, in a downloaded program, the licence texts of the
  libraries inside it (from its `THIRD-PARTY-NOTICES.txt`).
* **Night mode** (`gui/night.py`, `Night`; the button in the status bar, N; `Settings.night_mode`): a layer (`_Layer`) lies
  on top of each window and lets the mouse through. Qt draws a window from the bottom up into one picture, so when it comes to
  the layer, all that is below is in the picture already. The layer then turns the parts that are being redrawn into their
  brightness, in the red channel alone. So the ninety or so places that draw in a colour of their own need not know, and what is
  added later is red too. Lists, menus, tooltips and questions are windows as well: an event filter gives each its layer
  when it is shown (only while night mode is on).
  * **The live view is left out**, as the user has to see what the camera takes; it draws its texts in red itself
    (`LiveView.night`), and the marks keep the colours the legend explains. What lies on it (the Object view, the start screen)
    is red. With *Red* on (`Settings.night_red`) it is not left out.
  * **Dimming** (`Settings.night_preview`, percent) is a black shade that `LiveView` draws over the picture and under the
    marks, so frames, histogram and recording never see it (0.3 ms for 1920×1080).
  * **`Dimmer`** is the bar with the slider and *Red*, on the live view at the bottom in the middle. It comes when night
    mode goes on and when the mouse moves over the picture, and goes after 3 s unless the mouse is on it. A click beside the
    slider stops at the bar: on the picture it could move the telescope. Its controls never take the keyboard, or Qt
    would hand it to some other box when the bar goes.
  * **A pixel that is red alone stays as it is**, so one that is done twice does not get darker. That is needed with a screen
    scaling of 125 or 150 %, where the edge of a redrawn part falls between two pixels: the layer rounds outwards.
  * Middle greys are lifted (`LIFT`): red looks darker than white, and the messages were hard to read.
  * It works in strips that fit the processor's cache (1.3 instead of 3.8 ms a megapixel). A camera at 100 frames
    a second keeps its speed; the program took 67 % of a processor core by day, 77 % in night mode, and 83 % with *Red*.
  * The title bar is drawn by Windows, which is asked for a dark one with red text (the colours: Windows 11). Files are
    chosen in Qt's window, as Windows' own is white.
  * Not in the layer, but learnt with it: ask for a window's picture (`QBackingStore.paintDevice`) only while it is drawn. With a
    scaled screen Qt 6.12 crashes when the window has not been drawn yet.
* **Live view** (left) with overlays: read-out frame, frame centre, detected planet centre, crop box,
  lock-on target and held spot, ADC arrow, collimation circles, Moon labels, crater outlines, grid and
  the right-click callout, and a legend that explains whatever is drawn. Wheel: zoom around the pointer
  in steps (`ZOOM_STEPS`, percent of the camera's pixels per physical screen pixel, so the
  device-pixel ratio is divided out; "fit" sorted in by size), with the zoom and the sky per screen pixel
  in the bottom right; left drag: pan (only where the image is larger than the view, clamped to its
  edges); double-click: Fit ↔ 100 %; left click: centre a spot (Surface), sent after the double-click
  interval so a double-click is not also a click; right click: what is here (Moon labels). The preview
  is made at the drawn size (physical pixels, never above the frame's), and the zoom is saved
  (`Settings.view_zoom`).
* **Keyboard shortcuts** (`gui/shortcuts.py`, the table `KEYS`: the bindings and the list behind F1 come from it). Plain
  letters, for one hand in the dark. No `[` or `]`, which need AltGr on a Danish or German keyboard; not Space, which
  presses the button clicked last; no key moves the mount, because a bumped one could turn the telescope to the Sun. A text
  field keeps its letters; number boxes let them through (`_NumberBox`); while a list is open there are no shortcuts
  (`_OpenList`), because Qt offers a key to the main window's field before the list. They are `QShortcut`s of the window
  and not of the whole program: Qt lets them work in a detached tab (a `Tool` window), and not under a dialog. An exposure
  step is a third of a stop on a series of round numbers, a gain step 1 dB on the camera's own scale
  (`ControlRange.to_db`). A key that is held down steps about 6 times a second, not Windows' 30. `LiveView.say` shows the
  result on the picture, since the Capture tab may not be the one in view.
* **The strip under the live view** (`gui/exposure_bar.py`, `ExposureBar`): the histogram, the peak and the clipped values,
  the exposure, the gain and Auto. It is outside the tabs, because a focus or an ADC reading needs a well exposed picture
  too, and a changed exposure changes the sharpness.
  * The Capture tab's boxes stay the ones that talk to the camera. Those of the strip are second boxes for the same values
    (`_twin`): what is typed here goes there, and every change there (Auto, an object's own settings) shows here. A new
    range comes with the signals blocked, or the old value, cut to fit, would go to the new camera.
  * The histogram is in 128 steps from black to full scale, on a log scale, 5 times a second, from every 3rd row and column
    (every 5th of a large frame). An odd step, so that it lands on all colours of a Bayer sensor: with 2 or 4 it would
    see the red pixels only, and clipped green would not show. All the measuring takes 0.3 ms for 640×480 and 4 ms for
    3096×2080 in 16 bits.
  * It comes with the camera, together with the look-back bar below it. Most of its 52 px are taken from the messages. It fits
    under the narrowest live view (480 px): the clipped pixels' share is left out then, and the histogram is small.
* **Messages** below the live view; **status bar**: frame rate, size, frames, dropped; recording
  progress and write-queue fill; lock-on state.
* **Tabs** (right), each a `Panel` in its own file in `gui/tabs/`. What they share with each other and with the other windows
  (tooltips, number boxes, graphs, `Panel` itself) is in `gui/widgets.py`:

| Tab | Panel | Holds |
|---|---|---|
| Capture | `CapturePanel` (`capture.py`) | display (stretch, gamma, legend, clipping, Object view); camera controls; ROI, binning, stabilise, crop margin, move ROI; auto exposure; Object (Generic, Sun, Moon, planets) with Planet/Surface, target, output folder, raw/debayered; Open in Planetary Stacker |
| Sequence | `SequencePanel` (`sequence.py`) | frames, seconds, repeats, interval; the longest capture before rotation smears detail, with a quiet warning |
| Mount | `MountPanel` (`mount.py`) | mount type, site, GoTo speed; manual N/S/E/W and rates; tracking rate and Tracking on; RA/Dec, sky angle and site read in the background; lock-on: calibrate, hold at, gain, deadband, Lock, error plot |
| Moon | `MoonPanel` (`moon.py`) | labels on/off, density, outlines, lit side only, grid; what to label; find a feature, Go to; solve status |
| Moon mosaic | `MosaicPanel` (`mosaic.py`) | diameter, overlap, past the limb, skip night side, frames/seconds per tile, exposure on the brightest tile; plan; Start/Stop; Take the missing tiles; Moon map; log |
| Flats and darks | `FlatsPanel` (`flats.py`) | keep the image area still; made for the last recording or the settings now, frames; Record flat, Record dark, Stop; how to take them, for the object picked |
| Focus | `FocusPanel` (`focus.py`) | metric, % of best, sharpness plot |
| ADC | `AdcPanel` (`adc.py`) | dispersion readout, trend, plot, always show arrow |
| Collimation | `CollimationPanel` (`collimation.py`) | method, readout, advice, target, history plot, auto exposure, learn screws |
| Setup | `SetupPanel` (`setup.py`) | telescope name, aperture, focal length, Barlow; camera and pixel size; simulated Custom sensor; image scale and sampling; camera orientation for the Object view (north angle, mirrored); the Great Red Spot's longitude and drift (updated from IMCCE / Sky & Telescope once a day); program version and the update check |
| Simulator | `SimulatorPanel` (`simulator.py`) | scene, date and time, mount state and meridian flip, sliders, the front of the telescope and dust, collimation screws |

* **Object view** (`gui/object_view.py`, a child widget of the live view in its top right corner): the
  picked body as it looks now, turned like the image, with its axis, rotation arrow and facts; ⓘ all the
  facts, ⇋ mirror (orientation set by hand), – fold. It is drawn in a thread every 2 s.
* **Two rows of tabs** (`tab_rows.TabRows`, the rows in `MainWindow.tab_rows`): on top what sets up and adjusts the
  equipment, below what takes pictures. It is made of buttons over a `QStackedWidget`, with the methods of
  `QTabWidget`, which has one row only: ten tabs in it made the side pane 753 px wide.
* **The side pane's width** (`_fit_tabs_width`): what the rows of tabs and the widest tab need (about 480 px with Windows'
  font), so that no tab scrolls sideways. It is set when the window opens, and grows if a camera's controls need more
  when it is connected, unless the user has dragged the edge. A new row in a tab should fit in about 420 px.
* **Detachable tabs**: double-click a tab, right-click → Detach, or ⇱: the panel moves into its own
  window and keeps receiving frames; *⇲ Put back* or closing the window puts it back in its place. The button is there
  because on Linux the window may have no X: under GNOME on Wayland Qt draws the title bar itself, and leaves the X out
  when it cannot read GNOME's setting for it (the settings portal).
* **The Sun** (`MainWindow.solar_filter_fitted`): with a real camera, the first time in a session that the Sun is
  picked, or a camera is connected while it is the object, a question about the solar filter comes first. *No*
  keeps the previous object, or leaves the camera unconnected. The simulator never asks.
* **Near the Sun** (`control/sun.py`, `MainWindow.may_move_near_sun`): before the Moon tab's Go to and a Moon mosaic,
  a question when the Sun is nearer than 10°, once for each object picked; *Cancel* is the default. The distance is
  the smaller of the mount's (the nearest point of the way there) and the object's own from the Sun, because a mount
  that is not aligned does not know where it points. While the mount says it points that near, a note stands beside
  its position on the Mount tab, with one message: this also covers the N/S/E/W buttons and GoTos from other
  programs. No question with the simulated mount, with the Sun as the object (the solar filter was asked for), or
  after sunset (only when the site is known). Which way a mount takes is not known, so a GoTo from far away that
  crosses the Sun, or a meridian flip, is not noticed.
* **Update bar** (above the live view, `UpdateBar`): shown when a newer version is out; hidden while
  recording or running a mosaic. *What's new / download* opens the release page; *Skip this version*;
  ✕ hides it until the next start.
* **Timers**: a 30 ms timer takes the newest frame, runs auto exposure, the visible panels' analysis
  (≤ 15 Hz) and draws the overlays; a 500 ms timer updates panel states and the status bar.
* **Theme**: dark, black and orange with white text (`gui/theme.py`), applied before any plot is created.
* **Tooltips**: every control has one (and an accessible description); a test enforces it.
* **Log and reports** (`report.py`): everything logged goes to `config/app.log` as well (put aside at 2 MB),
  including the message list, errors nobody caught (`sys.excepthook`, `threading.excepthook`) and, after a crash
  inside a library, `faulthandler`'s trace, noticed at the next start. An error inside the program (not an `OSError` or an
  `OutsideError` that was caught) is shown once per place in the code in the message list, and logged at most ten times. *Report a problem*
  (`gui/report_dialog.py`) composes a text to edit and post; nothing is sent. The site, the observer and the
  home folder's name are left out.
* **At the end, and before it**: when the sequencer or a mosaic ends without being stopped, `end_sound` gives the system's
  beep (Windows' default sound; on Linux it depends on the desktop). `closeEvent` asks first while something records
  (`_still_recording`, `ask_close`), with "Go on recording" as the default.
* **Notices** (`notices.py`): `tell(text)` puts one line in the message list, from any module and any thread. For
  what fails outside the program while nobody waits for the answer: settings, a frame log or a mosaic's list of
  tiles that cannot be saved, a recording's `.txt` file (the recording itself is fine), a GoTo or a guide pulse that the mount refuses in the background, a timed move whose
  end the mount did not confirm. With a `key` (for what comes back by itself, like a pulse every second) it is said
  once in ten minutes. What is told before the window opens is shown when it does. Whether the settings can be
  saved is tried at the start: they are saved when the window closes, when nobody reads the list any more. The Mount
  tab says so when the mount has not answered for 5 s, and when it answers again. A mosaic ends with an error when
  not one frame of a tile could be recorded (a full disk). `OutsideError` is the base of `MountError`,
  `CameraError`, the camera libraries' own errors and `MosaicError`: a cable, a refusal, a Moon behind clouds. Their
  texts are for the user, and they are never called an error in the program. A pulled cable is a `MountError` too:
  `transport.py` turns pyserial's and the sockets' errors into one.
* **Folders** (`config.py`): the downloaded program writes nothing next to itself. Settings, the log file and
  downloaded data go to `user_dir()` (`%LOCALAPPDATA%\Planetary Imager`, `~/.local/share/planetary-imager`),
  recordings to `recordings_dir()`: the user's Videos folder, unless OneDrive synchronises it. Running from
  source, both are the repository. `PLANETARY_IMAGER_DIR` replaces `user_dir()` (the build's smoke test uses it).
* **The next step** (`stacker.py`, Qt-free; the button is on the Capture tab): *Open in Planetary Stacker* starts it with the
  smallest folder that has the whole last night in it as its argument (`last_night`). That is `<target>/<date>` most of the time,
  the target's folder when the night passed 0:00 UTC, and the output folder when there were several targets (also "jup R",
  "jup G", "jup B"). A night ends where nothing was recorded for more than 6 hours, as in Planetary Stacker, which shows the last
  night of what it opens. The program is looked for each time: the file the user chose (`stacker_path` in the settings), from source the `planetary_stacker` folder
  beside this one, a download unpacked beside this program's folder (the newest version), then the `PATH`. It is started as
  a list of arguments, never through a shell, in a session (Linux) or process group (Windows) of its own and with no open files of
  this program, so it goes on when this one closes. The downloaded build puts its own folder into the search paths for
  libraries (`LD_LIBRARY_PATH`, `PATH`, Qt's plugin path, Windows' DLL folder); `environment()` takes that out again, or
  Planetary Stacker would load this program's Qt. While something records the button only says so: reading large files
  from the same disk could cost frames.
* **Settings** are saved to `config/settings.json` in `user_dir()`:
  on close, and at once after a lock-on calibration, screw learning or a new memory of an object's settings
  (section 8). On connect the camera gets its own gain, offset, white balance, bandwidth and high speed
  (`camera_settings`, by `CameraRef.key`), the last exposure and the last applied ROI, and then the
  object's own settings; the lock-on calibration is restored when the
  same camera and the same kind of mount connect. Mount settings are kept per kind
  (`mount_params`); older settings files are migrated on load.

---

## 19. Threading and safety

* Camera control changes (`set_control`) are protected by a lock in each driver; mount I/O goes through
  one locked `command()` per connection, and an ASCOM driver is only ever called from its own COM
  thread.
* Nothing that can wait on a mount runs on the GUI thread: connecting, reading the position for the Mount
  tab, Find my mount, the ASCOM download. A connect the user gave up on (closed the window, pressed
  again) is closed when it finishes.
* Background threads never touch widgets: they hand results to the GUI through `Bridge.post` (a Qt signal) or
  through state the GUI reads on its timers. A closed window stops its timers and drops what threads still
  send; a mount that has just been connected for it is let go of.
* Stopping always happens in this order: controllers, then recording (the file is closed cleanly), then
  the stream, then the camera. Each step runs even when the one before failed.
* **The mount stops first.** `MountPanel.stop_everything` (the ■ button, *Disconnect*, closing the program)
  tells lock-on, centring, a calibration and the mosaic to send nothing more (`request_stop`), halts the mount
  (`Mount.halt`: `abort` for a GoTo, `stop` for button moves, both always tried), waits for them outside the
  window's thread, and halts once more for a move one of them had just begun. Most mounts finish a move by
  themselves after the link is closed. The Moon mosaic tab's own Stop does the same.
* **A relative GoTo of more than 5° is refused** (`mount.MAX_OFFSET_DEG`; the Moon is half a degree wide): it can
  only come from a wrong calibration. The mosaic also checks that the picture moved about as far as the mount
  was told to (a slipping clutch, a wrong focal length) before it plans any GoTo from it.
* **A camera that goes silent** (`CaptureEngine._check_silence`): after 3 s (more for long exposures or a slow
  camera) the status bar and the messages say so; after 10 s a running recording ends, so its file is finished
  and the reason is reported.
* Recording has priority: auto exposure never changes exposure or gain inside a SER file, analysis tabs
  pause, the preview slows down, and plate solves pause (following continues).

---

## 20. Testing and tools

`pytest` runs headless against the simulators (the GUI tests use Qt's offscreen platform, and a fixture
keeps them away from the real `config/settings.json`):

| File | Covers |
|---|---|
| `test_ser.py`, `test_bayer.py` | SER round trip and header layout, a file read while it is written, a full disk; Bayer pattern for odd ROI positions, debayer channel order, preview conversion against a plain NumPy version |
| `test_analysis.py`, `test_tracking.py`, `test_moon.py` | focus metric peaks at best focus, auto exposure converges (also on a star on the whole sensor, among hot pixels), ADC vector matches the injected dispersion; disk finding, small copies and their exact scales, every blurred frame of a surface followed, a reference from another exposure dropped; Moon phase; mosaic plans of the sunlit part, and that all neighbours overlap enough |
| `test_collimation.py` | donut offset, also for errors up to 30 %, brightness cross-check, limb hint; learning the screws through the GUI and following the advice |
| `test_exposure_bar.py` | the strip under the live view: the histogram's scale and every colour of a Bayer sensor; there on every tab; its boxes and the Capture tab's show and set the same; another camera's range; a number being typed; locked while recording; the wheel; the peak and the clipped pixels |
| `test_snapshot.py` | a snapshot's pixels are the camera's (8 and 16 bits, mono, Bayer, colour), whatever the screen shows; name and folder; a full disk; while recording; closing waits for it |
| `test_recording.py` | the pieces of a recording without a camera or an engine: limits, cuts and a full queue; one file's name, contents and clean-up; an error at any step |
| `test_unfinished.py` | a recording that was broken off becomes one like any other: with a frame log that lacks its end, without its other files, when finishing is broken off too; what is left alone; the bar in the window |
| `test_flat_dark.py` | flats and darks: how the light and a dark picture are judged; the exposure found, and the camera as it was afterwards; the same pixels, settings and filter as the recording, and a warning when they moved; Stop, the camera or the preview stopped, closing; the tab and the simulated dust |
| `test_recording_ends.py` | a recording ends with a readable file and a reason: a full disk, a file held by another program, a refused ROI move; what waiting frames keep in memory |
| `test_engine.py`, `test_settings_persist.py` | capture engine, recording, sequencer, a capture cut into files (none lost between them, until stopped); each capture of a sequence waiting for good seeing, stopped or let go while it waits; settings saved and restored, and taken over from an older version; the downloaded program keeps nothing in its own folder |
| `test_object_memory.py` | each object's own settings: per camera and telescope, kept only from recordings, back after picking the object, connecting, restarting or changing the Barlow, not during a recording; each camera's own gain and offset |
| `test_onstep.py`, `test_lx200.py` | OnStep, ZWO AM and Meade drivers ↔ the fake LX200 server in each dialect (parsing, low precision, GoTo, pulses in pieces or as timed moves, tracking, site, pier side, errors) |
| `test_nexstar.py`, `test_ioptron.py`, `test_synscan.py` | Celestron, iOptron, Sky-Watcher ↔ their fake devices: identify, coordinates, GoTo, pulses in each sky direction (and the fallbacks for old firmware), tracking, moves; Sky-Watcher's model (round trip, home, south), a fresh controller, an AZ-GTi on a wedge, tracking the right way after a fast move, only alt-az refused |
| `test_synscan_altaz.py` | the Sky-Watcher alt-az driver ↔ the fake controller as an AZ-GTi: azimuth and altitude there and back, following the sky north and south of the equator, a rough set-up, buttons, pulses, GoTo (the short way round), stops, encoders, no answer for a while, standing still after a disconnect, the type that does not fit |
| `test_collector.py` | garbage is collected on the window's thread only, and reading a picture leaves none |
| `test_cameras.py`, `camera_contract.py` | the same contract on every camera driver (simulator; ZWO, Player One, QHY, SVBONY and ToupTek against fake SDKs; ASCOM, Alpaca and INDI against fake devices): controls, gain in dB, ROI rules, 8/16 bit, Bayer phase after moves; 16-bit alignment, disconnects, the registry and scan, settings migration, the library search order, the SDK store (hash check, unsafe paths), FITS and ImageBytes |
| `test_camera_live.py` | a stand-in ZWO camera whose frames take as long as their exposure: the window is not held up by a long exposure, no call stops or closes the camera during a read, and frames from before a change of the ROI or exposure are not measured or saved as taken after it |
| `test_sim_sky.py` | the simulator's quick drawing, one Bayer site at a time, against the full one (planets, moons, a collimation error, 8 and 16 bit, an empty frame); a mono picture is blurred once and stays the same |
| `test_mono.py` | mono cameras: the simulated mono sensor and filters, the contract on every driver with a mono sensor, the sensor override, mono recording (ColorID 0, *debayered* ignored), the mono preview, and finding, following, exposing, focusing, the image scale and the Moon solver (through IR) on mono frames |
| `test_native_sdks.py` (`-m all_cameras`) | each binding against the maker's real library, where it is installed |
| `test_probe.py`, `test_update_sdks.py` | `--camera-probe` passes a good driver and finds an ROI start in unbinned pixels and right-aligned 16-bit data on a still fake scene; the report file. The SDK packing script: permission files (fields, quote, vendors, versions), packing refused without a licence that allows redistribution or a permission, a notice in every zip, never the maker's email (zips, release notes, manifest) |
| `test_alpaca_ascom.py`, `test_indi.py` | Alpaca ↔ fake Alpaca server (discovery, devices, GoTo, pulses, moves); the COM thread with a stand-in driver; the ASCOM Platform download (picked, checked, cleaned up); INDI ↔ fake INDI server (connect, GoTo, pulses, tracking, failures), install hints, driver names |
| `test_detect.py`, `test_gui_mount.py`, `test_gui_devices.py` | Find my mount on fake serial ports and addresses; every simulator protocol; settings migration and per-kind settings; Mount setup (tooltips, Find, Use), background connect, failures, Tracking on; the camera and mount chosen the same way (one setup layout with Simulator in both, *Other …* entries, Camera setup's libraries, servers and Find, the mount ⟳ finding and connecting a mount, mount labels) |
| `test_credits.py` | the About window: every included SDK credited with its maker and version (the brands' copies also credit ToupTek), the licence and permission texts, the libraries' licences of a downloaded program, a library chosen in Camera setup, every maker the packing script knows has a credit, the toolbar's Help |
| `test_third_party_notices.py` | the download's licence notices, from PyInstaller's lists of a small build: each package once with its texts, Qt with the LGPL and its third-party notices, Microsoft's runtime; the build stops on a file from an unknown place, a package without a licence text and Qt's GPL-only parts |
| `test_check_windows_dlls.py` | the Windows build runs without Microsoft's runtime installed: a camera library gets the runtime file it needs next to it; a file that is neither in the build nor part of Windows is found, even if this computer has it |
| `test_tab_rows.py` | the two rows of tabs: mouse, keys, taking a tab out and putting it back; which tab is in which row; no tab scrolls sideways at 1366 px, also with a camera connected; the side pane grows for a camera, but not after a drag |
| `test_gui_layout.py` | every form on the main window's tabs and on each page of the setup windows: the labelled fields start at one x and each label is level with its field |
| `test_control.py`, `test_field.py` | calibration recovers the camera angle and refuses a planet that is cut off, the loop holds a drifting target; surface lock and click to centre; mosaic planning, night side, past the limb, brightest tile, the GoTo calibration (every move measured, a row of tiles does not spoil it), a full simulated run, tiles behind clouds found and taken again; field rotation and flips, and a mount that does not tell its pier side |
| `test_lunar.py` | ephemeris against Meeus, places on the Moon against JPL Horizons, round trips, feature names and outlines, grid, names following a small noisy image; solver (known, turned, blind, refused, near), on simulated cameras, the tracker; the mosaic finding its start |
| `test_exposure_advice.py` | the detail measure free of noise bias (mono and Bayer), the pixel pairs and band, the planet's box; blur curves of synthetic bursts in slow and fast seeing; shorter advice for a bright target, longer for a faint one; the exposures named as equally good; a camera too slow, no detail; the noise model |
| `test_stack_meter.py` | the frame log's values (sharpness, position) and rows, a recording writing it; the stack's S/N from all samples of a recording, 0 from noise alone |
| `test_planet_watch.py` | the planet cut off at an edge, gone, back: told once it has lasted, and not for a wobble, before it was seen or after a shorter exposure; a moon left behind is not taken for the planet by the stabiliser, the ROI and lock-on, but a planet that is focused is |
| `test_seeing.py` | motion and seeing as inverses (r0 for 1.5″ on 254 mm), a reading through mount drift with its time scale, none without data, scale or after a jump; long exposures corrected or flagged; the simulator's seeing read back through the engine; no reading behind clouds or without pictures; the trigger's count of good seconds; the look-back buffer starting a file before Record without a gap or a repeated frame, or after the last change of exposure or gain, and its memory cap |
| `test_weather.py` | Open-Meteo's answer (the fastest level, missing values, refused answers), the hour now and the calmest, the rule of thumb, the position rounded in the request, the Object view's row; the main window asking only when turned on, once, and dropping the forecast when turned off |
| `test_clock.py` | SNTP against a local fake server: a clock slow, fast and right; refused answers (not synchronised, wrong mode, another request's reply, short); the corrected times in a recording; the main window's warning and correction |
| `test_report.py` | errors nobody caught reach the log and, once, the message list; a crash is noticed at the next start; the report: last messages and errors, no user name, site or observer; GitHub's address with the text |
| `test_notices.py` | what fails in the background reaches the message list: before there is a window, once for what repeats, each time for what was asked for; settings, frame log, mosaic tiles, ASCOM and Sky-Watcher moves; nothing for a move the user stopped; a good recording is not called failed for its `.txt` or `.csv` file; a pulled cable is the mount's error |
| `test_start_view.py` | the start screen: the simulator with one press; the camera plugged in, none, several |
| `test_sun_safety.py` | the solar filter question: once each session, when the Sun is picked or typed with a real camera and before one is connected; never in the simulator; Enter and Escape mean no. The warnings when a real mount is near the Sun |
| `test_update.py` | version order, GitHub's answers (release, pre-release, none, errors), the name a program asks by, the update bar (shown, skipped, hidden while recording, offline), the version in a recording's `.txt` |
| `test_stacker.py` | Planetary Stacker: found where the user chose it, beside this program and from source; the folder of the last recording; how it is started (a list, apart from this program, without the build's search paths); the button, not found, chosen and remembered, not while recording, ended at once |
| `test_bodies.py` | planets and the Sun against JPL Horizons (position, size, central meridian, tilt, axis angle), when the Moon is highest, Galilean and Saturn's moons and the middle of the Galilean moons' transits against Horizons, moon events, the rotation limit against Tanga's rule, the Great Red Spot's transit and its online sources (saved answers), the Object view's orientation and rotation arrow, the simulator's planet and Sun scenes |
| `test_scale.py` | the limb of rendered planets (full, gibbous, crescent, nearly full), the scale measured on the simulated camera with a wrong Barlow, what cannot be measured (Saturn, over-exposed, blurred, cut by the frame, no frames), the Moon close-up scale search |
| `test_start.py` | the program on any computer: started on the Moon without its maps, folders with letters like ø (maps, today's Sun, mosaic files, the theme's icons), decimals typed with a point or a comma in any language; a minimised window and a hidden tab do no work |
| `test_gui_use.py` | the window in use: the seeing trigger from the simulated air to the file, what is changed while it waits, no waiting on the Moon; a well exposed first picture of every simulated object, in the middle of the sensor; where a recording was saved, a recording that fails reported and not repeated for ever, the mouse wheel scrolling a tab without changing a value, *Go to* with a name as typed; the ■ button during a GoTo and a calibration, the mount stopped on disconnect and on closing, an unplugged camera; Jupiter's moon events following a changed time; a slow mount never holds up the window; the Moon tab's Go to with mounts of different guide rates; one thing at a time moving the mount; ■ during and after a Go to; a click on the Moon: a GoTo for a long way, pulses for a short one, when the mount refuses and near the meridian; stopped, locked, not found again |
| `test_moon_maps.py` | the Moon maps that come with the program (no download, exact enough, damaged), those of an older version; the download broken off, damaged or offline: nothing half is kept, the next try works; damaged maps downloaded again; not for the Sun |
| `test_stop.py` | stopping: `halt`, the limit on a relative GoTo, lock-on waiting behind clouds at a high gain, and letting go with a wrong calibration but not in poor seeing, long guide pulses, Sky-Watcher tracking on after a disconnect; a calibration and a mosaic stopped (and the tracking rate put back), a slipping clutch; a camera that goes silent during a recording; the dropped-frame count |
| `test_shortcuts.py` | the exposure and gain steps; each key; a second R at once, a key held down; nothing changes while recording; letters typed in a text field, a number box, the Moon search and an open list; a detached tab; the list behind F1 |
| `test_doc_view.py` | the documents in the Help window: every link between the documents leads to a heading or a file, no paragraph is missing, pictures fit, diagrams are links, Back and Find, letters typed in Find, a missing file; the start screen's guide; the guide has every tab, button and setting by its name on the screen; what the build packs |
| `test_monitors.py` | Help and a detached tab open on the program's monitor, wholly visible: on three monitors (one with negative coordinates, one scaled), from a window that fills one or hangs over its edge; night mode on the scaled one |
| `test_night.py` | night mode: every tab, Help, a detached tab, menus, lists, tooltips and questions in red alone, also after a change of size or a new message; the live picture in its colours, dimmed as the slider says, or red; the frames unchanged; the slider comes and goes; back by day; the mouse goes through; remembered |
| `test_live_view.py` | the zoom steps with Fit in its place; zooming out through 100 % to 12.5 %, the label and the sky per screen pixel; the point under the pointer kept; drag to pan (clamped at the edges) without a click; a click sent after the double-click wait; double-click Fit ↔ 100 % without a click |
| `test_gui.py` | the whole window: connect, preview, tabs, recording; tooltips everywhere; crop margin; detaching tabs; ADC arrow; Setup tab scale; mosaic map; Moon labels only on a followed Moon; the object picker, Object view and rotation warning; one button to record and stop, with and without a limit, also for a mosaic; measuring the image scale and using it |

Tools:

* `planetary-imager --camera-probe [KIND]`: lists the cameras of one backend (zwo, playerone, qhy, svbony,
  altaircam …; all when none is given; or one camera by its key, `zwo:ASI462MC`) and tests the first
  (`hardware/cameras/probe.py`): its controls, an exposure that gives a usable picture, the 16-bit data's
  alignment against 8 bit, frame rates and dropped frames at several ROI sizes and binnings, ROI moves at
  every binning (each ROI frame is found again in a full frame, which shows a start taken in the wrong units)
  and restarts. `--probe-report FILE` saves the report; `--probe-quick` shortens it. Exit code 1 when a
  check failed.
* `scripts/update_sdks.py --permission-template VENDOR` / `--check-permission FILE VENDOR`: a maker's
  permission file, empty or checked.
* `pytest --camera=<backend>`: the camera contract on a real camera; `pytest -m all_cameras` also checks
  each binding against the real library where it is installed.
* `planetary-imager --fake-mount KIND PORT`: a simulated mount controller for testing other software
  (`onstep`, `zwo`, `meade`, `celestron`, `skywatcher`, `ioptron`, `alpaca`, `indi`; port 0 picks a free
  one, and the port used is printed). `--fake-onstep PORT` is the same as `--fake-mount onstep PORT`.
* `tools/perf/`: result and speed checks (section 17).
* `tools/docs/make_media.py`: renders the README's screenshots and animations by driving the real app
  off screen with the simulator (animated WebP; settings go to a temporary folder).

No test goes online: fixtures replace the update check, the clock check (only a local fake time server
answers) and the download of today's Sun. No test starts Planetary Stacker either.

### Versions and releases

How to make a release, step by step: [releasing.md](releasing.md).

```mermaid
flowchart LR
    V["__version__ = &quot;0.2.0&quot;<br/>src/planetary_imager/__init__.py"] --> T[window title, Setup tab, --version]
    V --> S[each recording's .txt: Software=…]
    V --> B["make_executable.sh<br/>planetary-imager-0.2.0-windows-x64.zip<br/>folder of the same name, .exe file properties"]
    V --> R["make_release.sh 0.2.0<br/>commit, tag v0.2.0, push"]
    R --> A["GitHub Actions (release.yml)<br/>tests; Windows, Linux x64 and ARM64 builds"]
    A --> D["draft release, not public<br/>(text: the CHANGELOG.md section)"]
    D -->|"checked and published by hand"| U["update.py in running copies:<br/>GET api.github.com/…/releases"]
```

* **Semantic versions** `major.minor.patch`: a minor version adds features, a patch version only fixes.
  One source, `__version__`; `pyproject.toml` reads it from there (hatch), the scripts with `sed`.
* **The executable keeps its name** (`planetary-imager.exe`): shortcuts, firewall rules and Windows'
  SmartScreen reputation stay with it across updates. The version is in the archive and folder name
  and in the file properties (`--version-file`, written by `make_executable.sh`).
* **Release notes are written once**: `## 0.2.0 — unreleased` in `CHANGELOG.md` and a row in the
  README's Releases table. `make_release.sh` refuses to release without both and puts in the date;
  `draft_release.sh` uses the changelog section as the GitHub release text.
* **A person publishes**: `release.yml` and `draft_release.sh` only make drafts, and refuse to change a
  release that is already public.
* **Betas**: every version before 1.0.0, and every pre-release (`1.1.0-beta.1`). `update.version_text` adds
  "beta" to a 0.x version in the window title, the About window and the Setup tab; file names, tags and
  recordings keep the plain number. The next beta is simply the next number (0.1.1).
* **Update check** (`update.py`, Qt-free): `GET https://api.github.com/repos/sorenmik/planetary_imager/
  releases?per_page=20` with the program's name as `User-Agent` (`planetary-imager`; a program that uses this one as a
  library gives its own to `latest_release`), 5 s timeout, no token (GitHub allows 60 such requests an
  hour per address). The highest version counts, not the newest date; drafts never do, and releases marked as
  pre-release only for somebody who runs a beta. (`releases/latest` leaves pre-releases out, so testers would
  not hear of the next one.) Pre-releases are ordered too: beta.1 < beta.2 < rc1 < the release. The answer is
  kept in the settings (`update_latest`, `update_checked_at`),
  so the app asks at most once a day and still shows a found version on the next starts, also offline.
  Failures are silent unless the user pressed *Check now*. No usage data is collected.

---

## 21. Roadmap

What is done and what comes next: [roadmap.md](roadmap.md).
