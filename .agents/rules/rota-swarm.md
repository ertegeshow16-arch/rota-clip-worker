# Rota Antigravity Swarm / Teamwork roster

This workspace wires third-party agent repos into Antigravity (`agy` CLI and Desktop).

- Custom agents live in `.agents/agents/<name>/agent.md` (agy format). List them with `agy --agent <unknown>` error output or the `/agents` panel.
- Skills live in `.agents/skills/<name>/SKILL.md`. They are real copies (agy refuses symlinks or paths outside the workspace root).
- Native swarm: start with the `/swarm` slash command. Dynamic workflows: `run_workflow` with `workflows/*/workflow.py`.

## Repo-backed roles

| Agent | Source repo | Job |
| --- | --- | --- |
| ecc-architect | affaan-m/ECC | architecture and technical decisions |
| ecc-security-reviewer | affaan-m/ECC | secrets, SSRF, injection, auth |
| ecc-python-reviewer | affaan-m/ECC | Python correctness and style |
| ecc-code-simplifier | affaan-m/ECC | simplification without behaviour change |
| karpathy-simplicity-reviewer | multica-ai/andrej-karpathy-skills | simplicity, surgical changes, verifiable goals |
| ponytail-simplicity-reviewer | DietrichGebert/ponytail | cut code that need not exist |
| impeccable-finish-reviewer | pbakaus/impeccable | UI/DX and docs quality |
| impeccable-documenter | pbakaus/impeccable | developer documentation |
| cavecrew-reviewer | JuliusBrussee/caveman | terse severity-tagged review |
| cavecrew-investigator | JuliusBrussee/caveman | read-only root-cause tracing |
| obsidian-vault-scribe | obsidianmd/obsidian-skills | write swarm results into vault/ |
| superpowers-review-lead | obra/superpowers | consolidate and verify findings |

## Guardrails
- Reviewers are read-only on `app/`, `Dockerfile`, `entrypoint.sh`. Another worker may be editing them.
- Only the scribe writes `vault/` notes it is assigned.
- No deploys, no GCP changes, no paid usage. Gemini model pool only while Claude quota is 0.
