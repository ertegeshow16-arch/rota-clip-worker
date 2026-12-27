# Rota Swarm / Teamwork plan (Antigravity native swarm)

Antigravity CLI 1.6.4 ships the built-in **swarm** plugin and skills
(`native_swarm`, `native_swarm_coordination`, `native_swarm_sizing`, `swarm_monitor`).
A swarm is started by the coordinator agent with the `swarm` tool; there is no separate
"teamwork" subcommand in `agy --help`. Swarm is marked "Preview & Quota Heavy", so keep it lean.

## Coordinator steps
1. `swarm{action:"title", title:"rota clip worker go-live"}`
2. Add one worker per independent piece (no two workers edit the same file):

| Worker | Owns | Brief |
| --- | --- | --- |
| `image` | `Dockerfile`, `entrypoint.sh`, `requirements.txt` | Build the image locally if Docker exists, otherwise review. Confirm tailscaled userspace SOCKS5 on localhost:1055 comes up with an ephemeral key and the exit node. Do not deploy. |
| `api` | `app/main.py`, `app/db.py` | Run local smoke tests with SQLite fallback: /health, auth rejection, URL validation, /jobs. Report results. |
| `llm` | `app/vertex_llm.py` | Confirm prompt caching marker and agy fallback. Do not request quota changes. |
| `verifier` | none (read-only) | Re-run `python3 -m py_compile app/*.py`, scan for secrets, check the deploy script flags. Post [done] with findings. |

3. Workers post `[done]` plus evidence to the board; the verifier checks each.
4. Coordinator summarises for Ege in Turkish. Any GCP change or deploy waits for Ege's approval.

## Model choice
Leave `model` off so workers inherit the coordinator model. On 2026-12-27 the agy
"Claude and GPT models" weekly pool was at 0% remaining (resets 2026-12-31 20:19 UTC+3);
the Gemini pool had 41% weekly remaining.
