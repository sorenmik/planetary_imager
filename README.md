# Planetary Imager

A capture program for lunar and planetary imaging with ZWO colour cameras and an
OnStep mount. It runs on Windows and Linux. Every hardware device has a simulator,
so the whole program can be tried with nothing connected.

How it works internally: [docs/design.md](docs/design.md).

## Install

```bash
uv venv && uv pip install -e ".[gui,dev]"      # or: python -m venv .venv && pip install -e ".[gui,dev]"
```

The **ZWO ASI SDK** (v1.42, MIT licence, see
[LICENSE-ZWO.txt](src/planetary_imager/hardware/zwo/sdk/LICENSE-ZWO.txt)) is bundled for
Windows x64 and Linux x64 / arm64 / armv7, so the program finds the camera library by itself.
`python scripts/update_zwo_sdk.py` downloads the latest SDK from ZWO and refreshes the bundled
copy. To use another copy, set `ZWO_ASI_LIB=/path/to/ASICamera2.dll` (or `libASICamera2.so`).

* **Windows:** install the ZWO camera driver (zwoastro.com → Software → Camera Driver).
* **Linux:** to open the camera without root, install the udev rules once:
  `sudo install src/planetary_imager/hardware/zwo/sdk/asi.rules /etc/udev/rules.d/` and
  reconnect the camera.

To use OnStep over USB on Linux, your user needs to be in the `dialout` group. The
port is usually `/dev/ttyACM0` or `/dev/ttyUSB0`; on Windows it is a `COMx` port. The
port and the WiFi address are set in `config/settings.json`.

Settings are kept in `config/settings.json` next to the program (the repository root when
running from source): camera controls, ROI, display, the tabs' options, the lock-on axis
calibration and the learned collimation screws. Captures go to `images/<target>/<date>/`
next to the program unless another output folder is chosen. Both folders are git-ignored.
Settings from an older `~/.planetary_imager/settings.json` are taken over on first start.

## Run

```bash
scripts/run.sh                         # asks: simulation or hardware (creates .venv on first run)
scripts/run.sh sim                     # straight into simulation mode
scripts/run.sh hardware                # first ZWO camera + OnStep
```

or directly:

```bash
planetary-imager --sim           # GUI, simulator connected
planetary-imager --hardware      # GUI, connects the first ZWO camera
planetary-imager                 # GUI, connect devices yourself
planetary-imager --zwo-probe     # check the camera: lists controls and measures fps
planetary-imager --fake-onstep 9999   # simulated OnStep controller on TCP 9999
pytest                           # all tests run against the simulators
```

## Quick tour (works with the simulator)

Tip: any tab can be opened in its own window (double-click the tab, right-click → Detach,
or the ⇱ button at the end of the tab bar), e.g. keep the **Simulator** or the **Focus**
graph visible while working in another tab. Close the window to put the tab back.

