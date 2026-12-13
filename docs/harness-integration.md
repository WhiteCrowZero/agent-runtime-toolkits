# External Harness integration

The shared CLI owns the experiment lifecycle; each adapter owns its external Harness details.

## Shared model settings

Create the ignored root `.env` from [the template](../.env.example) and set the key locally. See the [routing examples](../README.md#统一模型配置). All three adapters use OpenAI-compatible Chat Completions with tool calls. `MODEL_API_KEY_ENV` names any credential variable in this file. The runner reads the exact `MODEL_NAME` and uses `MODEL_BASE_URL` when set. A bare origin gets `/v1`. An empty or absent URL selects the official endpoint for `MODEL_PROTOCOL` (`openai`, `deepseek` or `bigmodel`). Update protocol, model and key together when switching services. A failed request never triggers a change of endpoint.

Use `harness check-config` to inspect the effective model, URL and price estimates locally. The endpoint and model are archived, so keep credentials only in the selected key variable. Remove old TOML model profiles and the Pi/OpenHands `agent_config` paths. Each run generates SDK settings from the single selection. Cost estimates can be overridden with two positive USD rates per million tokens, `MODEL_INPUT_USD_PER_MILLION` and `MODEL_OUTPUT_USD_PER_MILLION`. For unknown IDs the shared fallback is 2.5 input and 10 output. Set actual gateway rates before comparing budgets.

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

The adapter supplies LiteLLM's OpenAI-compatible transport prefix, the resolved API base, and the selected key as `OPENAI_API_KEY` in the host process. Mini estimates cost from returned input and output token counts using the shared rates. Missing usage stops the run. Mini-SWE's Docker task container has forward_env empty, no network, a project workspace mount and configured cgroup limits.

Each default run gets a unique workspace. The archive is under runs/<experiment_id>/<run_id>. Inspect and verify it with:

~~~bash
uv run --locked agent-runtime-toolkits inspect mini-swe-smoke/<run_id> --format json
uv run --locked agent-runtime-toolkits verify mini-swe-smoke/<run_id>
~~~

The smoke task checks connectivity and lifecycle, so measurement_eligible is false. Use a fixed benchmark set and repeated runs before interpreting resource measurements.

The toolkit starts the sampler and checks the initial cgroup limits before releasing Mini-SWE to execute tools. The sampler writes as the owner of the run's control directory and runs outside the measured cgroup. The toolkit takes the terminal snapshot after the Harness exits, then stops the sampler and removes the labeled task container. The live `control/` directory is private to collection. After the writers stop, periodic samples move unchanged to `resources/container-samples.jsonl` and `resources/host-samples.jsonl`. Requested limits live in `config.resolved.json`. The sampler reads the effective limits once into `resources/container.json`. This assumes fixed limits throughout the run. The first periodic line usually serves as the baseline. A separate terminal read goes to `resources/cgroup-end.json`. If that read fails, collection is partial and `coverage.cgroup_end_line` references the last valid periodic line when available. The sampler reports its count, overhead and stop reason in `resources/sampler-receipt.json`. Check `result.json` for collection status, sample coverage, and sampler errors. For dataset runs the CLI checks process completion and submission capture. Smoke and explicit file checks still require validation.

## Pi Coding Agent

The adapter loads the SDK from `../harnesses/pi` with `node --import tsx`. It has been exercised with Pi 0.84.1 and Node 24.24.0 on Linux. The external checkout needs its npm workspace dependencies installed. There is no separate Pi build or global CLI requirement. This integration uses the shared runner, independently of the older Harbor installed-agent smoke command.

~~~bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/pi.toml --task-config configs/tasks/tb21.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/pi.toml --task-config configs/tasks/tb21.toml
~~~

Select `configs/tasks/swe-lite.toml` for Lite. Omit the task config for a two-byte file smoke check. The matrix setting is `harness_config = "../harnesses/pi.toml"`. The local integration test uses a loopback streaming provider, a temporary workspace and the local Python image.

~~~bash
ART_TEST_PI_DOCKER=1 .venv/bin/python -m unittest discover -s tests -p test_pi.py -v
~~~

The runner generates a single Pi provider with a reference to the host's `ART_PI_KEY` and the exact model ID. Pi requires streaming tool support. Budget checks use Pi's reported token usage after each turn. A single request can exceed the cost target. A tool turn reaching the step or cost limit ends with `LimitsExceeded`. See `native/exit.json` and `native/session.jsonl`.

The SDK keeps the model and session on the host. The adapter redirects Pi's read, write, edit and bash operations to the single disconnected task container. File tools target text and read at most 32 MiB per file. Tools run sequentially for unambiguous resource attribution. User extensions, skills, host context files, automatic retries, and compaction are disabled. The host uses Pi's CLI HTTP dispatcher for proxy settings. Model credentials and control paths stay out of Docker. The runner preserves the original submission and scoring flow.

## OpenHands SDK

Use the SDK workspace at `../harnesses/openhands` with its own `.venv/bin/python` and the local SDK installed there. The adapter was tested with SDK 1.68.0 and Python 3.13. The host runs an SDK Agent and Conversation. The only task tool is `shell`, which runs each command in a fresh `sh` in the same disconnected container. It reports the first 32 KiB of combined output, the omitted byte count and the exit code. Files persist between commands. The SDK's `finish` action completes the conversation without a Docker exec.

~~~bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/openhands.toml
ART_TEST_OPENHANDS_DOCKER=1 .venv/bin/python -m unittest discover -s tests -p test_openhands.py -v
~~~

The test uses a loopback Chat Completions fixture, Docker with cgroup v2 and the local `python:3.12-slim` image. It covers successful completion, iteration and cost limits, file validation, snapshots and archive integrity. For a live smoke task, replace `check-config` with `run`. Add either dataset configuration below or use `harness_config = "../harnesses/openhands.toml"` in a matrix.

The host bridge passes the selected key, base URL, model ID and per-token rates to the SDK through its OpenAI-compatible transport. Calls are non-streaming with SDK retries disabled. The SDK checks the budget after a step, so one call can overshoot. If the SDK records no charge, the adapter uses token counts and the configured rates. Missing usage in that case stops the run. Check `native/exit.json` for `Completed`, `LimitsExceeded` or `Error` and the SDK reason. The adapter observes the synchronous SDK transport, so rerun the fixture when changing SDK versions.

## Benchmark tasks and submission capture

Use `--task-config configs/tasks/tb21.toml` or `--task-config configs/tasks/swe-lite.toml` with `harness check-config` or `harness run`. Override the default instance with `--task-id`. The task config owns the instruction, working directory and budget. The CLI rejects combinations with `--task`, `--workspace` or `--expect-*`. The runner requires a local task image pinned in `first-batch/pulled-images.tsv` and uses the separate `python:3.12-slim` image for collection.

TB2.1 uses the local task definition and instruction, the specified CPU and memory limits, and the lesser of the task and configured timeouts. The first local list uses `/app` except for `fix-git`, which runs in `/app/personal-site`. The task container has no host workspace mount or internet access. Tasks requiring downloads may fail. Storage quotas are not enforced.

Lite uses the dataset Python environment with PyArrow to read only task metadata and prompts. Each run starts in `/testbed`. Once sampling stops, a temporary clean instance supplies the image HEAD for patch extraction. The Git diff includes committed changes and new non-ignored files. Neither the test patch nor grading dependencies are needed at run time.

The runner calls the task's `save_submission` function before container cleanup. Keep grading in [separate scripts](../scoring/README.md) that read sealed runs and write new results outside them. A successful process can have a native stop reason such as `LimitsExceeded`. Check both statuses before interpreting the run.

## Reading new runs

Inside `instances/<instance_id>/`, start with `trace/tool-calls.jsonl`. Join `before_snapshot_id` and `after_snapshot_id` to `snapshot_id` in `resources/tool-snapshots.jsonl`. Each row contains the complete raw `snapshot`, its `boundary` and the execution's `tool_event_id`. Retain rows with null links as unassigned evidence. The `periodic_sample_lines` values index `resources/container-samples.jsonl` from 1. Read duration, status and errors from `trace/events.jsonl` by `event_id`. Use `dispatch_event_id` for the enclosing dispatch and `docker_exec_id` for the Docker interval and exit code. Join usage from `model-requests.jsonl` to message sizes from `context-snapshots.jsonl` by `request_id`. Config, logs and original artifacts live under `native/`.

Tool completion still uses atomic per-request replies. The runner packs these replies only during finalization, checks every payload and link, and publishes the stream before removing individual replies. An incomplete run may retain raw data in `control/`. Inspect `result.json` at `coverage.trace.issues` before analysis. Successful, fully collected runs discard their temporary boundary logs, copied native artifacts, overlay and ready marker after sealing.

## Runtime observations

The default Mini overlay loads the toolkit's `ObservedLiteLLMModel` through Mini's model class setting. The existing `ObservedDockerEnvironment` delegates commands and completion handling to upstream Mini. Both run in the Harness process. The model adapter supplies the shared routing settings and calculates cost locally. Both observers leave upstream source unchanged. The integration has been exercised with Mini 2.4.6. If you replace the model or change Mini's preparation and request methods, verify the attempt and context counts again.

The external sampler handles the host process tree, periodic cgroup records and separate per-call snapshots. A second external Docker CLI process subscribes to this container's exec start and exit events. Look at `coverage.trace` for actual counts. See the [data contract](data-contract.md#3-当前采集数据) for stream names, timing and overhead. The configured memory limit applies to the task container only.

To test the default integration without a cloud key, use a prepared Mini virtualenv, Docker with cgroup v2 and the local task image. The test drives Mini with a loopback fixture, uses a temporary configuration and cleans up its temporary archive.

~~~bash
ART_TEST_MINI_DOCKER=1 .venv/bin/python -m unittest discover -s tests -p test_harness_observation.py -v
~~~

## Adding another Harness

Implement an adapter in src/agent_runtime_toolkits/harnesses/<name>.py that satisfies HarnessAdapter in harnesses/base.py:

1. inspect_source validates the external checkout and records its version without copying or modifying it.
2. render_config receives the public ModelConfig, overlays project-owned settings and inserts run-specific labels and limits. With container_cwd set, use that directory in the image and omit the host workspace mount.
3. build_command creates the external Harness command.
4. build_environment receives only the selected model name, key and minimal base environment.
5. task_container_role identifies the labeled workload container for shared Docker/cgroup sampling.
6. exit_status reads the native stop reason, or returns None when unavailable.
7. native_artifacts maps native outputs to paths relative to the instance’s `native/` directory.

Register it in harnesses/__init__.py and add an experiment TOML under configs/harnesses/. Keep Harness-specific overlays in the toolkit project. The common runner handles model-key selection, unique run/workspace IDs, timeout, Docker identity and limit checks, host and container sampling, secret redaction, validation, status and archive sealing.

The first shared runner assumes one labeled Docker workload container per run. A Harness using host-local tools or several containers needs an explicit adapter and collection-scope extension before its measurements can be compared.


Within that boundary, new adapters inherit host memory, runner intervals, periodic cgroup counters and Docker exec observation without any plugin. Changing the task requires no observation changes. Docker events cannot reveal message history, model attempts or the logical tool ID. These streams may be empty for an adapter without semantic events.

For semantic events, pass through the runner's `ART_BOUNDARIES` path, or translate native events into this file in the adapter. Use the shared `Recorder` with `source="harness_plugin"` and the runner host's monotonic clock. Set `turn` and a per-attempt `request_id` before recording context and request spans. Report counts and sizes only. Avoid forwarding these paths and secrets to the task container. The supplied Mini observer assumes serial turns. A concurrent adapter must keep per-call state independent and supply stable IDs.

- An adapter with `observes_model = True` should emit `model_turn`, `context_measure`, `model_request` and `parse_actions` as in `mini_swe_model.py`.
- An adapter with `observes_tools = True` enables the sampler request directory. Use the shared `request_snapshot()` before and after a nested `tool_execute` interval inside `tool_dispatch`. Record `tool_call_id` on both, plus `format_observations` for the results. See `mini_swe_environment.py`. Only enable this mode for tools in the observed container.
