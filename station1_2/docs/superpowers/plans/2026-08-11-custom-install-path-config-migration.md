# Custom Install Path and Configuration Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build installer version `1.2.0` with selectable program/data paths, configuration-only migration, transactional rollback, safe old-version removal, and Control Panel uninstall support.

**Architecture:** The WinForms bootstrapper collects installation choices and passes explicit paths and migration flags to `install.ps1`. A Python migration engine merges old JSON into new templates and remaps roots, while PowerShell owns privileged filesystem swaps, task/firewall registration, rollback, and uninstall. Release files and configuration are prepared and statically validated in a sibling staging directory; the local Python environment is created only after the tree reaches its exact final path, then full runtime validation completes before system integration.

**Tech Stack:** .NET 9 WinForms self-contained win-x64, Windows PowerShell 5.1, Python 3.11 standard library, pytest, existing offline wheelhouse and release manifest tooling.

## Global Constraints

- Version is `1.2.0`.
- Windows 10/11 x64; no Visual Studio, PowerShell 7, system Python, or network required on the industrial PC.
- `InstallRoot` and `DataRoot` must be separate; `DataRoot` cannot equal or be inside `InstallRoot`.
- Migrate only `runtime.json`, `ftp_credentials.json`, and station 1/2 `config1.json`/`config2.json`.
- Never copy, move, or delete old pictures, results, logs, models, algorithms, `.venv`, or vendor software.
- PLC contract remains S1 `0/1`, S2 `6/7/8`; new release values override old PLC fields.
- Old application removal happens only after the new final installation passes validation.
- All generated acceptance/build artifacts stay under `work/`.
- Preserve unrelated dirty-worktree changes.

---

### Task 1: Configuration migration engine

**Files:**
- Create: `scripts/migrate_configuration.py`
- Create: `tests/test_configuration_migration.py`

**Interfaces:**
- Consumes: `--old-install-root`, `--new-install-root`, `--new-data-root`, `--new-template-root`, `--backup-root`, `--detected-ftp-tool`.
- Produces: migrated JSON files under the new template root and `migration-report.json`; exit code `0` only when no migrated field references an old root.

- [ ] **Step 1: Write failing runtime path-remapping test**

```python
def test_runtime_migration_uses_new_roots_and_protects_release_contract(tmp_path):
    result = run_migration_fixture(tmp_path)
    runtime = json.loads(result.runtime_path.read_text(encoding="utf-8"))
    assert runtime["data_root"] == str(result.new_data_root)
    assert runtime["output_root"] == str(result.new_data_root / "results")
    assert runtime["station2"]["incoming_dir"] == str(
        result.new_data_root / "picture" / "station2" / "incoming"
    )
    assert runtime["plc"]["station2"]["angle_address"] == 8
    assert runtime["station1"]["algorithm_root"] == r"external\station1_algorithm"
    assert str(result.old_install_root).lower() not in result.all_migrated_text.lower()
    assert str(result.old_data_root).lower() not in result.all_migrated_text.lower()
```

- [ ] **Step 2: Run the test and verify RED**

Run: `pytest -q tests/test_configuration_migration.py::test_runtime_migration_uses_new_roots_and_protects_release_contract --basetemp D:/减震器测试临时/pytest-temp/migration-red`

Expected: FAIL because `scripts/migrate_configuration.py` does not exist.

- [ ] **Step 3: Implement typed deep merge and root remapping**

Implement these pure functions:

```python
def merge_compatible(template: object, old: object, path: tuple[str, ...]) -> tuple[object, list[dict]]: ...
def remap_rooted_strings(value: object, old_install: Path, new_install: Path,
                         old_data: Path | None, new_data: Path) -> object: ...
def migrate_runtime(template: dict, old: dict, request: MigrationRequest) -> dict: ...
```

Protect the exact dotted keys listed in the design spec and force all `DataRoot`-derived fields after merging.

- [ ] **Step 4: Add failing FTP and algorithm merge tests**

```python
def test_ftp_password_is_preserved_but_save_path_is_rewritten(tmp_path): ...
def test_algorithm_merge_keeps_new_fields_and_compatible_old_values(tmp_path): ...
def test_removed_old_fields_are_reported_not_copied(tmp_path): ...
def test_invalid_json_aborts_without_modifying_templates(tmp_path): ...
```

- [ ] **Step 5: Implement backup, SHA-256 report, and atomic writes**

