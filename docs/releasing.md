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
   builds on Windows and Linux and puts both archives in a **draft** release, with the changelog section as
   its text. Only people with write access to the repository see a draft.
4. Try both archives from the draft on the
   [releases page](https://github.com/sorenmik/planetary_imager/releases), then press *Edit* and *Publish
   release*. Nothing publishes it for you. Running copies of the program then find it with their daily
   update check.

If the draft is no good, delete it and its tag (`git push --delete origin v0.2.0 && git tag -d v0.2.0`), fix
the problem and run step 2 again. After publishing, fix it in a new version instead.

To try the builds without a release: *Actions → Release → Run workflow*; the archives are at the bottom of
the run's page for 7 days.

PyInstaller cannot cross-compile, so each archive is built on its own system. The Linux one is built on
Ubuntu 22.04 and needs a system at least as new (glibc 2.35). Without GitHub Actions: on each system,
`git checkout v0.2.0 && scripts/make_release.sh 0.2.0 --upload-only`. The included camera libraries (those
in the manifest: ZWO) for that platform go into both, with their licences.

The README's screenshots and animations are made by the program itself, with the simulator:
`python tools/docs/make_media.py` ([tools/docs](../tools/docs/make_media.py)).
