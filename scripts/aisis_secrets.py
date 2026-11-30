#!/usr/bin/env python3
"""One-command runtime secrets: `aisis_secrets.py init` (or `set KEY [VALUE]`).

Writes the env files under ~/.config/aisis with mode 0600 (atomic replace, other lines untouched) and restarts only the
running user services that read the changed key. Values are never printed.

  init                 generate AISIS_ADAPTER_TOKEN when missing; set AISIS_DASHBOARD_ALLOWED to this host's LAN /24 when missing
  set KEY [VALUE]      also `set KEY=VALUE`; KEY alone: AISIS_ADAPTER_TOKEN is (re)generated, any other value is read from stdin
  activate             restart the adapter, STT gateway and PM bridge so they enforce the token (see below)
  --no-restart         write only (before init/set)

The adapter enforces the token as soon as it restarts, but the speaker container sends it only after a blue/green deploy
recreated it. So a token written by init/set is activated by `activate`, or at once when `docker inspect` already shows every running
speaker container carrying it; until then the adapter keeps running unchanged. Prefer `set KEY` with the value on stdin to
`set KEY=VALUE` for secrets (argv is visible to other processes).

A key is only written when this checkout's code already honours it (the adapter token needs the blue/green compose file to
forward it to the speaker container, the dashboard allow-list needs the dashboard to enforce it): otherwise enabling it would
lock the speaker out, or promise protection nothing gives. Such a key is skipped by `init` and refused by `set` (exit 3).
Environment: AISIS_REPO (checkout to inspect, default this one), AISIS_CONFIG_DIR (default ~/.config/aisis), AISIS_SYSTEMCTL (default `systemctl --user`, for tests).
"""
import argparse
import getpass
import ipaddress
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

RUNTIME_UNITS = ["aisis-station-adapter.service", "aisis-station-stt.service", "aisis-station-pm.service"]
DASHBOARD = ("ha-dashboard.env", ["aisis-dashboard.service"])
RUNTIME = ("runtime.env", RUNTIME_UNITS)
# key -> (env file, units that read it). Keys not listed live in runtime.env (HA connection keys are set through the dashboard, not here).
ROUTES = {
    "AISIS_ADAPTER_TOKEN": RUNTIME,
    "AISIS_DASHBOARD_ALLOWED": DASHBOARD,
    "AISIS_DASHBOARD_PORT": DASHBOARD,
}
# key -> file (relative to the checkout) whose text must name the key: proof that the code reads/forwards it
READERS = {
    "AISIS_ADAPTER_TOKEN": "services/yandex-station/bluegreen/compose.bluegreen.yaml",
    "AISIS_DASHBOARD_ALLOWED": "services/yandex-station/code/dashboard.py",
}
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
UNSAFE_VALUE = re.compile(r"[\\'\"$\s\0]")  # systemd, compose --env-file and the shell read these differently


def route(key: str) -> tuple[str, list[str]]:
    return ROUTES.get(key, RUNTIME)


def honoured(key: str) -> bool:
    reader = READERS.get(key)
    if reader is None:
        return True
    repo = Path(os.environ.get("AISIS_REPO") or Path(__file__).resolve().parent.parent)
    path = repo / reader
    return path.exists() and key in path.read_text()


def config_dir() -> Path:
    return Path(os.environ.get("AISIS_CONFIG_DIR") or Path.home() / ".config" / "aisis")


