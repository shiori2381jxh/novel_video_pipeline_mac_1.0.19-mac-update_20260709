import json
import zipfile

import pytest

from scripts import build_release_package


def _write_required_payload(root, platform="windows"):
    for relative in build_release_package.required_entrypoints(platform):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative, encoding="utf-8")


def test_manifest_lists_required_windows_entrypoints_and_hashes(tmp_path):
    payload = tmp_path / "payload"
    _write_required_payload(payload)

    manifest = build_release_package.create_update_manifest(
        payload, version="1.2.0", platform="windows", source_commit="abc123"
    )

    assert manifest["platform"] == "windows"
    assert "app/gui.py" in manifest["required_entrypoints"]
    assert "启动.bat" in manifest["required_entrypoints"]
    assert manifest["managed"]["app/gui.py"] == build_release_package.file_sha256(payload / "app/gui.py")


def test_manifest_creation_rejects_missing_required_entrypoint(tmp_path):
    payload = tmp_path / "payload"
    _write_required_payload(payload)
    (payload / "启动.bat").unlink()

    with pytest.raises(RuntimeError, match="启动.bat"):
        build_release_package.create_update_manifest(
            payload, version="1.2.0", platform="windows", source_commit="abc123"
        )


def test_manifest_creation_rejects_missing_common_root_file(tmp_path):
    payload = tmp_path / "payload"
    _write_required_payload(payload)
    # README is a supported root-level release file, not optional metadata.
    (payload / "README.md").unlink()

    with pytest.raises(RuntimeError, match="README.md"):
        build_release_package.create_update_manifest(
            payload, version="1.2.0", platform="windows", source_commit="abc123"
        )


def test_archive_verification_rejects_digest_mismatch(tmp_path):
    payload = tmp_path / "payload"
    _write_required_payload(payload)
    manifest = build_release_package.create_update_manifest(
        payload, version="1.2.0", platform="windows", source_commit="abc123"
    )
    (payload / "update-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    archive = tmp_path / "update.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for path in payload.rglob("*"):
            if path.is_file():
                zf.write(path, path.relative_to(payload))
        zf.writestr("app/gui.py", "tampered")

    with pytest.raises(RuntimeError, match="digest"):
        build_release_package.verify_archive_manifest(archive, "windows")
