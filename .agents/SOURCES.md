# Vendored Antigravity skills: sources

agy only loads skills that physically live inside the workspace (it rejects symlinks and
paths outside the workspace root), so these skill folders are copies, not links.
Refresh a copy with: cp -rL <source> .agents/skills/<name>

| .agents/skills/ prefix | Source checkout | Upstream |
| --- | --- | --- |
| ecc-* | /workspace/rota-tools/ECC/skills | affaan-m/ECC |
| impeccable | /workspace/rota-tools/impeccable/.agents/skills/impeccable (scripts/data/font-index.json omitted, 1.1 MB) | pbakaus/impeccable |
| karpathy-guidelines | /workspace/rota-tools/andrej-karpathy-skills/skills | multica-ai/andrej-karpathy-skills |
| obsidian-* | /workspace/rota-tools/obsidian-skills/plugins/obsidian/skills | obsidianmd/obsidian-skills |
| ponytail* | /workspace/rota-tools/ponytail/skills | DietrichGebert/ponytail |
| caveman*, cavecrew, lean-build, investigate-first, verify-and-stop, surgical-patch, safe-refactor | /workspace/rota-tools/caveman/skills | JuliusBrussee/caveman |
| obscura | /workspace/rota-tools/obscura/skills | h4ckf0r0day/obscura |
| superpowers-* | cursor-public superpowers plugin cache | obra/superpowers |

Custom agents in .agents/agents/ are agy-format agent.md files. ECC, caveman and
impeccable roles are converted from their Claude Code agent markdown (frontmatter rewritten
to subagent: true, model: inherit). Karpathy, ponytail, obsidian and superpowers ship no
agent files, so those roles are short wrappers that point at the repo's skill.
