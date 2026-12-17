# Planetary Imager – Design

A small, focused capture program for lunar and planetary imaging with ZWO colour
cameras, a manually focused Meade 10" SCT, a manual ZWO ADC, and an OnStep mount.
It captures SER videos and leaves stacking and processing to AutoStakkert, WinJUPOS
and similar tools.

Every hardware device has a simulator, so the whole program can be run and tested
with no hardware attached. The program runs on Windows and Linux.

---

## 1. Scope

| In scope (v1) | Not in scope |
|---|---|
| ZWO colour cameras: ASI178MC (primary), ASI120MC, ASI533MC | Mono cameras, filter wheels |
| Live view, region of interest (ROI), exposure, gain, offset, white balance, 8/16-bit, binning | Stacking, wavelets, derotation |
| Auto exposure designed for planetary work | Ephemeris, GoTo by object name |
| SER recording, raw Bayer (default) or debayered RGB | Plate solving against star catalogues |
| Sequences: N frames or T seconds, repeated every X minutes | Motorised focuser control (left out for now, the interface is ready) |
| Keeping the object centred: software crop, then hardware ROI move, then mount | |
| Focus helper (sharpness against time) | |
| ADC helper (RGB dispersion vector) | |
| OnStep "lock-on" (keeps the object centred with the mount) | |
| Moon mosaic: grid planner, automatic slews, registration on lunar features | |
| SCT collimation helper: defocused star, in-focus star, planet-limb hint | |
| Simulators: camera, mount (in-process and as a fake OnStep device), scene | |

### Reference optics

| Camera | Sensor | Pixel | Scale at f = 2500 mm | Full field of view |
|---|---|---|---|---|
| ASI178MC | 3096 × 2080 | 2.4 µm | 0.198 "/px | 10.2′ × 6.9′ |
| ASI120MC | 1280 × 960 | 3.75 µm | 0.309 "/px | 6.6′ × 4.9′ |
| ASI533MC | 3008 × 3008 | 3.76 µm | 0.310 "/px | 15.5′ × 15.5′ |

`scale ["/px] = 206.265 × pixel_µm × bin / focal_mm`, with the effective focal length
`focal_mm × barlow` from the Setup tab (`Settings.effective_focal_mm`; defaults 2500 mm, 1×).
A real camera's pixel size and sensor come from the ZWO driver (optionally overridden on the
Setup tab); the simulated cameras are the three above plus *Custom* (any sensor, set on the
Setup tab). The simulator renders with the same focal length and aperture
(`MainWindow.apply_optics` pushes them into `SimSky.optics`), so the simulated image has the
scale the app assumes. Changing the scale restarts the Moon tracker (its last solve has the
old scale) and replans the mosaic. The lock-on calibration is in pixels and is not rescaled:
after swapping a Barlow, calibrate again.

---

## 2. Technology

* **Python ≥ 3.11**, **PySide6** (Qt 6) for the GUI and **pyqtgraph** for plots.
* **numpy + OpenCV** for all image work (debayering, image moments, phase
  correlation, template matching, warping).
* **ctypes** wrapper around ZWO's `ASICamera2` library (`ASICamera2.dll` on Windows,
  `libASICamera2.so` on Linux). ZWO's SDK is MIT-licensed, and its libraries are
  bundled in `hardware/zwo/sdk/` (refreshed by `scripts/update_zwo_sdk.py`). Another
  copy can be chosen in the settings or with the `ZWO_ASI_LIB` environment variable.
* **pyserial** for OnStep over USB, and plain sockets for OnStep over WiFi (TCP).
* The **core has no Qt dependency**. The capture engine, analysis, guiding,
  sequencer and mosaic code are plain Python with threads. The GUI is a thin layer
  that reads engine state on a 30 Hz timer. This lets every feature be tested
  headless against the simulators.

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
        OnStep[OnStepMount<br/>LX200 over serial/TCP]
        SimMount[SimMount]
        FakeOS[Fake OnStep server<br/>TCP, uses SimMount]
    end
    Sky[(SimSky<br/>shared scene + pointing)]

    ZWO --> CamIF
    SimCam --> CamIF
    OnStep --> MountIF
    SimMount --> MountIF
    SimCam <--> Sky
    SimMount <--> Sky
    FakeOS --> SimMount
    OnStep -. "TCP in tests" .-> FakeOS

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
        Track[Trackers<br/>disk / feature]
    end
    subgraph Control
        Guide[LockOn guider<br/>+ calibration]
        Mosaic[Moon mosaic<br/>planner + executor]
    end
    GUI[Qt GUI]

    CamIF --> Engine
    Engine --> Stab --> Writer
    Engine --> Taps
    Taps --> Guide & Mosaic & AE
    Guide --> MountIF
    Mosaic --> MountIF
    Mosaic --> Seq
    Seq --> Engine
    GUI --> Engine
    GUI --> Focus & ADC & Coll
    Track --> Stab & Guide & Mosaic
