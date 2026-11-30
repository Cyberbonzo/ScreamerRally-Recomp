"""Protect the writable DOS profile while Screamer Rally is running under Proton."""
import fcntl
import hashlib
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import time
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile


DATA = Path("data")
STORE = Path.home() / ".local/share/screamer-rally/saves"
PROFILE = Path("C/SR/CONFIG/CHOICE.DAT")


def valid_profile(data):
    return len(data) == 0x8500 and struct.unpack_from("<I", data)[0] < 4


def inventory():
    root = DATA / "C/SR"
    files = [p for p in root.rglob("*") if p.is_file()
             and p.relative_to(root).parts[0] not in {"GFX", "DATA"}]
    if (DATA / "settings.ini").is_file():
        files.append(DATA / "settings.ini")
    result = {}
    for p in sorted(files):
        st = p.stat()
        result[p.relative_to(DATA)] = (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    return result


def versions():
    return sorted(STORE.glob("save-*.zip"), reverse=True)


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def restore():
    for archive in versions():
        try:
            with ZipFile(archive) as z:
                if not valid_profile(z.read(PROFILE.as_posix())) or z.testzip():
                    continue
                for name in z.namelist():
                    rel = Path(name)
                    if rel.is_absolute() or ".." in rel.parts:
                        raise ValueError("Unexpected path in autosave")
                    dest = DATA / rel
                    if not dest.exists() or (rel == PROFILE and not valid_profile(dest.read_bytes())):
                        atomic_write(dest, z.read(name))
                        print("Recovered", rel, flush=True)
                return
        except (BadZipFile, EOFError, KeyError):
            continue


def snapshot(previous):
    state = inventory()
    if state == previous or PROFILE not in state:
        return previous
    content = {p: (DATA / p).read_bytes() for p in state}
    if not valid_profile(content[PROFILE]) or state != inventory():
        return previous
    digest = hashlib.sha256()
    for p, data in content.items():
        digest.update(p.as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
    stamp = digest.hexdigest()
    saved = versions()
    if saved and saved[0].stem.endswith(stamp):
        return state
    with tempfile.NamedTemporaryFile(dir=STORE, delete=False) as f:
        tmp = Path(f.name)
    try:
        with ZipFile(tmp, "w", ZIP_DEFLATED, compresslevel=1) as z:
            for p, data in content.items():
                z.writestr(p.as_posix(), data)
        with tmp.open("rb") as f:
            os.fsync(f.fileno())
        tmp.replace(STORE / f"save-{time.time_ns()}-{stamp}.zip")
        for p in versions()[6:]:
            p.unlink()
        print("Snapshot", stamp[:12], flush=True)
    finally:
        tmp.unlink(missing_ok=True)
    return state


def checkpoint(previous):
    try:
        return snapshot(previous)
    except OSError as e:
        print("Autosave backup:", e, file=sys.stderr, flush=True)
        return previous


def main():
    STORE.mkdir(parents=True, exist_ok=True)
    with (STORE / "session.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Screamer Rally already has an active session")
        if sys.argv[1:] == ["--snapshot"]:
            snapshot(None)
            return 0
        restore()
        previous = checkpoint(None)
        game = subprocess.Popen(sys.argv[1:])
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda received, frame: game.send_signal(received))
        try:
            while game.poll() is None:
                try:
                    game.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    previous = checkpoint(previous)
        finally:
            checkpoint(previous)
        return game.returncode


if __name__ == "__main__":
    sys.exit(main())
