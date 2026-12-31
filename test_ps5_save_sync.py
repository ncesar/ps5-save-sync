import ftplib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import ps5_save_sync as app

try:
    import pyftpdlib
except ImportError:
    pyftpdlib = None


def make_zip(text):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("save.bin", text)
    return data.getvalue()


class FakeFTP:
    """Read-only console. Any write command would raise AttributeError."""

    def __init__(self, files):
        self.files, self.reads, self.on_read, self.truncate = files, [], None, False
        self.empty = {"/data/garlic/backups"}

    def retrlines(self, command, callback):
        root = command[5:].replace("//", "/").rstrip("/") + "/"
        entries = {}
        for path, data in self.files.items():
            if path.startswith(root):
                name, _, rest = path[len(root):].partition("/")
                entries[name] = None if rest else data
        if not entries and root.rstrip("/") not in self.empty:
            raise ftplib.error_perm("550 missing")
        for name in (".", ".."):
            callback(f"drwxrwxrwx 2 0 0 65536 Dec 31 00:20 {name}")
        for name, data in entries.items():
            kind, size = ("d", 65536) if data is None else ("-", len(data))
            callback(f"{kind}rwxrwxrwx 1 0 0 {size} Dec 31 00:20 {name}")

    def retrbinary(self, command, callback, blocksize=0):
        path = command[5:]
        self.reads.append(path)
        data = self.files[path]
        callback(data[:-1] if self.truncate else data)
        if self.on_read:
            self.on_read()


class SyncTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dest = Path(folder.name)
        self.config = {**app.DEFAULTS, "host": "ps5", "dest": folder.name, "keep": 2}

    def run_sync(self, ftp):
        return app.sync(self.config, lambda: ftp)

    def saved(self):
        return sorted(p.name for p in self.dest.rglob("*.zip"))

    def garlic(self, *stamps, kind="enc"):
        return {f"/data/garlic/backups/PPSA01547/u1/{s}_PPSA01547_u1_{kind}.zip": make_zip(s) for s in stamps}

    def test_copies_newest_once_and_keeps_formats_apart(self):
        ftp = FakeFTP({**self.garlic("20260101-000000", "20260102-000000", "20260103-000000"),
                       **self.garlic("20260101-000000", kind="dec")})
        self.assertEqual(self.run_sync(ftp), 0)
        expected = ["20260101-000000_PPSA01547_u1_dec.zip", "20260102-000000_PPSA01547_u1_enc.zip",
                    "20260103-000000_PPSA01547_u1_enc.zip"]
        self.assertEqual(self.saved(), expected)
        ftp.reads.clear()
        self.run_sync(ftp)
        self.assertEqual(ftp.reads, [])

    def test_prunes_old_but_keeps_backups_gone_from_console(self):
        self.run_sync(FakeFTP(self.garlic("20260101-000000", "20260102-000000")))
        self.run_sync(FakeFTP({}))
        self.assertEqual(len(self.saved()), 2)
        self.run_sync(FakeFTP(self.garlic("20260103-000000")))
        self.assertEqual([n[:8] for n in self.saved()], ["20260102", "20260103"])

    def test_rejects_incomplete_and_damaged_files(self):
        ftp = FakeFTP(self.garlic("20260101-000000"))
        ftp.truncate = True
        self.assertEqual(self.run_sync(ftp), 1)
        path = next(iter(ftp.files))
        bad = FakeFTP({path: b"not a zip"})
        self.assertEqual(self.run_sync(bad), 1)
        self.assertEqual(self.saved(), [])

    def test_folder_backup_only_when_changed_and_stable(self):
        self.config["folders"] = {"MaxPayne3": "/game/saves/"}
        ftp = FakeFTP({"/game/saves/a/slot1": b"one"})
        self.run_sync(ftp)
        self.assertEqual(len(self.saved()), 1)
        with zipfile.ZipFile(next(self.dest.rglob("*.zip"))) as archive:
            self.assertEqual(archive.read("a/slot1"), b"one")
        self.run_sync(ftp)
        self.assertEqual(len(self.saved()), 1)
        ftp.files["/game/saves/a/slot1"] = b"two!"
        ftp.on_read = lambda: ftp.files.update({"/game/saves/a/slot2": b"x"})
        self.run_sync(ftp)
        self.assertEqual(len(self.saved()), 1)

    def test_wrong_console_clock_does_not_delete_the_new_backup(self):
        self.run_sync(FakeFTP(self.garlic("20260101-000000", "20260102-000000")))
        self.run_sync(FakeFTP(self.garlic("20200101-000000")))
        self.assertEqual([n[:8] for n in self.saved()], ["20200101", "20260102"])

    def test_one_damaged_zip_does_not_block_the_others(self):
        bad = {"/data/garlic/backups/PPSA00001/u1/20260101-000000_PPSA00001_u1_enc.zip": b"broken"}
        self.assertEqual(self.run_sync(FakeFTP({**bad, **self.garlic("20260101-000000")})), 1)
        self.assertEqual(self.saved(), ["20260101-000000_PPSA01547_u1_enc.zip"])

    def test_missing_folder_is_reported(self):
        self.config["folders"] = {"Typo": "/game/svaes"}
        self.assertEqual(self.run_sync(FakeFTP(self.garlic("20260101-000000"))), 1)

    def test_unreadable_folder_backup_is_replaced(self):
        self.config["folders"] = {"MaxPayne3": "/game/saves"}
        broken = self.dest / "folders/MaxPayne3/20250101-000000_MaxPayne3.zip"
        broken.parent.mkdir(parents=True)
        broken.write_bytes(b"")
        self.run_sync(FakeFTP({"/game/saves/slot1": b"one"}))
        self.assertEqual(len(self.saved()), 2)

    def test_offline_console_still_prunes(self):
        self.run_sync(FakeFTP(self.garlic("20260101-000000", "20260102-000000")))
        self.config["keep"] = 1

        def offline():
            raise OSError("no route")
        self.assertEqual(app.sync(self.config, offline), 1)
        self.assertEqual([n[:8] for n in self.saved()], ["20260102"])

    def test_corrupt_compressed_zip_is_not_ok(self):
        path = self.dest / "x.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("a", os.urandom(50) * 100)
        data = bytearray(path.read_bytes())
        data[31:60] = b"\xff" * 29
        path.write_bytes(data)
        self.assertFalse(app.zip_ok(path))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(pyftpdlib, "pyftpdlib is not installed")
