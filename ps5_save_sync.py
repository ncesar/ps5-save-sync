#!/usr/bin/env python3
"""Keep PS5 save backups on this computer. Never writes to the console.

  ps5_save_sync.py receive   wait for backups sent by Garlic SaveMgr (runs forever)
  ps5_save_sync.py sync      copy missing backups from the console now
  ps5_save_sync.py status    show the newest backup of each game
"""
import ftplib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from pathlib import Path

CONFIG = Path(os.environ.get("PS5_SAVE_SYNC_CONFIG", Path.home() / ".config/ps5-save-sync/config.json"))
DEFAULTS = {
    "host": "",                             # PS5 IP address
    "port": 2121,                           # ftpsrv on the PS5
    "receive_port": 2121,                   # where `receive` listens
    "passive_ports": [30000, 30009],
    "dest": "~/PS5-Saves",
    "keep": 20,                             # newest backups kept per game and format
    "garlic_path": "/data/garlic/backups",  # Garlic SaveMgr "local" target
    "folders": {},                          # extra saves: {"name": "/path/on/ps5"}
}
BACKUP = re.compile(r"(\d{8}-\d{6})_(.+)\.zip")


def load_config():
    config = {**DEFAULTS, **json.loads(CONFIG.read_text())} if CONFIG.exists() else DEFAULTS
    if not config["host"]:
        sys.exit(f'Set your PS5 address in {CONFIG}, for example: {{"host": "192.168.0.10"}}')
    if not isinstance(config["keep"], int) or config["keep"] < 1:
        sys.exit("keep must be 1 or more")
    return config


def walk(ftp, root, rel=""):
    """Return [(relative path, size, date)] for every file under root."""
    lines, files = [], []
    ftp.retrlines(f"LIST {root}/{rel}", lines.append)
    for line in lines:
        parts = line.split(None, 8)
        if len(parts) < 9 or parts[8] in (".", ".."):
            continue
        name = parts[8]
        if "/" in name or "\\" in name:
            raise ValueError(f"unsafe file name from console: {name!r}")
        if line[0] == "d":
            files += walk(ftp, root, f"{rel}{name}/")
        elif line[0] == "-":
            files.append((rel + name, int(parts[4]), " ".join(parts[5:8])))
    return sorted(files)


def download(ftp, remote, local, size):
    local.parent.mkdir(parents=True, exist_ok=True)
    with open(local, "wb") as out:
        ftp.retrbinary(f"RETR {remote}", out.write, blocksize=1 << 18)
    if local.stat().st_size != size:
        raise OSError(f"{remote}: got {local.stat().st_size} of {size} bytes")


def zip_ok(path):
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.testzip() is None
    except OSError:  # a disk problem says nothing about the ZIP
        raise
    except Exception:  # damaged ZIPs raise many different errors
        return False


def arrival(path):
    return path.stat().st_mtime_ns, path.name


def newest(paths, keep, key=None):
    """Split backups into (newest `keep` of each series, the rest). Sorted by name unless key is given."""
    series = {}
    for path in map(Path, paths):
        match = BACKUP.fullmatch(path.name)
        if match:
            series.setdefault((path.parent, match[2]), []).append(path)
    kept, old = [], []
    for group in series.values():
        group.sort(key=key, reverse=True)
        kept += group[:keep]
        old += group[keep:]
    return kept, old


def prune(config, dest):
    # Names come from the console's clock, which can be wrong. Arrival time comes from ours.
    for area in ("garlic", "folders"):
        for old in newest((dest / area).rglob("*.zip"), config["keep"], arrival)[1]:
            old.unlink(missing_ok=True)


def sync_garlic(ftp, config, dest, tmp):
    sizes = {name: size for name, size, _ in walk(ftp, config["garlic_path"])}
    copied = damaged = 0
    for rel in sorted(newest(sizes, config["keep"])[0], key=lambda path: path.name):
        size, target = sizes[rel.as_posix()], dest / rel
        if target.exists() and target.stat().st_size == size:
            continue
        part = tmp / rel.name
        download(ftp, f"{config['garlic_path']}/{rel.as_posix()}", part, size)
        if not zip_ok(part):
            print(f"damaged on the console: {rel}", file=sys.stderr)
            damaged += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part, target)
        print(f"saved {target}")
        copied += 1
    if damaged:
        raise OSError(f"{damaged} damaged ZIPs, {copied} new backups saved")
    return copied


