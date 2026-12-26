import csv
import json
from pathlib import Path
from statistics import mean, median
import unittest

from scripts.build_site import FILES, with_downloads


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class PublicSiteTest(unittest.TestCase):
    def test_isolated_static_content(self):
        for name in FILES:
            path = WEB / name
            self.assertTrue(path.is_file() and not path.is_symlink())
            if path.suffix not in {".ttf", ".png"}:
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)pqo_(demo|replay)_|127\.0\.0\.1|[A-Z]:\\|password=")
        sample = ROOT / "examples/transactions/retail-demo-stock-adjustment.sql"
        self.assertEqual((WEB / "retail.sql").read_text(encoding="utf-8"), sample.read_text(encoding="utf-8"))

    def test_every_displayed_pair_against_the_70_measurements(self):
        js = (WEB / "benchmark.js").read_text(encoding="utf-8")
        data = json.loads(js.removeprefix("const benchmark = ").strip().removesuffix(";"))
        with (WEB / "measurements.csv").open(encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 70)
        controls = [float(r["transaction_ms"]) for r in rows if r["variant"] == "original"]
        self.assertEqual(len(controls), 40)
        self.assertAlmostEqual(median(controls), data["original"]["time"], places=5)
        for key in ("indexes", "rewrite", "combined"):
            series = []
            for n in ("1", "2"):
                positions = [i for i, row in enumerate(rows) if row["variant"] == key and row["series"] == n]
                self.assertEqual(len(positions), 5)
                for i in positions:
                    for side in (-1, 1):
                        self.assertEqual(rows[i + side]["variant"], "original")
                        self.assertEqual(rows[i + side]["repeat"], rows[i]["repeat"])
                phases = [median(float(rows[i + side]["transaction_ms"]) for i in positions)
                          for side in (-1, 0, 1)]
                for actual, shown in zip(phases, data[key]["series"][int(n) - 1], strict=True):
                    self.assertAlmostEqual(actual, shown, delta=0.00501)
                series.append(phases)
            self.assertAlmostEqual(mean((a + c) / 2 for a, b, c in series), data[key]["control"], places=5)
            self.assertAlmostEqual(mean(b for a, b, c in series), data[key]["time"], places=5)

    def test_downloads_only_for_complete_stable_releases(self):
        page = (WEB / "index.html").read_text(encoding="utf-8")
        def release(version):
            names = [f"PredictiveQueryOptimization-Setup-{version}.exe",
                     f"PredictiveQueryOptimization-{version}-Linux-x86_64.tar.gz",
                     f"PredictiveQueryOptimization-{version}-macOS-arm64.zip", "SHA256SUMS.txt"]
            return dict(tag_name=f"v{version}", draft=False, prerelease=False,
                        assets=[dict(name=name, size=1, state="uploaded") for name in names])

        record = release("1.0.0")
        for bad in [{"draft": True}, {"prerelease": True}, {"assets": record["assets"][:-1]}]:
            self.assertEqual(with_downloads(page, [record | bad]), page)
        latest = release("1.1.0")
        incomplete = release("1.2.0")
        incomplete["assets"].pop()
        ready = with_downloads(page, [record, incomplete, latest])
        self.assertNotIn('id="systems" hidden', ready)
        self.assertNotIn('id="checksum" hidden', ready)
        self.assertIn('data-en="Download PQO 1.1.0">Скачать PQO 1.1.0</h2>', ready)
        self.assertIn('/releases/tag/v1.1.0"', ready)
        self.assertNotIn("/download/v1.0.0/", ready)
        for asset in latest["assets"]:
            self.assertEqual(ready.count("/download/v1.1.0/" + asset["name"]), 1)
        self.assertIn("/download/v1.0.0/", with_downloads(page, [incomplete, record]))

    def test_screenshots_for_both_languages_are_published(self):
        page = (WEB / "index.html").read_text(encoding="utf-8")
        for name in ("overview", "comparison", "series"):
            self.assertIn(f'href="{name}.png" data-en-src="{name}-en.png"', page)
            for suffix in (".png", "-en.png"):
                self.assertIn(name + suffix, FILES)
