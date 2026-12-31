import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import queue
import re
import shutil
import stat
import struct
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from app_catalog import BY_ID
from storage import atomic_json

MAX_PACKAGE = 768 * 1024 * 1024
MAX_UNPACKED = 1536 * 1024 * 1024
log = logging.getLogger(__name__)


def allowed_url(url, hosts):
    try:
        parsed = urllib.parse.urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname in hosts and not parsed.username
                and not parsed.password and parsed.port in (None, 443))
    except (ValueError, TypeError):
        return False


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not allowed_url(new_url, self.hosts):
            raise ValueError("Untrusted app download redirect")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def open_download(url, hosts):
    if not allowed_url(url, hosts):
        raise ValueError("Untrusted app download source")
    opener = urllib.request.build_opener(SafeRedirect(hosts))
    return opener.open(urllib.request.Request(url, headers={"User-Agent": "ConsoleUI/1.0"}), timeout=25)


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_executable(path):
    try:
        with Path(path).open("rb") as source:
            header = source.read(256)
        if not os.access(path, os.X_OK):
            return False
        if header.startswith(b"#!"):
            interpreter = header.split(b"\n", 1)[0][2:].strip().split()
            return bool(interpreter and interpreter[0].startswith(b"/") and b"\0" not in header)
        return (len(header) >= 64 and header[:7] == b"\x7fELF\x02\x01\x01"
                and struct.unpack_from("<HHI", header, 16) in ((2, 62, 1), (3, 62, 1)))
    except (OSError, ValueError, struct.error):
        return False


def _member_path(name):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name
            or any(not char.isprintable() for char in name)):
        raise ValueError("Unsafe app package path")
    return path


def _link_path(member, link, hard=False):
    parts = [] if hard or link.startswith("/") else list(member.parent.parts)
    for part in PurePosixPath(link).parts:
        if part in ("/", "."):
            continue
        if part == "..":
            if not parts:
                raise ValueError("App package link escapes its folder")
            parts.pop()
        else:
            if "\\" in part or any(not char.isprintable() for char in part):
                raise ValueError("Unsafe app package link")
            parts.append(part)
    if not parts:
        raise ValueError("Unsafe app package link")
    return PurePosixPath(*parts)


def safe_extract(package, target, cancelled, budget=None):
    target = Path(target)
    if target.is_symlink():
        raise ValueError("Unsafe app extraction folder")
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    options = {"fileobj": package} if hasattr(package, "read") else {"name": package}
    with tarfile.open(mode="r:*", **options) as archive:
        members, unpacked = [], 0
        for item in archive:
            if cancelled.is_set():
                raise InterruptedError("App download cancelled")
            unpacked += item.size
            if len(members) >= 40000 or unpacked + (budget[0] if budget else 0) > MAX_UNPACKED:
                raise ValueError("App package exceeds the extraction limit")
            members.append(item)
        if budget is not None:
            budget[0] += unpacked
        paths, links = {}, {}
        for item in members:
            if item.isdir() and item.name.rstrip("/") in ("", ".", "./"):
                continue
            path = _member_path(item.name)
            if (path in paths or item.size < 0 or item.sparse
                    or not (item.isfile() or item.isdir() or item.issym() or item.islnk())):
                raise ValueError("Unsafe app package entry")
            paths[path] = item
            if item.issym() or item.islnk():
                links[path] = _link_path(path, item.linkname, item.islnk())
        for path in paths:
            if any(parent in links for parent in path.parents):
                raise ValueError("App package writes through a link")
        for path, item in paths.items():
            if cancelled.is_set():
                raise InterruptedError("App download cancelled")
            destination = target / str(path)
            if destination.is_symlink() or not destination.resolve().is_relative_to(target):
                raise ValueError("Unsafe app package path")
            if item.isdir():
                destination.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(item) as source, destination.open("xb") as output:
                    while chunk := source.read(128 * 1024):
                        if cancelled.is_set():
                            raise InterruptedError("App download cancelled")
                        output.write(chunk)
                destination.chmod(0o755 if item.mode & 0o111 else 0o644)
        for path, link in links.items():
            if cancelled.is_set():
                raise InterruptedError("App download cancelled")
            destination, source = target / str(path), target / str(link)
            if (destination.is_symlink() or destination.exists()
                    or not destination.parent.resolve().is_relative_to(target)):
                raise ValueError("Unsafe app package link destination")
            destination.parent.mkdir(parents=True, exist_ok=True)
            if paths[path].islnk():
                linked = paths.get(link)
                if linked is None or not linked.isfile() or source.is_symlink():
                    raise ValueError("Unsafe app package hard link")
                os.link(source, destination)
            else:
                destination.symlink_to(os.path.relpath(source, destination.parent))
        for path in links:
            try:
                if not (target / str(path)).resolve().is_relative_to(target):
                    raise ValueError("Unsafe app package link")
            except RuntimeError as error:
                raise ValueError("App package contains a link cycle") from error


