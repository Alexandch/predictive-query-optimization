"""Stage only the public website. Use verified asset names from a published release."""

import json
from pathlib import Path
import re
import shutil
import sys


RELEASES = "https://github.com/Alexandch/predictive-query-optimization/releases"
FILES = (
    "app.js", "benchmark.js", "index.html", "style.css", "mark.svg", "measurements.csv",
    "retail.sql", "overview.png", "comparison.png", "series.png",
    "overview-en.png", "comparison-en.png", "series-en.png", "fonts/Manrope.ttf", "fonts/OFL.txt",
)


def with_downloads(html, releases):
    stable = [r for r in releases if not r["draft"] and not r["prerelease"]
              and re.fullmatch(r"v\d+\.\d+\.\d+", r["tag_name"])]
    for release in sorted(stable, key=lambda r: tuple(map(int, r["tag_name"][1:].split("."))), reverse=True):
        tag = release["tag_name"]
        version = tag[1:]
        names = {
            'data-os="win"': f"PredictiveQueryOptimization-Setup-{version}.exe",
            'data-os="mac"': f"PredictiveQueryOptimization-{version}-macOS-arm64.zip",
            'data-os="linux"': f"PredictiveQueryOptimization-{version}-Linux-x86_64.tar.gz",
            'id="checksum" hidden': "SHA256SUMS.txt",
        }
        published = {a["name"] for a in release["assets"] if a["state"] == "uploaded" and a["size"] > 0}
        if not published.issuperset(names.values()):
            continue
        for anchor, name in names.items():
            source = f'{anchor} href="{RELEASES}"'
            if html.count(source) != 1:
                raise ValueError(f"Missing download slot: {anchor}")
            html = html.replace(source, f'{anchor.removesuffix(" hidden")} href="{RELEASES}/download/{tag}/{name}"')
        return (html.replace('id="systems" hidden', 'id="systems"')
                .replace('id="pending"', 'id="pending" hidden')
                .replace(f'id="notes" hidden href="{RELEASES}"', f'id="notes" href="{RELEASES}/tag/{tag}"')
                .replace('>Скачать PQO</h2>', f'>Скачать PQO {version}</h2>')
                .replace('data-en="Download PQO">Скачать PQO ', f'data-en="Download PQO {version}">Скачать PQO '))
    return html


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    out = root / "build" / "pages"
    releases = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    for name in FILES:
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "web" / name, target)
    if {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()} != set(FILES):
        raise SystemExit("Unexpected files in build/pages")
    index = out / "index.html"
    index.write_text(with_downloads(index.read_text(encoding="utf-8"), releases), encoding="utf-8")
