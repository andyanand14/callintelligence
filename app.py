"""CallIntelligence entrypoint. Host/port come from GRADIO_SERVER_* env vars."""

import logging
import os

# P11: no third-party usage analytics unless enabled; set before gradio loads.
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

from src.services.pipeline import warm_up  # noqa: E402
from src.ui.app_ui import build_demo, launch_options, queue_options  # noqa: E402
from src.utils.config import load_config  # noqa: E402

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    config = load_config()
    warm_up(config)
    build_demo(config=config).queue(**queue_options(config)).launch(**launch_options(config))
