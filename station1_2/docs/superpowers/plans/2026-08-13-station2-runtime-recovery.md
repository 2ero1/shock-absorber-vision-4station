# Station2 Runtime Recovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver V1.2.9 with reliable first-trigger handling, station2 recovery, final-angle UI synchronization, calibrated migration, and separate expandable station runtime histories.

**Architecture:** Keep the existing independent worker/process and PLC register contracts. Close the station2 state machine at every terminal path, carry the already-normalized PLC angle into the UI event, preserve only intentional field configuration during migration, and treat PLC events as station history rather than station readiness.

**Tech Stack:** Python 3.11, pytest, .NET 9 WPF, PowerShell 5.1-compatible deployment scripts.

## Global Constraints

- Do not change the station2 final angle calculation or PLC angle register semantics.
- Keep S1 addresses 0/1 and S2 addresses 6/7/8.
- Keep trigger values 1=config1 and 2=config2.
- Build and test Python only with Python 3.11 x64.
- Publish as V1.2.9 everywhere.

---

### Task 1: Calibrated upgrade migration

**Files:** `scripts/migrate_configuration.py`, `tests/test_configuration_migration.py`

- [ ] Add a failing test proving the known 1.2.7 station2 config1 defaults upgrade to 22/42/0.35 while unrelated edits remain.
- [ ] Run the focused migration test and confirm it fails on the old merge behavior.
- [ ] Add a narrow conditional calibration rule and migration-report entry.
- [ ] Run all configuration migration tests.

### Task 2: Station2 trigger and recovery state machine

**Files:** `src/tongxun_inspection/communication/plc_server.py`, `src/tongxun_inspection/workers.py`, `tests/test_plc_server.py`, `tests/test_workers.py`

- [ ] Add failing tests for accepting the first high trigger and requiring a later low-to-high rearm.
- [ ] Add failing worker tests for diagnostic trigger stages and READY after success, timeout, and trigger error.
- [ ] Initialize the fresh PLC handshake as armed and emit station2 recovery events on every terminal path.
- [ ] Run PLC and worker regression tests.

### Task 3: Final angle and separated station histories

**Files:** `src/tongxun_inspection/workers.py`, `dotnet/InspectionConsole/ViewModels/StationViewModel.cs`, `dotnet/InspectionConsole/ViewModels/MainViewModel.cs`, `dotnet/InspectionConsole/MainWindow.xaml`, `tests/test_workers.py`, `tests/test_deployment_scripts.py`

- [ ] Add failing tests proving S2 RESULT contains the PLC-normalized angle, NG clears it, PLC events do not replace readiness, and two expanders exist.
- [ ] Pass `PlcInspectionResult.angle_deg` through RESULT and reset the WPF angle for no-angle results.
- [ ] Add per-station observable histories and two expandable runtime panels.
- [ ] Compile the WPF application and run focused tests.

### Task 4: Version and package

**Files:** all source-controlled version declarations, version tests, release scripts and README.

- [ ] Change every 1.2.8 declaration to 1.2.9 and update exact version assertions.
- [ ] Run source scans proving no active 1.2.8 declaration remains outside historical work output.
- [ ] Run the Python 3.11 target suite, eight-image field regression, .NET build, and static release check.
- [ ] Build `减震器双工位检测软件安装包-1.2.9.exe` and record its SHA-256.

