"""Workflow service entry point. Registers the tasks in tasks.py and serves runs.

Render starts it with `python -m workflows.main` (see render.yaml). Locally:
    render workflows dev -- python -m workflows.main
"""

import logging

from workflows.tasks import app

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

if __name__ == "__main__":
    app.start()
