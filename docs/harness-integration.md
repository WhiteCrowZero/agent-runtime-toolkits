# External Harness integration

The shared CLI owns the experiment lifecycle; each adapter owns its external Harness details.

## Mini-SWE-agent

The external source stays in its own checkout. The toolkit project owns the experiment TOML, Mini-SWE YAML overlay, .env credentials, task workspace, run command and archive.

In Ubuntu / WSL2, from this repository:

~~~bash
uv sync --locked
uv run --locked agent-runtime-toolkits doctor --format json
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/mini-swe-agent.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml
~~~

The last command runs the configured bounded smoke task. Override it with --task, select another external checkout with --harness-path, or use --workspace for a task directory. Add both --expect-file and --expect-content for an exact independent output check.

~~~bash
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml \
  --task "Create RESULT.txt containing exactly MINI_SWE_OK" \
  --workspace workspaces/my-task \
  --expect-file RESULT.txt --expect-content MINI_SWE_OK
~~~

The default external source path is ../harnesses/mini-swe-agent relative to the project root. Override it when needed:

~~~bash
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml \
  --harness-path /path/to/mini-swe-agent
~~~

Create the ignored project-root .env from .env.example, then add credentials only there. MODEL_API_KEY_ENV chooses the variable supplying the key. For example, GLM_API_KEY selects the GLM profile; the adapter maps its value to LiteLLM's BIGMODEL_API_KEY and chooses bigmodel/glm-5.3-flash. Switching providers only requires changing the selector and setting that provider's project-local key. The secret is not written to archives. Only the selected provider key reaches the Harness process. Mini-SWE's Docker task container has forward_env empty, no network, a project workspace mount and configured cgroup limits.

Each default run gets a unique workspace. The archive is under runs/<experiment_id>/<run_id>. Inspect and verify it with:

~~~bash
uv run --locked agent-runtime-toolkits inspect mini-swe-smoke/<run_id> --format json
uv run --locked agent-runtime-toolkits verify mini-swe-smoke/<run_id>
~~~

The smoke task checks connectivity and lifecycle, so measurement_eligible is false. Use a fixed benchmark set and repeated runs before interpreting resource measurements.

## Adding another Harness

Implement an adapter in src/agent_runtime_toolkits/harnesses/<name>.py that satisfies HarnessAdapter in harnesses/base.py:

1. inspect_source validates the external checkout and records its version and revision without copying or modifying it.
2. render_config overlays project-owned settings and inserts run-specific labels, workspace and limits.
3. build_command creates the external Harness command.
4. build_environment receives only the selected model profile/key and minimal base environment.
5. task_container_role identifies the labeled workload container for shared Docker/cgroup sampling.
6. native_artifacts maps native outputs into the common archive.

Register it in harnesses/__init__.py and add an experiment TOML under configs/harnesses/. Keep Harness-specific overlays in the toolkit project. The common runner handles model-key selection, unique run/workspace IDs, timeout, Docker identity and limit checks, host and container sampling, secret redaction, validation, status and archive sealing.

The first shared runner assumes one labeled Docker workload container per run. A Harness using host-local tools or several containers needs an explicit adapter and collection-scope extension before its measurements can be compared.