Copy each existing source config to the timestamped backup before writing. Write migrated JSON to `*.tmp`, flush, then `os.replace`. Record `source_sha256`, `target_sha256`, `merged`, `ignored`, `remapped`, and warnings in `migration-report.json`.

- [ ] **Step 6: Run migration tests and verify GREEN**

Run: `pytest -q tests/test_configuration_migration.py --basetemp D:/减震器测试临时/pytest-temp/migration-green`

Expected: all migration tests pass.

- [ ] **Step 7: Commit**

```bash
git add scripts/migrate_configuration.py tests/test_configuration_migration.py
git commit -m "feat: add configuration migration engine"
```

---

### Task 2: Existing-install discovery and path validation

**Files:**
- Create: `scripts/detect_existing_installation.ps1`
- Modify: `tests/test_deployment_scripts.py`
- Modify: `scripts/build_release.ps1`

**Interfaces:**
- Consumes: optional `-CandidateRoot`, `-SkipRegistry`, and `-SkipScheduledTask`.
- Produces: compressed JSON `{ found, installRoot, dataRoot, version, source }`.

- [ ] **Step 1: Write failing discovery behavior tests**

Create a temporary marked install containing `VERSION` and `config/runtime.json`, invoke the real PowerShell script with `-CandidateRoot` and system searches disabled, and assert the returned absolute roots. Add a second test proving an unmarked directory is rejected.

- [ ] **Step 2: Run discovery tests and verify RED**

Run: `pytest -q tests/test_deployment_scripts.py -k "existing_installation" --basetemp D:/减震器测试临时/pytest-temp/discovery-red`

Expected: FAIL because the discovery script is missing.

- [ ] **Step 3: Implement ordered discovery**

Search the uninstall registry, default Program Files root, scheduled-task actions/working directory, and explicit candidate. Validate the marker before reading runtime configuration. Never recursively scan an entire drive.

- [ ] **Step 4: Add release packaging assertion**

Extend the existing release-build test to assert `scripts/detect_existing_installation.ps1` exists in the built tree and is listed in `MANIFEST.sha256`.

- [ ] **Step 5: Verify GREEN and PowerShell 5.1 parsing**

Run:

```powershell
$env:TONGXUN_TEST_PYTHON311 = Join-Path $env:APPDATA 'uv\python\cpython-3.11.15-windows-x86_64-none\python.exe'
pytest -q tests/test_deployment_scripts.py tests/test_release_manifest.py --basetemp D:/减震器测试临时/pytest-temp/discovery-green
powershell -NoProfile -Command '$e=$null;$t=$null;[System.Management.Automation.Language.Parser]::ParseFile("scripts\detect_existing_installation.ps1",[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}'
```

- [ ] **Step 6: Commit**

```bash
git add scripts/detect_existing_installation.ps1 scripts/build_release.ps1 tests/test_deployment_scripts.py tests/test_release_manifest.py
git commit -m "feat: detect existing installations safely"
```

---

### Task 3: Installer options UI and explicit argument passing

**Files:**
- Create: `dotnet/InspectionInstaller/InstallationSelection.cs`
- Create: `dotnet/InspectionInstaller/InstallerOptionsForm.cs`
- Modify: `dotnet/InspectionInstaller/Program.cs`
- Modify: `dotnet/InspectionInstaller/InstallerProgressForm.cs`
- Modify: `tests/test_deployment_scripts.py`

**Interfaces:**
- Produces: `InstallationSelection(Mode, InstallRoot, DataRoot, ExistingInstallRoot, MigrateConfiguration, RemoveExistingAfterSuccess)`.
- `InstallerProgressForm` consumes the selection and passes exact PowerShell arguments.

- [ ] **Step 1: Add failing UI contract tests**

Assert the compiled source contains two folder pickers, free-space labels, migration/removal checkboxes, install and uninstall actions, and passes `-InstallRoot`, `-DataRoot`, `-ExistingInstallRoot`, `-MigrateConfiguration`, and `-RemoveExistingAfterSuccess` to PowerShell.

- [ ] **Step 2: Run UI contract tests and verify RED**

Run: `pytest -q tests/test_deployment_scripts.py -k "installer_options or explicit_install_paths" --basetemp D:/减震器测试临时/pytest-temp/ui-red`

- [ ] **Step 3: Implement immutable selection and options form**

