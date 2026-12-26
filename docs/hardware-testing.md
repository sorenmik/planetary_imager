# Planetary Imager – Testing with real hardware

The camera and mount drivers are written from the makers' documents and headers. The automated tests run
them against simulated SDKs and simulated mount controllers ([design.md](design.md#cameras)), so the logic
is checked, but how a real device behaves is known only once it has been tried ([so far](hardware.md)). This
page lists what to try on real equipment, in a useful order, and what to report.

Most camera checks work in daylight, aimed at something far away through a window. Mount checks need the
mount set up; the features at the end need a clear night.

## Contents

1. [Before you start](#1-before-you-start)
2. [Cameras](#2-cameras)
3. [Mounts](#3-mounts)
4. [At the telescope: the features end to end](#4-at-the-telescope-the-features-end-to-end)
5. [Reporting](#5-reporting)
6. [What has been tested](#6-what-has-been-tested)

---

## 1. Before you start

* Use the newest code or release, and note its version (window title, or the Setup tab).
* Start from a terminal with `-v` (`planetary-imager --hardware -v`, or `scripts/run.sh hardware -v`), so
  the driver's messages are printed. Keep that output: it is the most useful part of a report.
* Install the maker's camera driver (Windows) or udev rules (Linux) first, as in the
  [user guide](user-guide.md#14-connecting-your-own-equipment). For Player One, QHY, SVBONY and the
  ToupTek-made brands, also the maker's capture software: the app uses its library.
* **Safety with a mount**: balance the telescope, keep cables free to move, and stay within reach of the
  power switch. Start with a low GoTo speed (Mount tab). **In daylight, cap the telescope and the finder
  before any GoTo**: a slew can pass the Sun.

## 2. Cameras

**A first session**, per camera, in daylight, with the camera on its lens or telescope and aimed through a
window at something still and far away with detail in it (a roof, a tree line, an aerial):

1. The automated checks of 2.1, keeping the probe's report (about 10 minutes).
2. The table in 2.2, down to *Recording*.
3. 2.3 for a mono camera, 2.4 for a colour one, and the maker's row in 2.5.
4. An issue that says what worked and what failed, with the probe's report ([section 5](#5-reporting)).

The rest of 2.2 (long run, unplugging) and the night-time features (section 4) can wait for a later
session.

### 2.1 Automated checks (about 10 minutes)

With the camera plugged in and the maker's capture program closed (it would hold the camera):

```
python -m pytest tests/test_native_sdks.py -v
python -m pytest tests/test_cameras.py --camera=<kind> -k real_camera -v
planetary-imager --camera-probe <kind> --probe-report probe-<model>.txt
```

`<kind>` is the camera's backend: `zwo`, `playerone`, `qhy`, `svbony`, `toupcam`, `altaircam`,
`omegonprocam`, `mallincam`, `ogmacam`, `bressercam`, `nncam` (RisingCam), `starshootg` (Orion),
`tscam`, `meadecam`, `svbonycam` (SVBONY SC571CC / SC715C), `ascom`, `alpaca` or `indi`.

* **test_native_sdks** checks that the maker's library loads and has every function the app uses.
* **The camera contract** runs the checks every driver gets against its fake SDK on the first real camera
  of that kind: controls, gain in decibels, ROI rules, 8 and 16-bit frames, the Bayer phase after an ROI
  move, start and stop. For `ascom` the first camera may be ASCOM's own simulator: unplug or skip it.
* **--camera-probe** lists the cameras it finds, each with its key in [ ], and tests the first: with two
  cameras of one kind plugged in (a colour and a mono ZWO), give the one's key instead, as printed
  (`--camera-probe zwo:` and the serial number, or the model for a camera without one). Its report, one line per check marked OK, WARN, FAIL, INFO or SKIP:

  | Check | What it measures | What to look for |
  |---|---|---|
  | Camera, Controls | what the driver reports: sensor, pixel size, mono or colour, ADC bits, binnings; every control's range and value | the right model and sensor; no control that cannot be read. WARN *USB 2 speed*: another port or cable, or the frame rates say nothing about the camera |
  | Exposure | an exposure that puts the picture at about 30 % of full scale | WARN *too dark*: aim at something brighter, the next checks need light |
  | 16 bit | the same scene at 8 and 16 bit, as a fraction of full scale | about equal. FAIL *right-aligned*: the 16-bit data sits in the low bits |
  | Frame rate | frames per second and dropped frames at the full sensor, 640 × 480 (8 and 16 bit), 320 × 240 and each binning, at 1 ms | higher for smaller ROIs; WARN on dropped frames: try a lower USB bandwidth |
  | Delay | after a change of the exposure, and after an ROI move while streaming: how many frames still show the old one | how many frames your camera has on their way. FAIL *too few*: more than the app leaves out (4), so report it. SKIP: too dark, or too plain a scene |
  | ROI bin *n* | at each binning, six ROI moves while streaming: how long until the frames have the new ROI, and where each frame came from, found again in a full frame of the same scene | OK *landed where asked*. FAIL *not where the app asked*: the SDK takes the ROI start in other units (unbinned, say); WARN *a little beside*: the sensor is read in coarser steps than the driver knows, so report it; SKIP: the scene was too plain, moving or out of focus, looks the same in many places, or there was no lens |
  | Restart | three stops and starts | frames after each start |

  `--probe-report FILE` saves the report to attach to an issue; `--probe-quick` makes the frame-rate
  part shorter. The probe uses the app's own settings, so a library chosen in Camera setup (⚙) is used.
* **For a maker whose library is not included** (all but ZWO, Player One, SVBONY, ToupTek and MallinCam, for now),
  the tests use their own settings:
  point the maker's variable at the library first, e.g. for Altair, with AltairCapture installed (search
  its program folder for `altaircam.dll`):

  ```
  set ALTAIRCAM_LIB=C:\Program Files\AltairCapture\altaircam.dll     (Windows cmd; the real path)
  export ALTAIRCAM_LIB=/path/to/libaltaircam.so                     (Linux)
  ```

  The variable is the brand's library name in capitals with `_LIB`: `QHY_LIB`, `SVBONY_LIB`,
  `PLAYERONE_LIB`, `TOUPCAM_LIB`, `OMEGONPROCAM_LIB` …

### 2.2 In the app: every camera

| Check | What to look for |
|---|---|
| Connect | The message and the Setup tab's camera line give the right model, sensor size, pixel size and *mono* or *colour (pattern)*. |
| Controls | Exposure, gain, offset, USB bandwidth, high-speed mode and the sensor temperature (if it has one) do what they say. A mono camera shows no white balance row. |
| Preview | A clean picture with no fine grid pattern, no tint, no stripes or torn frames. |
| ROI sizes | 320×240, 640×480, the full sensor, bin 2 (and 3, 4 if offered). Each is used as soon as it is picked, with the planet still in the picture. No errors in the messages; the frame rate goes up as the ROI gets smaller. |
| ROI moves | **Centre on object** and the stabiliser's *Move ROI to follow planet* move the read-out area while the preview runs, without long stalls. |
| 8 and 16 bit | On the same scene the **Peak** in % under the live view is about the same in both. If 16 bit reads about 1/16 (or 1/4) of 8 bit, the 16-bit data is aligned wrongly: report it with the camera's bit depth. |
| Long exposures | At 2 s: changing the image size and *Disconnect* answer at once, and the preview goes on (a new picture every 2 s). |
| Frame rate | Note the frame rate at 640×480, 8 bit, and the dropped frames in the status bar. If frames stall or drop, lower the USB bandwidth and note where it became steady. |
| Auto exposure | **Auto once** settles on a bright target, with the level within the Capture tab's target. The gain steps look sensible (the gain unit differs per maker). |
| Clipping | Stripes appear on a clipped area (a lamp, a sunlit roof) and the clipped-pixel count goes up. |
| Recording | Record about 200 frames in 8 bit and in 16 bit. Open them in AutoStakkert!, PIPP or SER Player: the right size, the right colour mode, the timestamps rising. The `.txt` file next to each holds the camera, ROI, exposure, gain and frame rate. |
| Flats and darks | Record the Moon (or a lamp) with *Keep the image area still* on (Flats and darks tab). **Record flat** with a lit white cloth over the telescope ends with the histogram a little above the middle; **Record dark** starts by itself once the lid is on. AutoStakkert! makes a master frame of each and takes them for the recording. Exposure, gain and image size are as before afterwards. |
| Look back | The bar under the image says *Buffer filling*, then *Buffer ready*. Wave a hand in front of the telescope (or cover it), wait 3 s, press Record: the wave is in the file. With a large image at full speed, how many seconds fit in the memory? The percent and the time left run evenly to 100 %. |
| Seeing trigger | On a planet, for some minutes: set the limit (Sequence tab) a little above the dips of the graph, press Record. The bar says what it waits for, turns green in a dip, and the recording starts by itself. The red band in the graph begins at the start of the dip. Cover the telescope while it waits: *no reading now*, and nothing is recorded. |
| End of a recording | The computer makes a sound when a recording ends by itself, loud enough at the telescope. The size and the free space on the Sequence tab agree with the file and the disk. |
| Long run | Ten minutes of preview, then a 2-minute recording: no growing delay, no error. |
| Reconnect | Disconnect and connect again; close and restart the app: the camera is found again (chosen in the list by itself) and its settings come back. |
| Unplug | Pull the USB cable during the preview: the app reports it and keeps running; after plugging in, ⟳ finds the camera again. |

### 2.3 Mono cameras

* Grey preview with no grid; the Capture tab's debayer choice is greyed out; the ADC tab says it needs a
  colour camera.
* Recordings open as mono, and the `.txt` file says `Sensor=mono` and `Bayer=-`.
* Setup → **Sensor** → *Colour, RGGB* turns the preview into speckled colour noise (the override works);
  set it back to *As the driver reports*.

### 2.4 Colour cameras

* **Colours right**: a red object is red and a blue one blue. Red and blue swapped, or a green or magenta
  tint, means a wrong Bayer pattern: note which pattern on the Setup tab's **Sensor** choice fixes it.
* **After ROI moves**: the colours stay right when the ROI is moved (the start is kept even, so the
  pattern never changes).
* White balance red and blue change the preview's colour balance.
* A debayered recording opens as colour (RGB) in AutoStakkert! or SER Player.

### 2.5 What is special per maker

| Maker | Also check |
|---|---|
| **ZWO** | ROI moves while streaming (no restart). The USB 2 ASI120MM / MC needs a frame area that is a multiple of 1024 and a low USB bandwidth; the original ASI120 may need ZWO's "compatible" firmware on USB 3 ports. |
| **Player One** | ROI widths in multiples of 4. Its library comes with the app. |
| **QHYCCD** | Live mode; an ROI move restarts the stream (a short pause is expected). The gain has no stated unit: does auto exposure step it sensibly? *USB traffic* (shown as bandwidth): higher is slower. A colour camera must deliver raw Bayer data, not colour. Its library comes with the app; on Linux, after `sudo ./install-udev.sh` (the firmware), does the camera show up when plugged in? |
| **SVBONY** | Change the gamma or sharpness in SVBONY's own program, then connect here: the picture is the plain raw one (the app restores the camera's defaults), and a cooler that was on stays on. An ROI move restarts the stream. 16-bit alignment (some models send RAW12 right-aligned). Mono models use the Y8 / Y16 formats. |
| **ToupTek family** (Altair, Omegon, MallinCam, RisingCam, OGMA, Bresser, Orion, TS, Meade, SVBONY SC571CC / SC715C) | 16-bit alignment (some SDK versions send it right-aligned). Gain in percent (100 = unity), black level as the offset, binning. The brand's own library is the one found (Camera setup ⚙ shows it). |
| **ASCOM / Alpaca** | Single exposures: a few frames a second is normal. `SensorType` and the Bayer offsets (colours right?). Gains by name (a list) or by number. |
| **INDI** | A colour camera without `CCD_CFA` is taken for mono: fix it on the Setup tab and report the driver. Binning, ROI and gain reach the driver. |

## 3. Mounts

### 3.1 Every mount

| Check | What to look for |
|---|---|
| Find my mount | ⟳ next to the mount list (or ⚙ → **Find my mount**) finds the mount, with the right name. Close other programs that hold the port first. |
| Connect | It connects, and the Mount tab shows a position that matches the hand controller or the mount's app, and the site (latitude, longitude). |
| Manual moves | N, S, E and W move the mount while held down, at each rate, in the directions the buttons say; ■ stops. Through ASCOM the directions may be swapped on some drivers: note which. |
| Tracking | **Tracking on** shows the mount's own state and switches it. Sidereal, lunar and solar rates are taken. |
| GoTo | The Moon tab's **Go to** (a feature by name) and the Moon mosaic's moves end where intended. The GoTo speed is taken (OnStep only; other mounts keep their own). ■ stops a GoTo. |
| Guide pulses and calibration | Mount tab → **Calibrate** on a planet or the Moon finishes, and its result (the image's angle, mirrored or not) matches the camera's orientation. The messages give the backlash when Dec has much of it: is that about what you know of the mount? With tracking switched off it is refused ("moves by itself"). |
| Lock-on | **Lock** holds a planet (Planet) or the Moon's surface (Surface) for 15 minutes or more. Note the error graph's size and any steps. |
| Click to centre | On the Moon, a click on a crater brings it to the centre of the image. |
| Pier side | The side shown matches the telescope (German equatorial mounts; Sky-Watcher and Meade report none). |
| Tracking rate | Pick the Sun (with the filter on), the Moon and a planet in turn: the messages say solar, lunar and sidereal, the mount's own display or driver shows the same, and tracking goes on. |
| Close to the meridian | From 6 minutes before the Moon is highest: **Go to** on the Moon tab and **Start mosaic** (half an hour before) ask first. Does your mount turn the telescope over at such a GoTo? |
| Meridian flip | After a flip (the mount's own, or by GoTo across the meridian), lock-on and the Moon labels keep working without a new calibration (OnStep, and Celestron's hand controller). Other mounts: at the first flip a running lock lets go and asks for a calibration, and the messages then say whether north and south change places on this mount: note it. The next flip needs none. |
| GoTo after a flip | Calibrate, then click a crater far north or south of the middle, and use **Go to** on the Moon tab: both go straight there. Do it on both sides of the pier. On one of them the calibration's messages may say "north pulses go south" (many Celestron, iOptron and Sky-Watcher mounts through ASCOM or INDI): note on which. |
| Alt-az | The Mount tab's type set to *Alt-az*: lock-on keeps working for an hour while the field turns. |
| Reconnect and unplug | Disconnect and connect again. Pull the cable while connected: the app reports it and keeps running. |

### 3.2 What is special per mount

| Mount | Also check |
|---|---|
| **OnStep / OnStepX** | USB and WiFi (192.168.0.1:9999). Guide pulses up to the longest the calibration uses. GoTo speed from the Mount tab. |
| **ZWO AM3 / AM5 / AM7** | USB and WiFi (192.168.4.1:4030). Guide pulses only while tracking. The park state, and the error messages when a GoTo is refused (below the horizon, parked). |
| **Meade LX200 / Autostar** | The alignment mode (alt-az, polar, land) is read. Guide pulses are short moves at the guide rate: is the calibration clean? |
| **Celestron** | Align with the hand controller first; GoTo before that is refused with a message. Timed guide pulses need motor firmware 6.12 or newer: note the firmware the messages give. Pier side in the southern hemisphere, if possible. |
| **Sky-Watcher** | The mount's USB port (115200), an EQDIR cable (9600), a hand controller in PC-direct mode, and WiFi. With a SynScan hand controller that is not in PC-direct mode: ⟳ lists it as a Sky-Watcher (not a Celestron), and connecting says what to choose on it (is the menu called *Utility Function → PC Direct Mode*?). A mount just switched on is set up at home (counterweight down, at the pole) and starts tracking: check the position then reads right. GoTo legs land on target. The N and S buttons go north and south with the telescope on either side of the pier. Switch it on, open the clutches and turn it to a planet by hand: after **Calibrate** the messages say that it counts from the planet now, the position is right, and N and S are too. No pier side is reported: after a flip made elsewhere, calibrate again. |
| **iOptron** | USB and WiFi (10.10.100.254:8899). Pulse guiding with new (2021 or later) and older firmware, if possible. A small GoTo never flips the counterweight side. |
| **ASCOM** | With the maker's real driver (not only the simulator). 64-bit drivers load; a 32-bit-only driver gets a clear message. **Driver settings…** opens the driver's window. |
| **Alpaca** | Discovery finds the server; the address can also be typed. Pulses and GoTo as above. |
| **INDI** | With the app starting `indiserver` (localhost) and with a server on another computer. The *Mount's port* setting reaches the driver. |

## 4. At the telescope: the features end to end

On a clear night with a planet or the Moon up:

* **Image scale**: Setup → Image scale → **Measure** on a planet's disk or the Moon. The Barlow factor
  it finds is plausible and repeats within about 1 %.
* **Focus**: the focus meter's curve peaks where the image looks sharpest.
* **ADC** (colour camera): the arrow points along the vertical and shrinks as the ADC is adjusted. On Mars
  and Venus: is the picture free of colour fringes when the reading is at its lowest (within about 0.1–0.2″)?
* **Collimation**: the donut on a defocused star; learning the screws, if the telescope has them.
* **Moon labels**: Capture → Follow *Surface*, Moon tab → labels. The plate solve succeeds, and the
  names sit on the right craters at the edges of the field too.
* **Moon mosaic**: plan and run a small mosaic (4–6 tiles). Every tile is recorded, `tiles.json` and the
  preview PNG are saved, and the tiles stitch (Microsoft ICE, Hugin). On a night with some clouds: are the tiles behind
  them marked as missing, and no others? Does **Take the missing tiles** fill the holes?
* **Sequence**: a repeated recording (3 × 60 s every 2 minutes). The file names load in WinJUPOS.
* **Object view**: after lock-on is calibrated, the Object view is turned and mirrored like the live
  view.

## 5. Reporting

Open an issue at [github.com/sorenmik/planetary_imager/issues](https://github.com/sorenmik/planetary_imager/issues)
with:

* the program's version and the operating system;
* the equipment: the camera's exact model as the app shows it, the mount and its firmware, the
  connection (USB, WiFi, EQDIR …), and for ASCOM / INDI the driver's name and version;
* what was tried, what happened and what was expected;
* the terminal output from `-v`, and a screenshot or a short SER file for anything visual;
* the readings asked for above (8- and 16-bit peak levels, frame rate, the bandwidth that worked).

A report that something works is as useful as one that it does not: it marks the device as tested in
[Supported hardware](hardware.md).

## 6. What has been tested

[Supported hardware](hardware.md) has a table of every camera and mount the program supports, with what has been
tested inside the house and under the stars.

For each device tried, mark it there and add a short section with the date, the connection, the firmware and what
worked, with a link to its issue when there is one.