```

### Package layout

```
src/planetary_imager/
  config.py               settings dataclasses + JSON persistence
  hardware/
    camera.py             Camera ABC, CameraInfo, Frame, ControlRange
    mount.py              Mount ABC
    onstep.py             OnStepMount + SerialTransport / TcpTransport
    zwo/asi_sdk.py        raw ctypes bindings
    zwo/zwo_camera.py     ZwoCamera(Camera)
    sim/sky.py            SimSky: scenes, pointing, seeing, optics model
    sim/scenes.py         procedural Jupiter, Saturn, Mars, Moon, star
    sim/camera.py         SimCamera(Camera)
    sim/mount.py          SimMount(Mount)
    sim/onstep_server.py  fake OnStep device (LX200 over TCP)
  imaging/
    ser.py                SER writer/reader
    debayer.py            Bayer helpers (luminance, RGB)
    metrics.py            sharpness metrics
    tracking.py           disk centroid, feature (phase correlation) tracker
    autoexpose.py
    adc.py
    collimation.py
  capture/
    engine.py             CaptureEngine, recording, taps, stabilizer hook
    stabilizer.py         software crop + hardware ROI recentring
    sequencer.py
    naming.py             WinJUPOS-style file names + sidecar text file
  control/
    guiding.py            calibration + LockOn closed loop
    mosaic.py             planner, canvas, executor
    field.py              field rotation (alt-az) and meridian flips
  lunar/                  the real Moon
    ephemeris.py          Moon / Sun, libration, axis angle, topocentric (Meeus)
    maps.py               NASA LRO maps: download once, near-side cache
    render.py             the Moon lit and turned as at a given moment
    frame.py              MoonFrame: image px <-> sky <-> selenographic
    solver.py             lunar plate solving
    live.py               LiveSolver: solve the newest frame over and over in a thread
    tracker.py            MoonTracker: the Moon in the live preview (solve + follow)
    features.py           IAU feature names in an image (label overlay backend)
    data/moon_features.csv
  gui/                    PySide6 widgets
```

---

## 4. Hardware abstraction

### Camera

```python
class Camera(ABC):
    info: CameraInfo                 # name, sensor size, pixel µm, bayer pattern, bit depth
    def open(); def close()
    def controls() -> dict[str, ControlRange]       # gain, exposure (µs), offset, wb_r, wb_b,
                                                     # bandwidth, high_speed, temperature ...
    def get_control(name) -> int; def set_control(name, value)
    def set_roi(Roi(x, y, w, h, bin), bit_depth)    # restarts the video stream if running
    def move_roi(x, y) -> bool                       # moves the ROI while the stream runs
    def start(); def stop()
    def read_frame(timeout_ms) -> Frame | None
```

`Frame` holds: `data` (a 2-D uint8/uint16 array of raw Bayer data), `roi`,
`bayer` ("RGGB" and so on, adjusted for the ROI's start position), `timestamp`
(UTC, as a float), `seq` (frame number), `exposure_us` and `gain`.

ROI rules (the ZWO rules, enforced in the base class): width must be a multiple
of 8, height a multiple of 2, and the start x and y are **even**, so the Bayer
phase never changes. The ASI120 also needs `w*h % 1024 == 0`.

`move_roi` first tries `ASISetStartPos` while the stream is running (supported by
most current cameras). If the SDK refuses, it stops the stream, moves the ROI and
restarts.

### Mount

```python
class Mount(ABC):
    def connect(); def disconnect()
    def get_radec() -> (ra_hours, dec_deg)
    def pulse_guide(direction: 'N'|'S'|'E'|'W', ms)
    def is_pulse_guiding() -> bool
    def goto(ra_hours, dec_deg); def is_slewing() -> bool; def abort()
    def set_tracking_rate('sidereal'|'lunar'|'solar')
    def move(direction, rate) / stop(direction)     # manual jog buttons
    # optional (None when the mount cannot tell): for field rotation / meridian flips
    def get_sidereal_time() -> hours; def get_latitude() -> deg; def get_pier_side() -> 'E'|'W'
```

### OnStep driver (LX200 dialect)

| Purpose | Command | Reply |
|---|---|---|
| Identify | `:GVP#` | `On-Step#` / `OnStepX#` |
| Read RA / Dec | `:GR#`, `:GD#` | `HH:MM:SS#`, `sDD*MM:SS#` (the high-precision `HH:MM:SS.SSSS` form is also parsed) |
| Set target | `:SrHH:MM:SS#`, `:SdsDD*MM:SS#` | `1` / `0` |
| GoTo | `:MS#` | `0` = OK, `1..9` = error |
| Slewing? | `:D#` | `#` when idle, non-empty when slewing |
| Pulse guide | `:Mg[nsew]DDDD#` | (none) |
| Move / stop | `:Mn# :Ms# :Me# :Mw#` / `:Qn#`… / `:Q#` | (none) |
| Rate | `:RG# :RC# :RM# :RS#` | (none) |
| GoTo speed | `:SX93,n#` (n = 1..5: 200, 150, 100, 75, 50 % of the configured rate) | `1` / `0` |
| Tracking | `:TQ#` sidereal, `:TL#` lunar, `:TS#` solar | (none) |
| Sidereal time | `:GS#` | `HH:MM:SS#` |
| Site latitude | `:Gt#` | `sDD*MM#` |
| Pier side | `:Gm#` | `E#`, `W#` or `N#` (none / not a German mount) |

Transports: `SerialTransport(port, 9600)` and `TcpTransport(host, 9999)`. All I/O
goes through one lock-protected `command(cmd, reply=...)` call, so the guider, the
mosaic code and the GUI can share the connection safely.

---

## 5. Simulators

All simulators share **one `SimSky` object**, so a pulse sent to the SimMount
really moves the image in the SimCamera. This is what lets the guiding and mosaic
code be tested end to end.

```mermaid
flowchart TB
    subgraph SimSky
        P["pointing offset (arcsec)<br/>mount position − target position"]
        D["target drift + periodic error<br/>(moon vs sidereal, polar misalignment)"]
        S["scene: planet / moon / star<br/>(RGB float image + arcsec/px)"]
        O["optics: focus offset, seeing,<br/>ADC dispersion, collimation error"]
    end
    SimMount -- "pulse / goto / move" --> P
    D --> P
    SimCamera -- "render(roi, t)" --> SimSky
    SimSky --> R["affine warp scene → sensor<br/>(rotation, scale, pointing, seeing tilt)"]
    R --> B[blur: seeing + defocus]
    B --> C["coma flare (collimation)<br/>R/B shift (dispersion)"]
    C --> N["photons × exposure × gain<br/>+ shot + read noise"]
    N --> M[Bayer mosaic → uint8/16]
```

