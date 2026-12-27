# workflows/

- `clip-pipeline/workflow.json` + `clip-pipeline/workflow.py`: saved Antigravity Dynamic Workflow.
  Dynamic workflows are Python scripts executed by the `run_workflow` tool
  (`ScriptPath`, `Args`, `Description`). A saved workflow's entry script gets `Args` validated
  against the schema in `workflow.json` (per the built-in `run-workflow` skill of agy 1.6.4).
- `swarm/SWARM_PLAN.md`: lean swarm plan for the built-in swarm plugin.

Legacy markdown workflows (`.agents/workflows/*.md`) are migrated to skills by agy, so they are not used here.

- `swarm/workflow.json` + `swarm/workflow.py`: dynamic workflow that runs the repo-backed
  custom agents from `.agents/agents/` (ECC architect and security reviewer, Karpathy
  simplicity reviewer, Impeccable DX reviewer, Superpowers review lead, Obsidian vault scribe).
  Ask agy to run it with `run_workflow`. Not yet executed: the Gemini five-hour limit hit 0%
  right after the native swarm run.
- `swarm/RUN_LOG.md` + `swarm/run-prompt.txt`: record of the live native `/swarm` run
  (2026-12-27, Gemini Neon High) and the prompt that started it.

Roster and wiring: `.agents/rules/rota-swarm.md`, sources: `.agents/SOURCES.md`.
Start a native swarm in agy with `/swarm`.
