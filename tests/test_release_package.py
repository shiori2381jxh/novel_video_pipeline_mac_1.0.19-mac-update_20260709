from scripts import build_release_package


def test_windows_public_release_excludes_local_personal_config_attachment(monkeypatch, tmp_path):
    """A public release must not copy a local migration bundle that can contain API keys."""
    source_root = tmp_path / "source"
    attachment = source_root / "personal_config_windows_20260903" / "config_payload" / "data"
    attachment.mkdir(parents=True)
    (attachment / "settings.json").write_text('{"ai_api_key": "sk-private-key"}', encoding="utf-8")
    staging = tmp_path / "staging"

    monkeypatch.setattr(build_release_package, "ROOT", source_root)

    build_release_package.copy_source(staging, "windows")

    assert not (staging / "personal_config_windows_20260903").exists()