* **Scenes** are procedural and the same on every run (fixed seed): Jupiter
  (oblate, bands, limb darkening, Great Red Spot), Saturn (rings), Mars, and a
  star (which shows the defocused SCT donut, including the shadow of the 34 %
  secondary mirror and a collimation offset).
* **The Moon** is the real Moon (section 13a): the NASA maps rendered for the
  simulated date and time, seen from the simulated site, so the lunar plate
  solver and the feature names can be tried end to end. The scene is redrawn
  when the libration or the light has moved on (about every half hour). Until the
  maps are downloaded a procedural Moon stands in.
* **Only the ROI is rendered**: one `cv2.warpAffine` from scene pixels to sensor
  pixels per frame, so the Moon at full sensor size stays fast.
* **Seeing**: image tilt follows an AR(1) random process (about 1″ RMS), and the
  blur is a Gaussian whose full width at half maximum (FWHM) wanders around the
  seeing value.
* **The "focus knob"** (a GUI slider) changes the defocus blur. The focus is
  manual, so this slider stands in for the user's hand on the focuser.
* **The "ADC" slider** changes the residual dispersion along the altitude axis.
* **Collimation error** (magnitude and angle) adds a one-sided comatic flare to
  extended objects and offsets the secondary-mirror shadow in a defocused star.
  Turning a simulated secondary screw also moves the image (60″ per turn along the
  screw's direction), so the star has to be re-centred, as with a real SCT.
* **SimMount**: the camera is rotated by a configurable angle (default 23°)
  relative to RA/Dec, so calibration actually has something to find. Pulses move
  the pointing at guide-rate × 15.04 ″/s. GoTos speed up, cruise and slow down
  (top speed and acceleration on the Simulator tab, scaled by the GoTo speed %
  like OnStep, which speeds up over a fixed distance), so a mosaic tile step
  takes about a second, as on a real mount.
* **Mount type**: the simulated mount follows the type and latitude on the Mount
  tab. Equatorial: a *Meridian flip* button moves the telescope to the other side
  of the pier, which turns the image 180°. Alt-az: the image turns with the
  parallactic angle of the target, from the simulated date/time (sidereal time
  at 10° E). The fake OnStep server answers `:GS#`, `:Gt#` and `:Gm#`.
* **Fake OnStep server**: a TCP server that speaks the LX200 subset above on top
  of a SimMount. The real `OnStepMount` driver is tested against it, and it can
  be started on its own (`planetary-imager --fake-onstep 9999`) to test other
  software.

---

## 6. Capture pipeline

```mermaid
flowchart LR
    Cam[Camera.read_frame] --> Acq{{"Acquire thread"}}
    Acq -->|every frame| Stab[Stabilizer<br/>track + crop]
    Stab --> Latest[(latest frame<br/>for preview)]
    Stab --> Taps[(frame taps<br/>guider, mosaic, AE)]
    Stab -->|recording| Q[[bounded queue<br/>~1 GB]]
    Q --> W{{"Writer thread"}}
    W --> SER[(.ser file + timestamps)]
    W --> Side[(.txt sidecar)]
    Stab -. "object near edge" .-> ROI[Camera.move_roi]
    GUI[GUI 30 Hz timer] --> Latest
```

* The **stabiliser** has two modes, chosen with the Object switch on the Capture
  tab (not detected automatically: at the Moon's limb the disk finder would find
  the lit patch and chase its centre, and switching methods mid-recording would
  make the frame jump):
  * *planet*: the disk centre is found in every frame (`locate_disk`);
  * *surface* (Moon, Sun): each frame is matched against a reference frame by
    phase correlation on a copy about 320 px wide (≈1.3 ms at 640×480, ≈6 ms at
    full sensor), and the crop follows the measured shift. ROI moves of the
    keeper are included in the measured shift, so the reference stays valid. A
    poor match (clouds, blur) keeps the last crop; 3 s without a good match takes
    a new reference.
* The **acquire thread** only reads, stabilises and hands frames on. ctypes
  releases the GIL during `ASIGetVideoData`, and numpy releases it for large
  operations.
* The **writer thread** appends to the SER file. If the queue fills, frames are
  dropped and counted, never blocking acquisition.
* **Preview** is "latest wins": the GUI takes the newest frame at up to 30 Hz.
  Analysis tools (focus, ADC, collimation) run on that preview frame in the GUI
  thread, downsampled if large.
* **Taps** are small bounded queues that background controllers (guider, mosaic,
  auto exposure) read frames from, without affecting acquisition.

### SER format

* A 178-byte header: `LUCAM-RECORDER`, ColorID (`8..11` for Bayer RGGB/GRBG/GBRG/BGGR,
  `101` for BGR), little-endian pixel data, width, height, bit depth, frame count,
  observer, instrument and telescope strings, and the local and UTC start times.
* After the frames comes a trailer with one int64 UTC timestamp per frame, in .NET
  ticks (100 ns since 0001-01-01). The frame count in the header is patched when
  the file is closed.
* The *LittleEndian* field is written as `0` with little-endian data. This is what
  FireCapture, SharpCap and AutoStakkert actually use; the original spec meant the
  opposite.
* **Raw Bayer is the default** (the best input for AutoStakkert). **Debayered**
  recording stores BGR with ColorID 101 and triples the file size.

### File naming (works with WinJUPOS)

`<out>/<Target>/<YYYY-MM-DD>/<YYYY-MM-DD-HHMM_T>-<Target>[-<tag>].ser`, where the
time is the **midpoint** of the capture (in UTC, T = tenths of a minute). Files
are written under a temporary name and renamed when they are closed. A `.txt`
sidecar records the camera, ROI, exposure, gain, offset, white balance, bit depth,
frame count, frames per second, dropped frames and telescope.

---

## 7. Keeping the object centred: three layers

```mermaid
flowchart TB
    F[new frame] --> T["track object<br/>(disk centroid on 2×2-binned luminance,<br/>or feature phase correlation)"]
    T --> L1{"software crop enabled?"}
    L1 -- yes --> C["crop output window (even offsets)<br/>centred on object → recorded frame"]
    L1 -- no --> P[frame unchanged]
    T --> L2{"object farther than 25 % of the<br/>margin from the capture ROI centre?"}
    L2 -- yes --> M["Camera.move_roi (even x, y,<br/>kept inside the sensor)"]
    T --> L3{"lock-on active?"}
    L3 -- yes --> G[guider: PI loop → mount pulses]
```

1. **Software crop**, every frame: capture an ROI that is slightly larger than the
   output (default margin 64 px) and record a window centred on the object.
   This fixes small drift and removes most image motion. Offsets are kept even,
   so the Bayer pattern is preserved. The output size is always the ROI size the
   user chose; the margin only changes how much is *read* (capture ROI = output +
   2 × margin), so changing it never changes the saved frame or the image scale.
   Crop and margin are locked while recording, so a SER file never changes size.
2. **Hardware ROI move**: when the object moves too far for the margin to absorb,
   the capture ROI is moved on the sensor.
3. **The mount (lock-on)** keeps the object near the sensor centre, so steps 1
   and 2 never run out of room.

---

## 8. Auto exposure ("planetary" style)

The goal is **short exposures** that freeze the seeing, then **just enough gain**
to bring the histogram to the target level.

```mermaid
flowchart TB
    S[frame] --> H["p = 99.9th percentile (of the object)<br/>clip = fraction of pixels at maximum"]
    H --> F{"clip > 0.2 %?"}
    F -- yes --> K["factor = 0.6"]
    F -- no --> K2["factor = target(75 %) / p"]
    K & K2 --> D{"factor > 1?"}
    D -- "yes (too dark)" --> E1["raise exposure up to the limit<br/>(min of user max, 1/target fps)"]
    E1 --> G1["anything left over → raise gain<br/>(+200·log10 · 0.1 dB) up to max gain"]
    D -- "no (too bright)" --> G2["lower gain first, down to min gain"]
    G2 --> E2["anything left over → lower exposure"]
    G1 & E2 --> W["damp (move halfway), apply,<br/>skip 2 frames, repeat until |log factor| < 5 %"]
```

Modes: **Once** (converges, then stops) and **Continuous** (preview only, locked
while recording).

---

## 9. Sequencer

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Recording: start
    Recording --> Recording: frame written
    Recording --> Closing: frames ≥ N or elapsed ≥ T or stop
    Closing --> Waiting: repeat left and interval set
    Closing --> Idle: done
    Waiting --> Recording: now ≥ last start + interval
    Waiting --> Idle: stop
```

`SequenceSpec(target, max_frames|None, max_seconds|None, repeat_count (0 = ∞),
interval_s|None)`. If both N and T are set, whichever is reached first ends the
capture. The interval is measured **start to start**, so timelapse frames are
evenly spaced.

---

## 10. Focus helper

Focus is done by hand, so the tool is a **live meter with memory**:

* Metrics (selectable): **normalised Laplacian variance** (the default),
  **Brenner gradient**, and **high-frequency FFT energy ratio**. All are computed
  on 2×2-binned luminance inside the object's bounding box and normalised by
  brightness, so a change in exposure doesn't look like a change in focus.
* Seeing makes single-frame values noisy, so the plot shows the raw values plus a
  **rolling 90th percentile over a 1.5 s window**, along with a **"best so far"**
  line and a "% of best" readout.
* Method: turn the focuser slowly one way while watching the curve rise, peak and
  fall. Then come back until the readout is near 100 % of the best. "Reset best"
  starts a new pass.

---

## 11. ADC helper

* Bilinear debayer of the object region, then a mask (from the luminance
  threshold) shared by the R, G and B channels, then each channel's intensity-weighted
  centroid. The result is the **dispersion vector d = c_B − c_R** in pixels, with
  an exponential moving average to suppress seeing.
* The display shows an arrow on the live view (scaled ×20), its length in pixels
  and arcseconds, and its angle.
* Procedure for the ZWO ADC: (1) with the prisms at zero, turn the whole ADC so
  the arrow lines up with the horizon's vertical (the lever horizontal). (2) Then
  spread the prisms until |d| is at its minimum. The tool shows the trend
  (getting better or worse) and the minimum reached so far.

---

## 12. Mount lock-on

### What is tracked

Set by the Object switch (Capture tab):

* **Planet**: the disk centre (`DiskSource`).
* **Surface** (Moon, Sun): the whole field (`SurfaceSource`). Each frame is matched
  against a reference frame by phase correlation on a small copy, as the surface
  stabiliser does, so every crater in view contributes and no single feature can be
  lost. The source reports where one point of the surface is now: by default the
  reference frame's centre, so Lock holds the field where it is. A click in the
  live view re-aims the source at the clicked spot and sets the target to the frame
  centre. With Lock on, the spot is then held there; without, a one-off loop
  (`LockSettings.once`) moves it to the centre and lets go.

An earlier version tracked one 160 px patch around a clicked crater. It was lost as
soon as that crater left the frame or blurred, and it needed an extra click.

### Calibration

```mermaid
sequenceDiagram
    participant G as Guider
    participant M as Mount
    participant C as Camera (tap)
    G->>C: average object position over 0.5 s → p0
    loop each axis (RA then Dec)
        G->>M: pulse +axis (step ms), repeat until moved ≥ 40 px or 15 steps
        G->>C: position → p1
        G->>M: pulse back the same total
        Note over G: v_axis = (p1 − p0) / total_ms   [px/ms]
    end
    Note over G: J = [v_RA v_Dec] (2×2), check it is not singular<br/>camera angle = atan2(v_RA), orthogonality check
```

### Closed loop

```mermaid
flowchart LR
    A["average position over 1 s<br/>(smooths out seeing)"] --> E[e = target − position]
    E --> DB{"|e| < deadband (3 px)?"}
    DB -- yes --> A
    DB -- no --> PI["u = Kp·e + Ki·Σe<br/>(Kp 0.7, Ki 0.05)"]
    PI --> J["ms = J⁻¹ · u<br/>clip to ±2500 ms per axis"]
    J --> P["pulse_guide RA/Dec<br/>(sign → E/W, N/S, ≤ 2.5 s)"]
    P --> W[wait for the pulse to finish] --> A
```

* Tracking modes: **Disk** (planets: centroid of the thresholded disk) and
  **Feature** (the Moon: the user clicks a point, a 256 px patch around it becomes
  the reference, and each new frame is phase-correlated against it).
* Safety: the lock is released if the object is lost for 5 s, or if an error
  grows larger than half the frame.

### Mount type: field rotation and meridian flips (`control/field.py`)

A calibration is a snapshot of where the sky's east and north point on the
sensor. `SkyAngle` reads how the sky is turned against the camera, in degrees:

* **Equatorial**: 0, or 180 on the west side of the pier (`:Gm#`). Only a
  meridian flip changes it.
* **Alt-az**: the parallactic angle q (the position angle of the zenith seen
  from the object), from the mount's sidereal time, RA/Dec and latitude:
  `tan q = sin H / (tan φ cos δ − sin δ cos H)`. The latitude setting is used
  when the mount does not report one. The field turns at
  15°/h × cos φ cos A / cos h, fastest high in the south.

The calibration stores the angle it was made at. Any matrix whose columns are
what the sky's east and north do on the sensor is brought up to date with
`X · T(now − then)`, where T is a 2×2 rotation acting on the sky side. This
works whatever the camera's angle and mirroring, and it covers the lock-on axes
(J), the Mount tab orientation used by the mosaic plan, and the saved
calibration in later sessions. Guide pulses and GoTos are assumed to be in sky
directions on both mount types: OnStep converts them for alt-az and reverses Dec
on the other side of the pier. Changing the mount type clears the calibration.

---

## 13. Moon mosaic

### Planning

* Inputs: Moon diameter (arcmin; calculated from tonight's distance by default),
  the tile's field of view (the **full sensor** at the current binning × pixel scale:
  the mosaic switches to it, and pauses software stabilising and ROI following, which
  would move the tiles), the overlap (default 25 %), and a ring of extra tiles around
  the disk (default 0).
* **Phase** (`imaging/moon.py`): low-precision Sun and Moon positions (Meeus ch. 25
  and 47, main terms) give the lit fraction, the position angle of the bright limb
  and the apparent diameter. The Moon is treated as a sphere: a point is lit when
  its surface faces the Sun. Tiles with less than 6 % lit area are left out of the
  plan (their neighbours' overlap covers the sliver, and near the terminator such a
  sliver is too dim to register on anyway).
* **Orientation**: whether a tile is on the night side depends on where north and
  east are on the sensor. Before the run the Mount tab calibration is used (or
  north up is assumed). The mosaic's own GoTo calibration measures it, and the plan
  is then redone with the measured orientation.
* The tab shows a map of the Moon at the current phase (at the simulated date and
  time in the simulator) with the tiles in capture order, and an estimate: tiles, frames, SER files, disk space and duration at the
  frame rate expected for the full sensor.
* The grid is laid out **in camera pixel axes**, centred on the Moon's centre, so
  tiles are aligned with the sensor and the overlaps are exact rectangles.
* Tiles whose rectangle doesn't touch the disk are dropped. The order is
  **serpentine** (snake-like): each tile is next to the previous one, which keeps
  slews short and gives every tile an overlap to register against.
* Pixel offsets are converted to mount moves with the lock-on calibration matrix
  J: `ms = J⁻¹·Δpx` turns into an RA/Dec offset
  (`ΔRA_h = ms_RA·g/1000/3600·1.0027`, `ΔDec_″ = ms_Dec·g·15.04/1000`, g = guide
  rate). This is sent as a **GoTo to current position + offset**. If the guide
  rate setting is wrong, the registration step corrects the error.

ASI178 at full sensor with 20 % overlap: 4 columns × 6 rows, about 20 tiles after
corners outside the disk are dropped.

### Registration on lunar features (the "plate solve")

A downsampled **canvas** (1/4 scale) in Moon-centred pixel coordinates is built up
as tiles are captured. Each new tile is positioned by matching its overlap with
tiles already on the canvas, so every step is a local "plate solve" against real
lunar features.

```mermaid
flowchart TB
    Start(["user centres the Moon, sets tracking to lunar"]) --> T0["tile 0 (centre or first in snake):<br/>average 10 frames → paste onto canvas at the planned spot"]
    T0 --> Next{next tile?}
    Next -- no --> Done([save canvas PNG + tiles.json])
    Next -- yes --> Go["GoTo planned offset relative to the<br/>last measured position"]
    Go --> Settle[wait for slew to finish + 1.5 s settle]
    Settle --> Avg["average 10 frames → downsample ×4"]
    Avg --> Ov["pick the placed tile with the largest<br/>expected overlap rectangle O"]
    Ov --> Tex{"enough texture in O<br/>(std > threshold)?"}
    Tex -- no --> Dead["dead reckoning: accept the planned<br/>position, flag the tile 'unverified'"]
    Tex -- yes --> MT["matchTemplate(canvas[O],<br/>frame[O shrunk by search margin])<br/>normalised correlation (TM_CCOEFF_NORMED)"]
    MT --> Q{"peak ≥ 0.5?"}
    Q -- no --> Widen["widen the search / one retry"] --> Dead
    Q -- yes --> Err["actual position → error vs plan"]
    Err --> Tol{"|error| < 5 % of field of view?"}
    Tol -- no --> Fix["correct with pulses / small GoTo<br/>(max 3 tries)"] --> Avg
    Tol -- yes --> Rec["record the tile: SER (N frames / T s)<br/>name …-Moon-r{row}c{col}.ser"]
    Dead --> Rec
    Rec --> Paste[paste the averaged frame onto the canvas<br/>at its measured position]
    Paste --> Next
```

**Field rotation during a mosaic.** The GoTo calibration at the start fixes
the canvas orientation, and the tile positions are offsets on the sky, so the
moves stay right as the field turns. Before a tile is matched and pasted, its
preview is turned back by the field rotation since the calibration (alt-az, or
180° after a flip), about the frame centre. Each tile's angle is saved in
`tiles.json` (`rotation_deg`); the SER files themselves are not turned.

### Registration details (tuned against the simulator; see `tests/test_control.py`)

* **GoTo calibration is two-sided** (+offset, then −offset per axis), which halves the
  effect of goto noise. It is then **refined continuously**: every confidently
  registered move, including corrections, is added to a least-squares fit of the
  coordinate→pixel matrix.
* **Only frames exposed after the mount settled** are used. The frame tap filters on
  the start time of each exposure, because a single frame captured during the slew
  can produce a confident but wrong match.
* **Matching**: both images are high-pass filtered (σ = 3 canvas px). The local mean
  is normalised by the mask, so mask edges don't create false structure. Then masked
  `TM_CCORR_NORMED` is computed over a search window of ±48 canvas px (±384 sensor px).
  * The template mask keeps only **lit lunar surface**, leaving out the sky, the night
    side, and a margin around the limb and terminator. Those strong 1-D edges let
    matches slide along them.
  * Scores are weighted by √(fraction of the template that falls on real image data),
    with a minimum absolute overlap, and a mild prior penalises large shifts.
* **Acceptance** needs all three: score ≥ 0.25, **distinctiveness** ≥ 0.12 (the best peak
  minus the best peak more than 15 px away), and a peak that is not on the border of
  the search window. In the benchmark (σ = 80–150 px injected errors), distinctiveness
  was the measure that separated true matches from false ones.
* **Corrections** are only made when the error uses up more than 40 % of the overlap.
  A correction must be confirmed by the re-measurement; if it isn't, the tile is marked
  unverified.
* **Two canvases**: `canvas` holds verified tiles only and is the registration
  reference. `canvas_all` holds everything and is used for the preview and for
  "chained" registration when a tile has no verified neighbour. Dead-reckoned tiles
  never become a reference, so one bad tile can't spoil the rest.
* Simulator result (ASI178 binned 2×2, 24-tile plan, 10 runs): 21–23 of 23 tiles
  verified, worst position error 54 px (≈ 21″). The overlap is 260 px vertically and
  387 px horizontally.

* The live mosaic canvas is shown in the Mosaic tab while it is being built.
* `tiles.json` records each tile's planned and measured position, its correlation
  score and its file name, which helps with stitching later (Microsoft ICE,
  Hugin, …).
* Moving to the next tile is **relative to the last measured tile**, so drift
  of the Moon against the stars doesn't build up across the mosaic.
* The GoTo calibration moves a quarter of the field (not a fixed distance), so the
  features stay in view for any sensor size and binning.
* At the end (done, stopped or failed) the mount returns to the Moon's centre.

---

## 13a. The real Moon: plate solving and feature names (`lunar/`)

The same idea as the lunar plate solvers that appeared in late 2025 (Astronet's
Lunar Image Inspector, SkySolver's Moon mode, LunarAtlas): render the real Moon
for the moment and match the image against it. We know more than those tools
(the time, the pixel scale, and usually the orientation and mirroring from the
mount calibration), so the search is small.

* **Ephemeris** (`ephemeris.py`): the Moon from Meeus ch. 47 (60 + 60 terms,
  about 10″), the Sun (ch. 25), nutation (ch. 22, main terms), the topocentric
  place (ch. 40; the parallax changes the libration by up to 1°), the total
  libration, the position angle of the axis and the subsolar point (ch. 53).
  Checked against Meeus' worked examples 47.a and 53.a.
* **Maps** (`maps.py`): NASA SVS "CGI Moon Kit": LROC WAC colour mosaic at 8k
  (1.3 km/px) and LOLA elevation at 16 px/deg (1.9 km/px), downloaded once
  (115 MB) and reduced to longitudes ±100° (40 MB cache in `data/lunar/`).
* **Rendering** (`render.py`): albedo × Lommel–Seeliger with terrain slopes from
  LOLA, lit by the real Sun, seen with the libration and axis angle of the moment.
  No cast shadows (near the terminator craters show their sunlit and shaded walls
  but not the shadow they throw).
* **Solver** (`solver.py`):
  1. The image is reduced to about 2 km/px (at most 520 px) and band-passed
     (difference of Gaussians, 1 and 6 px); so is a rendering of the whole disk
     in the image's orientation. Faint fixed noise is added where the rendering
     is blank, so normalised correlation cannot "match" empty sky.
  2. The image is slid over the disk (`matchTemplate`, normalised correlation)
     for each angle within ±3° in 1° steps (orientation known), or for every 4°
     and both mirrorings at half the resolution first (orientation unknown).
  3. The best place must beat the best elsewhere by 0.06 and score 0.25, else the
     solve is refused rather than guessed.
  4. The angle is refined with a parabola through the neighbouring angles, then
     at twice the resolution a quarter step around it, and the position with it.
  * On rendered test frames (1548×1040 at 0.4″/px): 1.5 s with a known
    orientation, about 8 s blind; the field centre within 0.2–1 px; scores 0.9
    against 0.1 for the runner-up. Not yet tried on real images.
* **MoonFrame** (`frame.py`): the result: image px ↔ sky offset ↔ selenographic
  latitude / longitude, plus `shifted()` to follow the image between solves.
* **Feature names** (`features.py`): the IAU/USGS gazetteer (9,087 adopted
  names; lettered satellite craters left out by default). `labels(frame, w, h)`
  gives the named features whose centre is in the image and that are big enough
  to show, with their position, size on the image and whether the Sun is up
  there. `outline()` gives a crater's rim (a circle on the sphere, an ellipse
  near the limb); `at(lat, lon)` the features containing a point.
* **Live labels** (`tracker.py`, Moon tab): a `MoonTracker` thread solves the
  newest frame every ~10 s (not while recording) and follows the image in
  between by phase correlation against the solved frame (ROI moves included),
  so it holds a MoonFrame in sensor px at all times. Orientation for a solve:
  the last solve, else the mount calibration, else a blind search (all angles,
  both mirrorings). The preview draws the labels biggest first, leaving out any
  that would overlap; density sets the most labels and the smallest feature on
  screen. In the blind search the corners turned in from outside the
  reference are filled with the same faint noise as the sky (a flat window
  gives a meaningless "perfect" correlation on small fields).
* **Mosaic**: after its GoTo calibration the mosaic plate solves the field, so it
  knows where it starts relative to the Moon's centre; the Moon no longer has to
  be centred by hand. If the solve fails it assumes the Moon is centred, as
  before. For the rest of the run a `LiveSolver` solves the newest preview
  frame (at most once a second, not while a tile is being recorded). Each
  solved field is turned into map coordinates (px from the Moon's centre, in
  the sensor orientation of the calibration), so the map shows the live field
  of view, turned as solved, and the path of its centre. The path comes only
  from plate solves, independent of the mosaic's own feature registration, so
  it checks it; it is saved as `solved_track` in `tiles.json`. Solves during a
  slew may succeed at an intermediate position (real path) or fail (blur); the
  map then shows the last solved field dashed.
* **Site**: OnStep's site (`:Gt#`, `:Gg#`; LX200 longitudes are west-positive),
  else the latitude / longitude on the Mount tab.

## 14. Collimation helper (Meade 10" SCT)

The modern workflow combines the classic star test with image analysis. Tools
such as SkyWave reconstruct the full wavefront from defocused stars, which can
show that a "perfect donut" still has residual coma. This program implements
three methods, from coarse to fine:

| Method | Target | What it measures |
|---|---|---|
| **1. Defocused donut** | bright star, strongly defocused | offset of the secondary-mirror shadow from the centre of the outer disk, as a fraction of R. Shows an arrow, the error, and which screw to turn once the screw angles are entered. Repeated at smaller defocus. Goal: < 2 % of R. |
| **2. In-focus star symmetry** | star near focus, high frame rate | ring asymmetry: brightness-weighted centroid of the 1.5–4 × FWHM ring relative to the core peak. The best 10 % of frames are used. A coma-like flare gives a consistent vector. |
| **3. Planet-limb hint** | in-focus Jupiter, Saturn, Mars (full phase) or the Moon's limb | see below |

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

Seeing blurs the limb symmetrically and changes from frame to frame, while
collimation error causes a **consistent one-sided** softening or flare. Averaging
over many sharp frames brings out the one-sided part.

Coma moves part of the light toward one side. There the limb gets a faint outer
**tail**; on the opposite side a dimmer **shelf** appears just *inside* the edge (the
light that moved inward). A plain width measurement sees both and comes out nearly
symmetric — the first version only worked on overexposed planets, where saturation hid
the shelf. Each radial profile is therefore **clipped at 0.35 × the disk's interior
brightness** (median at 0.45–0.75 R) before measuring the fall-off from the end of the
clipped plateau (50 % → 10 %). That hides the shelf and keeps the tail, at any exposure.

Because the planet's own structure produces a baseline of about 0.01–0.07, a strength
below 0.10 is reported as "no significant asymmetry". In the simulator (unclipped and
clipped exposures alike) Jupiter reads 0.07 / 0.12 / 0.20 at 1 / 2 / 3 % collimation
error and ~0.45 at 6–12 %, with the direction within ~5° from 3 % up; Mars is about
twice as sensitive. Limitations: an object in
phase (Mars, Venus, a partial Moon limb) gives a biased result, and only the
direction and a rough strength are reliable. The simulator can inject known
collimation errors, so the hint's accuracy can be measured.

### Display: target + history (all three methods)

Each method gives an **error vector** in the image frame: donut shadow offset (fraction
of R), star flare vector (FWHM units), limb strength × direction. The tab shows it in two ways:

* **Target (bullseye)**, oriented like the live image: the averaged vector as a big dot,
  single measurements of the last 10 s as fading dots (their scatter shows whether the
  seeing allows a reliable reading) and green / yellow / red zones. After the screws are
  learned, dashed arrows show where one clockwise turn of each screw moves the error (not
  necessarily toward that screw: thread sense, pivot and a mirror diagonal all change it);
  the screw(s) to turn are highlighted with the turn written on the arrow. Screw positions
  are not drawn or entered; before learning, the tab asks you to learn the screws.
* **History graph**, like Focus and ADC: single measurements + the average over time, the
  same zones as background bands and a goal line at 0. After each screw turn the line
  should step down. It scrolls over the last 5 minutes.

A change of exposure or gain (for example continuous Auto exposure) changes the brightness
profile, so it restarts the running average but keeps the graph; a dotted vertical line
marks the change. The tab advises turning off continuous Auto while it is on, and has its
own **Auto exposure** button (one-shot, like *Auto once*) for use after refocusing
between the donut and the in-focus star. Recommended turns below 0.01 turn are not shown.

| Method | green | yellow | target radius |
|---|---|---|---|
| donut | < 2 % of R | 2–5 % | 10 % |
| in-focus star | < 0.30 | 0.30–0.45 | 0.8 (approximate, tuned on the simulator) |
| planet limb | < 0.10 | 0.10–0.18 | 0.3 |

### Donut brightness cross-check

A second, independent donut measurement (the plane fit used in LSST donut checks): fit
I = a + b·x + c·y to the ring's brightness (x, y in units of R). With coma the pupil is
mapped onto the image non-uniformly: from the ray aberration of coma, the ring is
compressed on the side the shadow is offset toward, so it is **thinner and brighter**
there (slope ≈ 3 × the offset fraction before blur). The slope must therefore point the
same way as the shadow offset; the tab reports "agrees", "disagrees" or "too small to tell"
(below about 3 % slope). The simulator renders this effect.

### Learning the screws

Without a model the tab can only name the screw nearest the error direction. "Learn
screws" measures what each screw actually does:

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

With the three responses, the correction for an error **e** is solved with **two** screws:
for each pair (i, j), solve [rᵢ rⱼ]·t = −e and take the pair with the least total turning.
Two screws are always enough for a 2-D error; CCD Inspector also uses two of the three
knobs to reduce the risk of loosening the secondary. The tab then says e.g. "Turn #2 ⟲
0.09 turn (32°) · #3 ⟳ 0.05 turn (17°)", and splits large corrections ("do half, then
re-measure"). Turns under 0.02 turn are left out. Learned responses are in the image frame, so
they must be relearned after rotating the camera. The simulator has three hidden screws
(direction and gain per turn) and buttons to turn them; a test learns them through the
GUI and then follows the advice until the error is in the green zone.

---

## 15. GUI

```
┌───────────────────────────────────────────────────────────────┬──────────────────────┐
│ [Camera ▾ Sim|ZWO#0] [Connect]  [Mount ▾ Sim|OnStep] [Connect]  [▶ Preview] [● Rec]   │
├───────────────────────────────────────────────────────────────┬──────────────────────┤
│                                                               │ Tabs:                │
│                       Live view                               │  Capture             │
│  overlays: ROI box (drag), crosshair, object marker,          │  Sequence            │
│  ADC arrow, collimation circles, mosaic tile outline           │  Focus  (plot)       │
│  mouse wheel = zoom, click = pick feature                     │  ADC                 │
│                                                               │  Mount / Lock-on     │
│                                                               │  Mosaic (canvas)     │
│                                                               │  Collimation         │
│                                                               │  Simulator           │
├───────────────────────────────────────────────────────────────┴──────────────────────┤
│ fps 187.3 | dropped 0 | rec 1532 f / 8.2 s | queue 3 % | 31.5 °C | lock: OK 0.8 px     │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

* **Capture**: exposure (ms), gain, offset, white balance R/B, USB bandwidth,
  high-speed mode, 8/16-bit, binning, ROI presets (320, 640, 800, 1024, full) with
  "centre on object", Auto exposure (Once/Continuous, max exposure, target level),
  software stabilisation and margin, raw or debayered recording, output folder,
  target name, histogram.
* **Simulator** tab (sim camera only): scene, date and time (the Moon's phase
  and, on alt-az, the field rotation follow it), mount state and a meridian flip
  button, seeing, focus knob, ADC dispersion, collimation error and angle,
  drift, camera rotation.
* Settings are saved to `config/settings.json` next to the executable (repository root when
  running from source): on close, and at once after a lock-on calibration or screw learning.
  Camera controls and the last applied ROI are pushed to the camera on connect; the lock-on
  calibration (stored in bin-1 pixels) is restored when the same camera and mount connect.
  The default output folder is `images/` there (relative paths are relative to that folder).

---

## 16. Threading & safety

| Thread | Owns | Talks to |
|---|---|---|
| GUI (Qt main) | widgets, preview analysis | engine (thread-safe getters/setters) |
| Acquire | `Camera.read_frame`, stabiliser | queue, taps, `move_roi` |
| Writer | SER file | — |
| Guider | mount pulses | tap, mount (locked) |
| Mosaic | mount gotos, sequencer | tap, mount, engine |
| Sequencer | start/stop recording | engine |

Camera control changes (`set_control`) are protected by a lock in each driver.
Stopping always happens in this order: controllers, then recording (the file is
closed cleanly), then the stream, then the camera.

---

## 17. Testing

* `pytest` runs headless against the simulators:
  * SER round trip and header layout (178 bytes, ColorID, trailer).
  * Bayer pattern handling for odd ROI positions, and debayer channel order.
  * Focus metric peaks at best focus in SimCamera.
  * Auto exposure converges.
  * ADC vector sign and size match the injected dispersion.
  * Donut analysis recovers the injected collimation offset.
  * OnStep driver ↔ fake OnStep server (coordinate parsing, goto, pulses).
  * Guider calibration recovers the sim camera angle, and the closed loop holds
    a drifting target within the deadband.
  * Mosaic planner tile count and coverage. The executor registers tiles within
    tolerance on the sim Moon.
  * Sequencer: limits and repeat timing.
* Hardware smoke test: `python -m planetary_imager.tools.zwo_probe` lists the
  cameras and controls and grabs 100 frames.

## 18. Milestones

1. Core + simulators + SER + engine + basic GUI.
2. ZWO driver (needs testing on real hardware).
3. Auto exposure, sequencer, stabiliser and ROI keeper.
4. Focus and ADC helpers.
5. OnStep + guider + lock-on.
6. Moon mosaic.
7. Collimation tools.
