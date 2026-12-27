# Predictive Query Optimization 1.1.0

Test SQL rewrites, indexes and transaction performance on PostgreSQL copies.
English is now available in connection setup, query analysis, transaction checks,
history, experiments, training and the guided demo.

## Interface language

Select **English** in the **Language** menu on the home screen or in Settings.
Russian remains the default. Save edits and results before switching languages.
The workspace reopens, remembers your choice and clears session passwords.
Use `--language en` or `--language ru` for a single session. Your SQL, database names
and saved screenshots stay in their original language.

[Explore the recorded demo](https://alexandch.github.io/predictive-query-optimization/?lang=en#demo)
using synthetic data in a browser without connecting to PostgreSQL.
For a live run with local PostgreSQL tools, use `python scripts/demo.py --language en`
from the [source environment](../README.md#run-from-source).

## Downloads and installation

| Platform | Download | Installation |
| --- | --- | --- |
| Windows 10/11 x64 | [PredictiveQueryOptimization-Setup-1.1.0.exe](https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/PredictiveQueryOptimization-Setup-1.1.0.exe) | Run the installer for the current user. |
| Linux x86_64 | [PredictiveQueryOptimization-1.1.0-Linux-x86_64.tar.gz](https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/PredictiveQueryOptimization-1.1.0-Linux-x86_64.tar.gz) | Extract with `tar -xzf`, then run `./PredictiveQueryOptimization/PredictiveQueryOptimization`. |
| macOS Apple Silicon | [PredictiveQueryOptimization-1.1.0-macOS-arm64.zip](https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/PredictiveQueryOptimization-1.1.0-macOS-arm64.zip) | Unzip and move the app to Applications. |

Compare the download with [SHA256SUMS.txt](https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/SHA256SUMS.txt) using `Get-FileHash`,
`sha256sum` or `shasum -a 256`. The Windows and macOS builds lack a trusted publisher
signature. The macOS app has not been notarized. Your OS may block launch. Follow
your system's security policy.

### Qt libraries on Ubuntu 24.04

The Linux build targets Ubuntu 24.04. Earlier distributions are unverified.
If Qt cannot find `libEGL.so.1` or XCB libraries, install the following dependencies.

```sh
sudo apt update
sudo apt install libegl1 libgl1 libglib2.0-0t64 libfontconfig1 fonts-dejavu-core libdbus-1-3 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-xinerama0
```

## First connection

- Connect to a trusted PostgreSQL server, select schemas and verify access.
- To create copies, install `pg_dump` and `pg_restore` and grant the test role `CREATEDB` on the test server.
- Use an isolated environment for measured trials. They can create indexes, change data and commit transactions on copies.
- Treat the plan-based estimate as approximate. Compare the baseline, index, rewrite and combined changes. Check returned rows, final data and timing variability.

[Source code](https://github.com/Alexandch/predictive-query-optimization/tree/v1.1.0)
· [Report an issue](https://github.com/Alexandch/predictive-query-optimization/issues)
· GPL-3.0-only. Third-party components retain their own licenses.