def extract_deb(package, target, cancelled, budget=None):
    with Path(package).open("rb") as source:
        if source.read(8) != b"!<arch>\n":
            raise ValueError("Invalid Linux app package")
        found = False
        for _ in range(16):
            header = source.read(60)
            if not header:
                break
            if len(header) != 60 or header[58:] != b"`\n":
                raise ValueError("Invalid Linux package header")
            name, size = header[:16].decode("ascii").strip().rstrip("/"), int(header[48:58])
            if size < 0 or size > MAX_PACKAGE or source.tell() + size > Path(package).stat().st_size:
                raise ValueError("Invalid Linux package size")
            if name in ("data.tar.gz", "data.tar.xz", "data.tar.zst", "data.tar"):
                if found:
                    raise ValueError("Duplicate Linux package payload")
                found = True
                with tempfile.TemporaryDirectory(prefix=".deb-", dir=Path(target).parent) as temporary:
                    data = Path(temporary) / name
                    with data.open("xb") as output:
                        remaining = size
                        while remaining:
                            if cancelled.is_set():
                                raise InterruptedError("App download cancelled")
                            chunk = source.read(min(128 * 1024, remaining))
                            if not chunk:
                                raise ValueError("Incomplete Linux package payload")
                            output.write(chunk)
                            remaining -= len(chunk)
                    safe_extract(data, target, cancelled, budget)
            else:
                source.seek(size, 1)
            if size % 2:
                source.seek(1, 1)
        if not found:
            raise ValueError("Linux package has no application payload")


def tree_hash(root, cancelled=None):
    root, digest = Path(root).resolve(), hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("App verification cancelled")
        name = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(struct.pack("<I", len(name)) + name)
        mode = path.lstat().st_mode
        if path.is_symlink():
            if not path.resolve().is_relative_to(root):
                raise ValueError("Saved app link escapes its folder")
            link = os.readlink(path).encode("utf-8")
            digest.update(b"L" + struct.pack("<I", len(link)) + link)
        elif stat.S_ISREG(mode):
            digest.update(b"F" + struct.pack("<I", mode & 0o777) + bytes.fromhex(file_hash(path)))
        elif stat.S_ISDIR(mode):
            digest.update(b"D")
        else:
            raise ValueError("Unsupported saved app file")
    return digest.hexdigest()


def package_specs(item):
    return [{"url": item["download_url"], "filename": item["filename"], "hosts": item["hosts"],
             "kind": item["package_kind"], "sha256": item.get("sha256"), "bytes": item.get("bytes", 0)},
            *item.get("components", ())]


