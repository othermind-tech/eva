# tools/default/task_tools.py
#
# T-04: the model's own checklist for a run (core/progress/tasks.py holds the rules).
#
#   task_list(tasks)   send the WHOLE list; it replaces the previous one and appears on the user's screen as a live checklist.
#   task_list()        with no 'tasks': read the current list back, unchanged.
#
# Why one tool that takes the whole list (not create/update/get): a model cannot get the ids of a half-updated list wrong, and one
# tool costs one manifest line instead of three. Authority READ_ONLY: it changes nothing but what the user sees, so it is never put to
# the user for approval and never judged by the risk gate. Not offered to the step agents of a plan-and-execute run: there the plan
# runner writes the same checklist from the plan's steps, and two writers of one list drift apart.

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from core.progress import tasks as _tasks
from core.tools.base import ToolBase, ToolResult, ToolAuthority
from core.tools.registry import default_tool


class TaskItem(BaseModel):
    title: str = Field(..., description="What this step is, in a few words (at most 200 characters).")
    status: str = Field("pending", description="pending | in_progress | done | dropped")


class TaskListArgs(BaseModel):
    tasks: Optional[List[TaskItem]] = Field(
        None,
        description=(
            "The WHOLE list, every time you change it (it replaces the last one). Keep at most one task in_progress. "
            "Omit this to read the current list back without changing it."
        ),
    )


@default_tool(
    name="task_list",
    description=(
        "Keep a live checklist of your own work that the user watches as you go. Use it when a job has three or more steps: "
        "send the whole list at the start (all 'pending', or the first 'in_progress'), then send it again each time a step "
        "starts or finishes. Statuses: pending, in_progress (at most one at a time), done, dropped (a step you decided not to do). "
        "Do not use it for a simple question or a single action. It does not run anything; call it with no 'tasks' to read the "
        "current list. When your work ends, any step still pending or in_progress is shown to the user as not finished."
    ),
    args_schema=TaskListArgs,
    authority=ToolAuthority.READ_ONLY,
    category="general",
    summary="Keep a live checklist of a multi-step job for the user: send the whole list, update it as steps start and finish.",
)
class TaskListTool(ToolBase):
    plan_excluded = True        # a plan-and-execute run shows the plan's own steps as the checklist

    async def run(self, args: Dict[str, Any]) -> ToolResult:
        execution = getattr(self, "execution", None)
        if execution is None:
            return ToolResult(result={"error": "task_list: no run is active, so there is no checklist to keep."})
        items = args.get("tasks")
        if items is None:
            tasks = _tasks.current(execution)
            return ToolResult(result={"tasks": tasks, "counts": _tasks.counts(tasks), "changed": False})
        try:
            items = [i.dict() if hasattr(i, "dict") else i for i in items]
            tasks = await _tasks.set_list(execution, items)
        except _tasks.TaskListError as exc:
            return ToolResult(result={"error": str(exc), "tasks": _tasks.current(execution)})
        return ToolResult(result={"tasks": tasks, "counts": _tasks.counts(tasks), "changed": True})
