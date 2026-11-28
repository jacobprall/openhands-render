"""Run workflow tasks in-process, without the Workflows runtime.

LocalContext stands in for TaskContext: ctx.run calls the task's function
directly instead of starting a run on its own instance. Sandboxes are still
real Render Sandboxes. Used by scripts/run_local.py and the tests.
"""

from __future__ import annotations

import inspect
from typing import Any

from render import TaskRunMetadata


class LocalContext:
    metadata = TaskRunMetadata()

    async def run(self, task: Any, *args: Any, **kwargs: Any) -> Any:
        result = task.func(self, *args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result