def _merge_payload(source, target):
    target.mkdir(parents=True, exist_ok=True)
    for child in source.iterdir():
        if child.name in (".BUILDINFO", ".MTREE", ".PKGINFO"):
            continue
        destination = target / child.name
        if child.is_dir() and not child.is_symlink():
            if destination.is_symlink() or destination.exists() and not destination.is_dir():
                raise ValueError("Conflicting Linux package components")
            _merge_payload(child, destination)
        elif destination.exists() or destination.is_symlink():
            same_link = child.is_symlink() and destination.is_symlink() and os.readlink(child) == os.readlink(destination)
            same_file = (not child.is_symlink() and not destination.is_symlink()
                         and child.is_file() and destination.is_file() and file_hash(child) == file_hash(destination))
            if not (same_link or same_file):
                raise ValueError("Conflicting Linux package components")
        else:
            os.replace(child, destination)


class AppDownloads:
    def __init__(self, apps_dir, opener=open_download):
        self.directory = Path(apps_dir).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.open = opener
        self.states, self.manifests, self.pending = {}, {}, {}
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.removing, self.removal_results = set(), queue.Queue()
        self.removal_threads = []
        self.closed = False
        self.worker = None
        for item in BY_ID.values():
            self._load(item)

    def _folder(self, item):
        if item.get("id") not in BY_ID or not re.fullmatch(r"app_[a-z0-9_]+", item["id"]):
            raise ValueError("Unknown app")
        base = self.directory / item["id"][4:]
        folder = base / "linux"
        for path in (base, folder):
            if path.is_symlink() or not path.resolve().is_relative_to(self.directory):
                raise ValueError("Unsafe app folder")
        return folder

    def _load(self, item):
        try:
            folder = self._folder(item)
            path = folder / "app.json"
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                return None
            manifest = json.loads(path.read_text(encoding="utf-8"))
            executable = folder / manifest["entry"]
            if (manifest.get("id") != item["id"] or manifest.get("version") != 2
                    or manifest.get("platform") != "linux" or manifest.get("installer") is not False
                    or manifest.get("entry") != "payload/" + item["entry"]
                    or not re.fullmatch(r"[a-f0-9]{64}", manifest.get("payload_sha256", ""))
                    or not executable.resolve().is_relative_to(folder.resolve()) or executable.is_symlink()
                    or (folder / "payload").is_symlink() or (folder / "packages").is_symlink()
                    or not valid_executable(executable)
                    or file_hash(executable) != manifest["entry_sha256"]):
                return None
            specs, packages = package_specs(item), manifest["packages"]
            if len(packages) != len(specs):
                return None
            total = 0
            for spec, record in zip(specs, packages):
                package = folder / "packages" / spec["filename"]
                if (record.get("file") != "packages/" + spec["filename"] or record.get("source") != spec["url"]
                        or record.get("kind") != spec["kind"]
                        or spec.get("sha256") and record.get("sha256") != spec["sha256"]
                        or package.is_symlink() or not package.is_file()
                        or not package.resolve().is_relative_to(folder.resolve())
                        or file_hash(package) != record["sha256"]):
                    return None
                total += package.stat().st_size
            self.manifests[item["id"]] = manifest
            self.states[item["id"]] = {"phase": "ready", "bytes": total, "total": total}
            return manifest
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return None

    def status(self, identity):
        return dict(self.states.get(identity, {"phase": "available", "bytes": 0, "total": 0}))

    def package_entry(self, identity):
        item, manifest = BY_ID.get(identity), self.manifests.get(identity)
        if not item or not manifest:
            return None
        try:
            folder = self._folder(item)
            path = folder / manifest["entry"]
            if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():
                return None
            return path
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return None

    def installed_entry(self, identity):
        return self.package_entry(identity)

    def verify(self, identity, cancelled=None):
        path, manifest = self.package_entry(identity), self.manifests.get(identity, {})
        if (not path or not valid_executable(path) or file_hash(path) != manifest.get("entry_sha256")
                or tree_hash(self._folder(BY_ID[identity]) / "payload", cancelled) != manifest.get("payload_sha256")):
            raise ValueError("The saved app files could not be verified")
        return path

    def request(self, identity):
        if self.closed or identity in self.pending or identity in self.removing:
            return False
        item = BY_ID.get(identity)
        if not item:
            raise ValueError("This app isn't available.")
        if self.package_entry(identity):
            self.results.put((identity, self.manifests[identity], None))
            return False
        cancel = threading.Event()
        self.pending[identity] = cancel
        self.states[identity] = {"phase": "queued", "bytes": 0, "total": 0}
        self.jobs.put(identity)
        if self.worker is None:
            self.worker = threading.Thread(target=self._work, name="console-app-downloads", daemon=True)
            self.worker.start()
        return True

    def cancel(self, identity):
        if identity in self.pending:
            self.pending[identity].set()

    def remove(self, identity, commit=None):
        if self.closed or identity in self.pending or identity in self.removing:
            raise ValueError("This app is still busy")
        item, manifest = BY_ID.get(identity), self.manifests.get(identity)
        if not item or not manifest:
            raise ValueError("This app has no managed download")
        folder = self._folder(item)
        paths = [folder / name for name in ("app.json", "packages", "payload")]
        for path in paths:
            if (path.is_symlink() or not path.resolve().is_relative_to(folder)
                    or (not path.is_file() if path.name == "app.json" else not path.is_dir())):
                raise ValueError("The app's installation folders could not be opened")
        if paths[0].stat().st_size > 65536:
            raise ValueError("The app's installation record is too large")
        saved = json.loads(paths[0].read_text(encoding="utf-8"))
        if saved != manifest or saved.get("id") != identity or saved.get("platform") != "linux" or saved.get("version") != 2:
            raise ValueError("The app's installation record changed")
        staging = Path(tempfile.mkdtemp(prefix=".delete-", dir=folder))
        moved = []
        try:
            for path in paths:
                os.replace(path, staging / path.name)
                moved.append(path)
            if commit is not None:
                commit()
        except Exception:
            for path in reversed(moved):
                os.replace(staging / path.name, path)
            staging.rmdir()
            raise
        self.manifests.pop(identity, None)
        self.removing.add(identity)
        self.states[identity] = {"phase": "deleting", "bytes": 0, "total": 0}

        def cleanup():
            error = None
            try:
                shutil.rmtree(staging)
            except OSError as failure:
                error = str(failure)
                log.warning("App deletion %s could not finish: %s", identity, failure)
            self.removal_results.put((identity, error))

        worker = threading.Thread(target=cleanup, name="console-app-delete", daemon=False)
        try:
            worker.start()
            self.removal_threads.append(worker)
        except RuntimeError:
            cleanup()
        return True

    def take_removals(self):
        while True:
            try:
                identity, error = self.removal_results.get_nowait()
            except queue.Empty:
                return
            self.removing.discard(identity)
            self.states[identity] = {"phase": "available", "bytes": 0, "total": 0}
            yield identity, error

    def download(self, identity, cancelled=None):
        if identity in self.removing:
            raise ValueError("This app is still being deleted")
        item = BY_ID[identity]
        cancelled = cancelled or threading.Event()
        if cancelled.is_set():
            raise InterruptedError("App download cancelled")
        folder = self._folder(item)
        folder.mkdir(parents=True, exist_ok=True)
        if any((folder / name).exists() or (folder / name).is_symlink() for name in ("payload", "packages", "app.json")):
            raise ValueError("Existing app files have been kept. Choose another app or check its saved files.")
        staging = Path(tempfile.mkdtemp(prefix=".download-", dir=folder))
        try:
            packages, payload = staging / "packages", staging / "payload"
            packages.mkdir()
            payload.mkdir()
            specs, records, budget = package_specs(item), [], [0]
            expected = sum(spec.get("bytes", 0) for spec in specs) if all(spec.get("bytes") for spec in specs) else 0
            started, completed = time.monotonic(), 0
            for index, spec in enumerate(specs):
                if Path(spec["filename"]).name != spec["filename"] or spec["kind"] not in ("deb", "tar", "appimage"):
                    raise ValueError("Invalid app package definition")
                temporary = packages / spec["filename"]
                count = 0
                with self.open(spec["url"], spec["hosts"]) as response, temporary.open("xb") as output:
                    if not allowed_url(response.geturl(), spec["hosts"]):
                        raise ValueError("Untrusted final app download source")
                    total = int(response.headers.get("Content-Length", "0"))
                    if total < 0 or total + completed > MAX_PACKAGE:
                        raise ValueError("App download exceeds the size limit")
                    progress_total = expected or (total if len(specs) == 1 else 0)
                    self.states[identity] = {"phase": "downloading", "bytes": completed, "total": progress_total}
                    while True:
                        if cancelled.is_set():
                            raise InterruptedError("App download cancelled")
                        if time.monotonic() - started > 900:
                            raise TimeoutError("App download timed out")
                        chunk = response.read(128 * 1024)
                        if not chunk:
                            break
                        count += len(chunk)
                        if count + completed > MAX_PACKAGE:
                            raise ValueError("App download exceeds the size limit")
                        output.write(chunk)
                        self.states[identity] = {"phase": "downloading", "bytes": completed + count, "total": progress_total}
                    output.flush()
                    os.fsync(output.fileno())
                if count < 64 or total and count != total:
                    raise ValueError("Incomplete app download")
                digest = file_hash(temporary)
                if spec.get("sha256") and digest != spec["sha256"]:
                    raise ValueError("The app did not match its published checksum")
                completed += count
                self.states[identity] = {"phase": "preparing", "bytes": completed, "total": expected}
                if spec["kind"] == "appimage":
                    shutil.copyfile(temporary, payload / item["entry"])
                    (payload / item["entry"]).chmod(0o755)
                else:
                    part = staging / ("part-" + str(index))
                    part.mkdir()
                    if spec["kind"] == "deb":
                        extract_deb(temporary, part, cancelled, budget)
                    else:
                        safe_extract(temporary, part, cancelled, budget)
                    _merge_payload(part, payload)
                    shutil.rmtree(part)
                records.append({"file": "packages/" + spec["filename"], "source": spec["url"],
                                "sha256": digest, "bytes": count, "kind": spec["kind"]})
            entry = "payload/" + item["entry"]
            if not valid_executable(staging / entry):
                raise ValueError("The download is not a supported app package")
            manifest = {"version": 2, "platform": "linux", "id": identity, "entry": entry,
                        "entry_sha256": file_hash(staging / entry), "payload_sha256": tree_hash(payload, cancelled),
                        "packages": records, "bytes": completed, "installer": False}
            if cancelled.is_set():
                raise InterruptedError("App download cancelled")
            for child in staging.iterdir():
                if (folder / child.name).exists() or (folder / child.name).is_symlink():
                    raise ValueError("Existing app files have been kept.")
            moved = []
            try:
                for child in staging.iterdir():
                    destination = folder / child.name
                    os.replace(child, destination)
                    moved.append(destination)
                atomic_json(folder / "app.json", manifest)
            except (OSError, ValueError):
                for path in reversed(moved):
                    os.replace(path, staging / path.name)
                raise
            self.manifests[identity] = manifest
            self.states[identity] = {"phase": "ready", "bytes": completed, "total": completed}
            return manifest
        finally:
            shutil.rmtree(staging)

    def _work(self):
        while True:
            identity = self.jobs.get()
            if identity is None:
                return
            try:
                result = self.download(identity, self.pending[identity])
                self.results.put((identity, result, None))
            except Exception as error:
                phase = "cancelled" if isinstance(error, InterruptedError) else "error"
                self.states[identity] = {"phase": phase, "bytes": 0, "total": 0}
                log.warning("App download %s failed: %s", identity, error)
                self.results.put((identity, None, phase))

    def take_results(self):
        while True:
            try:
                identity, result, error = self.results.get_nowait()
            except queue.Empty:
                return
            self.pending.pop(identity, None)
            yield identity, result, error

    def close(self):
        self.closed = True
        for event in self.pending.values():
            event.set()
        self.jobs.put(None)
        for worker in self.removal_threads:
            worker.join(timeout=15)
