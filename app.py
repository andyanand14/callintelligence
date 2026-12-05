"""CallIntelligence entrypoint. Host/port come from GRADIO_SERVER_* env vars."""

import logging
import os

# P11: no third-party usage analytics unless enabled; set before gradio loads.
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

from src.services.pipeline import create_runtime, warm_up  # noqa: E402
from src.services.seed import start_seeding  # noqa: E402
from src.services.views import SAMPLES_DIR  # noqa: E402
from src.ui.app_ui import build_demo, harden_app, launch_options, queue_options  # noqa: E402
from src.utils.config import load_config  # noqa: E402

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"  # timestamped (REQ-OBS-04)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    config = load_config()
    warm_up(config)
    workflow, engine = create_runtime(config)  # compiled once, shared by every request
    demo = build_demo(config=config, workflow=workflow, db_engine=engine)
    demo.queue(**queue_options(config)).launch(**launch_options(config), prevent_thread_lock=True)
    harden_app(demo.app)  # no debug tracebacks (security)
    start_seeding(config, engine, SAMPLES_DIR)  # background; the server is already bound
    demo.block_thread()
