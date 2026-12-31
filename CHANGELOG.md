# Changelog

What is new in each release, newest first. Downloads: [GitHub releases](https://github.com/sorenmik/planetary_imager/releases).

Versions are `major.minor.patch` ([semantic versioning](https://semver.org)): a new minor version adds
features, a new patch version fixes bugs and adds small things. Before 1.0.0 settings and file formats may still change
between minor versions. The program shows its version in the window title and on the Setup tab, writes it
into every recording's `.txt` file, and (if allowed on the Setup tab) tells you when a newer one is out.

## 0.1.2 — unreleased

- **Collimation: the in-focus star and the planet's limb showed the error on the wrong side**, opposite to the defocused star,
  because the flare of an error points away from the side the shadow is off to. Now all three methods put the dot on the same
  side, and the text gives the direction of the flare too. The turns of the screws were right: they come from the defocused star.
- **The simulator** drew that flare on the wrong side, on stars and on planets.

## 0.1.1 — 2026-12-30

- **Open in Planetary Stacker opens the whole night**: also when it passed 0:00 UTC, when there were several objects, and
  with the filter in the target's name. It used to open the folder of the last recording only. When that night is open in it
  already, the program says so instead of opening a second window.
- **A recording that is broken off** (the program or the computer stopped) keeps its settings and the times of its frames, but for
  the last second. Only the frames were left before. At the next start the program offers to finish it, and then it is a recording
  like any other. The button for Planetary Stacker opens it as it is, too.
- **A meridian flip during a recording is told**: a warning with a sound, and in the `.txt` file where north was before and after
  it, and when it happened (`TurnedOver_s`). Both ends of the recording used to get the direction from after the flip.
  The jump of the image no longer counts as bad seeing in the `.txt` file.
- **Filter** (Capture tab): choose or type the filter in front of the camera, and it goes into the file's name (`…-Jupiter-R.ser`)
  and into its `.txt` file. Planetary Stacker puts R, G and B together by it. A flat is not recorded through another filter than
  the recording it is for.
- **Auto once on an empty sky** goes on by itself when the object comes into the picture. It used to stay at the highest gain, and the
  object came out white. A recording that is started before that gets a warning.
- **A simulated date** is the date of the recordings too: in their names, their files and their folder. The planet had the size and the
  turn of that date, but the recording said today.
- **Flats and darks** says that Planetary Stacker can use a flat although the image area moved a little during the recording.
- **The frame log tells when the planet is cut off** (`cut`: at which edges of the frame). Planetary Stacker judges a recording by it.

## 0.1.0 — 2026-12-28

The first release. For Windows (x64), Linux (x64) and Linux on ARM64 (Raspberry Pi 4 / 5 and similar).

- **Cameras**: ZWO ASI, Player One, QHYCCD, SVBONY (both its SDKs: SVBCameraSDK, and svbonycam for its
  ToupTek-made SC571CC / SC715C), ToupTek and MallinCam (their libraries come with the app, by the makers'
  leave; on Linux `install-udev.sh` installs the udev rules, and QHYCCD's firmware and firmware loader), the
  other ToupTek-made brands (Altair, Omegon, RisingCam, OGMA, Bresser, Orion, TS, Meade) with the library
  from the maker's own software, and any other camera through
  ASCOM, ASCOM Alpaca or INDI (single exposures). **Camera setup** (⚙ next to the camera list) shows
  which library each maker's cameras use and lets you choose one. `--camera-probe` tests a real camera
  (frame rates, 16-bit data, where ROI moves land) and writes a report for an issue.
- **A start screen**: *Try it with the simulator* or *Connect my camera*. The object is chosen at the left end
  of the toolbar, the tabs stand in two rows (adjusting above, taking pictures below), and one Record / Stop
  button starts and ends everything.
- **Exposure, gain and histogram always in view**: a strip under the live view, the same on every tab, with the histogram and
  the peak in % of full scale, how many pixels are clipped, the exposure, the gain and Auto.
- **Snapshot** (under the live view, or S): saves the picture as a PNG file, with the camera's own 8 or 16 bits, also while
  recording.
- **Flats and darks** (a tab of their own, for the Moon and the Sun): short recordings your stacking program corrects a
  capture with. They get the image area, gain and bit depth of the last recording; the flat's exposure is found by itself, the
  dark starts when the telescope is covered. The tab tells when the image area moved during a recording, so that no flat fits it.
- **Keyboard shortcuts** for record, snapshot, preview, exposure, gain, auto exposure and zoom, from every tab. One rule: the
  letter is more, Shift + the letter is less. F1 lists them.
- **Night mode** (bottom right, or N): every window in red, so that your eyes stay used to the dark. The live picture keeps
  its colours and is dimmed; a slider on it sets how much, and **Red** makes it red too. The saved data is not changed.
- **Report a problem** (status bar and Setup tab) opens a GitHub issue with the version, system and equipment
  filled in, or copies the text for those without an account; *Open log folder* is next to it.
- **It tells when the planet is leaving**: cut off at the edge of the picture, gone, or behind clouds. That stands on the live
  view for as long as it is so, and there is a sound during a recording and when lock-on no longer sees it. A moon left in
  the picture is not taken for the planet.
- **Messages say what failed and what to do**: a mount that no longer answers or refuses a move, settings or files
  that cannot be saved, a full disk in the middle of a mosaic.
- **Nothing of yours is in the program's folder**: recordings go to *Planetary Imager* in your Videos folder,
  settings and the log to your user folder, so a new version can simply replace the old one.
- **Help** (at the right end of the toolbar): the user guide and how the program works inside, both without internet and
  with a search; the keyboard shortcuts; the version, licence and author, and credits
  for the camera makers whose libraries come with the app (with each library's version), the data sources and the
  software it is built with; the licence texts, also of every library in the download.
- **The `.txt` file has what stacking programs need**: image scale, where north is on the picture at the start and at the end
  (it turns on an alt-az mount) and how that is known, the object, the seeing, the camera's temperature, and which recordings
  belong to one sequence. The frame log also tells where the image area was on the sensor.
- **Capture**: SER recording (raw Bayer or debayered), WinJUPOS file names, region of
  interest and binning, sequences (N frames or T seconds, repeated every X minutes).
- **Captures as long as the planet allows**: the length is set from the planet's rotation limit, unless you
  choose your own. The Sequence tab shows how big the file gets and how much room the disk has, a sound tells
  when a recording has ended, and the program asks before it closes while it records.
- **Captures cut at the rotation limit**: one recording without a break, saved as files no longer
  than the planet's rotation limit (or a length you choose), ready for WinJUPOS derotation; no frame is
  lost between files.
- **Computer clock check**: the clock is compared with an internet time server at the start and every
  2 hours; an error from 0.5 s shows in the status bar, goes into every recording's `.txt` file and, if
  asked, is corrected in the recordings' times (WinJUPOS derotates by them).
- **Mono cameras** from every maker: saved as mono SER files, no white balance or debayer choice for
  them, and a **Sensor** choice on the Setup tab for drivers that report mono or the Bayer pattern
  wrongly. The simulator has mono cameras and a filter in front of the camera (L, R, G, B, IR, CH4).
- **Auto exposure** made for planets: short exposures, then just enough gain.
- **Every object remembers its settings**: pick Jupiter and the exposure, gain, image size, binning and bit depth of
  its last recording come back, for this camera and this telescope or Barlow. There are no profiles to manage.
  Each camera keeps its own gain, offset, white balance and USB settings.
- **Live view zoom** in percent of the camera's pixels (100 % = one camera pixel per screen pixel) from
  12.5 % to 1600 % and Fit, around the mouse pointer, with drag to pan; the zoom and the sky per screen
  pixel shown in the corner. Double-click: Fit ↔ 100 %.
- **Exposure advice from a burst**: a few seconds of short exposures show how fast tonight's air blurs
  the detail; with the noise measured at two exposures, the app gives the exposure with the most
  signal-to-noise in the stack's fine detail, and names the exposures it cannot tell from the best.
  **Fix** keeps it: auto exposure then changes only the gain
  (back to Auto when another object is picked). Auto exposure and the advice are one group on the
  Capture tab, and it says when the gain can go no further. The simulator's exposures now smear with
  the seeing, with a *seeing time scale* slider.
- **Jet stream forecast** (opt-in): the wind 9–12 km above the site from Open-Meteo, now and its calmest
  hour tonight, in the Object view. The request carries the site's position rounded to 0.1°. The Setup
  tab shows which position that is (the mount's own site or the Mount tab's) and warns while it is
  still the program's default.
- **Seeing monitor**: the seeing in arcseconds (with r0 and how fast the air changes) from how the
  planet's image moves, with a 15-minute graph on the Sequence tab and the reading in the status bar.
- **Look back**: each recording starts 10 s (you choose) before you press Record, so the moment of
  steady air that made you press it is in the file.
- **Seeing trigger** (off by default): Record waits until the seeing is as good as you ask for some seconds, and then
  starts by itself, with the seconds from the buffer since the seeing got good; in a sequence each capture waits.
- **A bar under the live view** shows what the look-back buffer holds, and during a recording the percent done, the time
  so far and the time left.
- **Stack S/N and frame log**: while recording, the bar shows how far the fine detail stands above the noise in a
  stack so far, to compare captures with (also in the `.txt` file). Each SER file gets a `.csv` frame log with every frame's time, sharpness,
  position and brightness.
- **Keeping the object centred**: software crop, moving the region of interest on the sensor, and mount
  lock-on (planet disk or the Moon's surface), with field rotation and meridian flips handled.
  Lock-on lets go when its corrections only make things worse, and the program warns when a real mount points
  near the Sun.
- **Focus, ADC and collimation helpers**: live sharpness meter with memory, blue–red dispersion arrow,
  defocused-star donut, in-focus star and planet-limb collimation with learned screws.
- **The Moon**: lunar plate solving against NASA maps (they come with the app: no internet needed), live feature names on the video, click a spot to
  centre it (a GoTo for a long way, then guide pulses; the messages say where it is), Go to a feature by name.
- **Moon mosaics** fitted to the sunlit Moon, with automatic slews and tiles placed by matching lunar
  features. Neighbouring tiles always overlap by at least the *Minimum overlap* (never less than 10 %), so they can be joined.
  Tiles taken behind clouds are found, and taken again with one button.
- **Mounts without extra software**: OnStep / OnStepX, ZWO AM3/AM5/AM7, Meade LX200 and compatibles,
  Celestron NexStar hand controllers, Sky-Watcher equatorial and alt-az mounts (USB, EQDIR cable or WiFi) and
  iOptron (CEM / GEM), over USB or WiFi, on Windows and Linux.
- **Every other mount** through **ASCOM** (Windows), **ASCOM Alpaca** (network) or **INDI** (Linux). The
  app downloads and starts the ASCOM Platform installer when asked, opens ASCOM's driver list and its
  Chooser, shows the command that installs INDI (and runs it on Debian, Ubuntu and Raspberry Pi OS), and
  starts and stops the INDI server itself.
- **Find my mount**: ⟳ next to the mount list asks the serial ports, the mounts' own WiFi, Alpaca and
  INDI, and the mounts that answer join the list. The camera and the mount are chosen the same way: a
  list of devices, ⟳ to look for more, and a setup window with one layout for both (⚙, or *Other …* at
  the end of the list), each with a Simulator. Mount settings are kept per kind of mount; a mount connects in the background, and the Mount tab can switch tracking on and off.
- **Object view**: pick the Sun, the Moon or a planet and a corner of the live view
  shows it as it looks now (phase, axis, Jupiter's Great Red Spot and moons, Saturn's rings, Mars'
  markings, today's sunspots from NASA SDO with NOAA's numbers), turned and mirrored like the camera's
  image, with its rotation axis and direction, and facts: size, altitude, central meridian, moon events,
  and the longest capture before rotation smears detail (with a quiet warning when a capture is longer).
  Jupiter's Great Red Spot longitude is updated once a day from IMCCE's JGRS service (JUPOS), with
  Sky & Telescope as the fallback.
- **Clipping**: over-exposed areas are striped in the live view (Capture → Display → Clipping), and the number
  beside the histogram says how many pixels are clipped.
- **Measuring the real image scale** (Setup → Image scale → Measure): from the size of a planet's, the
  Sun's or the whole Moon's disk against its size tonight, or by plate solving a part of the Moon at many
  scales; then one click sets the Barlow factor that gives it. The Moon tab suggests it when the solves
  keep failing, and the simulator can make its Barlow wrong on purpose to practise.
- **Simulator** for everything: camera, mount (also behind each mount protocol, and as a fake mount
  device for other software: `--fake-mount`), seeing, focus, dispersion,
  collimation, and the Sun, the Moon and all the planets as they look at any date and time.
- **Open in Planetary Stacker** (Capture tab): opens the folder of the last recording in
  [Planetary Stacker](https://github.com/sorenmik/planetary_stacker), the program for the next step: align, stack, derotate,
  sharpen. It is found by itself when it is unpacked beside this program.
- **Update check**: once a day the program asks GitHub whether a newer version is out (can be turned off).
