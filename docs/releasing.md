# Build and release

For the maintainer: how a new version is built, checked and published.

```bash
scripts/make_executable.sh             # PyInstaller build for this OS -> dist/planetary-imager-<ver>-<os>-<arch>.zip|.tar.gz
scripts/make_release.sh 0.2.0          # set version, test, tag v0.2.0, push; GitHub builds a draft release
scripts/make_release.sh 0.2.0 --upload-only   # by hand: build here, add it to the draft (needs gh)
```

The version lives in one place, `__version__` in `src/planetary_imager/__init__.py`. From there it
reaches the window title, the Setup tab, each recording's `.txt` file, the archive and folder names, the
Windows file properties of `planetary-imager.exe` and the git tag `v<version>`. To release:

1. Write what is new under `## 0.2.0 — unreleased` in [CHANGELOG.md](../CHANGELOG.md) and add a row
   `| 0.2.0 | unreleased | … |` to the [Releases](../README.md#releases) table in the README.
2. `scripts/make_release.sh 0.2.0`: sets the version, runs the tests, puts today's date in both places,
   commits, tags `v0.2.0` and pushes.
3. The tag starts [GitHub Actions](https://github.com/sorenmik/planetary_imager/actions), which tests and
   builds on Windows, Linux x64 and Linux ARM64 and puts the three archives in a **draft** release, with the changelog section as
   its text. Only people with write access to the repository see a draft.
4. Try the archives from the draft on the
   [releases page](https://github.com/sorenmik/planetary_imager/releases), then press *Edit* and *Publish
   release*. Nothing publishes it for you. Running copies of the program then find it with their daily
   update check.

**Betas.** Everything before 1.0.0 is a beta: the program and the release's title say so by themselves. Give
each one the next number: 0.1.0, then 0.1.1 for fixes or 0.2.0 for new features. Never publish the same number
twice: testers are told about a new version only when its number is higher. It does not matter whether *Set as a
pre-release* is ticked on GitHub; betas are offered either way.

If the draft is no good, delete it and its tag (`git push --delete origin v0.2.0 && git tag -d v0.2.0`), fix
the problem and run step 2 again. After publishing, fix it in a new version instead.

To try the builds without a release: *Actions → Release → Run workflow*; the archives are at the bottom of
the run's page for 7 days, the same files as in a release (not inside another zip).

The build also makes the Moon maps (21 MB, from 115 MB downloaded from NASA; `scripts/make_moon_maps.py`), on GitHub
in a job of their own. The tests there use them too. If NASA's server does not answer, run that job again.

PyInstaller cannot cross-compile, so each archive is built on its own system. A Linux archive needs
a system at least as new as the one it was built on: the x64 one is built on Ubuntu 22.04 (glibc 2.35), the
ARM64 one on Ubuntu 24.04 (glibc 2.39), because current PySide6 packages for ARM need that. The ARM64 one is
for any 64-bit ARM computer, not only the Raspberry Pi; there is no 32-bit one. Without GitHub Actions: on each system,
`git checkout v0.2.0 && scripts/make_release.sh 0.2.0 --upload-only`. The included camera libraries (those
in the manifest) for that platform go into each, with their licences.

**A Windows without Microsoft's C++ runtime.** Most developers' computers (and GitHub's) have it installed, so a
missing file does not show there. `scripts/check_windows_dlls.py` reads what every `.exe`, `.dll` and `.pyd` in the
build needs, and stops the build when that is neither in it nor part of Windows itself. The other way round,
PyInstaller only searches Python's folders and Windows' own, so that no copy from another program on the
building computer gets in (GitHub's has a MySQL server with an OpenSSL).

**Licences.** `scripts/third_party_notices.py` writes the download's `THIRD-PARTY-NOTICES.txt`: it goes through
everything PyInstaller put into the build, finds the package each file came from and adds its licence texts. The
build stops when something has none, comes from an unknown place, or is a part of Qt that is only free under the
GPL. The texts that the packages leave out (Qt's LGPL and its third-party notices, Python's OpenSSL and others,
pySerial) are in `packaging/licences/`: when the build warns that they are for another version of Qt, run
`python scripts/update_licences.py` and commit the result.

The README's screenshots and animations are made by the program itself, with the simulator:
`python tools/docs/make_media.py` ([tools/docs](../tools/docs/make_media.py)). Take them again when the window's layout
has changed (`make_media.py focus adc` makes only these two), and look at each one before you commit it.