def sync_folder(ftp, name, remote, dest, tmp):
    """Zip a plain folder when it changed. For games that keep saves outside the system."""
    files = walk(ftp, remote)
    if not files:
        return 0
    # ponytail: LIST dates lose the time after ~6 months, which costs one extra backup.
    signature = hashlib.sha256(json.dumps(files).encode()).hexdigest().encode()
    existing = sorted((dest / name).glob("*.zip"))
    if existing and zip_ok(existing[-1]):
        with zipfile.ZipFile(existing[-1]) as archive:
            if archive.comment == signature:
                return 0
    work = tmp / name
    for rel, size, _ in files:
        download(ftp, f"{remote}/{rel}", work / rel, size)
    if walk(ftp, remote) != files:
        print(f"{name}: files are changing, will retry on the next run")
        return 0
    filename = f"{time.strftime('%Y%m%d-%H%M%S')}_{name}.zip"
    with zipfile.ZipFile(tmp / filename, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
        for rel, _, _ in files:
            archive.write(work / rel, rel)
        archive.comment = signature
    (dest / name).mkdir(parents=True, exist_ok=True)
    os.replace(tmp / filename, dest / name / filename)
    print(f"saved {dest / name / filename}")
    return 1


def sync(config, connect=None):
    dest = Path(config["dest"]).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if connect:
            ftp = connect()
        else:
            ftp = ftplib.FTP(timeout=15)
            ftp.connect(config["host"], config["port"])
            ftp.login()
    except OSError as error:
        print(f"PS5 not reachable at {config['host']}:{config['port']} ({error})", file=sys.stderr)
        prune(config, dest)
        return 1
    failed = copied = 0
    jobs = [("Garlic", lambda tmp: sync_garlic(ftp, config, dest / "garlic", tmp))]
    for name, remote in config["folders"].items():
        jobs.append((name, lambda tmp, n=name, r=remote: sync_folder(ftp, n, r.rstrip("/"), dest / "folders", tmp)))
    for name, job in jobs:
        try:
            with tempfile.TemporaryDirectory(prefix=".tmp-", dir=dest) as tmp:
                copied += job(Path(tmp))
        except (*ftplib.all_errors, ValueError, zipfile.BadZipFile) as error:
            print(f"{name} failed: {error}", file=sys.stderr)
            failed = 1
    prune(config, dest)
    print(f"{time.strftime('%F %T')} done: {copied} new")
    return failed


def status(config):
    dest = Path(config["dest"]).expanduser()
    kept, _ = newest([p for a in ("garlic", "folders") for p in (dest / a).rglob("*.zip")], 1, arrival)
    for path in sorted(kept, key=lambda p: p.name, reverse=True):
        stamp, name = BACKUP.fullmatch(path.name).groups()
        when = time.strftime("%Y-%m-%d %H:%M", time.strptime(stamp, "%Y%m%d-%H%M%S"))
        print(f"{when}  {path.stat().st_size / 1e6:8.1f} MB  {name}")
    if not kept:
        print("No backups yet")
    return 0


def receive(config):
    """FTP server that only accepts uploads from the console. Each upload also triggers a sync."""
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import FTPServer

    dest = Path(config["dest"]).expanduser().resolve()  # pyftpdlib reports resolved paths
    for leftover in dest.glob(".tmp-*"):  # from a restart in the middle of a transfer
        shutil.rmtree(leftover)
    incoming = dest / ".tmp-incoming"
    incoming.mkdir(parents=True)
    wake = threading.Event()
    wake.set()  # catch up on start

    def sync_when_needed():
        while wake.wait():
            wake.clear()
            try:
                sync(config)
            except Exception:  # keep listening for the next backup
                traceback.print_exc()

    class Handler(FTPHandler):
        def on_connect(self):
            if self.remote_ip != config["host"]:
                print(f"refused {self.remote_ip}")
                self.close()

        def on_file_received(self, file):
            path = Path(file)
            if BACKUP.fullmatch(path.name) and zip_ok(path):
                target = dest / "garlic" / path.relative_to(incoming)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, target)
                print(f"received {target}")
            else:
                print(f"rejected {path.name}", file=sys.stderr)
                path.unlink()
            wake.set()  # sync also fetches a good copy of a rejected file

        def on_incomplete_file_received(self, file):
            print(f"incomplete {file}", file=sys.stderr)
            Path(file).unlink()
            wake.set()

    # Uploads only: enter and create folders, store files. A file reaches dest/garlic once complete.
    Handler.authorizer = DummyAuthorizer()
    Handler.authorizer.add_anonymous(str(incoming), perm="emw")
    first, last = config["passive_ports"]
    Handler.passive_ports = range(first, last + 1)
    threading.Thread(target=sync_when_needed, daemon=True).start()
    server = FTPServer(("0.0.0.0", config["receive_port"]), Handler)  # IPv4, so remote_ip matches host
    print(f"waiting for backups from {config['host']} on port {config['receive_port']}")
    server.serve_forever()


if __name__ == "__main__":
    commands = {"receive": receive, "sync": sync, "status": status}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    sys.exit(commands[sys.argv[1]](load_config()))
