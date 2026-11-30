# Installer Progress And Runtime Detection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a self-contained 1.1.2 installer with visible progress, direct upgrade support, and verified MVS/SCMVS path detection.

**Architecture:** `install.ps1` remains the privileged installation engine and emits machine-readable progress events. The WinForms bootstrapper streams those events into a dedicated progress form. Detection functions read uninstall registry entries and validate exact DLL/EXE candidates before updating `runtime.json`.

**Tech Stack:** Windows PowerShell 5.1, .NET 9 WinForms self-contained win-x64, Python 3.11 portable runtime, pytest.

## Global Constraints

- The industrial PC must not require Visual Studio, PowerShell 7, system Python, or network access.
- Direct upgrade preserves `DataRoot` and rebuilds only the installed application environment.
- MVS is detected and reported but never copied or modified.
- SCMVS configuration is written only when `FtpServerTool.exe` exists.
- Hardware camera and PLC validation remains outside automated acceptance.

---

### Task 1: Runtime detection and direct upgrade

**Files:**
- Modify: `scripts/install.ps1`
- Modify: `scripts/release_check.ps1`
- Test: `tests/test_deployment_scripts.py`

**Interfaces:**
- Consumes: uninstall registry `DisplayName`, `InstallLocation`, and `UninstallString`; existing `runtime.json`.
- Produces: `Find-MvsRuntimeDll -> string`, `Find-ScmvsFtpTool -> string`, progress lines formatted as `PROGRESS:<0-100>:<message>`.

- [ ] Add failing tests asserting registry-derived detection, verified candidate files, upgrade task stopping, and progress events.
- [ ] Run `pytest tests/test_deployment_scripts.py -q` and confirm the new tests fail for the missing behavior.
- [ ] Implement exact-path detection, preserve a valid old SCMVS path, stop only the two owned scheduled tasks, and emit progress events.
- [ ] Exclude `prerequisites/python-runtime` from the business `images` directory rule.
- [ ] Run the focused tests and PowerShell 5.1 parser checks.

### Task 2: Streaming installer progress window

**Files:**
- Create: `dotnet/InspectionInstaller/InstallerProgressForm.cs`
- Modify: `dotnet/InspectionInstaller/Program.cs`
- Test: `tests/test_deployment_scripts.py`

**Interfaces:**
- Consumes: asynchronous stdout/stderr lines from `powershell.exe` and `PROGRESS` events.
- Produces: one installation window with `ProgressBar`, current-step label, scrollable log, success state, and detailed failure state.

- [ ] Add failing tests for a dedicated progress form, redirected live output callbacks, progress parsing, and visible error details.
- [ ] Run the focused test and confirm failure because the progress form does not exist.
- [ ] Implement `InstallerProgressForm` and change `Program.Main` to run it after confirmation.
- [ ] Build `InspectionInstaller.csproj` self-contained for `win-x64` and require zero warnings/errors.

### Task 3: Offline package and isolated acceptance

**Files:**
- Modify: `scripts/build_release.ps1`
- Modify: `scripts/build_offline_installer.ps1`
- Verify: `work/offline-installer/release/tongxun-inspection-1.1.2`
- Produce: `work/installer/减震器双工位检测软件安装包-1.1.2.exe`

**Interfaces:**
- Consumes: complete portable Python source and local .NET package source.
- Produces: one self-contained installer and SHA-256 checksum.

- [ ] Rebuild release 1.1.2 and verify the bundled Python files and manifest.
- [ ] Create a new venv under `work/installer-acceptance-1.1.2` using only bundled Python.
- [ ] Install all wheelhouse dependencies offline and install the application wheel.
- [ ] Run dependency imports and `scripts/spawn_runtime_check.py` from the isolated venv.
- [ ] Run deployment tests, relevant PLC tests, PowerShell parsing, and both .NET builds.
- [ ] Move obsolete 1.1.1 installer into `work/installer/obsolete`, then report final size and SHA-256.

