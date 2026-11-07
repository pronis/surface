"""Lighthouse over every cockpit page, away from the owner's live session.

Loads the served cockpit (hai-cockpit.service, :18704), the real page behind the
real headers, but points its socket at selftest's stub gateway and opens it in a
throwaway profile: the live gateway would attach the live terminals and hear the
page's saves. Every page gets three runs (compare medians, never one report),
and the medians print as one line each; the reports stay in --out.

    .venv/bin/python cockpit/lighthouse.py [--runs 3] [--pages morning board] [--out DIR]

What the scores leave out: this is Chromium, the window is WebKitGTK; the panels
hold the stub's data, and the board's snapshot needs a token this never holds;
`--throttling-method=provided` times this box, so the page is graded as the
desktop app it is, not against a phone on a slow network.
"""
import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import selftest  # noqa: E402

LIGHTHOUSE = "lighthouse@13.6.0"
SERVED = "http://127.0.0.1:18704/index.html"


def audit(url: str, out: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="cockpit-lighthouse-") as profile:
        subprocess.run(
            ["npx", "-y", LIGHTHOUSE, url, "--preset=desktop", "--throttling-method=provided",
             "--output=json", "--output=html", f"--output-path={out}", "--quiet",
             f"--chrome-path={selftest.chrome_binary()}",
             "--chrome-flags=--headless=new --no-sandbox --mute-audio --hide-scrollbars "
             f"--user-data-dir={profile}"],
            check=True,
        )


def summary(page: str, reports: list[dict]) -> str:
    def score(name: str) -> int:
        return round(statistics.median(r["categories"][name]["score"] * 100 for r in reports))

    def ms(name: str) -> float:
        return statistics.median(r["audits"][name]["numericValue"] for r in reports)

    return (f"{page:10} perf {score('performance'):3} a11y {score('accessibility'):3} "
            f"practices {score('best-practices'):3} seo {score('seo'):3} | "
            f"lcp {ms('largest-contentful-paint'):.0f}ms tbt {ms('total-blocking-time'):.0f}ms")


def main() -> int:
    parser = argparse.ArgumentParser(description="Lighthouse over every cockpit page")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--pages", nargs="*")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    # The stub answers the gate's layout, not the shipped one: a page only the
    # shipped one has (inbox) is unknown there and the page falls back to Morning.
    pages = args.pages or [p["id"] for p in selftest.gate_layout()["pages"]]
    assert pages, "no pages to audit"
    out = args.out or Path(tempfile.mkdtemp(prefix="cockpit-lighthouse-reports-"))
    out.mkdir(parents=True, exist_ok=True)

    server = ThreadingHTTPServer(("127.0.0.1", selftest.PORT), selftest.Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    warnings = set()
    for page in pages:
        reports = []
        for run in range(1, args.runs + 1):
            audit(f"{SERVED}?gw=ws://127.0.0.1:{selftest.PORT}/ws&token=selftest&mode={page}",
                  out / f"{page}-{run}")
            reports.append(json.loads((out / f"{page}-{run}.report.json").read_text()))
            warnings.update(reports[-1].get("runWarnings", []))
        print(summary(page, reports), flush=True)
    # A browser extension or a slow CPU means the score is not the page's.
    for warning in sorted(warnings):
        print("warning:", warning)
    print("reports:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
