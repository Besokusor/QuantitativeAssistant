"""Run the checkout directly with Python 3.10+ on Windows, macOS or Linux."""

import sys
from pathlib import Path

if __name__ == "__main__":
    if sys.version_info < (3, 10):
        sys.exit("Python 3.10+ is required. Open index.html to view the offline dashboard.")
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from quant_assistant.cli import main

    sys.exit(main(sys.argv[1:] or ["dashboard"]))
