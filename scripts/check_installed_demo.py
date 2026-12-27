"""Exercise an installed distribution in an empty client directory, outside the checkout."""
import argparse
from importlib.metadata import distribution
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen


def require(condition, explanation):
    if not condition:
        raise RuntimeError(explanation)


def check_files(full):
    package = distribution("nexus-quantos")
    files = {path.as_posix() for path in package.files or ()}
    require("examples/demo_snapshot/price_cache/2330.csv" in files, "Need a wheel with the historical sample")
    require(("frontend/dist/index.html" in files) == full, "Unexpected dashboard build")
    for name in files:
        if name.endswith(".db"):
            require(name in {"examples/demo_snapshot/market_data_demo.db", "examples/demo_snapshot/institutional_demo.db"},
                    "Unexpected database in the wheel")
        require(not name.startswith(("frontend/app/", "data/", "reports/", "price_cache/"))
                and ".env" not in Path(name).name, "Unexpected working files in the wheel")
    return package.version


def check_studies(cli, root, env):
    def run(*args):
        result = subprocess.run([cli, *args], cwd=root, env=env, check=True, timeout=120,
                                encoding="utf-8", stdout=subprocess.PIPE)
        return result.stdout

    study = json.loads(run("risk", "2330:0.3,2603:0.3", "--source", "demo", "--json", "--html", "risk.html"))
    require(len(study["series"]) == 61 and study["end"] == "2026-12-21", "Portfolio history unavailable")
    require('id="review-data"' in (root / "risk.html").read_text(encoding="utf-8"), "Missing portfolio renderer")
    allocation = json.loads(run("hrp", "--source", "demo", "--symbols", "2330,2454,2317,2382",
                                "--days", "120", "--max-weight", "0.30"))
    weights = allocation["weights"]
    require(len(weights) == 4 and max(weights.values()) <= .30
            and math.isclose(sum(weights.values()), 1), "Unexpected portfolio allocation")
    require("7/7 functional checks completed" in run("tour"), "Offline tour failed")
    require((root / "reports/2330_interactive.html").is_file(), "Missing offline chart")
    require(any((root / "reports").glob("2330_*.png")), "Missing PNG")


def check_demo(cli, root, env, version, full):
    log = root / "demo.log"
    with log.open("wb") as output, subprocess.Popen(
        [cli, "demo", "--port", "0"], env=env, cwd=root, stdout=output, stderr=subprocess.STDOUT,
    ) as server:
        try:
            deadline = time.monotonic() + 150
            while server.poll() is None and time.monotonic() < deadline:
                match = re.search(r"Uvicorn running on (http://127\.0\.0\.1:\d+)", log.read_text(errors="replace"))
                if match:
                    origin = match[1]
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("Demo failed to start")

            def read(path):
                with urlopen(origin + path, timeout=60) as response:
                    return response.read()

            require(json.loads(read("/health"))["version"] == version, "Installed and running versions disagree")
            index = read("/?lang=en")
            if full:
                assets = re.findall(rb'(?:src|href)="(/assets/[\w.\-]+)"', index)
                require(any(path.endswith(b".js") for path in assets), "Dashboard entry script missing")
                for path in assets:
                    require(read(path.decode()), "Missing dashboard asset")
                report = read("/decision?lang=en&symbol=2603")
            else:
                report = index
            require(b'id="dataset"' in report and b'id="ticket"' in report, "Closing report unavailable")
            payload = re.search(rb'<script [^>]*id="dataset"[^>]*>(.*?)</script>', report, re.S)
            cards = json.loads(payload[1])
            require(len(cards) == 9 and all(c["date"] == "2026-12-21" for c in cards), "Incomplete closes")
            require(sum(c["research"]["fscore"] is not None for c in cards) == 8, "Quarterly checks missing")
            require(b'id="orderCode"' in read("/terminal?symbol=2603&view=ems"), "Missing paper ticket")
            quote = json.loads(read("/api/terminal/paper-quote/2603"))
            require(quote["band"] == [226.5, 276.5] and quote["close"] == 262., "Paper prices unavailable")
            account = json.loads(read("/api/terminal/account"))
            require(account["frozen_demo"] and account["simulation"] and account["positions"] == {}
                    and account["cash_balance_twd"] == 10_000_000, "Expected an isolated paper account")
        except Exception:
            print(log.read_text(errors="replace")[-2000:], file=sys.stderr)
            raise
        finally:
            if server.poll() is None:
                server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
                raise
        require(server.returncode == 0, "Server did not shut down cleanly")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="Expect the React dashboard inside the wheel")
    options = parser.parse_args()
    cli = Path(sys.executable).parent / ("quantos.exe" if os.name == "nt" else "quantos")
    require(cli.is_file(), "Activate an environment containing the installed wheel")
    version = check_files(options.full)
    with tempfile.TemporaryDirectory(prefix="quantos-client-") as tmp:
        root = Path(tmp)
        env = {k: v for k, v in os.environ.items() if k in (
            "PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "VIRTUAL_ENV",
        )}
        env.update(HOME=tmp, USERPROFILE=tmp, QUANT_HOME=tmp, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                   QUANTOS_OFFLINE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        check_studies(cli, root, env)
        check_demo(cli, root, env, version, options.full)
        require(not (root / "strategy.db").exists(), "Demo wrote to the client account")
    surface = "Command Center" if options.full else "Closing report"
    print(f"[OK] QuantOS {version} · {surface} · installed wheel · tour, risk, HRP and paper account")


if __name__ == "__main__":
    main()
