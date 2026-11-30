"""Run the checkout directly with Python 3.10+ on Windows, macOS or Linux."""

import sys
from pathlib import Path

if __name__ == "__main__":
    if sys.version_info < (3, 10):
        sys.exit("Python 3.10+ is required. Open index.html to view the offline dashboard.")
    if sys.argv[1:] == ["--check-market-python"]:
        from importlib.metadata import PackageNotFoundError, version
        from importlib.util import find_spec

        try:
            has_market = version("baostock") == "0.9.4"
        except PackageNotFoundError:
            has_market = False
        sys.exit(0 if has_market or (find_spec("venv") and find_spec("ensurepip")) else 1)
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from quant_assistant.cli import main

    sys.exit(main(sys.argv[1:] or ["dashboard"]))
