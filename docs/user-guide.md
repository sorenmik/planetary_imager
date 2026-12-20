# Planetary Imager – User guide

How to use the program, tab by tab. Everything here also works with the simulator, so you can try it
at your desk before a night out. For how the program works inside, see [design.md](design.md).

## Contents

1. [First start](#1-first-start)
2. [The window](#2-the-window)
3. [Setup: your telescope and camera](#3-setup-your-telescope-and-camera)
4. [Capture: exposure, region of interest, stabilising](#4-capture-exposure-region-of-interest-stabilising)
5. [Sequence: recording](#5-sequence-recording)
6. [Focus](#6-focus)
7. [ADC](#7-adc)
8. [Collimation](#8-collimation)
9. [Mount: lock-on and click to centre](#9-mount-lock-on-and-click-to-centre)
10. [Moon: feature names](#10-moon-feature-names)
11. [Moon mosaic](#11-moon-mosaic)
12. [Simulator](#12-simulator)
13. [Connecting your own equipment](#13-connecting-your-own-equipment)
14. [Files and settings](#14-files-and-settings)
15. [When something does not work](#15-when-something-does-not-work)

---

## 1. First start

Start the program in simulation mode (`scripts/run.sh sim` or `planetary-imager --sim`). It connects
the simulated camera (an ASI178MC) and a simulated mount, and shows Jupiter. Nothing else is needed.

To connect devices yourself, choose a camera in the toolbar (the *Simulator …* entries work without
hardware) and press **Connect camera**; the preview starts. Then choose a mount and press
**Connect mount**.

## 2. The window

![The main window: live view on the left, tabs on the right](media/hero.png)

* **Live view** (left). Mouse wheel: zoom; double-click: fit. A legend in the corner explains the
  markers (turn it off on the Capture tab). On the Moon, a left click centres that spot (with a
  calibrated mount) and a right click tells you what is there (with the Moon labels on).
* **Tabs** (right): Capture, Sequence, Mount, Moon, Moon mosaic, Focus, ADC, Collimation, Setup and
  Simulator. Any tab can be opened in its own window: double-click the tab, right-click → *Detach*, or
  the ⇱ button at the end of the tab bar. That way you can keep the Focus graph or the Simulator in
  view while working in another tab. Close the window to put the tab back.
* **Messages** (below the live view): connections, saved files, warnings.
* **Status bar**: frame rate, image size, frames received and dropped; while recording, the frames,
  seconds and how full the write buffer is; the lock-on state.

Hover over any control for an explanation.

## 3. Setup: your telescope and camera

Enter the telescope's **aperture**, its own **focal length** and the **Barlow or reducer** in use
(1 = none). The tab shows the effective focal length and focal ratio, and with a camera connected the
**image scale** (arcseconds per pixel), the field of view of the sensor and of the region of interest,
and whether the sampling suits planetary work (a focal ratio of about 3.5–5 × the pixel size in µm).

Everything that converts pixels to arcseconds uses this: the Moon labels and plate solving, the Moon
mosaic, the ADC readout and the rotation limit. If a plate solve keeps failing, check the Barlow factor
first: its real value depends on the distance to the sensor.

*Own pixel size* overrides the size the camera's driver reports (rarely needed). *Simulated camera
'Custom'* lets you simulate your own sensor: choose *Simulator Custom* as the camera.

**Program** shows the version you are running (also in the window title). With *Look for new versions*
on, the program asks GitHub once a day whether a newer version has been released; if so, a thin bar
above the live view says so, with a link to what is new and the downloads (never during a recording).
*Skip this version* stops the reminder for that one; *Check now* asks at once. Only the list of
releases is read: nothing about you or your computer is sent. To update, unpack the new version next to
the old one and copy `config/settings.json` across.

## 4. Capture: exposure, region of interest, stabilising

* **Camera**: exposure, gain, offset, white balance, USB bandwidth, bit depth (8 or 16), high-speed mode.
* **Region of interest (ROI)**: pick a size and binning, then **Apply** (centre of the sensor) or
  **Centre on object**. Smaller regions give higher frame rates.
* **Auto once** sets the shortest exposure that reaches the target level and adds gain only when
  needed. *Continuous* keeps adjusting during the preview (never while recording).
* **Software stabilise** reads a slightly larger area and saves a window centred on the planet: small
  drift and most of the image motion disappear from the recording. **Move ROI to follow planet** moves
  the read-out area on the sensor when the planet wanders further. The saved size is always the ROI
  size you chose.
* **Object** (next to *Target*): **Planet** follows the planet's disk. **Surface** (Moon, Sun) locks on
  to the surface features instead, so stabilising and following also work when the frame is full of
  craters. Typing *Moon* or *Sun* as the target selects Surface.
* **Output**: target name, output folder (with a button to open it), and raw or debayered recording.
  Raw Bayer (the default) is the best input for stacking programs.

## 5. Sequence: recording

Set a number of frames and/or a duration (whichever comes first ends the capture), and optionally
repeat every N minutes for a timelapse (measured start to start). Press **● Record** in the toolbar.

Files are saved as `<Target>/YYYY-MM-DD/YYYY-MM-DD-HHMM_T-<Target>.ser`, where the time is the
**midpoint** of the capture in UTC and T is tenths of a minute: WinJUPOS reads it directly. Each file
gets a `.txt` file next to it with the camera, ROI, exposure, gain, frame rate, dropped frames,
telescope and the program's version.

While recording, the analysis tabs (Focus, ADC, Collimation) pause and the preview slows to about 10
frames a second, so the camera and the disk get the computer's time.

## 6. Focus

Turn the focuser (in the simulator: the *Focus knob* on the Simulator tab) slowly one way and watch
the green curve rise, peak and fall. Then come back until the reading says close to **100 % of best**.
The blue dots are single frames, which jump with the seeing; trust the green curve (the 90th
percentile over 1.5 s). **Reset best** starts a new pass, e.g. after the seeing changed.

Metrics: *laplacian* (a good default), *brenner*, and *fft* (good on the Moon).

## 7. ADC

The blue arrow on the planet shows the atmospheric dispersion, 20× enlarged: how far blue is shifted
from red.

1. With the prisms at zero, turn the whole ADC until the arrow is parallel to the horizon's vertical
   (the lever horizontal).
2. Spread the prisms until the arrow is as short as possible. The graph and *best* help you find the
   minimum.

*Always show arrow in preview* keeps measuring while other tabs are open.

## 8. Collimation

Choose a method:

* **Defocused star (donut)**: a bright star, strongly defocused. The most reliable; needed for learning
  the screws.
* **In-focus star**: fine tuning near focus, in good seeing.
* **Planet limb**: a quick hint (direction only) from an in-focus planet.

The **target** (oriented like the live image) shows the error now as a big dot and single measurements
of the last 10 seconds as small dots; a wide scatter means the seeing is too poor to trust the reading.
The **graph** shows the error over time, with the same green / yellow / red zones.

**Learn screws…** (donut mode) asks you to turn each collimation screw clockwise by 1/8 turn and
measures what each one does. After that the tab says which screws to turn, which way and how much
(⟳ clockwise, ⟲ counter-clockwise, seen from the front of the telescope). Large corrections are split:
do half, then measure again. Learn again after rotating the camera.

Keep the exposure fixed while collimating: use the tab's own **Auto exposure** button after refocusing
rather than continuous Auto.

## 9. Mount: lock-on and click to centre

1. Connect the mount (*Simulator* or *OnStep*), choose the **mount type** (*Equatorial* or *Alt-az*)
   and enter your site's latitude and longitude (OnStep's own site is used when it reports one).
2. With the target in view, press **Calibrate**. A few guide pulses measure how the mount moves the
   image. The calibration is kept for later sessions; calibrate again only after turning the camera in
   the focuser or changing the Barlow.
3. Press **Lock**. *Hold at* chooses the sensor centre or where the object is now. The graph shows the
   error of every frame.

What is tracked follows Capture → Object: the planet's disk, or (Surface) the whole field.

On the Moon (Surface), **click a crater in the live view** to bring it to the centre. With Lock on it is
held there afterwards; without, the mount stops once it is centred. Centring moves the mount with guide
pulses, so a long way across the field takes a while.

On an alt-az mount the sky slowly turns on the sensor (field rotation); on an equatorial mount it turns
180° at a meridian flip. Both are read from the mount and compensated, so lock-on and the Moon mosaic
keep working without a new calibration.

**GoTo speed** (50–200 % of the mount's own GoTo rate) slows the moves between Moon mosaic tiles;
slower moves shake the telescope less.

## 10. Moon: feature names

![Feature names, crater outlines and a latitude/longitude grid; a right-click shows what is at a spot](media/moon_labels.png)

Turn on **Show labels on the preview** (Capture → Object must be *Surface*). The video is plate solved
against a map of the Moon as it looks now. The first time without a known orientation takes a few
seconds; with a calibrated mount it is quicker. After that it solves again in the background every
~10 s, and the labels follow the image in between.

* Choose **what to label** (maria, craters, mountains, valleys and rilles, landing sites, the thousands of
  lettered craters), how many (**Density**), **crater outlines**, **Lit side only**, and a
  **latitude / longitude grid** (automatic spacing or 1–30°).
* **Right-click** the preview: the lunar latitude and longitude, the height of the Sun there and the
  named features at that spot (with the origin of the name).
* **Find a feature**: type a name. If it is in view it is outlined in white; if not, an arrow points to
  it with the distance. **Go to** moves the mount there (needs the Mount tab calibration) and then
  centres it precisely.

The Moon maps (NASA LRO, public domain) are downloaded once, in the background, the first time the
Moon is used: about 115 MB, of which a 40 MB cache is kept in `data/lunar/` next to the program.

## 11. Moon mosaic

![The mosaic plan following the focal length](media/mosaic_plan.webp)

The map shows tonight's Moon (phase and size are calculated) with the planned tiles in capture order,
and the plan line says how many frames, files, gigabytes and minutes the mosaic will take.

* The tiles are fitted row by row to the Moon's **sunlit part**: the fewest tiles that keep the
  **Minimum overlap** (default 20 %; the plan shows the overlap it gave). With **Skip the night side**
  the rows span only the sunlit height, the top and bottom rows are pulled in toward the light, and a
  tile whose sunlit Moon the others already cover is dropped.
* **Past the limb** (default 10 % of a tile) lets the outer tiles reach beyond the limb and the
  terminator, so GoTo and plate-solving errors do not cut them off.
* **Frames per tile** or **Seconds per tile** set how much is recorded per tile.

Point at any part of the Moon and press **Start mosaic**. The mosaic switches to the full sensor (your
ROI comes back afterwards), calibrates the mount with a few small GoTo moves, plate solves the field to
find where it starts, places each tile by matching lunar features with the tiles already taken, and
returns to the Moon's centre at the end. While it runs, the live video is plate solved about once a
second: the map shows the camera's field of view (magenta) and the path it has taken.

**Exposure** and gain are the same for every tile. With **Set the exposure on the brightest tile
first** (on by default), the mosaic predicts each tile's brightness from the Moon maps lit by
tonight's Sun (☀ on the map), goes to the brightest tile, runs auto exposure there (Capture tab target
and limits) and keeps that setting for all tiles, so no tile is over-exposed.

A preview PNG and `tiles.json` (each tile's planned and measured position, score and file name, and
the solved path) are saved next to the SER files, to help with stitching (Microsoft ICE, Hugin, …).

## 12. Simulator

Active when a simulated camera is connected. **Scene**: Jupiter, Saturn, Mars, the Moon or a star.
In the simulator the Moon is the real Moon (NASA maps) at the **date and time** set here, seen from
your site (the Moon is assumed to be up).

Sliders: focus knob (replaces your hand on the focuser), seeing, dispersion and its angle,
collimation error and angle, drift in RA and Dec (lock-on should cancel it), camera rotation, and the
GoTo top speed and acceleration. **Meridian flip** moves the simulated telescope to the other side of
the pier (equatorial). The **secondary screws** let you practise collimation and the screw learning.

## 13. Connecting your own equipment

* **ZWO camera**: on Windows install ZWO's camera driver; on Linux install the udev rules once (see the
  [README](../README.md#install)). Choose the camera in the toolbar (⟳ rescans) or start with
  `--hardware`. `planetary-imager --zwo-probe` lists the camera's controls and measures its frame rate.
* **OnStep / OnStepX**: choose *OnStep (USB serial)* or *OnStep (WiFi/TCP)*. The serial port (default
  `COM3`) and the WiFi address (`192.168.0.1:9999`) are in `config/settings.json`
  (`onstep_port`, `onstep_host`, `onstep_tcp_port`). On Linux your user must be in the `dialout` group.

Which other cameras and mounts are planned: [README](../README.md#supported-hardware) and
[design.md](design.md#4-hardware-support).

## 14. Files and settings

* **Settings** are kept in `config/settings.json` next to the program (the repository folder when
  running from source): camera controls, ROI, display, the tabs' options, the lock-on calibration and
  the learned collimation screws. They are saved when the program closes, and at once after a
  calibration. Settings from an older `~/.planetary_imager/settings.json` are taken over on first start.
* **Captures** go to `images/<target>/<date>/` next to the program unless you choose another folder.
* **Moon maps**: `data/lunar/` next to the program.

## 15. When something does not work

| Symptom | What to check |
|---|---|
| The Moon plate solve fails ("no clear match") | The image scale: focal length and especially the Barlow factor on the Setup tab. Focus, and enough lit surface in view. |
| No Moon labels | Capture → Object must be *Surface*; the preview must run; the Moon maps must have finished downloading (see the messages). |
| "Calibrate first" / click does nothing | Calibrate on the Mount tab; a click centres only in Surface mode and not while recording. |
| Frames dropped while recording | The disk is too slow: watch the queue % in the status bar; use a smaller ROI or 8 bit. |
| Lock-on drifts away after turning the camera | Calibrate again (the calibration is in pixels). |
| No ZWO camera found | Windows: the ZWO driver. Linux: the udev rules, then reconnect. `planetary-imager --zwo-probe` lists the cameras the SDK sees. |
