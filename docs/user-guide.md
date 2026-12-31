# Planetary Imager – User guide

How to use the program, tab by tab. Everything here also works with the simulator, so you can try it
at your desk before a night out. The guide is also in the program, without internet: **Help**, at the right end of the
toolbar. For how the program works inside, see [design.md](design.md) (in *Help*: *How it works*).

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
12. [Flats and darks](#12-flats-and-darks)
13. [Simulator](#13-simulator)
14. [Connecting your own equipment](#14-connecting-your-own-equipment)
15. [Files and settings](#15-files-and-settings)
16. [When something does not work](#16-when-something-does-not-work)

---

## 1. First start

[Download the program](../README.md#download), unpack it and start `planetary-imager`. While no camera is
connected, two buttons lie over the live view:

* **Try it with the simulator** connects a simulated camera (an ASI178MC) and a simulated mount, and shows Jupiter
  as a telescope would: out of focus at first. The [Simulator](#13-simulator) tab has the focuser, the seeing and
  the wind; the other tabs work as they would at the telescope.
* **Connect my camera** looks for cameras and connects the one it finds. With several, it takes the one used the
  last time, or opens the list for you to choose. If it finds none, **Camera setup** says what your camera needs.

You can also choose a camera in the toolbar (the *Simulator …* entries work without
hardware) and press **Connect camera**; the preview starts. Then choose a mount and press
**Connect mount**. Started with `--sim` in a terminal, the program goes straight to the simulator.

The camera and the mount are chosen the same way. Each list holds what can be connected now: the cameras
found and the simulated ones; for mounts *None*, *Simulator*, the mounts you have set up and the ones
found. **⟳** looks for devices (cameras: plug one in and press it; mounts: it asks the serial ports, the
mounts' WiFi, Alpaca and INDI, so it runs only when you press it). **⚙**, or the list's last entry
*Other camera…* / *Other mount…*, opens the setup window for a device that is not in the list
([more](#14-connecting-your-own-equipment)).

### A night with a planet, step by step

Practise it once with the simulator: the steps are the same.

1. **Setup** tab: enter the telescope's aperture, its focal length and the Barlow. Once is enough, until you change the
   Barlow.
2. Pick the planet as the **Object** (top left), then **Connect camera**. If the program can steer your mount,
   **Connect mount** too.
3. Bring the planet into the picture with the finder. Far out of focus it is a large, faint disk: press **E** (longer
   exposure) and **G** (more gain) until you see it.
4. **Focus** tab: focus until the reading is green ([more](#6-focus)). With an ADC, set it on the **ADC** tab and focus
   again.
5. **Capture** tab: choose a small region of interest, which gives more frames a second. Then press **Auto** under the
   picture (**A**). No red stripes should show on the planet: they mark over-exposed areas.
6. **Mount** tab, if you like: **Calibrate**, then **Lock** keeps the planet in the middle.
7. Press **● Record** (**R**). The recording ends by itself, before the planet's rotation smears the detail. The messages
   say where the file is: open it in your stacking program, for example with **Open in Planetary Stacker** (Capture tab).

For the Moon, see [Moon](#10-moon-feature-names) and [Moon mosaic](#11-moon-mosaic). For the Moon and the Sun there are also
[flats and darks](#12-flats-and-darks), if you want them.

## 2. The window

![The main window: live view on the left, with the buffer's bar and the messages below it; the tabs on the right, in two rows](media/hero.png)

* **Live view** (left). A legend in the corner explains the markers (turn it off on the Capture tab).
  On the Moon, a left click centres that spot (with a calibrated mount) and a right click tells you what
  is there (with the Moon labels on).
  * **Zoom** with the mouse wheel, around the pointer, in steps from 12.5 % to 1600 %. **100 %** shows
    one camera pixel per screen pixel (after Windows' display scaling), so you see the camera's real
    pixels; **Fit** (the whole image in the view) is one of the steps. The bottom right corner shows the
    zoom and how much sky one screen pixel covers (*Fit · 37 % · 0.54″ per screen px*). **Double-click**
    switches between Fit and 100 %. The zoom is kept for the next start.
  * **Drag** with the left button to move the image when it is larger than the view (the pointer turns
    into a hand). A click acts after a moment's wait, so that a double-click does not also centre a spot.
* **Object** (first in the toolbar): what you are imaging, **Generic**, the **Sun**, the **Moon** or a planet from
  Mercury to Neptune. Pick it first: it fills in the target name for the files, chooses how the object is followed
  (Planet or Surface), and shows the **Object view**. The simulator's sky follows. *Generic* is for anything else
  (a star, a comet): no Object view.
* **● Record** (toolbar) starts a recording and becomes **■ Stop** while anything records, a Moon mosaic or a flat too. Its
  tooltip says when the recording will stop by itself ([more](#5-sequence-recording)).
* **Snapshot** (under the live view, on the right, or **S**) saves the picture as a PNG file, also while a recording runs.
  It goes to the folder of the recordings, with the time in UTC in its name: `2026-12-25-2134_5-Jupiter-snapshot.png`.
  * It has the camera's own data: 8 or 16 bits, and in colour from a colour camera. Stretch, gamma, night mode and the
    marks are only on the screen, so a faint picture that you see stretched is faint in the file.
  * With *Software stabilise* on, it is the area that a recording would save. With the preview stopped, it is the last
    picture.
* **Object view** (top right corner of the live view): the planet, the Moon or the Sun picked in the
  toolbar, as it looks now and turned like the image ([more](#the-object-view)).
* **Tabs** (right), in two rows, each in the order of a night:

  | Row | Tabs | For |
  |---|---|---|
  | Top | Setup, Mount, Collimation, Focus, ADC, Simulator | setting up and adjusting the equipment (or the simulated one) |
  | Bottom | Capture, Sequence, Moon, Moon mosaic, Flats and darks | taking pictures |

  Any tab can be opened in its own window: double-click the tab, right-click → *Detach*, or
  the ⇱ button at the right end of the tabs. That way you can keep the Focus graph or the Simulator in
  view while working in another tab. *⇲ Put back* at the top of the window puts the tab back, and so does closing
  the window.
  The mouse wheel scrolls a tab; it changes a number, list or slider only after you click into it.
  Decimals can be typed with a point or a comma.
* **Is the planet still there?** When it is cut off at the edge of the picture, or has left it, that stands on the live view for
  as long as it is so (⚠), and in the messages. During a recording there is a sound too. The recording goes on. *Move ROI to follow
  planet* on the Capture tab, or lock-on, keeps the planet in the picture. One of its moons that is still in the picture is not
  taken for the planet: lock-on and the ROI wait until the planet is back. (Pick the planet under *Object* for this. With
  *Generic* the largest bright thing is followed, whatever it is.)
* **Exposure and brightness** (just under the live view), the same on every tab, so that you also see them while you focus
  or set the ADC:
  * The **histogram** shows how many pixels are how bright, from black (left) to full scale (right), with dotted lines at 25,
    50 and 75 %. A spike at the right edge means over-exposed pixels.
  * **Peak** is how bright the brightest part of the object is; 70–80 % is a good value. Below it is how many pixels are
    **clipped** (over-exposed: their detail is lost), with their share of the object if there is room. Both turn orange when any
    are. A pixel counts as clipped at 98.5 % of full scale or more.
  * **Exposure** and **Gain** are the same settings as on the Capture tab. While recording they can be read, but not
    changed.
  * **Auto** (**A**) finds both once, like *Auto once* on the [Capture tab](#4-capture-exposure-region-of-interest-stabilising).
* **The bar below that**: before a recording, the [look-back buffer](#look-back) (blue): how many seconds are
  kept now. During a recording, how far it is (red): percent, the time so far and the time left, with the part from the
  buffer in blue, and the [stack S/N](#stack-sn). It also counts down to the next capture of a timelapse, shows the tiles of a Moon mosaic, and with the
  [seeing trigger](#seeing-trigger) the seeing now and what it waits for.
* **Messages** (below the bar): connections, where each recording was saved, warnings (⚠) with what to do
  about them. A recording that
  fails (no such folder, a full disk) also opens a small window.
* **Status bar**: frame rate, image size, frames received and dropped; while recording, the frames,
  seconds and how full the write buffer is; the lock-on state.
* **Night mode** (bottom right, or **N**): everything in red, so that your eyes stay used to the dark. Only the live
  picture and the marks on it keep their colours, so that you see what the camera takes.
  * The picture is dimmed. Move the mouse over it, and at the bottom comes a slider, **Preview brightness** (10–100 %, at
    first 50 %). Tick **Red** beside it to make the picture and the marks red too. Both go again after a few seconds.
  * This is only on the screen: the saved data and the histogram are not changed. So judge the exposure by the
    histogram, not by how bright the picture looks.
  * In red, green looks like orange. Where a colour tells you something (the focus curve, the zones of the collimation),
    read the number beside it, or press **N** for a moment.
  * It is remembered for the next start. Other programs, the taskbar and the windows of ASCOM drivers stay as they are.

  ![Night mode on the Focus tab: everything is red but the live picture, which is dimmed; the slider for its brightness is at the bottom of the live view](media/night.png)
* **Help** (right end of the toolbar) can stay open while you work, above the main window: the keys go on working. Press it
  again to close it. Its tabs:
  * *User guide*: this guide. **Contents** goes to the list of chapters, **◀ Back** to where you were before you followed a
    link, and *Find* to the next place with a word.
  * *Shortcuts*: the [keyboard shortcuts](#keyboard-shortcuts). **F1** opens and closes it.
  * *How it works*: the technical description, [design.md](design.md).
  * *About*: the version, the licence, the author, and the credits: the camera makers whose libraries come with the app
    (with each library's version), the data the app downloads and the software it is built with.
  * *Licences*: the licence texts, also of the libraries inside the download (Qt, Python, OpenCV and others).

Hover over any control for an explanation.

### Keyboard shortcuts

One rule for the letters: **the letter is more, Shift + the letter is less.** They work on every tab, also in a tab's own
window.

| Key | Does |
|---|---|
| **R** | Record, and stop. A second press within a second does nothing, so a bumped key does not end the recording just begun |
| **S** | [Snapshot](#2-the-window): saves the picture as a PNG file, also while recording |
| **P** | Preview on or off (not while recording) |
| **E** / **Shift + E** | Longer / shorter exposure. Three presses: twice as long, or half |
| **G** / **Shift + G** | More / less gain, one decibel a press |
| **A** | *Auto once* |
| **+** / **−** | Zoom in / out, around the middle of the view |
| **Z** | Zoom: Fit ↔ 100 % |
| **N** | [Night mode](#2-the-window) on or off |
| **F1** | Show this list (*Help*, *Shortcuts*), or close it |

The picture shows the new value for a moment, or why nothing changed: exposure and gain stay as they are while
recording. Exposure, gain and zoom go on while the key is held down.

In a text field (*Target*, *Folder*) the letters are text. **Enter**, or a click on the picture, leaves the field.

## 3. Setup: your telescope and camera

Enter the telescope's **aperture**, its own **focal length** and the **Barlow or reducer** in use
(1 = none). Its **name** is written into the recordings. The tab shows the effective focal length and focal ratio, and with a camera connected the
**image scale** (arcseconds per pixel), the field of view of the sensor and of the region of interest,
and whether the sampling suits planetary work (a focal ratio of about 3.5–5 × the pixel size in µm).

Everything that converts pixels to arcseconds uses this: the Moon labels and plate solving, the Moon
mosaic, the ADC readout and the rotation limit (the aperture sets the telescope's resolution for it). If a plate solve keeps failing, check the Barlow factor
first: its real value depends on the distance to the sensor.

**Measure** (under the image scale) measures the real scale on the live image, for the object picked on
the Capture tab, and tells you the Barlow factor that gives it:

* **A planet, the Sun or the whole Moon**: the size of its disk in pixels against its size tonight. The
  disk must be wholly in the frame, at least 40 px across, in focus and not over-exposed; it takes about
  4 seconds (30 frames). On a phase (Venus, Mars, the Moon) only the lit limb counts. Saturn cannot be
  measured (its rings hide the limb), nor a crescent under 20 % lit.
* **A part of the Moon**: plate solved at many scales, from 0.6× to 1.6× the one set; the best match
  gives the scale. 5–20 seconds, quicker with the Mount tab calibrated or the labels solved.

The result is the real focal length (± how sure it is) and how far it is from the one set. If they differ
by more than that, **Use 2.130×** (for example) sets the Barlow factor to it. The focal length stays as
you typed it: with no Barlow, a factor of, say, 1.04× says the real focal length is 4 % longer (an SCT's
changes with where its mirror is focused). Measure again after changing the Barlow or its spacers. How
close it comes, on the simulator: a full disk within about 0.5 %, a phase within 1.5 %, a Moon solve
within 0.3 %. The **Stop** button ends a measurement.

*Own pixel size* overrides the size the camera's driver reports (rarely needed). The camera line also says
whether the camera is **mono** or **colour** (with its Bayer pattern). **Sensor** corrects a driver that
reports it wrongly: a colour camera whose preview is grey with a fine grid pattern was taken for mono (some
INDI drivers); a picture with red and blue swapped, or a green or magenta tint, has the wrong Bayer pattern
(some ASCOM drivers). It is kept for that camera; *As the driver reports* goes back. *Simulated camera
'Custom'* lets you simulate your own sensor, colour or **mono**: choose *Simulator Custom* as the camera.

**Camera orientation (Object view)**: where north is on the camera's image (degrees clockwise from the
top) and whether it is a **mirrored image**. A star diagonal or a flip mirror in front of the camera
mirrors it; a camera straight behind a refractor, SCT or Newtonian does not. This is only used until
lock-on is calibrated on the Mount tab: the calibration measures both, and follows the sky as it turns
(alt-az mounts, meridian flips). The line below says where the orientation comes from now.

**Jupiter's Great Red Spot**: its System II longitude on a date, and its drift per month. The spot
drifts slowly and unevenly, so with **Update from the internet** on (the default) the program asks for
the current values once a day: first IMCCE's JGRS service (Paris Observatory), which works from the JUPOS
project's measurements and gives the longitude today and the drift over the last 60 days; if it does not
answer, the values Sky & Telescope's transit page uses. Only the dates are sent. Offline, the last values
are kept, and **Update now** asks again. To use your own value (from JUPOS, the BAA Jupiter Section or
ALPO), just type it: that turns the updates off. The line below says where the values come from and the
longitude they give for today. The Object view draws the spot there and says when it crosses the
central meridian.

**Computer clock**: WinJUPOS combines and derotates captures by their times, so the times in the file
names, the SER file and the `.txt` file must be right. Jupiter's surface moves 0.1″ at the centre of the
disk in about 25 seconds, and a computer clock that is not synchronised drifts by seconds a week. With
*Check against internet time* on (the default), the program asks an internet time server (pool.ntp.org)
a few seconds after it starts and every 2 hours how far the computer's clock is off. From 0.5 s it warns
in the log and in the status bar (*⚠ clock 5.43 s fast*). Only the computer's current time is sent. The
error goes into every recording's `.txt` file (`ClockError_s`, positive = the computer is fast).

The best fix is to synchronise the clock: on Windows *Settings → Time & language → Date & time → Sync
now*; on Linux `timedatectl set-ntp true`. Where that is not possible (setting the clock needs
administrator rights), turn on *Correct the recording times*: the measured error is then taken off every
time the program writes (file name, SER timestamps, `.txt` file), and `TimeCorrection_s` in the `.txt`
file says by how much. *Check now* asks at once.

**Jet stream forecast** (off until you turn it on): fast wind high up, 9–12 km where airliners fly, makes
the image boil, and on many nights it decides the seeing. With *Get the forecast* on, the program asks
Open-Meteo (open-meteo.com, free) every 3 hours for the wind at those heights above your site; the Object
view then shows it now and its calmest hour in the next 12 (*Jet stream: 38 m/s now (strong: the seeing
is usually poor); 14 m/s at 23:00*). Under about 20 m/s it rarely spoils the seeing, over about 35 m/s it
usually does (**Get now** asks at once): a rule of thumb, not a seeing forecast (low wind, the ground and the telescope's own heat
count too). The request carries your site's latitude and longitude, **rounded to 0.1° (about 10 km)**,
and nothing else; that is why it is off until you turn it on. Weather data by Open-Meteo.com, CC BY 4.0.
The program does not look up where you are: the position is the mount's own site when the connected
mount reports one, otherwise the latitude and longitude on the Mount tab. The line under the forecast
says which (*For 56.0° N, 10.0° E (Mount tab)*) and warns while it is still the program's default
position (56° N, 10° E) rather than one you entered.

**Program** shows the version you are running (also in the window title). With *Look for new versions*
on, the program asks GitHub once a day whether a newer version has been released; if so, a thin bar
above the live view says so, with a link to what is new and the downloads (never during a recording).
*Skip this version* stops the reminder for that one; *Check now* asks at once. Only the list of
releases is read: nothing about you or your computer is sent. To update, unpack the new version to a folder
of its own and start it: it finds your settings by itself. The old folder can then be deleted.

## 4. Capture: exposure, region of interest, stabilising

* **Camera**: these settings and the region of interest are greyed out while recording, so every frame of a file is taken
  with the same ones.
  * **Exposure** and **gain**: **Auto once** (below) finds them. They are under the live view too.
  * **Offset**: added to every pixel, so that the darkest parts are not cut off at zero. Leave it, unless the histogram is
    squashed against its left edge.
  * **USB bandwidth**: how much of the USB connection the camera may use. Raise it for the highest frame rate; lower it if
    frames are dropped or the camera stops on a slow port or hub.
  * **WB red**, **WB blue** (white balance): only the colours, which can also be set later, when stacking. A mono camera has
    no white balance, so that row is hidden.
  * **Bit depth**: *8 bit* gives the highest frame rate and the smallest files, normally best for planets. *16 bit* keeps
    the sensor's full range, at about half the frame rate and twice the file size.
  * **High speed**: a faster read-out with a little more noise, usually worth it for planets (only some cameras have it).
* **Region of interest (ROI)**: the part of the sensor that is read. The size and binning you pick are used at once, around the planet when the picture shows
  it (on the Moon and the Sun the middle of the picture stays). **Centre on object** and **Centre on sensor** move the
  region later on. Smaller regions give higher frame rates. **Binning** joins 2 × 2 or more pixels into one: brighter and
  faster, but with less detail. Normally 1 for planets.
* **Auto exposure and advice** (one group):
  * **Target level**: how bright the brightest part of the object should be. 70–80 % of full scale leaves room, so that
    nothing is clipped. **Max exposure**: the longest exposure Auto may choose; beyond it, it raises the gain. Keep it
    short for planets.
  * **Exposure: Auto** — **Auto once** sets the shortest exposure that reaches the target level and adds
    gain only when needed. *Continuous* keeps adjusting during the preview (never while recording). When nothing is seen
    any more (clouds, or the planet has left the picture) it leaves the exposure and gain as they are, and says so.
    *Auto once* with nothing in the picture ends at the highest gain. It goes on by itself when the object comes into the picture,
    unless you change the exposure or gain. Do not record before that: the object would be white.
  * **Exposure: Fixed** — the exposure stays as set; **Auto gain once** and *Continuous* change only the
    gain. *Max exposure* is not used. Picking another object goes back to Auto (the message log says so),
    because the best exposure depends on the object's brightness.
  * **Measure best exposure** finds the exposure that gives the stack the most fine detail tonight, and
    **Fix at …** fixes it (see [Exposure advice](#exposure-advice) below).
  * When the gain can go no further, the line under the buttons says so in orange: at its top, allow a
    longer exposure (or go back to Auto); at its bottom, a shorter one.
* **Software stabilise** reads a slightly larger area and saves a window centred on the planet: small
  drift and most of the image motion disappear from the recording. **Move ROI to follow planet** moves
  the read-out area on the sensor when the planet wanders further. The saved size is always the ROI
  size you chose. (For the Moon and the Sun with a flat, turn both off: see [Flats and darks](#12-flats-and-darks).)
  **Crop margin** is how much more is read on each side: the planet can drift that far, but a larger margin
  means fewer frames a second. **Show it in the preview** shows the margin around the saved area (the white box).
* **Follow**: **Planet** follows the planet's disk. **Surface** (Moon,
  Sun) locks on to the surface features instead, so stabilising and following also work when the frame
  is full of craters. Picking the Moon or the Sun as the object selects Surface; you can override it.
* **Output**: target name, output folder (with a button to open it), and **Save debayered RGB**.
  Typing a body's name as the target (*Jupiter*, *jup IR*, *Moon*) also picks it as the object.
  Raw Bayer (the default) is the best input for stacking programs. A mono camera's frames are always saved
  as they are (there is nothing to debayer), so the choice is greyed out.
* **Next step**: **Open in Planetary Stacker** opens all recordings of your last night in
  [Planetary Stacker](https://github.com/sorenmik/planetary_stacker), the program that goes with this one: it aligns, stacks,
  derotates and sharpens your recordings. It is a free download of its own. Unpack it beside this program's folder and it
  is found by itself; otherwise you are asked once where it is, and **…** chooses another copy. It goes on when you close
  this program. It does not open while something records: reading the recordings could cost frames.
* **Every object remembers its settings**, by itself (see [below](#each-objects-own-settings)).
* **Display**: stretch, gamma, the legend, **Object view** on or off, and **Clipping**: clipped
  (over-exposed) areas get moving red stripes in the live view, so you see at once where detail is lost.
  They are found on the camera's own values, before the stretch and gamma, so only real over-exposure is
  marked, and a single clipped pixel still shows when the image is shown smaller. How many pixels are clipped is
  [under the live view](#2-the-window), beside the histogram.

### Each object's own settings

Pick Jupiter and it comes back **the way you last recorded it** with this camera and telescope: exposure, gain,
size of the region of interest, binning and bit depth. The messages say what was set: *Jupiter: 5 ms, gain 300,
640x480, as recorded on 12 December*. It is a start: the air and the planet's height change, so press **Auto once**
when the picture is too dark or too bright.

* They are remembered **when a recording starts**. What you set only to find the planet or to focus is not
  remembered, and neither is a change you did not record with, or a recording in which nothing was seen.
* They are set when you pick the object, connect the camera, or change the telescope or the Barlow on the Setup tab.
  Never during a recording or a running sequence: a change on the Setup tab waits for its end, and another object cannot be
  picked until then.
* **Another telescope or Barlow** has its own memory, so tell the Setup tab when you put a Barlow in. Focal lengths
  within 10 % count as the same. The first time, the message asks you to press *Auto once* and to check the image
  size.
* An object you never recorded with this camera changes nothing. *Generic* remembers nothing, as it can be any object.
* The filter is not part of it: after a change of filter, press *Auto once*.

Offset, white balance, USB bandwidth and high speed belong to the camera: each camera keeps its own, and its last gain.

### Exposure advice

"As short as you can" is not always right. A long exposure smears the moving air, but a short one adds
read noise and, at high frame rates, may hit the camera's limit. Where the balance lies depends on how
fast the air moves (the wind high above) and on how bright the object is: in simulations the best
exposure moved from 1–2 ms (Jupiter under a fast jet stream) to 8–16 ms (a faint methane-band target),
and a wrong choice cost 14–30 % of the detail.

Set the exposure and gain so that nothing is clipped, then press **Measure best exposure** (not while recording). It takes
a few seconds: one at the set exposure, then a burst of very short ones. Neighbouring pictures of the burst, added together,
show what each longer exposure would have caught, moving air included
([how it works](design.md#exposure-advice-imagingdetailpy-imagingexposure_advicepy)).

The result says the best exposure and how much more signal-to-noise the stack's fine detail gets with it
than with the exposure set now, for the same recording time. The graph shows it for every exposure the
burst could imitate (dashed: the exposure set now). The exposure is always set back after the burst.

A few seconds of air give a rough measurement. When neighbouring exposures are as good as the best
within the measurement's error, the result names them ("5 ms to 10 ms are as good"): any of them will
do, and a second measurement may pick another one of them. The same is said of the exposure set now
when it cannot be told from the best. The advice also leans a little long: it counts the read noise at
the gain set now, and a shorter exposure runs at a higher gain, where most cameras have less of it.

**Fix at …** sets the advised exposure, changes the gain to keep the image as bright as before, and
switches the exposure to **Fixed**: from then on Auto (once or continuous) changes only the gain. At the
telescope:

1. Centre the planet, focus, and press **Auto once**: a short exposure with enough gain.
2. Press **Measure best exposure**, then **Fix at …**. Auto brings the gain to the target level.
3. Turn on *Continuous* if you like: through haze, or as the planet sinks, only the gain follows.
4. When the air changes (the wind high up, the seeing in the status bar), measure again. With the
   exposure fixed, **Fix at …** is offered only when the new advice differs by 15 % or more.
5. Picking another object goes back to Auto; measure again for it.

The advice can only cover exposures the burst can imitate: from the burst's exposure up to about 60
burst frames. If the best is the burst's own exposure, shorter ones may be better still. The camera must
deliver frames close together: make the region of interest small (a frame rate of a few hundred frames
a second is ideal). It works on a planet's disk, the Moon and the Sun.

In the simulator the frame rate is what your computer can draw, not what a camera can deliver. The advice
is then often close to that limit, so do not carry the number over to a real camera; the result says how
many frames a second it was measured at.

### The Object view

![The Object view: Jupiter, its axis, the way it turns and its moons, turned like the camera's image](media/object_view.webp)

With a planet, the Moon or the Sun picked, a small window in the top right corner of the live view shows
it **as it looks now**, turned and mirrored the way your camera shows it:

* the planet's phase, the tilt of its axis, its belts and markings: Jupiter's Great Red Spot and the
  shadows of its moons, Saturn's rings (with the globe's shadow on them), Mars' dark markings and polar
  cap for the season, Venus' and Mercury's phase. The Moon is drawn from NASA's maps (libration, phase).
  The Sun is today's white-light image from NASA's Solar Dynamics Observatory, turned to the Sun's
  rotation since it was taken, with NOAA's numbers on the sunspot groups (downloaded at most once an
  hour, and kept: offline you see the last one, or a plain disk). Always use a proper solar filter: before a
  real camera shows the Sun, the program asks once each session whether it is on. With *No* the camera is not
  connected, or the previous object stays.
* the **rotation axis** (dashed, **N** at the north pole) and an **arrow** along the equator: the way
  the planet turns, so the way features move across the disk;
* **N** and **E** on the sky in the corner, and the moons' names (an arrow at the edge points to a moon
  outside the picture).

**How it is turned**: by the Moon's plate solve when there is one (Moon tab), else by the lock-on
calibration (Mount tab), which also follows field rotation and meridian flips. Without either, it uses
the north angle and mirroring on the Setup tab, and says so in orange: **drag the picture** to turn it
until it matches the image, and use **⇋** if it is mirrored. Calibrating lock-on is the easy way.

The facts below the picture: size, phase, altitude now and the best time tonight (when it crosses the
meridian), central meridian longitudes (Jupiter: Systems I, II and III), when the Great Red Spot crosses
the centre, the Moon's libration, the sunspot groups, the **longest capture** (below) and, if you turned
the forecast on (Setup tab), the **jet stream**. **ⓘ** shows
everything: distance, brightness, distance from the Sun in the sky, axis angle and tilt, Saturn's ring
opening, Mars' season, the next events of Jupiter's moons (transits, shadow transits, eclipses,
occultations), and the focal ratio that suits your pixels. Click the title (or **–**) to fold the view up to its title line, and again to open it; it opens at every start.

When the capture planned on the Sequence tab is longer than the longest capture, a short orange line
says so. Nothing is stopped: a longer capture is fine if you derotate it (WinJUPOS) before stacking.

#### How the longest capture is worked out

A planet turns, so the features on it move across the picture. A capture is "too long" once a feature in the middle of the
disk has moved by more than the finest detail your setup records: the telescope's resolution, or one pixel if a pixel is
coarser. So a larger telescope, a larger planet and a faster rotation all make it shorter. Examples with a 254 mm telescope:

* Jupiter at 45″: about 2 minutes.
* The Sun turns slowly but is large: about 3 minutes.
* For Venus the clouds count, which go round in about 4 days.
* The Moon keeps its face to us, so it has no limit.

It is the rule of thumb planetary imagers know from Paolo Tanga; the formula is in
[design.md](design.md#the-rotation-limit). With derotation (WinJUPOS) captures can be several times longer.

## 5. Sequence: recording

A capture is **as long as the rotation allows**: with a planet or the Sun picked as the object, the duration is set to
the longest capture before the rotation smears detail (5 minutes at most), and to 1 minute for the Moon, a star
or no object. Type another duration to choose it yourself, tick the box to go back.

You can also set a number of **Frames** (whichever comes first ends the capture). With both set to *off*, a capture runs until
you stop it. For a timelapse, **Captures** says how many (*until stopped*: until you press ■ Stop), and **Every** the time from
the start of one to the start of the next (*back to back*: straight away).

The line below the settings says what **● Record** in the toolbar will do with them: *stops by itself
after 1 min 55 s*, how big the recording gets, and how much room is left on the disk (orange when that is too little).
While recording the button is **■ Stop**; what is recorded so far is kept.

**Sound at the end and for warnings**: the computer's warning sound when a recording has ended by itself (after the last
capture of a sequence, not after each), when it failed, at the end of a Moon mosaic, when the planet leaves the picture or is cut off at its edge during a recording, and when lock-on no longer sees the object. Closing the program or
disconnecting the camera while it records asks first.

Files are saved as `<Target>/YYYY-MM-DD/YYYY-MM-DD-HHMM_T-<Target>.ser`, where the time is the
**midpoint** of the capture in UTC and T is tenths of a minute: WinJUPOS reads it directly. Each file
gets a `.txt` file next to it with the camera, ROI, exposure, gain, frame rate, dropped frames,
telescope and the program's version.

**Filter** (Capture tab, under *Target*): with a filter in front of the camera, choose its name there, or type one. It goes into
the file's name (`…-Jupiter-R.ser`) and the `.txt` file, and that is how Planetary Stacker and you know which recording is
red, green or blue. Choose the next one each time you turn the filter wheel. The recordings through all filters lie in the
same folder. It is empty after each start: a filter that is missing does less harm than a wrong one.

While recording, the analysis tabs (Focus, ADC, Collimation) pause and the preview slows to about 10
frames a second, so the camera and the disk get the computer's time.

With a planet or the Sun picked as the object, a line below the settings gives the **longest
capture** before the rotation smears detail ([how it is worked out](#how-the-longest-capture-is-worked-out)),
and adds a short orange warning when the frames or seconds set here take longer.

**Files** decides how a capture is saved:

* *One file per capture* (the default).
* *Cut at the rotation limit*: record as long as you like without a break, and get several files, each
  no longer than the longest capture shown below (in whole seconds, at least 10 s). Each file can be
  stacked on its own; WinJUPOS derotates the stacks and adds them up. No frame is lost between two files,
  each file is named by its own mid time, and its `.txt` file says which part it is (`Segment=3`). For the
  Moon, which has no rotation limit, each capture stays one file.
* *Cut every …*: the same with a length you choose.

Frames and Duration then count the whole capture. With both *off* (as set when the duration follows the rotation) it
runs until you press ■ Stop, so you never have to restart the recording between files.

### Look back

**Look back** (*Start before Record*, 10 s by default) starts each recording that many seconds *before* you press Record. The program always
keeps the newest pictures in memory (the buffer). When the seeing gets good and you press **● Record**, the file
begins with the pictures in the buffer and goes on with the new ones: the steady moment that made you press it is saved
too. The first pictures in the file are therefore older than your click, and none is missing in between.

1. *Buffer filling: 4.2 of 10 s*: just after the preview starts, after a recording, and after a change of the
   exposure, the gain or the image size.
2. *Buffer ready: the last 10 s are kept*: the oldest picture goes out as a new one comes in.
3. You press **● Record**: the bar starts with a blue part, which came from the buffer. A capture of 2 minutes then
   ends 1 min 50 s after you pressed it.

The bar under the live image and the Sequence tab both say which it is. The frames are kept in memory while you are
not recording, at most 512 MB (with large frames at a high frame rate that is
fewer seconds, and it says how many). If you changed the exposure, the gain or the image size meanwhile, the file starts at that
change. Frames and Duration count these seconds too, so a capture still keeps within the rotation
limit; at most half of a capture comes from before Record, so a short one goes on after it as well. The `.txt` file says how
much it was (`LookBack_s`). Set it to *off* to keep nothing.

### Seeing trigger

With **● Record waits for good seeing** on (it is off by default), the program watches the seeing for you:

1. Set **This good or better** (in arcseconds, lower is better) and **For at least** (3 s by default). The limit is the
   dashed line in the graph below: set it a little above the dips of tonight. The line under the settings says how often
   the seeing was that good lately, or what the best was if it never was. A limit from another night is often too strict
   or too easy.
2. Press **● Record**. Nothing is recorded yet. The bar under the live image says *Waiting for good seeing: 2.4″ now,
   needs 1.5″*, the buffer goes on keeping the newest pictures, and the button is ■ Stop.
3. When the seeing is good the bar turns green (*Good seeing: 1.3″ for 2 of 3 s*), and then the recording starts by
   itself. The file begins with pictures from the buffer, from about when the seeing got good.

**How much comes from the buffer:** *For at least* + 5 s, so 8 s with the 3 s it is set to at first. The 3 s are the good
seeing it waited for. The other 5 s are there because the reading is late: it is the mean of the last 5 seconds, so when the
air calms down it takes 2 to 5 s until the number is good. The file can therefore begin with up to about 3 s from before the
seeing got good; the stacking program leaves the bad frames out. The trigger sets this itself, and *Look back* counts only
when you start a recording yourself. As always, at most half of a capture comes from the buffer, so a short one (under 16 s
here) begins later; the tab says so.

A capture that has started goes on to its end, also when the seeing gets worse again: set a shorter Duration if the good
moments are short. With more than one capture (*Repeat*), each waits for good seeing. With *Captures* on *until stopped*
the program records the good moments of the whole night.

While it waits you can change every setting. A new limit counts at once, and turning the trigger off starts the recording
at once. ■ Stop ends the waiting.

It needs a [seeing](#seeing) reading, so a planet's disk and the image scale. The Moon and the Sun give none and are
recorded at once; the tab and the messages say so. When clouds hide the planet there is no reading and it goes on
waiting. The Moon mosaic does not wait. The `.txt` file has the limit and the seeing at the start
(`SeeingTrigger_arcsec`, `SeeingTrigger_s`, `SeeingAtStart_arcsec`).

### Frame log

**Frame log (.csv) beside each file** (on by default): one row per frame, in the order of the SER file,
with its time (`utc`, and `t_s` from the first frame), its `sharpness` (high when the seeing was steady;
compare it within one file only), the planet's position `x`, `y` in the frame, the brightness
`level`, where the image area was on the sensor (`roi_x`, `roi_y`: its top left corner), and whether the whole planet was in
the frame: `cut` is `no`, or the edges that cut it off (`left`, `left+top`). It is empty when no planet was found. Open it in a spreadsheet to see how the seeing went through the capture, or to find its best
stretch, without opening the video. If the computer falls behind while recording, a row keeps its time and place and
leaves the measurements empty rather than slow the recording down.

### Seeing

The **Seeing** group gives the seeing in arcseconds, from how much the moving air makes the planet's image jump about, as a
seeing monitor does. It needs nothing extra ([how it works](design.md#9-sequencer)).

* The reading is the blur a long exposure would have at 500 nm, the number seeing forecasts and other
  observers use. With it: r0 (the size of the steady cells of air: larger is better), and how fast the air changes (in milliseconds: keep the exposure well below
  it). The status bar shows the reading too.
* The graph shows the last 2, 5 or 15 minutes, with now at the right. Record when it dips, or let the
  [trigger](#seeing-trigger) do it. A reading is the mean of 5
  seconds, so a dip shows a few seconds late: that is what [Look back](#look-back) is for. The blue band is what the
  buffer holds now, and red bands are what you have recorded.
* It needs a planet's disk in the image and the image scale (Setup), and a few seconds of frames without
  the mount moving the image. The Moon and the Sun give no reading, and neither does a planet behind clouds.
* Wind shaking the telescope reads as poor seeing: a sharp image with a poor reading means shake. Very
  large telescopes read a little too good (the largest eddies move the image less than the theory
  says). With exposures long for tonight's air the reading would be too good: it is corrected from the
  measured time scale, and says so when the exposure is too long to correct.

### Stack S/N

While recording, the bar under the live view shows for example **stack S/N 146**: how far the finest detail stands above the
noise (the signal-to-noise ratio) in a stack of this file so far, if the stacking program keeps the best quarter of the
frames. It is measured on the preview the same way the [exposure advice](#exposure-advice) does, without counting noise
as detail.

Higher is cleaner, and it grows slowly: four times the frames double it. There is no number to reach. Use it to compare
captures of the same object: another exposure or gain, another filter, another night. Bad seeing or a poor focus lowers it
too, as the detail is gone then, and more frames do not bring that back: *0* means there is no fine
detail in the picture. It is not shown when the object is over-exposed.

Each file's `.txt` has the S/N of the whole file (`StackSNR`), so captures can be compared later. A capture of
less than about 2 seconds has none.

## 6. Focus

Turn the focuser (in the simulator: the *Focus knob* on the Simulator tab) slowly one way and watch
the green curve rise, peak and fall. Then come back until the reading is **green**: 85 % of the best or more (90 % with
*brenner*). In steady focus the seeing alone moves it between about 80 and 100 %, so do not hunt for the 100 %.
Until the curve has gone up and down once, the reading says **Move through focus first**: the best so far is
not the focus yet. The blue dots are single frames, which jump with the seeing; trust the green curve (the 90th
percentile over 1.5 s). **Reset best** starts a new pass, e.g. after the seeing changed; **Clear** empties the graph too.

Keep the exposure, the gain and the ROI fixed while you focus. A shorter exposure alone makes the picture sharper,
so the best value starts again when one of them changes.

Metrics: *laplacian* (a good default), *brenner*, and *fft* (good on the Moon).

## 7. ADC

The blue arrow on the planet shows the atmospheric dispersion, 20× enlarged: how far blue is shifted
from red.

1. With the prisms at zero, turn the whole ADC until the arrow is parallel to the horizon's vertical
   (the lever horizontal).
2. Spread the prisms until the arrow is as short as possible. The graph (the last 30 seconds) and *best* help
   you find the minimum. **Reset** clears both.

*Always show arrow in preview* keeps measuring while other tabs are open.

The shift is measured on the planet's outline, so Mars' polar cap and the phase of Venus do not count. On Jupiter and
Saturn the reading is good to a few hundredths of an arcsecond, on Mars, Venus and Mercury to about 0.1–0.2″. When the arrow
is that short, judge the last bit by the colour fringes in the picture.

The ADC helper compares the blue and the red image, so it needs a colour camera; with a mono camera the tab
says so. Through a single filter (R, G, B, IR) the dispersion is small, and set once with a colour camera,
the ADC can stay as it is.

## 8. Collimation

The method follows the object and the picture (**Choose by the object**): the limb for a planet picked at the top left, and
for a star the donut or the in-focus star, whichever is seen. Pick a method by hand to keep it. The methods:

* **Defocused star (donut)**: a bright star, strongly defocused. The most reliable; needed for learning
  the screws.
* **In-focus star**: fine tuning near focus, in good seeing.
* **Planet limb**: a quick hint from a planet: is its edge always softer on the same side? It cannot tell small errors, as
  the planet's own shadow side is a little soft too, and it is best near the planet's opposition. So check it on a star before
  you turn a screw. Venus cannot be used (it is only partly lit).

The **target** (oriented like the live image) shows the error now as a big dot and single measurements
of the last 10 seconds as small dots; a wide scatter means the seeing is too poor to trust the reading.
The dot is on the same side with all three methods: where the shadow of a defocused star is off to. In focus the
flare points to the opposite side, and the text above the target gives both directions.
The **graph** shows the error over time, with the same green / yellow / red zones.

**Reset** clears the measurements and the graph, for example after a large correction.

**Learn screws…** (donut mode) asks you to turn each collimation screw clockwise by the **Learning turn** (1/8 turn; press
**Next ▶** after each one) and measures what it does. After that the tab says which screws to turn, which way and how much
(⟳ clockwise, ⟲ counter-clockwise, seen from the front of the telescope). Large corrections are split:
do half, then measure again. After rotating the camera, learn again; **Forget** drops what was learned.

Keep the exposure fixed while collimating: use the tab's own **Auto exposure** button after refocusing
rather than continuous Auto.

## 9. Mount: lock-on and click to centre

1. Connect the mount, choose the **mount type** (*Equatorial* or *Alt-az*) and enter your site's
   latitude and longitude (the mount's own site is used when it reports one). If the mount says it is
   set up differently from the type chosen here, the messages tell you.
2. With the target in view, press **Calibrate**. A few guide pulses measure how the mount moves the
   image, in about half a minute; the messages say when it is done. Backlash in the gears and a slow drift are allowed for, and the messages tell when they are large. A
   measurement that cannot be right (the mount does not track, wind or clouds) is refused, with the reason. The calibration is kept for later sessions; calibrate again only after turning the camera in
   the focuser or changing the Barlow.
3. Press **Lock** (it turns solid orange while on, with its state beside it). *Hold at* chooses the
   sensor centre or where the object is now; *Gain* is how much of the error each correction takes
   away, and errors smaller than the *Deadband* are left alone (seeing). The graph shows the error of
   every frame. If five corrections in a row only make the error bigger, lock-on **lets go** and says so:
   calibrate again. Behind clouds the state is **lost**: the mount gets no corrections until the object is seen again. The
   messages say both, with a sound for the first.

What is tracked follows Capture → Follow: the planet's disk, or (Surface) the whole field.

On the Moon (Surface), **click a crater in the live view** to bring it to the centre. With Lock on it is
held there afterwards; without, the mount stops once it is centred. A long way is made with one GoTo, and guide
pulses do the last few arcseconds. Close to the meridian, where a GoTo could turn the telescope over to the other
side of the pier, and with a mount that refuses the GoTo, pulses go the whole way: that can take half a minute.
The messages (and the log file) say where the spot is on the Moon (with the labels on the Moon tab on), how far away it
was, and where the mount says it points (RA / Dec) when the spot is centred.

On an alt-az mount the sky slowly turns on the sensor (field rotation); on an equatorial mount it turns
180° at a meridian flip. Both are read from the mount (if it tells them) and compensated, so lock-on and the Moon mosaic
keep working without a new calibration. With some mounts north and south also change places after a flip (many Celestron,
iOptron and Sky-Watcher mounts through ASCOM or INDI). The program cannot ask for that, so at the first flip lock-on lets
go and asks you to calibrate again. The two calibrations tell which kind your mount is, and it is remembered. GoTos (a
click, and **Go to** on the Moon tab) are not affected by this: the calibration also notes which way the mount's own Dec
went. If the mount does not tell, a click makes the whole way with small corrections, and the message says so.

**GoTo speed** (50–200 % of the mount's own GoTo rate) slows the moves between Moon mosaic tiles;
slower moves shake the telescope less. Only OnStep and the simulated mount take it from here; other mounts
keep the speed set on the mount.

**Manual**: the N/S/E/W buttons move the mount while held down, at the chosen rate: from *guide*
(the slowest, to centre finely) over *center* and *find* to *slew* (the fastest). **■** stops everything:
a GoTo, button moves, lock-on, a calibration and a mosaic. The mount stays where it is and goes on tracking
(*Disconnect mount* and closing the program stop it in the same way). **Tracking** is the
tracking rate (sidereal, lunar, solar). It follows the object you pick at the top left: solar for the Sun, lunar for
the Moon, sidereal for everything else; the messages say so, and you can choose another one afterwards.
(A Celestron mount in alt-az mode takes the rate only from its hand controller.) And **Tracking on** starts or stops tracking; it shows the
mount's own state and is greyed out when the mount cannot tell. Through ASCOM the buttons' east/west (or
north/south) can be swapped on some drivers, because ASCOM leaves the direction to the driver; lock-on
and click-to-centre are not affected (the calibration measures the directions).

**Sky-Watcher and Meade mounts** do not say on which side of the pier the telescope is. The calibration is
different on each side, so after the object has crossed the meridian the program asks you to calibrate again
before it locks on, also when the calibration is from another night. A lock that is running goes on.

A **Sky-Watcher** knows only how far its motors have turned. If you switch it on and then turn the telescope to the planet
by hand (with the clutches open), it still believes that it looks at the pole. Choose the object at the top left and press
**Calibrate** with the object in the picture: the mount then counts from there, the position is right, and N and S are the
right way round.

**Near the Sun**: when the mount points less than 10° from the Sun, the Mount tab and the messages say so, and
before *Go to* and a Moon mosaic the program asks. It cannot see which way a mount takes: if you use the telescope
in daylight, stay with it, and keep it capped while it moves far.

## 10. Moon: feature names

![Feature names, crater outlines and a latitude/longitude grid; a right-click shows what is at a spot](media/moon_labels.png)

Turn on **Show labels on the preview** (Capture → Follow must be *Surface*). The video is plate solved
against a map of the Moon as it looks now. The first time without a known orientation takes a few
seconds; with a calibrated mount it is quicker. After that it solves again in the background every
~10 s, and the labels follow the image in between. After a slew (Go to, a mosaic tile) the labels go
away until the new field is solved, about a second later; while recording nothing new is solved.

The solve also checks the **image scale**. If the Barlow factor on the Setup tab is a few percent off,
the solve finds the real scale and uses it, and the Moon tab says how far off it is: measure it on the
Setup tab (Image scale → Measure) so that everything else uses it too. Much further off (more than about
5 %), most solves fail: measure the scale first.

* Choose **what to label** (*Maria, lakes, bays, marshes*; *Craters*; *Mountains and capes*; *Valleys, rilles, ridges,
  scarps*; *Landing sites*; and the thousands of *Lettered craters*, only useful at high magnification), how many
  (**Density**), **Crater outlines**, **Lit side only**, and **Latitude / longitude lines** (**Spacing**: automatic, or
  1–30°).
* **Right-click** the preview: the lunar latitude and longitude, the height of the Sun there and the
  named features at that spot (with the origin of the name).
* **Find a feature**: type a name, also *Apollo 11* to *17*. When no feature has that name, the nearest one is shown
  (*Kopernikus* finds Copernicus), and *Go to* wants a second press. If it is in view it is outlined in white; if not, an arrow points to
  it with the distance; **Clear** stops marking it. **Go to** moves the mount there (needs the Mount tab calibration) and then
  centres it precisely. Not while a Moon mosaic or a calibration moves the mount: only one of them can. Close to the
  meridian it asks first, as some mounts turn the telescope over to the other side of the pier there.

If the solves keep failing with "no clear match", the status line suggests measuring the image scale
(Setup tab): a Barlow factor a few percent off is the most common reason. If it says that the image shows only
a small piece of the Moon (less than about 120 km across), choose a larger image size on the Capture tab.

The Moon maps (NASA LRO, public domain) come with the program: no internet is needed. Running from source, they
are downloaded in the background the first time the Moon is used (about 115 MB, of which 21 MB are kept). If
that fails, pick the Moon again to try again.

## 11. Moon mosaic

![The mosaic plan following the focal length](media/mosaic_plan.webp)

The map shows tonight's Moon (phase and size are calculated) with the planned tiles in capture order,
and the plan line says how many frames, files, gigabytes and minutes the mosaic will take.

* The tiles are fitted row by row to the Moon's **sunlit part**: the fewest tiles that keep the
  **Minimum overlap** (default 20 %; the plan shows the overlap it gave). Wherever the Moon goes on past the edge of a
  tile, it goes on in one that shares at least that much with it, so the tiles can be joined. 10 % is the least you can
  choose; more is safer with a mount that misses, and takes more tiles. With **Skip the night side**
  the rows span only the sunlit height, the top and bottom rows are pulled in toward the light, and a
  tile whose sunlit Moon the others already cover is dropped.
* **The time** it says is an estimate. After a mosaic it knows how long your mount needs from tile to tile, and is closer.
* **Past the limb** (default 10 % of a tile) lets the outer tiles reach beyond the limb and the
  terminator, so GoTo and plate-solving errors do not cut them off.
* **Moon diameter** is how large the Moon looks, which changes with its distance. With **From the Moon's distance** on, the
  program works it out.
* **Frames per tile** *or seconds* set how much is recorded per tile.

Point at any part of the Moon and press **Start mosaic**. The mosaic switches to the full sensor (your
ROI comes back afterwards), calibrates the mount with a few small GoTo moves, plate solves the field to
find where it starts, places each tile by matching lunar features with the tiles already taken, and
returns to the Moon's centre at the end. **Stop** ends it at once: the mount stays where it is, and the
tiles recorded so far are kept, and **Take the missing tiles** goes on with the others. When the Moon is close to the meridian, or will be within half an hour, the mosaic asks
before it starts: some mounts turn the telescope over to the other side of the pier there. While it runs, the live video is plate solved about once a
second: the map shows the camera's field of view (magenta) and the path it has taken.

Every tile is placed relative to where the mosaic starts, so that start has to be right. If the field
cannot be plate solved (three tries), the mosaic **stops** and says so instead of guessing: focus, check
the image scale, or start from a part of the Moon with more detail. The same solve measures the image
scale; if it is off the Setup tab's, the mosaic is planned again with the measured scale and the messages
say so (measure it on the Setup tab to fix it for good). Without the Moon maps it cannot solve at all;
then start it pointed at the Moon's centre.

**Exposure** and gain are the same for every tile. With **Set the exposure on the brightest tile
first** (on by default), the mosaic predicts each tile's brightness from the Moon maps lit by
tonight's Sun (☀ on the map), goes to the brightest tile, runs auto exposure there (Capture tab target
and limits) and keeps that setting for all tiles, so no tile is over-exposed.

**Clouds**: a tile that is less than half as bright as the tiles around it was taken behind clouds, and counts as
missing (red on the map). At the end the tab and the Messages list say how many are missing, and the button **Take the
missing tiles** takes only those, with the same exposure, into the same mosaic: wait until the sky is clear, point at any
part of the Moon, and press it. Camera, binning, bit depth and image scale must still be the same. What was recorded
through the clouds is kept too, so such a tile can have two files: use the newer one (`tiles.json` names it).

A preview PNG and `tiles.json` (each tile's planned and measured position, score and file name, and
the solved path) are saved next to the SER files, to help with stitching (Microsoft ICE, Hugin, …).

## 12. Flats and darks

You can do without this chapter. Flats and darks can make a stack of the **Moon** or the **Sun** cleaner; for **planets** they
are rarely worth it.

* A **flat** is a short recording of an evenly lit surface. It shows what the telescope and the camera add to every picture:
  the shadows of dust, dark corners, and in H-alpha rings and uneven light.
  The program looks at the light first. When the picture is uneven in detail it does not record: craters and sunspots do not
  belong in a flat. If you see only dust and rings, press **Record flat** once more.
* A **dark** is a short recording with the telescope covered. It shows hot pixels and the sensor's glow.

The program only records them. Your stacking program uses them to correct the recording. The recording itself is never changed.

![The Flats and darks tab while it records a flat for a recording of the Moon: the live view shows the shadows of the dust on the sensor](media/flats.png)

### Keep the image area still

The dust stays in one place on the sensor. So a flat or a dark fits only when **every frame of the recording comes from the
same part of the sensor**. Two settings on the Capture tab move that part while you record: *Software stabilise* and *Move ROI
to follow planet*, which is on at first. That is good for planets, and wrong here.

1. Before you record the Moon or the Sun, tick **Keep the image area still on the sensor**. It turns both off. Untick it to
   have them back.
2. Let the **mount** hold the object instead: *Calibrate* once, then *Lock* on the
   [Mount tab](#9-mount-lock-on-and-click-to-centre). Then the telescope follows the object, and the image area stays where
   it is.

If the area did move during the last recording, the tab says so, with how many times. The recording is fine for stacking.
Planetary Stacker can still use a flat or a dark for it, as long as the area moved by less than a tenth of its size: the
`.csv` file tells where it was in each frame. Other programs cannot. The `.txt` file has the number too (`ROIMoves`).

### Record them

Record the object first, and the flat right after it. **Do not turn or take off the camera, change the focus or the Barlow,
or clean anything in between.**

* **Made for**: *The last recording* takes the same part of the sensor, bit depth, gain and white balance as that recording,
  also when you have changed them since, and puts the file beside it. *The settings now* is for a recording you make
  afterwards.
* **Frames**: 500 at first. A few hundred are plenty. Below it is how big the file gets.
* **Record flat** finds the exposure by itself (the histogram a little above the middle), records, and sets the exposure back.
  It says so when there is too little or too much light, when part of the picture is dark, and when the lamp flickers.
* **Record dark** waits until you have covered the telescope, and starts by itself when the picture is dark. It uses the
  exposure and the gain of the recording. **It is covered: record now** starts it at once.
* **Stop**, or **■ Stop** in the toolbar, ends it. What is recorded so far is kept.

Lock-on lets go when a flat or a dark starts, as there is nothing to follow. Press *Lock* again afterwards.

The files are named like the recording, with `-flat` or `-dark` at the end: `2026-12-25-2134_5-Moon-flat.ser`.

### What to put over the telescope

| | How |
|---|---|
| **Flat for the Moon** | A white cloth, for example a T-shirt, stretched smoothly over the front of the telescope. Light it evenly with a dimmed light panel, or a tablet that shows a white page. |
| **Flat of the Sun** | **Leave the solar filter on.** Stretch clear cling film or a thin clear plastic bag over the front, on top of the filter, so that nothing on the Sun is sharp. Point at the middle of the disk, away from sunspots. This is where a flat helps most, above all in H-alpha. |
| **Dark** | The telescope's lid. A cloth lets light through. Short exposures hardly need a dark; long ones at a high gain do, for example with a methane filter. |

Many lamps flicker, which shows in short exposures. Dim the lamp or add a layer of cloth: the longer exposure evens it out.

### Use them when you stack

In AutoStakkert, use the menu **Image Calibration**: create a master frame from the flat, and one from the dark if you made
one. Then load them as master flat and master dark before you stack the recording. The frames must have the same size as
those of the recording, which *Made for* sees to.

To try it at your desk, turn on *Dust on the sensor* on the [Simulator tab](#13-simulator), and choose the white cloth or the
lid under *Over the front*.

## 13. Simulator

Active when a simulated camera is connected. **Scene**: Jupiter, Saturn, Mars, Venus, Mercury, Uranus,
Neptune, the Moon, the Sun or a star. It follows the object picked in the toolbar (and picks it), and the
exposure and gain are set for it once, unless [its own settings](#each-objects-own-settings) come back (with a real
camera, press **Auto once** when the object is in view).
The planets and the Sun are drawn as they really look at the **Date / time** set here: Jupiter turns
(the Great Red Spot comes round) and its moons move, with their shadows; Saturn's rings are tilted as on
that date; the Sun shows today's sunspots once its image has been downloaded. The Moon is the real Moon
(NASA maps), seen from your site. The object is assumed to be up. **Now** goes back to the real date and time.
Recordings of the simulator get this date and time too, in their names, their files and their folder.

**Filter**: the filter in front of the simulated camera: none, L, R, G, B, IR or CH4 (methane). With a mono
camera (*Simulator ASI462MM*, *ASI174MM*, or *Custom* with *Mono* on the Setup tab) this is how a planet is
imaged in colour: one recording each through R, G and B. Infrared and methane pass little light (methane
very little: raise the exposure and the gain), and the seeing is a little better at longer wavelengths. A
filter also works on a colour camera: through R only its red pixels get light. *Filter* on the Capture tab follows it.

What you can change:

| Setting | What it is for |
|---|---|
| **Focus knob** | your hand on the focuser |
| **Clouds**, **Seeing FWHM** | the sky: haze and clouds, and how much the air blurs |
| **Seeing time scale** | how fast the seeing changes: about 5 ms under a fast jet stream, 20–50 ms on a calm night. Longer exposures smear the image: try the [exposure advice](#exposure-advice) with it |
| **Dispersion B−R**, **Dispersion angle** | the colour fringes an ADC takes away |
| **Collimation error**, **Collimation angle**, the **secondary screws** (**⅛ turn**, **1/32 turn**) | practise collimation, and learning the screws |
| **Drift RA**, **Drift Dec** | a mount that does not follow exactly: lock-on should cancel it |
| **Camera rotation** | the camera turned in the focuser |
| **Over the front**, **Dust on the sensor** | a lit white cloth or the lid over the telescope, and dust with dark corners: practise [flats and darks](#12-flats-and-darks) |
| **Real Barlow off by** | the image's scale differs from the Setup tab's by this many percent: practise *Image scale → Measure*, and see the Moon solves measure it or fail. When you use the measured Barlow factor this goes back to about 0, as the simulated telescope stays as it is |
| **GoTo top speed**, **GoTo acceleration** | how the simulated mount moves |
| **Meridian flip** | moves the simulated telescope to the other side of the pier (equatorial) |

The simulated mount can also be reached through any of the app's mount drivers: press ⚙ next to the mount
list (Mount setup), choose the kind *Simulator* and a **Protocol** (OnStep, ZWO AM, Meade / LX200, Celestron, Sky-Watcher,
iOptron, Alpaca or INDI). A simulated controller of that kind then sits between the app and the simulated
mount, so each driver can be tried without its mount. *Direct* skips the driver.

## 14. Connecting your own equipment

Cameras and mounts have one setup window each, with the same layout: **⚙** next to the list (or the
list's *Other camera…* / *Other mount…*) opens it.

| Part of the window | Camera setup | Mount setup |
|---|---|---|
| **Kind** | Simulator, ZWO, Player One, QHY, SVBONY, the ToupTek family, ASCOM, Alpaca, INDI | None, Simulator, OnStep, ZWO AM, Meade / LX200, Celestron, Sky-Watcher, iOptron, ASCOM, Alpaca, INDI |
| A line under it | what that kind is | what that kind is |
| **Find my …** | looks for cameras, with the settings in the window | looks for mounts on the ports, WiFi, Alpaca and INDI |
| **Use this …** | picks the camera found in the toolbar's list | fills the mount's connection in |
| The kind's page | the maker's library (found, included or chosen: **Choose…** / **Default**); the servers for INDI and Alpaca; the ASCOM camera drivers | the port or address; the simulator's protocol; the ASCOM, Alpaca or INDI settings |
| **OK** | keeps it and looks for cameras again | keeps it and puts the mount in the list |

* **Camera**: on Windows install the maker's camera driver; on Linux run `sudo ./install-udev.sh` once (see
  the [README](../README.md#connect-your-camera-and-mount)). ZWO, Player One, QHYCCD, SVBONY, ToupTek and
  MallinCam cameras then work at once: their libraries come with the app. For the other ToupTek-made brands
  (Altair, Omegon, RisingCam …) install the maker's own capture software too: the app uses its library. **Camera setup** (⚙ next to the camera list) shows, per
  maker, which library was found, and lets you choose the file yourself (for example from the folder of
  the maker's capture program). It also holds the INDI server's address and Alpaca servers the discovery
  does not reach. Choose the camera in the toolbar (⟳ looks again) or start with `--hardware`.
  `planetary-imager --camera-probe <kind>` (zwo, playerone, qhy, svbony, altaircam …) tests a camera:
  frame rates, 16-bit data and ROI moves, as described in [hardware-testing.md](hardware-testing.md).
* **Any other camera** with an ASCOM driver (Windows), on an Alpaca server or on an INDI server appears in
  the list too (as "ASCOM …", "Alpaca …", "INDI …"). These take single exposures one after the other: fine
  for focusing and the Moon, too slow for lucky imaging of planets.
* **Mount**: switch the mount on and plug in its USB cable (or join its WiFi network), then press **⟳**
  next to the mount list. It asks every serial port, the mounts' usual WiFi addresses, Alpaca servers on
  the network and an INDI server on this computer who they are; the mounts that answer join the list
  (the first is picked if none was). Pick yours and press **Connect mount**: it then stays in the list
  as a mount set up. **Mount setup** (⚙) does the same with **Find my mount** and **Use this mount**, and
  lets you fill the connection in by hand. ⟳ does not run while a mount is connected. On Linux your
  user must be in the `dialout` group for USB.

  | Mount | How | What you need |
  |---|---|---|
  | OnStep / OnStepX | USB, or WiFi (192.168.0.1, port 9999) | nothing |
  | ZWO AM3 / AM5 / AM7 | USB, or the mount's WiFi (192.168.4.1, port 4030) | nothing |
  | Sky-Watcher alt-az (AZ-GTi, Virtuoso, the GoTo Dobsons) | the same, with **Type** *Alt-az* on the Mount tab | nothing |
  | Sky-Watcher equatorial (EQ3 to EQ8, HEQ5, AZ-EQ5/6, Star Adventurer GTi, AZ-GTi on a wedge) | the mount's USB port or an EQDIR cable, a SynScan hand controller in PC-direct mode, or WiFi (192.168.4.1; the SynScan app on this computer: 127.0.0.1) | nothing |
  | Celestron | USB or serial at the hand controller (NexStar, NexStar+, StarSense) | nothing |
  | iOptron CEM26, GEM28, CEM40, GEM45, CEM70, CEM120 | USB, or WiFi (10.10.100.254, port 8899) | nothing |
  | Meade LX200 / Autostar and LX200-compatible | USB / serial | nothing |
  | any mount with an ASCOM driver | ASCOM (Windows) | the ASCOM Platform and the mount's driver |
  | any mount behind ASCOM Alpaca | the network | nothing on this computer |
  | any mount with an INDI driver | INDI (Linux; or an INDI server on another computer, also from Windows) | INDI |

  * **Sky-Watcher**: connecting a mount that was just switched on sets it up as EQMOD does (the
    *home* position: counterweight down, pointing at the pole) and starts sidereal tracking.
  * **Sky-Watcher alt-az** (AZ-GTi, Virtuoso, the GoTo Dobsons): choose **Type** *Alt-az* on the Mount tab, and enter
    your latitude and longitude there, *before* you connect. Set the mount up level, with the telescope level and pointing
    north, and switch it on. It need not be exact: choose the planet, bring it into the picture with the arrow buttons and
    press **Calibrate**, and the mount counts from there. These mounts cannot follow the sky by themselves. The program
    steers them twice a second, and **stops them when you disconnect** or close it.
    An **AZ-GTi** can also stand on a wedge as an equatorial mount, and does not say which it is: the *Type* decides.
    After you change it, disconnect the mount and connect it again. Close the SynScan app first: two programs that steer
    the same mount get in each other's way.
  * **SynScan hand controller** (Sky-Watcher): choose *Utility Function → PC Direct Mode* on it first. It then only
    passes the commands on to the motors, and shows no position of its own.
  * **Celestron**: align the mount with the hand controller first (GoTo needs it). Celestron's WiFi
    (SkyPortal, the Evolution's) and CPWI are reached through ASCOM.
  * **iOptron**: mounts with iOptron's newer command language (the models in the table). Older ones
    (CEM60, iEQ45 Pro, iEQ30 Pro, CEM25...) through ASCOM or INDI.
  * **Meade / LX200**: guide pulses are made of short moves at the guide rate, since older handsets
    have no pulse command.
  * **ASCOM** (Windows): Mount setup says whether the ASCOM Platform is installed. If not, **Install
    ASCOM Platform…** downloads the latest one from the ASCOM Initiative (GitHub) and
    starts its installer; Windows asks for permission. Then install your mount's ASCOM driver from its
    maker (**Find my mount's driver** opens ASCOM's list), and pick it in the list or with **Choose…**
    (ASCOM's Chooser). **Driver settings…** opens the driver's own window (its COM port, for one).
  * **Alpaca**: Find my mount finds Alpaca servers on the network; or enter the address, port and device
    number.
  * **INDI**: with *localhost* the app starts the INDI server with the chosen driver when you connect and
    stops it when you disconnect; with another computer's address it uses the INDI server running
    there. When INDI is not installed, Mount setup shows the command that installs it on your system
    (with **Copy**; on Debian, Ubuntu and Raspberry Pi OS **Install INDI** runs it for you). *Mount's
    port* is the serial port the driver should use (/dev/ttyUSB0...); empty keeps the driver's own.

Which other cameras are planned: [README](../README.md#supported-hardware) and
[design.md](design.md#4-hardware-support).

## 15. Files and settings

Nothing is written into the program's own folder, so you can replace or delete it at any time. In the table,
*user folder* is `%LOCALAPPDATA%\Planetary Imager` on Windows (paste it into the Explorer's address bar) and
`~/.local/share/planetary-imager` on Linux.

| What | Where |
|---|---|
| Recordings | `Planetary Imager` in your Videos folder (in your home folder if OneDrive copies Videos to the internet), or the Output folder you choose on the Capture tab |
| Settings | `config/settings.json` in the user folder |
| The log file | `config/app.log` in the user folder |
| Today's Sun (the SDO image and NOAA's sunspot groups) | `data/sun/` in the user folder |

Running from source, all of it is in the repository folder instead: `images/`, `config/` and `data/`. To keep
the settings somewhere else, on a USB stick for example, set the environment variable `PLANETARY_IMAGER_DIR` to
that folder.

* **Settings**: camera controls, ROI, [each object's own settings](#each-objects-own-settings), display, the
  tabs' options, the lock-on calibration and the learned collimation screws. They are saved when the program
  closes, and at once after a calibration or when an object's settings are remembered. Settings that an older version kept next to the program are taken over on first start.
  Each kind of mount keeps its own connection (port, address, driver) in `mount_params`, so switching
  between, say, a Sky-Watcher at home and a ZWO AM in the field needs no typing.
* **Recordings** go to `<target>/<date>/` in the output folder.
  Each SER file has a `.txt` file beside it with the settings it was recorded with, including the
  computer clock's error at the last check (`ClockError_s`), and a [frame log](#5-sequence-recording)
  (`.csv`) with every frame's time, sharpness, position and brightness. [Flats and darks](#12-flats-and-darks) and
  snapshots go into the same folder; the `.txt` file of a flat or a dark names the recording it was made for (`MadeFor`).

### What the `.txt` file tells a stacking program

Besides the camera's settings it has what is needed to derotate and combine recordings, and what nobody can find out
afterwards:

| Line | What it is |
|---|---|
| `Object` | the object picked in the toolbar (`jupiter`), beside the name you gave it (`Target`). Not for *Generic* |
| `Filter` | the filter in front of the camera (Capture tab), when you chose one |
| `ImageScale_arcsec_px` | arcseconds per pixel of the file, from `PixelSize_um`, `Binning` and `FocalLength_mm`. It is as good as the focal length on the Setup tab: measure that once |
| `NorthAtStart_deg`, `NorthAtEnd_deg` | where celestial north is on the picture in the first and the last frame, in degrees clockwise from up. On an alt-az mount the picture turns meanwhile. The second one is missing when the program cannot know how far: no mount connected, or an alt-az mount that does not tell its time |
| `TurnedOver_s` | only after a meridian flip during the recording: how many seconds after the first frame the telescope turned over. The picture is upside down from then on. The program warns when it happens, if the mount tells its side of the pier: stop, and start a new recording |
| `Mirrored` | `True`: the picture is mirrored, as with a star diagonal |
| `NorthFrom` | how that is known: `plate solve` (the Moon's labels), `calibration` (lock-on, Mount tab), `by hand` (Setup tab), or `assumed`: nobody told, so do not rely on it. Calibrate lock-on once to have it right |
| `MountType` | `eq` or `altaz`, when a mount is connected |
| `Seeing_arcsec`, `SeeingBest_arcsec` | the median and the best of the [seeing](#seeing) readings during the file. None for the Moon and the Sun, and for files of a few seconds |
| `SequenceStart_UTC`, `Sequence`, `SequenceInterval_s` | the recordings of one sequence have the same start here; which one of how many it is; the time from one to the next |
| `Temperature_C` | the camera's temperature at the end, if it has a sensor for it |


## 16. When something does not work

**Report a problem** (bottom right of the window, and on the Setup tab) is for errors, and just as much for
what is missing or confusing. It opens a text with the version, the camera, the settings that matter, the last
messages and the last errors. Write at the top what happened, delete what you do not want to share, then
**Open GitHub** (needs a free account) or **Copy** it into the forum where you found the program. The program
sends nothing by itself, and your site and the observer's name are not in the text. **Open log folder** shows
the complete log, `app.log`.

| Symptom | What to check |
|---|---|
| ⚠ clock … fast / slow in the status bar | The computer's clock is wrong. Synchronise it, or turn on *Correct the recording times* (Setup → Computer clock). If the check cannot reach a time server, a firewall may block UDP port 123: the check then simply stays off. |
| The Moon plate solve fails ("no clear match", "the image scale looks … off") | The image scale: focal length and especially the Barlow factor on the Setup tab (measure it: Setup → Image scale → Measure). Focus, and enough lit surface in view. |
| The Moon tab says the image scale is a few % off | The labels already use the measured scale. Measure it on the Setup tab and use it, so the mosaic and the rest do too. |
| The mosaic stops: "could not find where on the Moon the telescope points" | As for a failing plate solve (above). Or start it from a part of the Moon with more detail than a smooth mare. |
| No Moon labels | Capture → Follow must be *Surface*; the preview must run. From source: the Moon maps must have finished downloading (see the messages). |
| "Calibrate first" / click does nothing | Calibrate on the Mount tab; a click centres only in Surface mode and not while recording. |
| "No pictures from the camera" | Its cable or USB port: disconnect and connect it again. If that does not help, the camera itself may have locked up, and only unplugging it brings it back: disconnect, unplug it, plug it in and connect it. A running recording ends after 10 s and keeps the frames it has. |
| "… hung at 16 ms exposure" | The camera maker's library stopped answering at that exposure and image size. The program started the pictures again with a slightly longer exposure, so there is nothing to do. If it comes back often, choose another exposure or image size. |
| "a USB 3 camera, connected at USB 2 speed" | Large pictures come much more slowly. Push the plug in, use a USB 3 port (often blue) and a USB 3 cable, and leave out hubs. Then connect again. Only ZWO's cameras and those made by ToupTek tell the program. |
| "The mount does not answer" | Its cable, its power or the network: disconnect and connect it again. "The mount answers again" means it came back by itself. |
| "The mount refused: it is in standby" | OnStep moves only after it has tracked once since it was switched on: switch **Tracking on** (Mount tab). You can switch it off again. |
| "… refused …: it is parked" | OnStep does not move or track while it is parked, and the program cannot unpark it. Do it on the hand controller or in OnStep's own app. |
| "Calibration failed: the object moves by itself" | Switch **Tracking on** (Mount tab) and choose the right rate (Lunar for the Moon). Wind or clouds can cause it too: try again. |
| "Calibration failed: … did not bring the object back" / "should be at right angles" | Very large backlash, a clutch that slips, a cable that pulls, wind or clouds. Tighten the clutches and try again. |
| "Calibration failed: the planet is cut off at the … edge" | Only the visible part could be followed, and the lock-on would be wrong. Bring the planet to the middle, or choose a larger **Size** (Capture tab), and calibrate again. |
| "The mount is not aligned yet" | Do the alignment on the hand controller. Until then a Celestron mount refuses every GoTo. |
| "Your settings cannot be saved" | The folder it names is full or may not be written to (see [Files and settings](#15-files-and-settings)). |
| "Planetary Stacker ended at once" / "could not be started" | The program file is not (or no longer) the right one: choose it with **…** beside *Open in Planetary Stacker* (Capture tab). |
| The mosaic stops: "tile … could not be recorded" | The Output folder (Capture tab) cannot be written to, or its disk is full. |
| "Refused a relative GoTo" / "the picture moved … of what the mount was told" | The mount's clutches are tight, and focal length, Barlow and pixel size are right (Setup tab); then calibrate again. |
| A file named `.recording-….ser.part` | A recording that was cut short (the program or the computer stopped), or that another program held open. At the next start, a bar above the live view offers to finish it: it gets its name, the times of its frames and its `.txt` file. |
| "… is cut off at the … edge", "… has left the picture" | The planet has drifted, or wind or a cable moved the telescope: bring it back, and take a larger region of interest, *Move ROI to follow planet* (Capture tab) or lock-on. "Not seen any more" can also be clouds. |
| Frames dropped while recording | The disk is too slow: watch the queue % in the status bar; use a smaller ROI or 8 bit. |
| "The spot was not found again after the GoTo" | The GoTo went too far or not far enough: measure the image scale (Setup → Image scale → Measure). Then click again. |
| "Lock-on let go" | The corrections pushed the object away. Calibrate again: the camera was turned, or the telescope is on the other side of the pier. And check that the mount is tracking. |
| The Object view is turned or mirrored wrong | Calibrate lock-on (Mount tab); without it, drag the picture to match and use ⇋ (or set it on the Setup tab). |
| The Object view's Sun is a plain disk | Today's image needs the internet once; the messages say if the download failed. |
| The Great Red Spot is in the wrong place | Setup tab: press **Update now**, or type a recent longitude from JUPOS, the BAA or ALPO. The online values are partly extrapolated, so they can be a few degrees off (each degree is about 1⅔ minutes of transit time). |
| A colour camera's preview is grey with a fine grid; red and blue are swapped; a green or magenta tint | The driver reports the sensor wrongly: Setup → Camera → **Sensor** (mono, or the right Bayer pattern). |
| Camera not in the list | Windows: the maker's camera driver. Linux: `sudo ./install-udev.sh` in the program's folder (QHY cameras need it to show up at all), then reconnect. ⟳ rescans and the messages say which makers' libraries are missing; the ToupTek-made brands other than ToupTek and MallinCam need the maker's software installed, or the library chosen in Camera setup (⚙). `planetary-imager --camera-probe <kind>` lists the cameras an SDK sees. |
| ⟳ / Find my mount finds no mount | The mount is on and its cable in (or this computer is on the mount's WiFi). Another program (the SynScan app, EQMOD, a planetarium) that holds the serial port keeps it from answering: close it. Linux: the `dialout` group. A Celestron must be past the hand controller's start screens. |
| "Could not connect mount" | The message says why. A wrong port or address: ⟳ next to the mount list, or ⚙ → Find my mount. ASCOM "cannot load the driver": the driver is not installed, or it is 32-bit only (ask its maker, or use it through Alpaca with ASCOM Remote). INDI: the driver's messages are in the program's log (`-v`). |
| The mount moves the wrong way with the N/S/E/W buttons | ASCOM drivers choose the direction themselves; the iOptron and Celestron directions follow their makers' documents. Lock-on is not affected. |
| "A hand controller answers, but it does not pass the commands on" | A SynScan hand controller must be in PC Direct mode: *Utility Function → PC Direct Mode* on it. |
| Celestron: "the mount is not aligned" | Do the hand controller's alignment first; GoTo works only after it. |
