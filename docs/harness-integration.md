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
  --task "Create RESULT.txt containing exactly OK" \
  --workspace workspaces/my-task \
  --expect-file RESULT.txt --expect-content OK
~~~

The default external source path is ../harnesses/mini-swe-agent relative to the project root. Override it when needed:

~~~bash
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml \
  --harness-path /path/to/mini-swe-agent
~~~

Create the ignored project-root .env from .env.example, then add credentials only there. MODEL_API_KEY_ENV chooses the variable supplying the key. For example, BIGMODEL_API_KEY selects the GLM profile with bigmodel/glm-5.3-flash. Only the selected provider key reaches the Harness process. Mini-SWE's Docker task container has forward_env empty, no network, a project workspace mount and configured cgroup limits.

Each default run gets a unique workspace. The archive is under runs/<experiment_id>/<run_id>. Inspect and verify it with:

~~~bash
uv run --locked agent-runtime-toolkits inspect mini-swe-smoke/<run_id> --format json
uv run --locked agent-runtime-toolkits verify mini-swe-smoke/<run_id>
~~~

The smoke task checks connectivity and lifecycle, so measurement_eligible is false. Use a fixed benchmark set and repeated runs before interpreting resource measurements.

The toolkit starts the sampler and checks the initial cgroup limits before releasing Mini-SWE to execute tools. The sampler writes as the owner of the run's control directory and runs outside the measured cgroup. The toolkit takes the terminal snapshot after the Harness exits, then stops the sampler and removes the labeled task container. The live `control/` directory is private to collection. After the writers stop, periodic samples move unchanged to `resources/container-samples.jsonl` and `resources/host-samples.jsonl`. Requested limits live in `config.resolved.json`. The sampler reads the effective limits once into `resources/container.json`. This assumes fixed limits throughout the run. The first periodic line usually serves as the baseline. A separate terminal read goes to `resources/cgroup-end.json`. If that read fails, collection is partial and `coverage.cgroup_end_line` references the last valid periodic line when available. The sampler reports its count, overhead and stop reason in `resources/sampler-receipt.json`. Check `result.json` for collection status, sample coverage, and sampler errors. The CLI exit code continues to reflect Harness execution and independent task validation.

## Benchmark task and evaluation

Pass `--task-config configs/tasks/tb21-log-summary.toml` or `--task-config configs/tasks/swe-lite.toml` to `harness check-config` or `harness run`. The task config selects the experiment, dataset, local data, timeout and step budget. Paths resolve relative to the task config. The Harness config still selects the model profiles, cost limit, sampling interval, PID cap and swap budget. A benchmark owns the instruction, working directory and evaluator, so the CLI rejects combinations with `--task`, `--workspace` and `--expect-*`.

Terminal-Bench 2.1 currently supports `log-summary-date-ranges` only. The loader checks the task metadata, instruction and test file against pinned hashes. The agent receives the original instruction and uses the image's own `/app` with no host workspace mount. CPU and memory come from the task. The local trial shortens the agent timeout from 900 to 300 seconds and disables container networking. Docker storage quotas are not enforced. The sampler uses the separate local `python:3.12-slim` image.

After the Harness exits successfully, the runner takes the terminal sample and stops collection. Before removing the task container, the evaluator copies only a regular `/app/summary.csv` up to 64 KiB. An independent, offline verifier runs the unchanged `tests/test_outputs.py` against that read-only file. The image in `benchmarks/tb21/Dockerfile` preinstalls the Python dependencies specified by `tests/test.sh`, replacing its online bootstrap. The test file and reference solution are never mounted in the agent container. This evaluation method applies only to this output-only task.

To exercise missing, incorrect and reference submissions without a model call, first build the verifier as shown in the README. Then run

~~~bash
ART_TEST_TB21_DOCKER=1 .venv/bin/python -m unittest discover -s tests -p test_tb21.py -v
~~~

For SWE-bench Lite, `--task-id` overrides the configured test instance. The adapter checks the local Parquet digest and looks up the image by name in `first-batch/pulled-images.tsv` (columns `image` and `repo_digests`). A separate Python process in the dataset's `.venv-lite` reads the selected row with PyArrow and generates the evaluation script with SWE-bench 4.1.0. It omits image-building steps because the instance images are prebuilt. The agent sees the problem statement and the repository at `/testbed`. The loader excludes the reference patch and hints.

Once measurement stops, the evaluator starts a clean offline container from the same image ID. It compares the agent tree against the clean image HEAD, including new non-ignored files and committed changes. This avoids counting permission changes introduced by image packaging. It applies the submitted patch in the verifier, runs the generated script including the dataset test patch and grades the output with SWE-bench's `get_eval_report`. Empty or rejected submissions fail. An unusable test log or evaluator timeout is a validation error. The verifier has a separate 600-second budget by default.

