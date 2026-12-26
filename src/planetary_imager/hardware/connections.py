"""The kinds of mount the app can drive, what each needs to be reached (port, address, driver...), and making the
Mount for a choice. The GUI's mount list, the connection window and "Find my mount" all work from here.

Settings: ``mount_choice`` is the kind's name (KINDS), ``mount_params[kind]`` that kind's own settings, and
``mount_recent`` the kinds set up or used, most recent first (the toolbar's list shows them).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field

from .mount import Mount, MountError

SIM_PROTOCOLS = ("Direct", "OnStep", "ZWO AM", "Meade / LX200", "Celestron", "Sky-Watcher", "iOptron", "Alpaca",
                 "INDI")


@dataclass(frozen=True)
class Kind:
    name: str
    #: how it can be reached: "serial", "tcp", "udp" (the choice is the "link" parameter); empty for the others
    links: tuple[str, ...] = ()
    defaults: dict = field(default_factory=dict)
    blurb: str = ""
    windows_only: bool = False

    def params(self, saved: dict | None) -> dict:
        """The defaults with the saved values on top (unknown keys dropped, types kept)."""
        out = dict(self.defaults)
        for k, v in (saved or {}).items():
            if k in out:
                try:
                    out[k] = type(out[k])(v) if out[k] is not None else v
                except (TypeError, ValueError):
                    pass
        return out


KINDS: dict[str, Kind] = {k.name: k for k in [
    Kind("None", blurb="No mount: the app only uses the camera."),
    Kind("Simulator", defaults={"protocol": "Direct"},
         blurb="A simulated mount that moves the simulated sky (needs the simulated camera). Its protocol runs "
               "it through one of the real drivers, to try them without hardware."),
    Kind("OnStep", ("serial", "tcp"),
         {"link": "serial", "port": "", "baud": 9600, "host": "192.168.0.1", "tcp_port": 9999},
         "OnStep / OnStepX controllers: USB, or WiFi (its own network: 192.168.0.1, port 9999)."),
    Kind("ZWO AM", ("serial", "tcp"),
         {"link": "serial", "port": "", "baud": 9600, "host": "192.168.4.1", "tcp_port": 4030},
         "ZWO AM3 / AM5 / AM7: USB, or the mount's WiFi (192.168.4.1, port 4030)."),
    Kind("Meade / LX200", ("serial", "tcp"),
         {"link": "serial", "port": "", "baud": 9600, "host": "", "tcp_port": 4030},
         "Meade LX200 / Autostar and other LX200-compatible controllers (USB/serial, or a serial-to-WiFi "
         "adapter)."),
    Kind("Celestron", ("serial", "tcp"),
         {"link": "serial", "port": "", "baud": 9600, "host": "", "tcp_port": 2000},
         "Celestron mounts through the hand controller's USB or serial port (NexStar, NexStar+, StarSense). "
         "Celestron's WiFi and CPWI are not supported here: use ASCOM for those."),
    Kind("Sky-Watcher", ("serial", "udp"),
         {"link": "serial", "port": "", "baud": 0, "host": "192.168.4.1", "udp_port": 11880},
         "Sky-Watcher equatorial mounts (EQ3 to EQ8, HEQ5, AZ-EQ5/6, Star Adventurer GTi) and alt-az mounts (AZ-GTi, "
         "Virtuoso, the GoTo Dobsons), as the Type on the Mount tab says: the mount's USB port or an EQDIR cable, a hand "
         "controller in PC-direct mode, or WiFi (192.168.4.1; the SynScan app on this PC: 127.0.0.1)."),
    Kind("iOptron", ("serial", "tcp"),
         {"link": "serial", "port": "", "baud": 115200, "host": "10.10.100.254", "tcp_port": 8899},
         "iOptron CEM26, GEM28, CEM40, GEM45, CEM70, CEM120: USB, or WiFi (10.10.100.254, port 8899)."),
    Kind("ASCOM", (), {"prog_id": ""},
         "Any mount with an ASCOM driver (Windows). Needs the ASCOM Platform and the mount's driver.",
         windows_only=True),
    Kind("Alpaca", (), {"host": "127.0.0.1", "port": 11111, "device": 0},
         "ASCOM Alpaca: a mount (or a program) that serves the ASCOM interface over the network."),
    Kind("INDI", (), {"host": "localhost", "port": 7624, "device": "", "driver": "", "device_port": ""},
         "Any mount with an INDI driver: on this computer (the app starts INDI with the chosen driver) or on "
         "another one (a Raspberry Pi, a StellarMate...)."),
]}

#: the old names of mount_choice (before the connection window), and what they are now
LEGACY_CHOICES = {
    "Simulator via OnStep protocol (TCP)": ("Simulator", {"protocol": "OnStep"}),
    "OnStep (USB serial)": ("OnStep", {"link": "serial"}),
    "OnStep (WiFi/TCP)": ("OnStep", {"link": "tcp"}),
}


def kind_names() -> list[str]:
    return [k for k, v in KINDS.items() if not v.windows_only or sys.platform == "win32"]


def migrate(settings) -> None:
    """Bring older settings to the kinds (mount_choice, mount_params, guide_cal_mount)."""
    params = dict(getattr(settings, "mount_params", None) or {})
    choice = settings.mount_choice
    if choice in LEGACY_CHOICES:
        kind, extra = LEGACY_CHOICES[choice]
        p = dict(params.get(kind) or {})
        if kind == "OnStep" and "port" not in p:  # the old OnStep fields
            p.update(port=settings.onstep_port, baud=int(settings.onstep_baud), host=settings.onstep_host,
                     tcp_port=int(settings.onstep_tcp_port))
        p.update(extra)
        params[kind] = p
        settings.mount_choice = kind
    elif choice not in KINDS:
        settings.mount_choice = "None"
    if "OnStep" not in params and settings.onstep_port != "COM3":  # someone had set the old fields up
        params["OnStep"] = {"port": settings.onstep_port, "baud": int(settings.onstep_baud),
                            "host": settings.onstep_host, "tcp_port": int(settings.onstep_tcp_port)}
    settings.mount_params = params
    cal = getattr(settings, "guide_cal_mount", "")
    if cal in LEGACY_CHOICES:
        settings.guide_cal_mount = LEGACY_CHOICES[cal][0]


def params_for(settings, kind: str) -> dict:
    return KINDS[kind].params((settings.mount_params or {}).get(kind))


def describe(kind: str, p: dict) -> str:
    """One line for the toolbar's tooltip and the log: where the mount is reached."""
    if kind == "Simulator":
        return f"Simulator ({p['protocol']})"
    k = KINDS.get(kind)
    if k is None or kind == "None":
        return kind
    link = p.get("link")
    if link == "serial":
        baud = p.get("baud") or "auto"
        return f"{kind}, USB/serial {p.get('port') or '(no port chosen)'} at {baud}"
    if link == "tcp":
        return f"{kind}, network {p.get('host')}:{p.get('tcp_port')}"
    if link == "udp":
        return f"{kind}, WiFi {p.get('host')}:{p.get('udp_port')} (UDP)"
    if kind == "ASCOM":
        return f"ASCOM {p.get('prog_id') or '(no driver chosen)'}"
    if kind == "Alpaca":
        return f"Alpaca {p.get('host')}:{p.get('port')} device {p.get('device')}"
    if kind == "INDI":
        where = f"{p.get('host')}:{p.get('port')}"
        return f"INDI {p.get('device') or p.get('driver') or 'mount'} on {where}"
    return kind