1. Choose **Simulator ASI178MC** (or your ZWO camera), press **Connect camera**, and
   preview starts. On the **Setup** tab, enter your telescope: aperture, focal length
   and the Barlow or reducer in use. The tab shows the resulting image scale ("/px),
   field of view and sampling. Everything that converts pixels to arcseconds uses this:
   the Moon labels and plate solving, the Moon mosaic, the ADC readout and the rotation
   limit. **Simulator Custom** is a simulated camera with the sensor you enter there.
2. **Capture** tab:
   * Pick an ROI size and press **Centre on object**.
   * Press **Auto once**: it uses the shortest exposure that reaches the target level,
     and adds gain only when needed.
   * Optional: **Software stabilise** crops each frame around the planet, and
     **Move ROI** keeps the planet on the sensor.
   * **Object** (next to Target): *Planet* follows the planet's disk; *Surface*
     (Moon, Sun) locks on to surface features instead, so stabilising and ROI
     following also work when the frame is full of craters. Typing Moon or Sun
     as the target selects Surface.
3. **Focus** tab: turn the focuser (in the simulator, the *Focus knob* on the
   Simulator tab) and watch the green curve and the "% of best" reading.
4. **ADC** tab: shorten the blue arrow with the ADC prisms.
5. **Sequence** tab: set frames and/or a duration, and optionally repeat every N
   minutes. Press **● Record**. Files are saved as
   `Target/YYYY-MM-DD/YYYY-MM-DD-HHMM_T-Target.ser` (WinJUPOS-style, midpoint UTC),
   each with a `.txt` file listing the settings.
6. **Mount** tab: connect *Simulator* or *OnStep*, choose the mount type
   (*Equatorial* or *Alt-az*) and your latitude, press **Calibrate**, then **Lock**.
   The calibration is kept for later sessions. On an alt-az mount the sky slowly
   turns on the sensor (field rotation); on an equatorial mount it turns 180° at a
   meridian flip. Both are read from the mount and compensated, so lock-on and the
   Moon mosaic keep working without a new calibration. Calibrate again only after
   turning the camera in the focuser. *GoTo speed* (50–200 % of the mount's own
   GoTo rate) slows the moves between Moon mosaic tiles; slower moves shake the
   telescope less.
   What is tracked follows the Object switch: the planet's disk, or (Surface) the
   whole field. On the Moon, click a crater in the live view to bring it to the
   centre; with Lock on it is then held there. With the Moon labels on (Moon
   tab), right-click a spot to see what is there.
7. **Moon** tab: names of the lunar features in view, on the live preview.
   Turn on *Show labels*: the video is plate solved against a map of the Moon
   (the first time with an unknown orientation takes ~10 s; then every ~10 s in
   the background) and the labels follow the image in between. Choose what to
   label (maria, craters, mountains, rilles…, landing sites), how many
   (*Density*, up to 200), crater outlines, *Lit side only* and a latitude /
   longitude grid (spacing automatic or 1–30°). Right-click the preview to
   see the lunar position, the Sun's height there and the named features at
   that spot. *Find a feature* marks a name in view, or points an arrow to it;
   *Go to* moves the mount there (needs the Mount tab calibration; in Surface
   mode it then centres it precisely).
8. **Moon mosaic** tab: the map shows tonight's Moon (phase and size are
   calculated) with the planned tiles, and the plan line says how many frames,
   files, gigabytes and minutes the mosaic will take. The tiles are fitted row by
   row to the Moon's sunlit part: the fewest tiles that keep the **Minimum
   overlap** (default 20 %; the plan shows the overlap it gave), so no tile is
   wasted on a sliver of limb or on the night side (with *Skip the night side*
   the rows span only the sunlit height, the top and bottom rows are pulled in
   toward the light, and a tile whose sunlit Moon the others already cover is
   dropped). **Past the limb** (default
   10 % of a tile) makes the outer tiles reach beyond the limb and the
   terminator, so GoTo and plate-solving errors do not cut them off. Point at any
   part of the Moon and press **Start mosaic**: it
   switches to the full sensor (your ROI comes back afterwards), plate solves the
   field against a map of the Moon to find where it starts, places the tiles by
   matching lunar features, and returns to the Moon's centre at the end. While
   it runs, the live video is plate solved about once a second: the map shows
   the camera's field of view (magenta) and the path it has taken since the
   start. A preview PNG and `tiles.json` (with that path) are saved next to the
   SER files. In the simulator
   the Moon is the real Moon (NASA maps) at the date and time set on the
   Simulator tab, seen from your site (the Moon is assumed to be up).

   Exposure and gain are the same for every tile. With **Set the exposure on the
   brightest tile first** (on by default), the mosaic predicts each tile's
   brightness from the NASA maps lit by tonight's Sun (☀ on the map), goes to the
   brightest tile, runs Auto exposure there (Capture tab target and limits) and
   keeps that setting for all tiles, so no tile is over-exposed. The Capture
   tab's Auto exposure is paused while a mosaic runs.

   The Moon maps (NASA LRO, public domain) are downloaded once, in the
   background, the first time the Moon is used (about 115 MB; a 40 MB cache is
   kept in `data/lunar/` next to the program). Set your site's latitude and
   longitude on the Mount tab (OnStep's own site is used when it reports one).
9. **Collimation** tab:
   * *Donut*: a strongly defocused star.
   * *In-focus star*: fine tuning near focus.
   * *Planet limb*: a hint (direction only) from an in-focus planet.

   A bullseye target shows the error now (with its scatter) and a history graph shows it
   over time. **Learn screws…** (donut mode) asks you to turn each secondary screw 1/8 turn
   and measures what it does; after that the tab tells you which screws to turn, which way
   and how much. In the simulator, use the screw buttons on the **Simulator** tab.
   Keep the exposure fixed while collimating: use the tab's **Auto exposure** button after
   refocusing rather than continuous Auto.

## Build and release

```bash
scripts/make_executable.sh             # PyInstaller build for this OS -> dist/planetary-imager-<ver>-<os>-<arch>.zip|.tar.gz
scripts/make_release.sh 0.2.0          # set version, test, build, tag v0.2.0, push, GitHub release (needs gh)
scripts/make_release.sh 0.2.0 --upload-only   # on the other OS: add its build to the same release
```

PyInstaller cannot cross-compile: build the Windows archive on Windows and the Linux one on Linux.
The ZWO SDK is not bundled (ZWO licence); users install it themselves.

## Licence

MIT - see [LICENSE](LICENSE). Free to use, change and share; no warranty.

Moon data: NASA's Scientific Visualization Studio, "CGI Moon Kit" (LROC WAC mosaic,
NASA/GSFC/Arizona State University; LOLA elevation, NASA/GSFC), and the IAU/USGS
Gazetteer of Planetary Nomenclature for the feature names. All public domain.