For other grading methods implement the `Evaluator` protocol in `tasks/` and select it when resolving the task. The evaluator can read the host workspace or collect from the labeled task container and write evidence into the archive. The Harness adapter only needs to honor the supplied working directory and container settings.

## Reading new runs

Inside `instances/<instance_id>/`, start with `trace/tool-calls.jsonl`. Join `before_snapshot_id` and `after_snapshot_id` to `snapshot_id` in `resources/tool-snapshots.jsonl`. Each row contains the complete raw `snapshot`, its `boundary` and the execution's `tool_event_id`. Retain rows with null links as unassigned evidence. The `periodic_sample_lines` values index `resources/container-samples.jsonl` from 1. Read duration, status and errors from `trace/events.jsonl` by `event_id`. Use `dispatch_event_id` for the enclosing dispatch and `docker_exec_id` for the Docker interval and exit code. Join usage from `model-requests.jsonl` to message sizes from `context-snapshots.jsonl` by `request_id`. Config, logs and original artifacts live under `native/`.

Tool completion still uses atomic per-request replies. The runner packs these replies only during finalization, checks every payload and link, and publishes the stream before removing individual replies. An incomplete run may retain raw data in `control/`. Inspect `result.json` at `coverage.trace.issues` before analysis. Successful, fully collected runs discard their temporary boundary logs, copied native artifacts, overlay and ready marker after sealing.

## Runtime observations

The default Mini overlay loads the toolkit's `ObservedLiteLLMModel` through Mini's model class setting. The existing `ObservedDockerEnvironment` delegates commands and completion handling to upstream Mini. Both run in the Harness process. They record metadata without changing upstream source, requests, commands, retry policy or network routing. The integration has been exercised with Mini 2.4.6. If you replace the model or change Mini's preparation and request methods, verify the attempt and context counts again.

The external sampler handles the host process tree, periodic cgroup records and separate per-call snapshots. A second external Docker CLI process subscribes to this container's exec start and exit events. Look at `coverage.trace` for actual counts. See the [data contract](data-contract.md#3-当前采集数据) for stream names, timing and overhead. The configured memory limit applies to the task container only.

To test the default integration without a cloud key, use a prepared Mini virtualenv, Docker with cgroup v2 and the local task image. The test drives Mini with a loopback fixture, uses a temporary configuration and cleans up its temporary archive.

~~~bash
ART_TEST_MINI_DOCKER=1 .venv/bin/python -m unittest discover -s tests -p test_harness_observation.py -v
~~~

## Adding another Harness

Implement an adapter in src/agent_runtime_toolkits/harnesses/<name>.py that satisfies HarnessAdapter in harnesses/base.py:

1. inspect_source validates the external checkout and records its version without copying or modifying it.
2. render_config overlays project-owned settings and inserts run-specific labels and limits. With container_cwd set, use that directory in the image and omit the host workspace mount.
3. build_command creates the external Harness command.
4. build_environment receives only the selected model profile/key and minimal base environment.
5. task_container_role identifies the labeled workload container for shared Docker/cgroup sampling.
6. native_artifacts maps native outputs to paths relative to the instance’s `native/` directory.

Register it in harnesses/__init__.py and add an experiment TOML under configs/harnesses/. Keep Harness-specific overlays in the toolkit project. The common runner handles model-key selection, unique run/workspace IDs, timeout, Docker identity and limit checks, host and container sampling, secret redaction, validation, status and archive sealing.

The first shared runner assumes one labeled Docker workload container per run. A Harness using host-local tools or several containers needs an explicit adapter and collection-scope extension before its measurements can be compared.


Within that boundary, new adapters inherit host memory, runner intervals, periodic cgroup counters and Docker exec observation without any plugin. Changing the task requires no observation changes. Docker events cannot reveal message history, model attempts or the logical tool ID. These streams may be empty for an adapter without semantic events.

For semantic events, pass through the runner's `ART_BOUNDARIES` path, or translate native events into this file in the adapter. Use the shared `Recorder` with `source="harness_plugin"` and the runner host's monotonic clock. Set `turn` and a per-attempt `request_id` before recording context and request spans. Report counts and sizes only. Avoid forwarding these paths and secrets to the task container. The supplied Mini observer assumes serial turns. A concurrent adapter must keep per-call state independent and supply stable IDs.

- An adapter with `observes_model = True` should emit `model_turn`, `context_measure`, `model_request` and `parse_actions` as in `mini_swe_model.py`.
- An adapter with `observes_tools = True` enables the sampler request directory. Use the shared `request_snapshot()` before and after a nested `tool_execute` interval inside `tool_dispatch`. Record `tool_call_id` on both, plus `format_observations` for the results. See `mini_swe_environment.py`. Only enable this mode for tools in the observed container.
