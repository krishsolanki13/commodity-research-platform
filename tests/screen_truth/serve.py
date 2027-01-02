"""Write the store of the screen truth test and serve the API on it.

Usage: python tests/screen_truth/serve.py <empty folder> <port>

The folder takes the place of the data folder and is the working directory of the
server, with a copy of the configuration and without config/local.yaml.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]


def main() -> None:
    root, port = Path(sys.argv[1]).resolve(), int(sys.argv[2])
    root.mkdir(parents=True, exist_ok=True)
    os.environ["CRP_DATA_ROOT"] = str(root / "data")
    os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
    sys.path[:0] = [str(REPOSITORY), str(Path(__file__).resolve().parent)]

    from seed_store import copy_settings, write_store

    copy_settings(REPOSITORY / "config", root / "config")
    os.chdir(root)
    write_store(root / "data")

    import uvicorn

    uvicorn.run("api.main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
