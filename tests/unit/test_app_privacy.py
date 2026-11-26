"""P11: the app must not send usage analytics to third parties unless explicitly enabled."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE = "import os, app; print(os.environ['GRADIO_ANALYTICS_ENABLED'])"


def _probe(env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, check=True
    )
    return result.stdout.strip().splitlines()[-1]


def test_analytics_off_by_default() -> None:
    assert _probe({"PATH": "/usr/bin:/bin"}) == "False"


def test_analytics_env_override_respected() -> None:
    assert _probe({"PATH": "/usr/bin:/bin", "GRADIO_ANALYTICS_ENABLED": "True"}) == "True"