Use `FolderBrowserDialog` for both paths. Validate with `Path.GetFullPath`, reject drive roots, reject nested data paths, and display `DriveInfo.AvailableFreeSpace`. Default the install root to the detected old path for upgrades; when the user chooses another drive, default the data root to the detected old data root until explicitly changed.

- [ ] **Step 4: Add build metadata consumption**

Read `install-metadata.json` from the extracted release and disable installation when program free space is below `requiredProgramBytes` or data free space is below `minDataFreeBytes`.

- [ ] **Step 5: Pass selection into progress execution**

For install mode append explicit paths and flags to `install.ps1`. For uninstall mode execute the extracted `scripts/uninstall.ps1 -InstallRoot <old> -BackupConfiguration`.

- [ ] **Step 6: Build and verify GREEN**

Run:

```powershell
pytest -q tests/test_deployment_scripts.py -k "installer_options or explicit_install_paths"
dotnet build dotnet\InspectionInstaller\InspectionInstaller.csproj -c Release --no-restore "-p:PayloadPath=$((Resolve-Path work\offline-installer\payload.zip).Path)"
```

Expected: tests pass; build reports `0` warnings and `0` errors.

- [ ] **Step 7: Commit**

```bash
git add dotnet/InspectionInstaller tests/test_deployment_scripts.py
git commit -m "feat: add installer path selection UI"
```

---

### Task 4: Transactional staged installation and rollback

**Files:**
- Create: `scripts/swap_install_tree.ps1`
- Modify: `scripts/install.ps1`
- Modify: `scripts/copy_release_tree.ps1`
- Modify: `scripts/release_check.ps1`
- Create: `tests/test_install_transaction.py`

**Interfaces:**
- `swap_install_tree.ps1` consumes `-Mode Commit|Rollback`, `-StagingRoot`, `-FinalRoot`, `-PreviousRoot` and emits JSON describing the resulting roots.
- `install.ps1` accepts `-ExistingInstallRoot`, `-MigrateConfiguration`, and `-RemoveExistingAfterSuccess`.

- [ ] **Step 1: Write failing swap and rollback tests**

Use temporary marked directories to verify: staging becomes final, existing final becomes previous, rollback restores previous, drive roots are rejected, and no unmarked directory is removed.

- [ ] **Step 2: Run transaction tests and verify RED**

Run: `pytest -q tests/test_install_transaction.py --basetemp D:/减震器测试临时/pytest-temp/transaction-red`

- [ ] **Step 3: Implement safe same-volume swap helper**

Resolve every path, require staging/final on the same volume, reject roots, and verify any replaced final/previous directory has the Tongxun marker. `Commit` moves final to previous and staging to final; `Rollback` moves failed final aside and restores previous to final. Use `Move-Item -LiteralPath`; do not enumerate in one shell and delete in another.

- [ ] **Step 4: Refactor install.ps1 into prepare, commit, runtime, integrate phases**

Prepare in `<InstallRoot>.installing-<guid>`: copy release, run configuration migration, create new data directories, and run a static-only `release_check.ps1` against staging. Do not create `.venv`, change tasks, shortcuts, firewall, or old files during prepare.

- [ ] **Step 5: Implement commit and rollback**

After prepare succeeds, stop owned processes/tasks and swap staging into final. At the exact final path, install the VC++ runtime, create `.venv`, install offline wheels, and run the full release check including ONNX Runtime and spawn. Only after that validation succeeds may final system integration be registered. On failure unregister incomplete new integration if any, remove the failed new tree, restore the previous root, call the old root's `register_startup.ps1`, and restore the old shortcut target. For a cross-directory migration, leave the old root untouched until the new final installation passes validation.

- [ ] **Step 6: Add residual-old-path validation**

Extend `release_check.ps1` with `-ForbiddenRoot` parameters. Recursively inspect JSON string values and fail with the exact field path when a migrated config still references an old install/data root.

Add a static-only validation mode for the staging phase that checks the manifest, packaged assets, configuration shape, and forbidden roots without requiring `.venv`. The normal final validation remains full and must test Python dependencies, ONNX Runtime, and spawn from the final root.

- [ ] **Step 7: Verify transaction tests, deployment tests, and parser**

Run:

```powershell
pytest -q tests/test_install_transaction.py tests/test_configuration_migration.py tests/test_deployment_scripts.py --basetemp D:/减震器测试临时/pytest-temp/transaction-green
Get-ChildItem scripts -Filter *.ps1 | ForEach-Object { $t=$null;$e=$null;[System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$t,[ref]$e)|Out-Null;if($e.Count){throw $e[0]} }
```

- [ ] **Step 8: Commit**

```bash
git add scripts/install.ps1 scripts/swap_install_tree.ps1 scripts/copy_release_tree.ps1 scripts/release_check.ps1 tests/test_install_transaction.py
git commit -m "feat: install transactionally with rollback"
```

---

### Task 5: Safe old-version removal and Control Panel uninstall

**Files:**
- Create: `scripts/register_uninstall.ps1`
- Create: `scripts/remove_install_tree.ps1`
- Modify: `scripts/uninstall.ps1`
- Modify: `scripts/install.ps1`
- Modify: `tests/test_deployment_scripts.py`
- Modify: `tests/test_install_transaction.py`

**Interfaces:**
- `remove_install_tree.ps1 -InstallRoot <path> -ProtectedDataRoot <path>` deletes only a valid marked application tree and refuses a target equal to or containing the protected data root.
- `uninstall.ps1` accepts `-BackupConfiguration` and `-PreserveSharedResources`.
- `register_uninstall.ps1` writes the HKLM uninstall entry for the final root.

- [ ] **Step 1: Write failing safe-removal tests**

Test deletion of a marked temporary application root and rejection of an unmarked directory, drive root, workspace root, and `DataRoot`. Verify only the six allowed configuration files are copied to `uninstall-backup`.

- [ ] **Step 2: Run removal tests and verify RED**

Run: `pytest -q tests/test_install_transaction.py -k "remove or uninstall" --basetemp D:/减震器测试临时/pytest-temp/uninstall-red`

- [ ] **Step 3: Implement reusable marked-tree removal**

Move the current marker guard and application-tree deletion into `remove_install_tree.ps1`. Require resolved target and explicit marker content; log the exact removed root.

- [ ] **Step 4: Implement two uninstall modes**

Full uninstall removes owned tasks, firewall rules, shortcuts, uninstall registry, then the marked tree. Migration cleanup uses `-PreserveSharedResources` and removes only the old marked tree after new final validation.

- [ ] **Step 5: Register Programs and Features entry**

Write `DisplayName`, `DisplayVersion=1.2.0`, `Publisher=温岭轴昇光电`, `InstallLocation`, `DisplayIcon`, `UninstallString`, `QuietUninstallString`, `NoModify=1`, and `NoRepair=1` under `HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\TongxunInspection`.

- [ ] **Step 6: Verify GREEN**

Run: `pytest -q tests/test_install_transaction.py tests/test_deployment_scripts.py --basetemp D:/减震器测试临时/pytest-temp/uninstall-green`

- [ ] **Step 7: Commit**

```bash
git add scripts/register_uninstall.ps1 scripts/remove_install_tree.ps1 scripts/uninstall.ps1 scripts/install.ps1 tests/test_install_transaction.py tests/test_deployment_scripts.py
git commit -m "feat: add safe uninstall and registration"
```

---

### Task 6: Build metadata, version, logs, and operator documentation

**Files:**
- Modify: `scripts/build_release.ps1`
- Modify: `scripts/build_offline_installer.ps1`
- Modify: `dotnet/InspectionInstaller/Program.cs`
- Modify: `dotnet/InspectionInstaller/InstallerProgressForm.cs`
- Modify: `README.md`
- Modify: `docs/工控机迁移与目录配置.md`
- Modify: `tests/test_deployment_scripts.py`

**Interfaces:**
- Produces `install-metadata.json` containing `version`, `requiredProgramBytes`, and `minDataFreeBytes`.

- [ ] **Step 1: Add failing metadata and version tests**

Assert a built release contains `install-metadata.json`, version `1.2.0`, a conservative program-space estimate of `release bytes + 3 * wheelhouse bytes + 512 MiB`, and minimum data free space derived from `debug.min_free_space_mb`.

- [ ] **Step 2: Implement metadata generation and UI version update**

Generate metadata before `MANIFEST.sha256`, include it in the manifest, set the offline builder default to `1.2.0`, and update installer window titles.

- [ ] **Step 3: Add migration event rendering**

