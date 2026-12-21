# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import sys
from importlib.metadata import PackageNotFoundError, distribution
import tomllib

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path.cwd()
if not (ROOT / "src" / "pqo").is_dir():
    ROOT = Path(SPECPATH).resolve().parent.parent

datas = [
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "database/vendor/pagila/LICENSE.txt"), "licenses/pagila"),
    (str(ROOT / "assets" / "pqo.ico"), "assets"),
    (str(ROOT / "examples" / "manual-check-queries.sql"), "examples"),
    (str(ROOT / "examples" / "logistics-index-check.sql"), "examples"),
    (str(ROOT / "examples" / "logistics-rewrite-check.sql"), "examples"),
    (str(ROOT / "examples" / "retail-scalar-aggregate-rewrite.sql"), "examples"),
    (str(ROOT / "examples" / "logistics-distinct-join-rewrite.sql"), "examples"),
    (str(ROOT / "examples" / "university-unseen"), "examples/university-unseen"),
    (str(ROOT / "examples" / "defense"), "examples/defense"),
    (str(ROOT / "examples" / "transactions"), "examples/transactions"),
    (str(ROOT / "models"), "models"),
    (str(ROOT / "database" / "init"), "database/init"),
    (str(ROOT / "dataset" / "postgresql" / "aviation_dataset.csv"), "dataset/postgresql"),
    (
        str(ROOT / "dataset" / "postgresql" / "multidomain_dqn_augmented.jsonl"),
        "dataset/postgresql",
    ),
]
datas += [
    entry
    for entry in collect_data_files("xgboost")
    if Path(entry[0]).name in {"VERSION", "py.typed"}
]

# Retain third-party notices shipped with the runtime wheels.
for package in (
    "PyQt6", "PyQt6-Qt6", "PyQt6-sip", "psycopg", "psycopg-binary", "sqlglot",
    "psutil", "joblib", "numpy", "pandas", "scipy", "scikit-learn", "xgboost",
    "torch", "threadpoolctl", "python-dateutil", "six", "sympy", "mpmath",
    "typing-extensions", "filelock", "jinja2", "markupsafe", "networkx", "fsspec",
    "cloudpickle", "narwhals", "tzdata", "packaging", "pyinstaller",
):
    try:
        dist = distribution(package)
    except PackageNotFoundError:
        # Transitive dependencies vary by OS and version (e.g. dateutil 4 dropped six).
        continue
    for entry in dist.files or ():
        if entry.parts[0].endswith(".dist-info") and (
            "licenses" in entry.parts or entry.name.lower().startswith(("license", "notice", "copying"))
        ):
            target = Path("licenses", package, *entry.parts[1:-1])
            datas.append((str(entry.locate()), str(target)))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    datas.append((str(python_license), "licenses/python"))

hiddenimports = [
    "sklearn.compose._column_transformer",
    "sklearn.pipeline",
    "sklearn.preprocessing._encoders",
    "sqlglot.dialects.postgres",
    "xgboost.sklearn",
]

analysis = Analysis(
    [str(ROOT / "packaging" / "desktop_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=collect_dynamic_libs("xgboost"),
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "IPython",
        "PIL",
        "_pytest",
        "matplotlib",
        "notebook",
        "pytest",
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="PredictiveQueryOptimization",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon=str(ROOT / "assets" / "pqo.ico"),
)

collection = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="PredictiveQueryOptimization",
)

if sys.platform == "darwin":
    with (ROOT / "pyproject.toml").open("rb") as metadata:
        version = tomllib.load(metadata)["project"]["version"]
    app = BUNDLE(
        collection,
        name="PredictiveQueryOptimization.app",
        icon=str(ROOT / "assets" / "pqo.ico"),
        bundle_identifier="org.pqo.PredictiveQueryOptimization",
        version=version,
    )
