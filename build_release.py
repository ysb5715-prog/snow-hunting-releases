"""Build immutable Windows onedir payload, signed components and a single setup EXE."""
import argparse
import base64
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from release_core import atomic_json, canonical, digest, version, verify_manifest

ROOT = Path(__file__).resolve().parent


def pyinstaller(name, entry, data=(), onedir=False, frozen_root=None):
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
               "--onedir" if onedir else "--onefile", "--name", name,
               "--distpath", str(frozen_root or ROOT / "build/frozen"), "--workpath", str(ROOT / "build/pyinstaller" / name),
               "--specpath", str(ROOT / "build/specs"), "--exclude-module", "IPython",
               "--exclude-module", "pytest", "--exclude-module", "tensorboard"]
    command += ["--icon", str(ROOT / "assets/snow_hunting.ico")]
    data = [*data, (ROOT / "assets/icon_2.png", "assets"), (ROOT / "assets/snow_hunting.ico", "assets")]
    if onedir:
        data.extend((path, "assets/weapons") for path in sorted((ROOT / "assets/weapons").glob("*.png")))
    for source, dest in data:
        command += ["--add-data", f"{source}{os.pathsep}{dest}"]
    if onedir:
        command += ["--collect-data", "ultralytics", "--hidden-import", "mss.windows",
                    "--recursive-copy-metadata", "ultralytics"]
    command.append(str(ROOT / entry))
    env = dict(os.environ, SOURCE_DATE_EPOCH="1577836800", PYTHONHASHSEED="0")
    subprocess.run(command, cwd=ROOT, env=env, check=True)


def component_group(path):
    if path.startswith("control/"):
        return "updater"
    if path.startswith("runs/"):
        return "models"
    if path == "SnowHuntingApp.exe" or path in ("caved.png", "portaled.png", "event_popup.png", "_internal/release_config.json") or path.startswith("_internal/assets/"):
        return "app"
    if path.startswith(("_internal/torch/", "_internal/torchvision/", "_internal/nvidia/")):
        return "runtime"
    return "dependencies"


