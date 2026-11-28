"""One issue end to end, from your machine, without deploying Workflows.

The tasks run in this process (see workflows/local.py); the agent and the
tests still run in real Render Sandboxes.

    python scripts/run_local.py examples/issues/01-word-count-hyphens.json
    python scripts/run_local.py examples/issues/01-word-count-hyphens.json --agent-only
    python scripts/run_local.py --build-snapshot
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env loader, so the script has no extra dependency."""
    import os

    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


async def main() -> None:
    # Imported here, after .env is loaded: config reads the environment at import.
    from workflows import tasks
    from workflows.local import LocalContext

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("issue", nargs="?", help="path to an issue JSON file")
    parser.add_argument(
        "--agent-only", action="store_true", help="run the agent, print the diff, stop"
    )
    parser.add_argument(
        "--build-snapshot", action="store_true", help="only build the environment snapshot"
    )
    args = parser.parse_args()

    ctx = LocalContext()
    if args.build_snapshot:
        print(await ctx.run(tasks.prepare_environment))
        return
    if not args.issue:
        parser.error("give an issue file, or --build-snapshot")
    issue = json.loads(Path(args.issue).read_text())

    if args.agent_only:
        await ctx.run(tasks.prepare_environment)
        run = await ctx.run(tasks.run_agent, issue)
        print(run["diff"] or "(no changes)")
        print(json.dumps({"summary": run["summary"], "cost": run["cost"]}, indent=2))
        return
    print(json.dumps(await ctx.run(tasks.factory, issue), indent=2))


if __name__ == "__main__":
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(main())
