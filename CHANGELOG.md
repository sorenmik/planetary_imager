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
- **Simulator** for everything: camera, mount (also as a fake OnStep device), seeing, focus, dispersion,
  collimation, the real Moon for any date.
- **Update check**: once a day the program asks GitHub whether a newer version is out (can be turned off).
