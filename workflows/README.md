# workflows/

- `clip-pipeline/workflow.json` + `clip-pipeline/workflow.py`: saved Antigravity Dynamic Workflow.
  Dynamic workflows are Python scripts executed by the `run_workflow` tool
  (`ScriptPath`, `Args`, `Description`). A saved workflow's entry script gets `Args` validated
  against the schema in `workflow.json` (per the built-in `run-workflow` skill of agy 1.6.4).
- `swarm/SWARM_PLAN.md`: lean swarm plan for the built-in swarm plugin.

Legacy markdown workflows (`.agents/workflows/*.md`) are migrated to skills by agy, so they are not used here.