def package(payload, output, config, private_key):
    output.mkdir(parents=True, exist_ok=True)
    cache = ROOT / "build/component-cache"
    cache.mkdir(parents=True, exist_ok=True)
    records = []
    for path in sorted(payload.rglob("*")):
        if path.is_file():
            relative = path.relative_to(payload).as_posix()
            if not (relative in {"SnowHuntingApp.exe", "control/Updater.exe", "control/SnowHunting.exe", "runs/v2/weights/best.pt",
                                 "caved.png", "portaled.png", "event_popup.png"}
                    or relative.startswith(("_internal/", "licenses/"))):
                raise ValueError(f"배포 허용 목록 밖의 파일입니다. 개인 자료를 제거한 깨끗한 빌드를 사용하세요: {relative}")
            records.append(dict(path=relative, size=path.stat().st_size, sha256=digest(path)))
    runtime_hashes = {item["sha256"] for item in records if component_group(item["path"]) == "runtime"}
    groups = {}
    for item in records:
        group = "runtime" if item["sha256"] in runtime_hashes else component_group(item["path"])
        groups.setdefault(group, {}).setdefault((item["sha256"], item["size"]), []).append(item)
    components = {}
    # Bound assets below GitHub's 2 GiB limit. Individual large DLLs compress independently.
    for group, unique_files in sorted(groups.items()):
        parts, current, size = [], [], 0
        for aliases in sorted(unique_files.values(), key=lambda values: values[0]["path"]):
            primary, *duplicates = aliases
            if current and size + primary["size"] > 768 * 1024**2:
                parts.append(current)
                current, size = [], 0
            current.append(primary)
            current.extend(dict(item, link_to=primary["path"]) for item in duplicates)
            size += primary["size"]
        if current:
            parts.append(current)
        for index, items in enumerate(parts):
            name = f"{group}-{index:03}"
            content_hash = hashlib.sha256(canonical(items)).hexdigest()
            asset = f"{name}-{content_hash}.zip"
            cached = cache / asset
            stamp = cached.with_suffix(".json")
            try:
                reusable = cached.is_file() and digest(cached) == json.loads(stamp.read_bytes())["sha256"]
            except (OSError, ValueError, KeyError):
                reusable = False
            if reusable:
                try:
                    os.link(cached, output / asset)
                except OSError:
                    shutil.copyfile(cached, output / asset)
            else:
                with ZipFile(output / asset, "w", ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
                    for item in items:
                        if "link_to" in item:
                            continue
                        info = ZipInfo(item["path"], (2020, 1, 1, 0, 0, 0))
                        info.compress_type = ZIP_DEFLATED
                        with (payload / item["path"]).open("rb") as reader, archive.open(info, "w", force_zip64=True) as writer:
                            shutil.copyfileobj(reader, writer, 1024 * 1024)
                temporary = cache / (asset + ".tmp")
                shutil.copyfile(output / asset, temporary)
                os.replace(temporary, cached)
                atomic_json(stamp, dict(sha256=digest(cached)))
            size = (output / asset).stat().st_size
            if size >= 2 * 1024**3:
                raise ValueError(f"GitHub asset exceeds 2 GiB: {asset}")
            components[name] = dict(group=group, content_hash=content_hash, archive=asset,
                                    size=size, sha256=digest(output / asset), files=items)
            print(f"{name}: {size/1024**2:.2f} MiB", flush=True)
    raw = canonical(dict(schema=1, version=config["version"], repository=config["repository"], components=components))
    sig = private_key.sign(raw)
    verify_manifest(raw, sig, config["public_key"], config["repository"])
    (output / "manifest.json").write_bytes(raw)
    (output / "manifest.sig").write_bytes(sig)
    return raw


def notices(payload):
    destination = payload / "licenses"
    destination.mkdir(exist_ok=True)
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        shutil.copyfile(python_license, destination / "Python-LICENSE.txt")
    for name in ("tcl8.6", "tk8.6"):
        for filename in ("license.terms", "license.terms.txt"):
            path = Path(sys.base_prefix) / "tcl" / name / filename
            if path.is_file():
                shutil.copyfile(path, destination / f"{name}-{filename}")
    inventory = []
    # Collect installed distribution license files, including NVIDIA redistribution terms.
    distributions = {dist.metadata.get("Name", "unknown").lower(): dist for dist in metadata.distributions()}
    for _, dist in sorted(distributions.items()):
        name = dist.metadata.get("Name", "unknown")
        inventory.append(dict(name=name, version=dist.version, license=dist.metadata.get("License-Expression") or dist.metadata.get("License")))
        for file in dist.files or []:
            if "license" in str(file).lower() or Path(str(file)).name.lower().startswith(("copying", "notice")):
                path = Path(dist.locate_file(file))
                if path.is_file() and path.stat().st_size < 2 * 1024**2:
                    target = destination / name / str(file).replace("..", "_").replace(":", "_")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)
    (destination / "inventory.json").write_bytes(canonical(inventory))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", type=Path, default=ROOT / ".release-secrets/signing.key")
    parser.add_argument("--skip-freeze", action="store_true")
    parser.add_argument("--reuse-app", action="store_true", help="Reuse the already-frozen app; rebuild controllers and packages")
    parser.add_argument("--skip-installer", action="store_true")
    args = parser.parse_args()
    import tkinter
    # A restricted build account may import tkinter but fail Tcl initialization.
    # PyInstaller then silently omits the entire GUI, so fail before spending time on Torch.
    interpreter = tkinter.Tcl()
    interpreter.eval("info patchlevel")
    config = json.loads((ROOT / "release_config.json").read_text(encoding="utf-8"))
    version(config["version"])
    private = Ed25519PrivateKey.from_private_bytes(base64.b64decode(args.key.read_text().strip(), validate=True))
    if base64.b64encode(private.public_key().public_bytes_raw()).decode() != config["public_key"]:
        raise ValueError("서명 비밀키와 배포 공개키 불일치")
    import torch
    if torch.version.cuda != "11.8":
        raise ValueError("검증한 CUDA 11.8 빌드 환경이 필요합니다. CPU 휠로 빌드하지 마세요.")
    if not args.skip_freeze:
        trust = ROOT / "build/trust/release_config.json"
        trust.parent.mkdir(parents=True, exist_ok=True)
        trust.write_bytes(canonical({key: config[key] for key in ("public_key", "repository")}))
        if not args.reuse_app:
            pyinstaller("SnowHuntingApp", "launch_beta.py", [(trust, ".")], onedir=True)
        pyinstaller("Updater", "release_controller.py", [(trust, ".")])
        pyinstaller("SnowHunting", "release_bootstrap.py")
    payload = ROOT / "build/frozen/SnowHuntingApp"
    (payload / "control").mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "build/frozen/Updater.exe", payload / "control/Updater.exe")
    shutil.copyfile(ROOT / "build/frozen/SnowHunting.exe", payload / "control/SnowHunting.exe")
    model = payload / "runs/v2/weights/best.pt"
    model.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "runs/v2/weights/best.pt", model)
    for name, source_name in (("caved.png", "caved.png"), ("portaled.png", "portaled.png"), ("event_popup.png", "화면가리는개병신놈.png")):
        source = ROOT / "assets" / name
        if not source.exists():
            source = ROOT / source_name if (ROOT / source_name).exists() else ROOT.parent / source_name
        shutil.copyfile(source, payload / name)
    notices(payload)
    output = ROOT / "dist" / config["version"]
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"출력 버전 폴더를 보존합니다. 새 버전 또는 빈 폴더를 사용하세요: {output}")
    package(payload, output, config, private)
    if not args.skip_installer:
        bootstrap_assets = ROOT / "build/installer-assets"
        bootstrap_assets.mkdir(exist_ok=True)
        for name in ("manifest.json", "manifest.sig"):
            shutil.copyfile(output / name, bootstrap_assets / name)
        pyinstaller("SnowHuntingSetup-" + config["version"], "release_controller.py", [
            (ROOT / "release_config.json", "."), (bootstrap_assets, "release-assets"),
            (ROOT / "build/frozen/SnowHunting.exe", ".")])
        setup = ROOT / "build/frozen" / f'SnowHuntingSetup-{config["version"]}.exe'
        if setup.stat().st_size >= 2 * 1024**3:
            raise ValueError("설치 EXE가 GitHub의 2 GiB 파일 제한을 초과합니다.")
        os.replace(setup, output / setup.name)
    (output / "SHA256SUMS.txt").write_text("\n".join(f"{digest(p)}  {p.name}" for p in sorted(output.iterdir()) if p.is_file()) + "\n", encoding="ascii")
    print(output, flush=True)


if __name__ == "__main__":
    main()
