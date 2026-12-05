"""Signed component releases and crash-safe, immutable installation slots."""
from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import time
from urllib.request import Request, urlopen
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
HASH = re.compile(r"[a-f0-9]{64}")
GROUPS = {"app", "models", "runtime", "dependencies", "updater"}
MAX_METADATA = 16 * 1024 * 1024


def version(value):
    if not isinstance(value, str) or not SEMVER.fullmatch(value):
        raise ValueError("정식 버전은 1.2.3 형식이어야 합니다.")
    return tuple(map(int, value.split(".")))


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def safe_path(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("허용되지 않은 파일 경로")
    parts = PurePosixPath(value).parts
    if value.startswith("/") or any(p in (".", "..") or p.endswith((".", " ")) for p in parts):
        raise ValueError("허용되지 않은 파일 경로")
    for part in parts:
        if re.search(r'[<>"|?*\x00-\x1f]', part) or part.split(".")[0].upper() in {
                "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}:
            raise ValueError("허용되지 않은 Windows 파일 이름")
    if "/".join(parts) != value:
        raise ValueError("정규화되지 않은 파일 경로")
    return value


def verify_manifest(raw, signature, public_key, repository):
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(signature, raw)
    manifest = json.loads(raw)
    if manifest.get("schema") != 1 or manifest.get("repository") != repository:
        raise ValueError("배포 정보 형식 또는 저장소 불일치")
    version(manifest["version"])
    seen = set()
    for name, component in manifest["components"].items():
        if not re.fullmatch(r"[a-z]+-\d{3}", name) or component["group"] not in GROUPS:
            raise ValueError("알 수 없는 구성 요소")
        if not HASH.fullmatch(component["sha256"]) or not HASH.fullmatch(component["content_hash"]):
            raise ValueError("잘못된 구성 요소 해시")
        if component["archive"] != f'{name}-{component["content_hash"]}.zip':
            raise ValueError("잘못된 배포 파일 이름")
        if type(component["size"]) is not int or not 0 < component["size"] < 2 * 1024**3:
            raise ValueError("지원되지 않는 배포 파일 크기")
        if not component["files"] or hashlib.sha256(canonical(component["files"])).hexdigest() != component["content_hash"]:
            raise ValueError("구성 요소 목록 해시 불일치")
        for item in component["files"]:
            path = safe_path(item["path"])
            if path.lower() in seen or not HASH.fullmatch(item["sha256"]):
                raise ValueError("중복 경로 또는 잘못된 파일 해시")
            if type(item["size"]) is not int or item["size"] < 0:
                raise ValueError("잘못된 파일 크기")
            seen.add(path.lower())
        local_files = {item["path"]: item for item in component["files"]}
        for item in component["files"]:
            if "link_to" in item:
                reference = local_files.get(safe_path(item["link_to"]))
                if (reference is None or "link_to" in reference or reference["path"] == item["path"]
                        or (reference["size"], reference["sha256"]) != (item["size"], item["sha256"])):
                    raise ValueError("잘못된 중복 파일 참조")
    if not {"snowhuntingapp.exe", "control/updater.exe"} <= seen:
        raise ValueError("필수 실행 파일 누락")
    return manifest


def read_url(url, limit=MAX_METADATA, timeout=3):
    with urlopen(Request(url, headers={"User-Agent": "SnowHunting-Updater/1"}), timeout=timeout) as response:
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("응답 크기 초과")
        return raw


def latest(repository, public_key):
    # One bounded request for the common, unchanged case; never use a client token.
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        raise ValueError("배포 저장소가 설정되지 않았습니다.")
    release = json.loads(read_url(f"https://api.github.com/repos/{repository}/releases/latest"))
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease") or not tag.startswith("v"):
        raise ValueError("정식 릴리스가 아닙니다.")
    version(tag[1:])
    return release, tag[1:]


def fetch_manifest(repository, tag, public_key):
    base = f"https://github.com/{repository}/releases/download/v{tag}/"
    raw, sig = read_url(base + "manifest.json"), read_url(base + "manifest.sig", 64)
    manifest = verify_manifest(raw, sig, public_key, repository)
    if manifest["version"] != tag:
        raise ValueError("태그와 서명 버전이 다릅니다.")
    return raw, sig, manifest


def download(url, target, component, report, done=0, total=0):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".part")
    start, received = time.monotonic(), 0
    try:
        with urlopen(Request(url, headers={"User-Agent": "SnowHunting-Updater/1"}), timeout=15) as response, part.open("wb") as stream:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > component["size"]:
                    raise ValueError("다운로드 크기 초과")
                stream.write(chunk)
                report("다운로드", done + received, total, received / max(.001, time.monotonic() - start))
            stream.flush()
            os.fsync(stream.fileno())
        if received != component["size"] or digest(part) != component["sha256"]:
            raise ValueError("다운로드 SHA-256 검증 실패")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def verified_files(folder, component):
    for item in component["files"]:
        path = Path(folder) / item["path"]
        if path.is_symlink() or not path.is_file() or path.stat().st_size != item["size"] or digest(path) != item["sha256"]:
            return False
    return True


def extract(archive, folder, component):
    expected = {item["path"]: item for item in component["files"]}
    stored = {name: item for name, item in expected.items() if "link_to" not in item}
    with ZipFile(archive) as source:
        entries = source.infolist()
        if len(entries) != len(stored) or {item.filename for item in entries} != set(stored):
            raise ValueError("압축 파일 목록 불일치")
        for entry in entries:
            item = expected[safe_path(entry.filename)]
            if entry.file_size != item["size"] or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("압축 항목 크기 또는 형식 불일치")
            target = Path(folder) / entry.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(entry) as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
            if digest(target) != item["sha256"]:
                raise ValueError("설치 파일 SHA-256 검증 실패")
    for item in expected.values():
        if "link_to" in item:
            reference = expected.get(safe_path(item["link_to"]))
            if (reference is None or "link_to" in reference
                    or (reference["sha256"], reference["size"]) != (item["sha256"], item["size"])):
                raise ValueError("잘못된 중복 파일 참조")
            target = Path(folder) / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(Path(folder) / reference["path"], target)
            except OSError:
                shutil.copyfile(Path(folder) / reference["path"], target)


def slot_id(manifest):
    return manifest["version"] + "-" + hashlib.sha256(canonical(manifest)).hexdigest()[:16]


def slot_path(root, slot):
    if not isinstance(slot, str) or not re.fullmatch(r"\d+\.\d+\.\d+-[a-f0-9]{16}", slot):
        raise ValueError("잘못된 설치 슬롯")
    return Path(root) / "versions" / slot


class Installation:
    def __init__(self, root, public_key, repository):
        self.root, self.key, self.repo = Path(root), public_key, repository
        self.pointer = self.root / "active.json"

    def state(self):
        return json.loads(self.pointer.read_text(encoding="utf-8")) if self.pointer.exists() else {}

    def manifest(self, slot):
        folder = slot_path(self.root, slot)
        return verify_manifest((folder / "version.json").read_bytes(), (folder / "version.sig").read_bytes(), self.key, self.repo)

    def recover(self):
        state = self.state()
        if state.get("pending"):
            # Unacknowledged start, including power loss: return to the last healthy slot.
            if state.get("previous"):
                atomic_json(self.pointer, {"current": state["previous"], "rejected": state["current"]})
            else:
                atomic_json(self.pointer, {"current": state["current"]})
        return self.state()

    def stage(self, raw, sig, obtain, report=lambda *args: None):
        new = verify_manifest(raw, sig, self.key, self.repo)
        slot = slot_id(new)
        destination = slot_path(self.root, slot)
        state = self.state()
        old_slot = state.get("current")
        old = self.manifest(old_slot) if old_slot else {"components": {}}
        changes = {name: comp for name, comp in new["components"].items()
                   if old["components"].get(name, {}).get("content_hash") != comp["content_hash"]
                   or not verified_files(slot_path(self.root, old_slot), comp)}
        # Full copy space covers filesystems that cannot hardlink; existing files remain intact.
        needed = sum(item["size"] for comp in new["components"].values() for item in comp["files"])
        needed += sum(comp["size"] for comp in changes.values()) + 64 * 1024**2
        self.root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.root).free < needed:
            raise OSError("업데이트 작업 공간이 부족합니다.")
        work = Path(tempfile.mkdtemp(prefix="stage-", dir=self.root))
        total, done = sum(c["size"] for c in changes.values()), 0
        try:
            payload = work / "payload"
            payload.mkdir()
            for name, comp in new["components"].items():
                if name in changes:
                    archive = work / comp["archive"]
                    obtain(comp, archive, done, total)
                    if archive.stat().st_size != comp["size"] or digest(archive) != comp["sha256"]:
                        raise ValueError("구성 요소 SHA-256 검증 실패")
                    report("파일 검증 및 설치", done + comp["size"], total, 0)
                    extract(archive, payload, comp)
                    done += comp["size"]
                    archive.unlink()
                else:
                    for item in comp["files"]:
                        target = payload / item["path"]
                        target.parent.mkdir(parents=True, exist_ok=True)
                        source = slot_path(self.root, old_slot) / item["path"]
                        try:
                            os.link(source, target)
                        except OSError:
                            shutil.copy2(source, target)
            (payload / "version.json").write_bytes(raw)
            (payload / "version.sig").write_bytes(sig)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                # A previous interrupted download may already have completed this slot.
                if not all(verified_files(destination, c) for c in new["components"].values()):
                    raise ValueError("기존 설치 슬롯이 손상되었습니다.")
            else:
                os.replace(payload, destination)
            return slot
        finally:
            shutil.rmtree(work)

    def activate(self, slot):
        self.manifest(slot)
        old = self.state().get("current")
        atomic_json(self.pointer, dict(current=slot, previous=old, pending=True))

    def acknowledge(self):
        state = self.state()
        state.pop("pending", None)
        atomic_json(self.pointer, state)


@contextmanager
def instance_lock(path):
    """OS releases the lock after process termination; no stale lock-file heuristic."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            if not stream.read(1):
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RuntimeError("설원 자동 사냥이 이미 실행 중입니다.") from None
    try:
        yield
    finally:
        stream.close()
