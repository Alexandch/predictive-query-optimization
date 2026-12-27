# Windows packaging and cross-platform releases

PyInstaller and Inno Setup 6 build the Windows 10/11 x64 installer. It includes Python,
Qt, dependencies and selected models. Connect to PostgreSQL separately. The package
and installer versions live in [pyproject.toml](../pyproject.toml) and
[installer.iss](../packaging/installer.iss).

## Build

Create `.venv` and install Inno Setup 6. The verified build environment uses Windows
x64 with Python 3.13.3. Test other configurations independently.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

The script installs the `desktop,build` dependency groups, creates the icon, builds
the executable, smoke-tests Qt and model loading, then builds the installer.

- `dist/PredictiveQueryOptimization` contains the application.
- `dist/installer/PredictiveQueryOptimization-Setup-<version>.exe` is the installer.

Use `-SkipInstaller` to build just the application or `-SkipDependencyInstall` to
reuse installed dependencies. A regular build clears the PyInstaller cache.
`-Incremental` retains it. Use a clean build for release verification.

## Verify the distribution

```powershell
.\dist\PredictiveQueryOptimization\PredictiveQueryOptimization.exe --smoke-test
```

Also run with `QT_QPA_PLATFORM=windows` and check repeated predictions, error and
cancellation handling, source switching and measured trials on a separate server.
Offscreen tests do not exercise native Windows events. See [testing](testing.md)
for clean-profile and executable automation.

Windows index inference uses NumPy exports of the same DQN weights. Deep analysis
does not load PyTorch. Update the app and its artifacts together when changing
features or models. `Prediction features are missing` signals an incompatible
feature contract. Do not insert zeros for missing features.

If policy blocks an unsigned build, obtain a trusted signature or consult the
administrator. The application must leave system policy unchanged.

## Installation and user data

The default destination is `%LOCALAPPDATA%\Programs\PredictiveQueryOptimization`.
Setup creates a Start menu shortcut and an optional desktop shortcut.
Uninstall from Windows Settings or with `unins000.exe`.

Local logs and results live in `%LOCALAPPDATA%\PredictiveQueryOptimization\artifacts`.
Settings use QSettings. Isolate the paths with `PQO_APP_DATA_ROOT` and
`PQO_SETTINGS_FILE`. Before releasing, test an upgrade on a separate profile
and verify the selected model, its backup and connection profiles survive.

## Release for all three platforms

1. Update `pyproject.toml` and `packaging/installer.iss`. Add `docs/release-<version>.md` with build details and limitations.
2. Open **Desktop builds** in GitHub Actions. A normal manual run checks the builds. Enable `publish` to release from `main` only. Retry a canceled macOS job if runners were unavailable.
3. If all three builds succeeded but publishing failed, first check whether the release already exists. If it does not, push a lightweight `v<version>` tag at the tested commit to `origin` and specify the original run ID in `existing_run` when retrying publication. A conflicting tag or incomplete build blocks publication.
4. A successful release tags the tested commit and publishes three packages with `SHA256SUMS.txt`. **Publish PQO website** updates the site. Its download page selects the latest stable release with a complete asset set. Update the links in the [README](../README.md#download) for the new version.
5. Download the EXE, ZIP and `SHA256SUMS.txt` to `build/releases`. Run `python scripts/distribution.py build/releases` to check hashes, update the Cask and generate local WinGet files under `artifacts/publication/winget/manifests`. Pass the directory containing the four YAML files to `winget validate --manifest`. Submit to the central WinGet catalog separately.