class ReceiveTest(unittest.TestCase):
    def start(self, host):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "garlic"
        leftover = Path(folder.name) / ".tmp-old"
        leftover.mkdir()
        (leftover / "partial.zip").write_bytes(b"x")
        port = free_port()
        # The console's own FTP server is offline here, so sync() returns early.
        config = {**app.DEFAULTS, "host": host, "port": free_port(), "dest": folder.name, "receive_port": port}
        path = Path(folder.name) / "config.json"
        path.write_text(json.dumps(config))
        server = subprocess.Popen([sys.executable, app.__file__, "receive"], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, env={**os.environ, "PS5_SAVE_SYNC_CONFIG": str(path)})
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        for _ in range(100):
            try:
                ftp = ftplib.FTP(timeout=5)
                ftp.connect("127.0.0.1", port)
                self.addCleanup(ftp.close)
                return ftp
            except ConnectionRefusedError:
                time.sleep(0.05)
        self.fail("server did not start")

    def files(self):
        time.sleep(0.3)
        return [p.name for p in self.root.rglob("*") if p.is_file()]

    def test_stores_good_backups_only(self):
        ftp = self.start("127.0.0.1")
        ftp.login("anonymous", "anonymous")
        for folder in ("PPSA01547", "u1"):  # same steps as Garlic
            ftp.mkd(folder)
            ftp.cwd(folder)
        good = "20260101-000000_PPSA01547_u1_enc.zip"
        ftp.storbinary(f"STOR {good}", io.BytesIO(make_zip("a")))
        ftp.storbinary("STOR 20260102-000000_PPSA01547_u1_enc.zip", io.BytesIO(b"broken"))
        ftp.storbinary("STOR notes.txt", io.BytesIO(b"x"))
        self.assertEqual(self.files(), [good])
        self.assertEqual([p.name for p in self.root.parent.glob(".tmp-*")], [".tmp-incoming"])
        for command in (f"DELE {good}", f"RNFR {good}", f"SIZE ../../../{good}"):
            with self.assertRaises(ftplib.error_perm):
                ftp.sendcmd(command)
        with self.assertRaises(ftplib.error_perm):
            ftp.retrbinary(f"RETR {good}", lambda data: None)

    def test_cut_upload_keeps_the_good_copy_and_hides_the_partial(self):
        ftp = self.start("127.0.0.1")
        ftp.login("anonymous", "anonymous")
        name = "20260101-000000_PPSA01547_u1_enc.zip"
        good = make_zip("a")
        ftp.storbinary(f"STOR {name}", io.BytesIO(good))
        self.assertEqual(self.files(), [name])
        ftp.voidcmd("TYPE I")
        data = ftp.transfercmd(f"STOR {name}")
        data.sendall(good[:20])
        time.sleep(0.2)
        stored = next(p for p in self.root.rglob(name))
        self.assertEqual(stored.read_bytes(), good)
        ftp.sock.close()  # the console disappears
        data.close()
        self.assertEqual(self.files(), [name])
        self.assertEqual(stored.read_bytes(), good)

    def test_refuses_other_devices(self):
        with self.assertRaises((EOFError, OSError)):
            self.start("127.0.0.2")


if __name__ == "__main__":
    unittest.main()