def read_env(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def read_value(text: str, key: str) -> str | None:
    found = None
    for line in text.splitlines():
        m = re.match(rf"^\s*{re.escape(key)}=(.*)$", line)
        if m:
            found = m.group(1).strip()
    return found


def with_value(text: str, key: str, value: str) -> str:
    """Drop every assignment of KEY and append one."""
    lines = [l for l in text.splitlines() if not re.match(rf"^\s*{re.escape(key)}=", l)]
    lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def check_pair(key: str, value: str) -> None:
    if not KEY_RE.match(key):
        raise ValueError("bad key name")
    if not value or UNSAFE_VALUE.search(value):
        raise ValueError(f"{key}: value is empty or has a backslash, quote, dollar sign or whitespace")


def set_key(directory: Path, key: str, value: str) -> bool:
    """Write KEY; True when the stored value changed."""
    path = directory / route(key)[0]
    old = read_env(path)
    if read_value(old, key) == value:
        if (path.stat().st_mode & 0o777) != 0o600:
            os.chmod(path, 0o600)
        return False
    write_private(path, with_value(old, key, value))
    return True


def restart(units: list[str]) -> None:
    ctl = shlex.split(os.environ.get("AISIS_SYSTEMCTL") or "systemctl --user")
    for unit in units:
        if subprocess.run(ctl + ["is-active", "--quiet", unit]).returncode == 0:
            subprocess.run(ctl + ["restart", unit], check=True)
            print(f"restarted {unit}")


def container_envs(docker: list[str]) -> list[list[str]]:
    """Environment lines of every running quasar container (all prod colors)."""
    ids = subprocess.run(docker + ["ps", "--filter", "name=aisis-quasar-prod", "--format", "{{.ID}}"], capture_output=True, text=True, timeout=30).stdout.split()
    return [subprocess.run(docker + ["inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", cid], capture_output=True, text=True, timeout=30).stdout.splitlines()
            for cid in ids]


def token_reaches_speaker(directory: Path) -> bool:
    """The adapter may enforce the token only once every running speaker container sends it (an adapter without a token ignores the header)."""
    token = read_value(read_env(directory / RUNTIME[0]), "AISIS_ADAPTER_TOKEN")
    docker = shlex.split(os.environ.get("AISIS_DOCKER") or "docker")
    try:
        envs = container_envs(docker)
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(token) and bool(envs) and all(f"AISIS_ADAPTER_TOKEN={token}" in env for env in envs)


def lan_cidr() -> str | None:
    try:
        out = subprocess.run(["ip", "-4", "route", "get", "1.1.1.1"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\bsrc (\d+\.\d+\.\d+\.\d+)", out)
    if not m or not ipaddress.ip_address(m.group(1)).is_private:
        return None
    return str(ipaddress.ip_network(f"{m.group(1)}/24", strict=False))


def apply(directory: Path, items: dict[str, str], do_restart: bool) -> None:
    units: list[str] = []
    for key, value in items.items():
        check_pair(key, value)
        if set_key(directory, key, value):
            print(f"set {key} in {route(key)[0]}")
            units += [u for u in route(key)[1] if u not in units]
        else:
            print(f"{key} already set")
    # Any restart of the adapter, STT gateway or PM bridge makes them enforce the token in runtime.env, whichever key changed.
    pending = read_value(read_env(directory / RUNTIME[0]), "AISIS_ADAPTER_TOKEN") and not token_reaches_speaker(directory)
    if do_restart and pending and any(u in RUNTIME_UNITS for u in units):
        print("the adapter keeps running unchanged: the token in runtime.env is not carried by every speaker container yet;"
              " deploy (blue/green), then run `aisis_secrets.py activate`")
        units = [u for u in units if u not in RUNTIME_UNITS]
    if do_restart:
        restart(units)


def init_items(directory: Path) -> dict[str, str]:
    items: dict[str, str] = {}
    wanted = {
        "AISIS_ADAPTER_TOKEN": lambda: secrets.token_urlsafe(32),
        "AISIS_DASHBOARD_ALLOWED": lan_cidr,
    }
    for key, make in wanted.items():
        if read_value(read_env(directory / route(key)[0]), key):
            continue
        if not honoured(key):
            print(f"{key} skipped: this checkout's code does not read it yet")
            continue
        value = make()
        if value:
            items[key] = value
    return items


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-restart", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("activate")
    s = sub.add_parser("set")
    s.add_argument("key")
    s.add_argument("value", nargs="?")
    args = ap.parse_args(argv)
    directory = config_dir()
    if args.cmd == "activate":
        if not token_reaches_speaker(directory):
            print("the running speaker container does not carry the current AISIS_ADAPTER_TOKEN yet: deploy first", file=sys.stderr)
            return 3
        restart(RUNTIME_UNITS)
        return 0
    if args.cmd == "init":
        items = init_items(directory)
    else:
        key, value = args.key, args.value
        if "=" in key:
            if value is not None:
                ap.error("give KEY=VALUE or KEY VALUE, not both")
            key, value = key.split("=", 1)
        if not KEY_RE.match(key):
            ap.error("bad key name")
        if not honoured(key):
            print(f"{key} refused: this checkout's code does not read it yet", file=sys.stderr)
            return 3
        if value is None:
            if key == "AISIS_ADAPTER_TOKEN":
                value = secrets.token_urlsafe(32)
            else:
                value = getpass.getpass(f"{key}: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
        items = {key: value}
    try:
        apply(directory, items, not args.no_restart)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