def is_set_up(kind: str, p: dict) -> bool:
    """Has this kind what it needs to be reached (a port, an address, a driver)?"""
    if kind in ("None", "Simulator"):
        return True
    link = p.get("link")
    if link == "serial":
        return bool(p.get("port"))
    if link in ("tcp", "udp"):
        return bool(p.get("host"))
    if kind == "ASCOM":
        return bool(p.get("prog_id"))
    return kind in KINDS


def short_label(kind: str, p: dict) -> str:
    """The mount as the toolbar's list shows it: the kind and where it is ("OnStep · COM5")."""
    if kind == "None":
        return "None"
    if kind == "Simulator":
        proto = p.get("protocol", "Direct")
        return "Simulator" if proto == "Direct" else f"Simulator ({proto} protocol)"
    if not is_set_up(kind, p):
        return f"{kind} · not set up"
    link = p.get("link")
    if link == "serial":
        return f"{kind} · {p['port']}"
    if link == "tcp":
        return f"{kind} · {p['host']}:{p.get('tcp_port')}"
    if link == "udp":
        return f"{kind} · {p['host']}"
    if kind == "ASCOM":
        return f"ASCOM · {p['prog_id']}"
    if kind == "Alpaca":
        dev = int(p.get("device") or 0)
        return f"Alpaca · {p.get('host')}:{p.get('port')}" + (f" #{dev}" if dev else "")
    if kind == "INDI":
        what = p.get("device") or p.get("driver") or "mount"
        return f"INDI · {what} on {p.get('host')}"
    return kind


