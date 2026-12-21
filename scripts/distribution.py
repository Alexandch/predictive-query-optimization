"""Generate the Homebrew cask and WinGet manifests from verified release hashes."""

from argparse import ArgumentParser
import hashlib
from pathlib import Path
import re
import tomllib


PROJECT = "PredictiveQueryOptimization"
ID = f"Alexandch.{PROJECT}"
ROOT = Path(__file__).resolve().parents[1]
GITHUB = "https://github.com/Alexandch/predictive-query-optimization"
HOME = "https://alexandch.github.io/predictive-query-optimization/"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def generate(directory: Path, version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("A stable release is required")
    base = f"{GITHUB}/releases/download/v{version}"
    win = f"{PROJECT}-Setup-{version}.exe"
    mac = f"{PROJECT}-{version}-macOS-arm64.zip"
    known = {}
    for line in (directory / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines():
        value, name = line.split()
        if not re.fullmatch("[a-f0-9]{64}", value) or name in known:
            raise ValueError("Invalid checksum list")
        known[name] = value
    for name in (win, mac):
        if digest(directory / name) != known[name]:
            raise ValueError(f"Hash mismatch for {name}")

    casks = ROOT / "Casks"
    casks.mkdir(exist_ok=True)
    (casks / "predictive-query-optimization.rb").write_text(f'''cask "predictive-query-optimization" do
  version "{version}"
  sha256 "{known[mac]}"

  url "{GITHUB}/releases/download/v#{{version}}/{PROJECT}-#{{version}}-macOS-arm64.zip"
  name "Predictive Query Optimization"
  desc "Compare query rewrites and indexes on PostgreSQL test databases"
  homepage "{HOME}"

  depends_on arch: :arm64

  app "{PROJECT}.app"
end
''', encoding="utf-8")

    target = ROOT / "packaging" / "winget" / "manifests" / "a" / "Alexandch" / PROJECT / version
    target.mkdir(exist_ok=True, parents=True)

    def manifest(kind, suffix, body):
        content = f"""# yaml-language-server: $schema=https://aka.ms/winget-manifest.{kind.lower()}.1.28.0.schema.json

PackageIdentifier: {ID}
PackageVersion: {version}
{body}ManifestType: {kind}
ManifestVersion: 1.28.0
"""
        (target / f"{ID}{suffix}.yaml").write_text(content, encoding="utf-8")

    manifest("version", "", "DefaultLocale: en-US\n")
    manifest("installer", ".installer", f"""InstallerType: inno
Scope: user
UpgradeBehavior: install
Installers:
  - Architecture: x64
    InstallerUrl: {base}/{win}
    InstallerSha256: {known[win].upper()}
    ProductCode: '{{8C346D60-073E-46AF-AEA5-F25365CD8C7D}}_is1'
""")
    manifest("defaultLocale", ".locale.en-US", f"""PackageLocale: en-US
Publisher: Alexandch
PublisherUrl: https://github.com/Alexandch
PublisherSupportUrl: {GITHUB}/issues
PackageName: Predictive Query Optimization
PackageUrl: {HOME}
License: GPL-3.0-only
LicenseUrl: {GITHUB}/blob/v{version}/LICENSE
ShortDescription: Compare SQL rewrites, indexes and transaction performance on PostgreSQL test copies.
Description: Desktop application with a Russian interface for PostgreSQL plan inspection, query time estimation, index trials, transaction replay and concurrency testing.
Tags:
  - database
  - postgresql
  - sql
ReleaseNotesUrl: {GITHUB}/releases/tag/v{version}
""")
    manifest("locale", ".locale.ru-RU", """PackageLocale: ru-RU
Publisher: Alexandch
PackageName: Predictive Query Optimization
ShortDescription: Проверка индексов, переписывания SQL и производительности транзакций на копиях PostgreSQL.
Description: Настольное приложение для анализа планов и прогноза времени запросов, сравнения транзакций и проверки параллельной нагрузки на тестовых копиях.
""")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Downloaded Windows, macOS and SHA256SUMS.txt files")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    generate(args.directory, version)
