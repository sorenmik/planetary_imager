# Changelog

What is new in each release, newest first. Downloads: [GitHub releases](https://github.com/sorenmik/planetary_imager/releases).

Versions are `major.minor.patch` ([semantic versioning](https://semver.org)): a new minor version adds
features, a new patch version only fixes bugs. Before 1.0.0 settings and file formats may still change
between minor versions. The program shows its version in the window title and on the Setup tab, writes it
into every recording's `.txt` file, and (if allowed on the Setup tab) tells you when a newer one is out.

## 0.1.0 — unreleased

The first release.

- **Capture**: ZWO ASI cameras, SER recording (raw Bayer or debayered), WinJUPOS file names, region of
  interest and binning, sequences (N frames or T seconds, repeated every X minutes).
- **Auto exposure** made for planets: short exposures, then just enough gain.
- **Keeping the object centred**: software crop, moving the region of interest on the sensor, and mount
  lock-on (planet disk or the Moon's surface), with field rotation and meridian flips handled.
- **Focus, ADC and collimation helpers**: live sharpness meter with memory, blue–red dispersion arrow,
  defocused-star donut, in-focus star and planet-limb collimation with learned screws.
- **The Moon**: lunar plate solving against NASA maps, live feature names on the video, click a spot to
  centre it, Go to a feature by name.
- **Moon mosaics** fitted to the sunlit Moon, with automatic slews and tiles placed by matching lunar
  features.
- **OnStep / OnStepX mounts** over USB or WiFi.
- **Object view**: pick the Sun, the Moon or a planet on the Capture tab and a corner of the live view
  shows it as it looks now (phase, axis, Jupiter's Great Red Spot and moons, Saturn's rings, Mars'
  markings, today's sunspots from NASA SDO with NOAA's numbers), turned and mirrored like the camera's
  image, with its rotation axis and direction, and facts: size, altitude, central meridian, moon events,
  and the longest capture before rotation smears detail (with a quiet warning when a capture is longer).
  Jupiter's Great Red Spot longitude is updated once a day from IMCCE's JGRS service (JUPOS), with
  Sky & Telescope as the fallback.
- **Clipping**: over-exposed areas are striped in the live view (Capture → Display → Clipping), and the
  histogram says how many pixels are clipped.
- **Measuring the real image scale** (Setup → Image scale → Measure): from the size of a planet's, the
  Sun's or the whole Moon's disk against its size tonight, or by plate solving a part of the Moon at many
  scales; then one click sets the Barlow factor that gives it. The Moon tab suggests it when the solves
  keep failing, and the simulator can make its Barlow wrong on purpose to practise.
- **Simulator** for everything: camera, mount (also as a fake OnStep device), seeing, focus, dispersion,
  collimation, and the Sun, the Moon and all the planets as they look at any date and time.
- **Update check**: once a day the program asks GitHub whether a newer version is out (can be turned off).
