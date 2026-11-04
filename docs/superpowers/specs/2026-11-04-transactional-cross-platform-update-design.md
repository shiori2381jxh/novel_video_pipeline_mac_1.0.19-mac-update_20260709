# Transactional Cross-Platform Update Design

## Goal

Make release-package generation and in-app updates reliable on Windows and macOS: an update either installs a complete, verified application payload or restores the exact prior managed files. It must never report success after a partial install.

## Scope and constraints

- Windows and macOS packages are built independently and carry an explicit `platform` value.
- An updater rejects a package whose platform does not match the installed operating system.
- User-owned `data/` content, `.venv/`, and `.venv/pyvenv.cfg` are never replaced, deleted, or modified by the updater.
- A Windows update creates or repairs `%USERPROFILE%\\Desktop\\Novel Video Pipeline.lnk`.
- `requirements.txt` supports Selectolax 1.x; all scraper imports use `selectolax.lexbor`.
- A successful update is recorded only after the post-install integrity checks and platform shortcut action succeed.

## Release package format

`build_release_package.py` will produce one ZIP per platform with a root `update-manifest.json`. The manifest contains:

- `schema_version`, `version`, `platform`, and source commit;
- every managed directory (`app`, `assets`, `docs`, `scripts`, `prompts`, `vendor`, `TTS试听`) and root file with its SHA-256 digest;
- a required-entrypoint list: `app/gui.py`, `scripts/apply_update.py`, `requirements.txt`, and all platform startup scripts;
- the expected package root name.

The builder fails before emitting an archive if a required entrypoint is absent. It also reopens the completed ZIP and verifies every manifest path and digest, so an incomplete archive cannot be published with a valid `latest-windows.json` or `latest.json` manifest.

Windows and macOS manifests remain separate (`latest-windows.json` and `latest.json`) and their `platform` values are checked by the client before download and again by the applier before any local write.

## Transactional application

The applier extracts the archive below `data/updates/`, validates ZIP paths, platform, required files, and every digest before backing up or replacing anything. It writes a transaction journal under `data/updates/` that records each managed target before it is changed.

The target root itself is not renamed: the updater can be running from its virtual environment, and moving that root risks a broken interpreter. Instead, each managed directory or root file is copied to a sibling staging location, then swapped with `os.replace`. Before each swap, the old target is moved to the transaction rollback area. `.venv/` and all protected data paths are outside the managed list.

If staging, a swap, post-install verification, or shortcut creation fails, rollback walks the journal in reverse order, restores every old item, removes staged replacements, and logs the failure. The update marker is written only after verification succeeds. A failed log must state `ROLLBACK COMPLETE` or `ROLLBACK FAILED`; it must never contain the success message.

## Post-install checks

Before a transaction is committed, the applier verifies all required paths, all managed-file digests, `app/gui.py` importability via the preserved virtual-environment interpreter when available, and that `.venv/pyvenv.cfg` has the same pre-update digest. On Windows it creates or refreshes `Novel Video Pipeline.lnk` with the installed root's `启动.bat` as target. On macOS it verifies the platform launch command is executable. Any failure triggers rollback.

## Selectolax migration

The dependency declaration becomes `selectolax>=1.0,<2`. The scraper modules import `LexborHTMLParser` and `LexborNode` from `selectolax.lexbor`, retaining the existing parser and node behavior through local aliases only where necessary. Scraper tests verify imports and representative CSS extraction under the Lexbor backend.

## Tests and acceptance criteria

- Unit tests prove a release build includes a complete manifest and rejects a missing required file.
- Applier tests cover successful replacement, missing payload file before mutation, digest mismatch, mid-transaction failure, and rollback restoration.
- Tests assert `.venv/pyvenv.cfg` and protected data remain byte-identical after both successful and failed updates.
- Windows-specific tests verify the generated shortcut command without requiring a real desktop shell; platform helpers are dependency-injected.
- Tests reject a Windows package on macOS and a macOS package on Windows.
- Selectolax scraper tests import from Lexbor and preserve expected extracted text.
- A clean temporary install is built, updated, verified, and launched through its platform entrypoint in the release-validation test path.
