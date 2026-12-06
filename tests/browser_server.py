import os
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from genealogy_eval import openrouter
from genealogy_eval.app import create_app
from genealogy_eval.challenge import read_challenge


def mock_openrouter(key, path, payload=None):
    if path != "/key":
        raise ValueError("Unknown fixture key.")
    return {
        "is_management_key": False,
        "is_provisioning_key": False,
        "limit": 500,
        "limit_remaining": 465.25,
        "usage": 34.75,
    }


openrouter.fetch_data = mock_openrouter

with TemporaryDirectory(prefix="genealogy-browser-") as directory:
    app = create_app(
        read_challenge(Path("examples/challenge.synthetic.json")),
        Path(directory) / "organizer.db",
        "synthetic-administrator-key-for-browser-tests",
    )
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("GENEALOGY_TEST_PORT", "8785")))