Parse `MIGRATION:<level>:<message>` in the progress form, append every event to the visible log, and switch the final log path to `<NewDataRoot>\logs\install.log` after selection while retaining the ProgramData fallback.

- [ ] **Step 4: Update Chinese deployment documentation**

Document custom program/data paths, configuration-only migration, preserved old data, uninstall modes, backup/report locations, and rollback behavior. Remove stale installer version references.

- [ ] **Step 5: Run tests and builds**

Run:

```powershell
$env:TONGXUN_TEST_PYTHON311 = Join-Path $env:APPDATA 'uv\python\cpython-3.11.15-windows-x86_64-none\python.exe'
pytest -q tests/test_deployment_scripts.py tests/test_release_manifest.py --basetemp D:/减震器测试临时/pytest-temp/metadata-green
dotnet build dotnet\InspectionConsole\InspectionConsole.csproj -c Release --no-restore
dotnet build dotnet\InspectionInstaller\InspectionInstaller.csproj -c Release --no-restore "-p:PayloadPath=$((Resolve-Path work\offline-installer\payload.zip).Path)"
```

- [ ] **Step 6: Commit**

```bash
git add scripts/build_release.ps1 scripts/build_offline_installer.ps1 dotnet/InspectionInstaller README.md docs/工控机迁移与目录配置.md tests/test_deployment_scripts.py tests/test_release_manifest.py
git commit -m "docs: document custom installation migration"
```

---

### Task 7: End-to-end migration acceptance and final installer

**Files:**
- Create generated evidence under: `work/acceptance/custom-path-1.2.0/`
- Produce: `work/installer/减震器双工位检测软件安装包-1.2.0.exe`

**Interfaces:**
- Consumes the final release builder and all migration/install scripts.
- Produces acceptance logs, migration report, manifest verification, installer SHA-256, and a field-ready offline package.

- [ ] **Step 1: Create simulated old C-drive installation fixture**

Under `work/acceptance/custom-path-1.2.0/old-install`, create a marked old install with runtime, FTP credentials, station config files, and an old data tree containing sentinel image/result/log files.

- [ ] **Step 2: Run configuration-only migration to simulated D-drive paths**

Use workspace-owned target paths representing `D:\TongxunInspection` and `D:\TongxunInspectionData`. Assert the six config categories migrate, all configured roots change, and old data sentinels are neither copied nor deleted.

- [ ] **Step 3: Inject a failure before commit and prove rollback**

Force release validation failure with a tampered manifest. Assert the old marked root remains, the target final root is absent/restored, and the old startup registration command can be regenerated.

- [ ] **Step 4: Run successful transactional acceptance**

Create the venv only from the bundled Python, install only from wheelhouse, import `onnxruntime`, run `spawn_runtime_check.py`, verify the release manifest, and validate no JSON contains the old roots.

- [ ] **Step 5: Run full automated verification**

Run:

```powershell
$env:TONGXUN_TEST_PYTHON311 = Join-Path $env:APPDATA 'uv\python\cpython-3.11.15-windows-x86_64-none\python.exe'
pytest -q --ignore=tests/test_station1_classifier_outer_crop.py --basetemp D:/减震器测试临时/pytest-temp/full-120
Get-ChildItem scripts -Filter *.ps1 | ForEach-Object { $t=$null;$e=$null;[System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$t,[ref]$e)|Out-Null;if($e.Count){throw $e[0]} }
dotnet build dotnet\InspectionConsole\InspectionConsole.csproj -c Release --no-restore
```

Record the known external-sample test boundary separately; do not report missing `<数据根目录>` samples as a migration regression.

- [ ] **Step 6: Build and inspect final package**

Run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_offline_installer.ps1 -Version 1.2.0
Get-FileHash work\installer\减震器双工位检测软件安装包-1.2.0.exe -Algorithm SHA256
```

Inspect `payload.zip` for exactly one migration engine, discovery script, uninstall registration script, and no `__pycache__` or nested `config/config` entries.

- [ ] **Step 7: Archive obsolete installer packages**

Move prior `1.1.x` installers into `work/installer/obsolete` after resolving and verifying both source and destination remain under `work/installer`. Do not delete them.

- [ ] **Step 8: Record acceptance without broad staging**

Acceptance outputs stay under ignored `work/`. Do not run broad `git add` commands in the dirty worktree. If Task 7 requires a tracked correction, stage only the exact corrected file paths and commit those paths explicitly.

