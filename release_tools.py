"""Maker commands: key setup, version bump, artifact verification and tag release."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from release_core import atomic_json, digest, version, verify_manifest

ROOT = Path(__file__).resolve().parent


def verify(folder, config):
    manifest = verify_manifest((folder / "manifest.json").read_bytes(), (folder / "manifest.sig").read_bytes(),
                               config["public_key"], config["repository"])
    for comp in manifest["components"].values():
        path = folder / comp["archive"]
        if path.stat().st_size != comp["size"] or digest(path) != comp["sha256"]:
            raise ValueError(f"배포 파일 검증 실패: {path.name}")
    print("RELEASE_VERIFIED", manifest["version"])
    return manifest


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keygen")
    bump = commands.add_parser("version")
    bump.add_argument("value")
    check = commands.add_parser("verify")
    check.add_argument("folder", type=Path)
    tag = commands.add_parser("tag")
    tag.add_argument("--push", action="store_true")
    args = parser.parse_args()
    config_path = ROOT / "release_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if args.command == "keygen":
        path = ROOT / ".release-secrets/signing.key"
        path.parent.mkdir(exist_ok=True)
        if path.exists() or config["public_key"]:
            raise FileExistsError("서명키가 이미 있습니다. 기존 설치의 신뢰키를 임의 교체하지 마세요.")
        private = Ed25519PrivateKey.generate()
        with path.open("x", encoding="ascii") as stream:
            stream.write(base64.b64encode(private.private_bytes_raw()).decode())
        config["public_key"] = base64.b64encode(private.public_key().public_bytes_raw()).decode()
        atomic_json(config_path, config)
        print("키 생성 완료. .release-secrets/signing.key를 안전한 별도 위치에 백업하세요. Git에 추가하지 마세요.")
    elif args.command == "version":
        version(args.value)
        if version(args.value) <= version(config["version"]):
            raise ValueError("현재보다 큰 버전이 필요합니다.")
        config["version"] = args.value
        atomic_json(config_path, config)
        print("버전:", args.value)
    elif args.command == "verify":
        verify(args.folder, config)
    elif args.command == "tag":
        # Never tag the parent fishing repository accidentally.
        top = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=ROOT, text=True).strip()
        if Path(top).resolve() != ROOT:
            raise RuntimeError("설원 전용 저장소에서만 태그를 생성할 수 있습니다.")
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip():
            raise RuntimeError("변경 사항을 먼저 검토·커밋하세요.")
        tag = "v" + config["version"]
        version(config["version"])
        subprocess.run(["git", "tag", "-a", tag, "-m", f"SnowHunting {tag}"], cwd=ROOT, check=True)
        if args.push:
            subprocess.run(["git", "push", "origin", "HEAD", tag], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