def make_mount(kind: str, p: dict, *, guide_rate: float = 0.5, latitude: float = 56.0, longitude: float = 10.0,
               sky=None, mount_type: str = "eq"):
    """(mount, fake_server or None), not yet connected. Raises MountError when the settings are incomplete.
    mount_type: the Mount tab's Type, for the mounts that cannot tell how they are set up (Mount.driven_as_type)."""
    if kind == "None":
        raise MountError("choose a mount")
    if kind == "Simulator":
        return _make_simulated(p.get("protocol", "Direct"), sky, guide_rate)
    link = p.get("link")
    if link == "serial" and not p.get("port"):
        raise MountError(f"choose the {kind} mount's port (⚙ next to the mount list, or Find my mount)")
    if link in ("tcp", "udp") and not p.get("host"):
        raise MountError(f"enter the {kind} mount's network address (⚙ next to the mount list)")
    if kind in ("OnStep", "ZWO AM", "Meade / LX200", "iOptron", "Celestron"):
        cls = _lx200_class(kind)
        if link == "serial":
            return cls.serial(p["port"], int(p["baud"]) or None, guide_rate=guide_rate), None
        return cls.tcp(p["host"], int(p["tcp_port"]), guide_rate=guide_rate), None
    if kind == "Sky-Watcher":
        cls = _skywatcher_class(mount_type)
        kw = dict(guide_rate=guide_rate, latitude=latitude, longitude=longitude)
        if link == "serial":
            return cls.serial(p["port"], int(p["baud"]) or None, **kw), None
        return cls.udp(p["host"], int(p["udp_port"]), **kw), None
    if kind == "ASCOM":
        from .ascom import AscomMount

        return AscomMount(p["prog_id"], guide_rate=guide_rate), None
    if kind == "Alpaca":
        from .alpaca import AlpacaMount

        return AlpacaMount(p["host"], int(p["port"]), int(p["device"]), guide_rate=guide_rate), None
    if kind == "INDI":
        from .indi import IndiMount

        return IndiMount(p["host"], int(p["port"]), p["device"], p["driver"], p["device_port"],
                         guide_rate=guide_rate), None
    raise MountError(f"unknown mount kind {kind!r}")


def _skywatcher_class(mount_type: str):
    if mount_type == "altaz":
        from .synscan_altaz import SkyWatcherAltAzMount

        return SkyWatcherAltAzMount
    from .synscan import SkyWatcherMount

    return SkyWatcherMount


def _lx200_class(kind: str):
    if kind == "OnStep":
        from .onstep import OnStepMount

        return OnStepMount
    if kind == "ZWO AM":
        from .lx200 import ZwoAmMount

        return ZwoAmMount
    if kind == "Meade / LX200":
        from .lx200 import MeadeMount

        return MeadeMount
    if kind == "iOptron":
        from .ioptron import IoptronMount

        return IoptronMount
    from .nexstar import CelestronMount

    return CelestronMount


def _make_simulated(protocol: str, sky, guide_rate: float):
    if sky is None:
        raise MountError("the simulated mount needs the simulated camera (they share one sky)")
    from .sim.mount import SimMount

    sim = SimMount(sky, guide_rate=guide_rate)
    if protocol == "Direct":
        return sim, None
    if protocol in ("OnStep", "ZWO AM", "Meade / LX200"):
        from .sim.onstep_server import FakeLx200Server

        srv = FakeLx200Server(sim, dialect={"OnStep": "onstep", "ZWO AM": "zwo", "Meade / LX200": "meade"}[protocol])
        return _lx200_class(protocol).tcp(srv.host, srv.port, guide_rate=guide_rate), srv.start()
    if protocol == "Celestron":
        from .nexstar import CelestronMount
        from .sim.nexstar_server import FakeNexStarServer

        srv = FakeNexStarServer(sim)
        return CelestronMount.tcp(srv.host, srv.port, guide_rate=guide_rate), srv.start()
    if protocol == "iOptron":
        from .ioptron import IoptronMount
        from .sim.ioptron_server import FakeIoptronServer

        srv = FakeIoptronServer(sim)
        return IoptronMount.tcp(srv.host, srv.port, guide_rate=guide_rate), srv.start()
    if protocol == "Sky-Watcher":
        from .sim.synscan_server import AZ_GTI, FakeSynScanServer

        srv = FakeSynScanServer(sim, altaz=True, **AZ_GTI) if sky.mount_type == "altaz" else FakeSynScanServer(sim)
        m = _skywatcher_class(sky.mount_type).udp(srv.host, srv.port, guide_rate=guide_rate, latitude=sky.latitude,
                                                  longitude=sky.longitude, lst=sky.sidereal_time)
        return m, srv.start()
    if protocol == "Alpaca":
        from .alpaca import AlpacaMount
        from .sim.alpaca_server import FakeAlpacaServer

        srv = FakeAlpacaServer(sim, discovery_port=None)
        return AlpacaMount(srv.host, srv.port, 0, guide_rate=guide_rate), srv.start()
    if protocol == "INDI":
        from .indi import IndiMount
        from .sim.indi_server import FakeIndiServer

        srv = FakeIndiServer(sim)
        return IndiMount(srv.host, srv.port, guide_rate=guide_rate), srv.start()
    raise MountError(f"unknown simulator protocol {protocol!r}")


def connect(mount: Mount, server=None) -> None:
    """Connect, closing the fake server again if that fails."""
    try:
        mount.connect()
    except Exception:
        if server is not None:
            server.close()
        raise
