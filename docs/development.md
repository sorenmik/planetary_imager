# Install from the source code

**This page is for developers, and others who want to do more than just use the program**, such as changing it
or trying the newest code. To just use it, [download it](../README.md#download): nothing on this page is needed.

## Install

You need Python 3.11 or newer.

```bash
uv venv && uv pip install -e ".[gui,dev]"      # or: python -m venv .venv && pip install -e ".[gui,dev]"
```

## Camera libraries

The libraries of the makers whose licence or written permission allows it come with the app: ZWO, Player One,
SVBONY, ToupTek and MallinCam. They are not in this repository: `python scripts/fetch_sdks.py` downloads the
pinned versions from [planetary_imager_sdks](https://github.com/sorenmik/planetary_imager_sdks) and checks them
(`scripts/run.sh` and the build do it for you). Each maker's licence is in
`src/planetary_imager/sdk/<maker>/` and in the release archive's `THIRD-PARTY-NOTICES.txt`.

On Linux, to use a ZWO camera without root, install its udev rules once, then reconnect the camera:
`sudo install src/planetary_imager/sdk/zwo/linux-x64/*.rules /etc/udev/rules.d/`.

## Run

```bash
scripts/run.sh                   # asks: simulation or hardware (creates .venv on first run)
scripts/run.sh sim               # straight into the simulator
scripts/run.sh hardware          # the first real camera, the last real mount preselected
```

or directly:

```bash
planetary-imager --sim           # simulated camera and mount, connected
planetary-imager --hardware      # connects the first real camera
planetary-imager                 # connect devices yourself
planetary-imager --camera-probe zwo   # test a camera (zwo, playerone, qhy, altaircam …): frame rates,
                                      # 16-bit data, ROI moves; see docs/hardware-testing.md
planetary-imager --fake-mount onstep 9999   # a simulated mount controller for other software (also zwo,
                                             # meade, celestron, skywatcher, ioptron, alpaca, indi)
pytest                           # all tests run against the simulators
```

How the program works: [design.md](design.md). Building and releasing: [releasing.md](releasing.md).
