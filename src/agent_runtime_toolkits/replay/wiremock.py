"""Record public installed-agent requests and replay them with WireMock."""

import base64
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
import tomllib
from uuid import UUID, uuid4

from agent_runtime_toolkits.adapters.harbor import HarborTrialEvidence, import_harbor
from agent_runtime_toolkits.adapters.installed_agents import (
    AGENT_IMAGE, CODEX_IMAGE, CODEX_MODEL, NODE_IMAGE, VERSIONS, installed_model, installed_task_files,
    launch_installed_agent, resolve_installed_agent,
)
from agent_runtime_toolkits.adapters.public_tasks import public_task_files, verify_public_images
from agent_runtime_toolkits.archive.store import RunArchive
from agent_runtime_toolkits.collectors.harbor_runtime import COLLECTION_INTERVALS
from agent_runtime_toolkits.collectors.timeline import union_duration
from agent_runtime_toolkits.config import ConfigError
from agent_runtime_toolkits.replay.agentsysperf import _recording_model
from agent_runtime_toolkits.replay.codex import codex_request_pattern
from agent_runtime_toolkits.runtimes.docker import DockerError, docker, local_image


IMAGE = "wiremock/wiremock:3.13.2"
DIGEST = "wiremock/wiremock@sha256:0d4ecb3e4dc8213fd7a4d37d6a78f6e6b553a6d2e15bd51b0999781282ac61b3"
UPSTREAM = "http://host.docker.internal:11434"
SERVICE = "replay-engine"
ROUTE = "/v1/chat/completions"
RESPONSES_ROUTE = "/v1/responses"
FIXTURE = "replay/mappings.json"
TASK_FILES = ("task.toml", "instruction.md", "environment/docker-compose.yaml", "tests/test.sh")
COMPOSE = b"""services:
  main:
    networks:
      - default
networks:
  default:
    external: true
    name: ${AGENT_RUNTIME_TOOLKITS_NETWORK}
"""
ADMIN_CLIENT = """
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const headers = {Authorization: "Basic " + Buffer.from(input.auth).toString("base64")};
if (input.body !== undefined) headers["Content-Type"] = "application/json";
(async () => {
  for (let attempt = 0; ; attempt++) {
    try {
      const health = await fetch("http://127.0.0.1:8080/__admin/health", {
        headers, signal: AbortSignal.timeout(750)
      });
      if (health.ok) break;
      if (health.status === 401) throw new Error("WireMock admin authentication failed");
    } catch (error) {
      if (attempt === 39) throw error;
    }
    if (attempt === 39) throw new Error("WireMock did not become ready");
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  const response = await fetch("http://127.0.0.1:8080/__admin/" + input.path, {
    method: input.method, headers, signal: AbortSignal.timeout(12000),
    body: input.body === undefined ? undefined : JSON.stringify(input.body)
  });
  if (!response.ok) throw new Error("WireMock admin HTTP " + response.status);
  process.stdout.write(await response.text());
})().catch(error => { console.error(error.message); process.exitCode = 1; });
"""
NETWORK_PROBE = """
const urls = process.argv.slice(1);
(async () => {
  async function probe(url) {
    try {
      return (await fetch(url, {signal: AbortSignal.timeout(1500)})).status;
    } catch {
      return null;
    }
  }
  const [admin, upstream] = await Promise.all(urls.map(probe));
  console.log(JSON.stringify({admin_http_status: admin, upstream_http_status: upstream}));
})();
"""


def _json(document: object) -> bytes:
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _admin(container: str, auth: str, path: str, method: str = "GET", body: dict | None = None) -> dict:
    request = {"auth": auth, "path": path, "method": method}
    if body is not None:
        request["body"] = body
    command = ("docker", "run", "--rm", "-i", "--pull=never", "--network", f"container:{container}",
               NODE_IMAGE, "node", "-e", ADMIN_CLIENT)
    try:
        result = subprocess.run(command, input=_json(request), capture_output=True, check=True, timeout=40)
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ConfigError(f"WireMock administration failed for {path}") from exc


def _response_frames(body: str, route: str = ROUTE) -> dict:
    events = [
        line.removeprefix("data:").strip()
        for line in body.splitlines() if line.startswith("data:")
    ]
    frames = [json.loads(event) for event in events if event and event != "[DONE]"]
    if route == RESPONSES_ROUTE:
        final = frames[-1] if frames else {}
        response = final.get("response", {})
        return {
            "frames": len(frames),
            "terminated": final.get("type") == "response.completed" and response.get("status") == "completed",
            "tool_call_indices": [
                item.get("output_index") for item in frames if item.get("type") == "response.output_item.done"
                and item.get("item", {}).get("type") == "function_call"
            ],
            "usage": response.get("usage"),
        }
    tool_indices = [
        tool.get("index") for frame in frames for choice in frame.get("choices", [])
        for tool in choice.get("delta", {}).get("tool_calls", [])
    ]
    usage = [frame["usage"] for frame in frames if frame.get("usage") is not None]
    return {"frames": len(frames), "terminated": bool(events and events[-1] == "[DONE]"),
            "tool_call_indices": tool_indices, "usage": usage[-1] if usage else None}


def _static_mappings(value: object, route: str = ROUTE, *, recording: bool = False) -> list[dict]:
    """Accept only static JSON matches and inline SSE responses from the recorder."""
    if not isinstance(value, list) or not value:
        raise ConfigError("WireMock fixture has no recorded model requests")
    mappings = []
    for mapping in value:
        try:
            request, response = mapping["request"], mapping["response"]
            [pattern] = request["bodyPatterns"]
            body = json.loads(pattern["equalToJson"])
            headers = response["headers"]
            content_type = next(v for k, v in headers.items() if k.lower() == "content-type")
            stream = _response_frames(response["body"], route)
            if (
                request["method"] != "POST" or request["url"] != route
                or pattern.get("ignoreArrayOrder", False) or pattern.get("ignoreExtraElements", False)
                or body.get("stream") is not True or response["status"] != 200
                or not content_type.startswith("text/event-stream") or not stream["terminated"]
                or not stream["frames"] or "proxyBaseUrl" in response
            ):
                raise ValueError("Unexpected model request or SSE response")
            identifier = str(mapping["id"])
            if len(identifier) != 36 or str(UUID(identifier)) != identifier:
                raise ValueError("Invalid stub ID")
            pattern_body = codex_request_pattern(body) if route == RESPONSES_ROUTE and recording else pattern["equalToJson"]
        except (KeyError, StopIteration, TypeError, AttributeError, ValueError) as exc:
            raise ConfigError(f"WireMock did not produce a complete static stream for {route}") from exc
        mappings.append({
            "id": identifier,
            "request": {"method": "POST", "url": route, "bodyPatterns": [{
                "equalToJson": pattern_body, "ignoreArrayOrder": False, "ignoreExtraElements": False,
            }]},
            "response": {"status": 200, "body": response["body"], "headers": {"Content-Type": content_type}},
            **{key: mapping[key] for key in ("scenarioName", "requiredScenarioState", "newScenarioState") if key in mapping},
        })
    if len({mapping["id"] for mapping in mappings}) != len(mappings):
        raise ConfigError("WireMock fixture contains duplicate stub IDs")
    return mappings


@contextmanager
def _wiremock(job: str, mappings: list[dict] | None):
    network = job + "-net"
    container = job + "-model"
    auth = "toolkits:" + uuid4().hex
    image = local_image(IMAGE)
    if DIGEST not in image.digests:
        raise ConfigError(f"Expected the pinned WireMock image {IMAGE}")
    with TemporaryDirectory(prefix="agent-runtime-toolkits-wiremock-") as folder:
        args = []
        if mappings is not None:
            for index, mapping in enumerate(mappings):
                (Path(folder) / f"{index:03}.json").write_bytes(_json(mapping))
            args = ["--mount", f"type=bind,source={folder},target=/home/wiremock/mappings,readonly"]
        docker("network", "create", "--internal", "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated", network)
        try:
            docker("run", "-d", "--pull=never", "--name", container, "--network", network,
                   "--network-alias", SERVICE, *args, image.id, "--disable-gzip", "--admin-api-basic-auth", auth)
            try:
                if mappings is None:
                    docker("network", "connect", "bridge", container)
                    _admin(container, auth, "recordings/start", "POST", {
                        "targetBaseUrl": UPSTREAM, "persist": False,
                        "requestBodyPattern": {"matcher": "equalToJson", "ignoreArrayOrder": False,
                                               "ignoreExtraElements": False},
                    })
                else:
                    _admin(container, auth, "health")
                yield network, container, auth, image.id
            finally:
                docker("rm", "-f", container)
        finally:
            docker("network", "rm", network)


def _verify_replay_network(network: str, container: str) -> dict:
    details = json.loads(docker("network", "inspect", network))[0]
    attached = json.loads(docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", container))
    if not details["Internal"] or set(attached) != {network}:
        raise ConfigError("WireMock replay requires a bridge without external connectivity")
    coverage = json.loads(docker(
        "run", "--rm", "--pull=never", "--network", network, NODE_IMAGE, "node", "-e", NETWORK_PROBE,
        f"http://{SERVICE}:8080/__admin/mappings", f"{UPSTREAM}/api/version",
    ))
    if coverage != {"admin_http_status": 401, "upstream_http_status": None}:
        raise ConfigError("The isolated bridge can reach Ollama or the WireMock admin endpoint is unprotected")
    return {"internal_network": True, "sidecar_network_count": len(attached), "upstream_connections": 0, **coverage}


def _requests(journal: dict, *, recording: bool) -> list[dict]:
    rows = []
    for event in reversed(journal["requests"]):
        request = event["request"]
        response = event.get("response") or {}
        body = request.get("body", "")
        matched = event.get("wasMatched", False)
        rows.append({
            "method": request["method"], "url": request["url"], "matched": matched,
            "status": response.get("status"), "stub_id": (event.get("stubMapping") or {}).get("id"),
            "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "response_body_sha256": hashlib.sha256(base64.b64decode(response.get("bodyAsBase64", ""))).hexdigest(),
            "received_unix_ms": request.get("loggedDate"),
            "timing": event.get("timing"),
            **({"request_body": body} if not recording and not matched else {}),
        })
    return rows


def _model_service_evidence(mappings: list[dict], requests: list[dict], route: str, mode: str) -> dict:
    responses = {
        hashlib.sha256(mapping["response"]["body"].encode("utf-8")).hexdigest():
            _response_frames(mapping["response"]["body"], route)
        for mapping in mappings
    }
    attempts, intervals = [], []
    for number, row in enumerate(requests, start=1):
        raw = responses.get(row["response_body_sha256"], {}).get("usage") or {}
        usage = {
            "prompt_tokens": raw.get("input_tokens", raw.get("prompt_tokens")),
            "completion_tokens": raw.get("output_tokens", raw.get("completion_tokens")),
        }
        start = row["received_unix_ms"]
        duration = (row["timing"] or {}).get("totalTime")
        if type(start) is int and type(duration) is int and duration >= 0:
            intervals.append((start, start + duration))
        attempts.append({
            "request": number, "status": row["status"], "latency_ms": duration, "usage": usage,
            "total_tokens": raw.get("total_tokens"),
        })
    return {
        "source": "wiremock_live_upstream" if mode == "record" else "wiremock_local_replay",
        "attempts": attempts,
        "timing": {
            "request_count": len(attempts), "timed_requests": len(intervals),
            "model_service_wall_sum_ms": sum(stop - start for start, stop in intervals) if intervals else None,
            "model_service_wall_union_ms": union_duration(
                intervals, (min(start for start, _ in intervals), max(stop for _, stop in intervals)),
            ) if intervals else None,
        },
    }


def run_wiremock_trial(
    root: Path, image_name: str | None = None, *, agent: str | None = None, task: Path | None = None,
    recording: str | None = None, change_input: bool = False, batch_context: dict | None = None,
    start_gate: Barrier | None = None, cpu_millis: int | None = None, collection_profile: str = "basic",
) -> dict:
    root = root.resolve()
    mode = "replay" if recording else "record"
    if cpu_millis is not None and (not recording or type(cpu_millis) is not int or cpu_millis <= 0):
        raise ConfigError("A CPU override must be a positive integer in millicores and requires replay")
    if collection_profile not in COLLECTION_INTERVALS:
        raise ConfigError("Unknown Harbor collection profile")
    mappings = None
    capture_error = None
    if recording:
        previous = RunArchive.open(root, recording)
        previous.verify()
        inputs = previous._read_json("inputs.json")
        receipt = previous._read_json("replay/receipt.json")
        if receipt.get("engine") != "WireMock" or receipt.get("status") != "recorded":
            raise ConfigError("The selected archive does not contain a complete WireMock recording")
        agent = inputs["agent"]
        image_name = inputs["resolved_image"]["id"]
        task_paths = inputs.get("task_files_sha256", dict.fromkeys(TASK_FILES))
        files = {name: previous._file(f"task/{name}").read_bytes() for name in task_paths}
        model = inputs["recorded_model"]
    else:
        if task is None:
            raise ConfigError("A task directory is required for recording")
        task = task.resolve()
        if (task / "runtime.json").is_file():
            files = public_task_files(task)
            if image_name and image_name != json.loads(files["runtime.json"])["runtime_image"]:
                raise ConfigError("The public task selects its locked runtime image")
            image_name = json.loads(files["runtime.json"])["runtime_image"]
        else:
            image_name = image_name or (CODEX_IMAGE if agent == "codex" else AGENT_IMAGE)
            files = installed_task_files(task, image_name, agent=agent)
        files["environment/docker-compose.yaml"] = COMPOSE
    if agent not in VERSIONS:
        raise ConfigError("Expected an installed Codex, OpenCode or Pi runtime")
    route = RESPONSES_ROUTE if agent == "codex" else ROUTE
    public = "runtime.json" in files
    if public:
        verify_public_images(json.loads(files["runtime.json"]))
    if recording:
        mappings = _static_mappings(json.loads(previous._file(FIXTURE).read_bytes()), route)
    else:
        model = _recording_model(CODEX_MODEL if public else installed_model(agent))
    if change_input:
        task_config = tomllib.loads(files["task.toml"].decode("utf-8"))
        name = task_config["artifacts"][0].encode("utf-8")
        original = files["instruction.md"]
        files["instruction.md"] = original.replace(name, name + b".mismatch")
        if files["instruction.md"] == original:
            raise ConfigError("Cannot change the output file name in the recorded instruction")
    image = resolve_installed_agent(agent, image_name)
    staged_image = tomllib.loads(files["task.toml"].decode("utf-8"))["environment"]["docker_image"]
    try:
        if local_image(staged_image).id != image.id:
            raise ConfigError("The installed agent image differs from the recorded image")
    except DockerError as exc:
        raise ConfigError(str(exc)) from exc
    job = f"t10-{agent}-{mode}-{uuid4().hex[:12]}"
    try:
        with _wiremock(job, mappings) as (network, container, auth, engine_id):
            isolation = _verify_replay_network(network, container) if recording else {}
            if start_gate is not None:
                start_gate.wait(timeout=60)
            trial, code, observation, options, retained = launch_installed_agent(
                agent, files, root, job, f"http://{SERVICE}:8080/v1", network=network, model_name=model["name"],
                cpu_millis=cpu_millis, collection_profile=collection_profile,
            )
            requests = _requests(_admin(container, auth, "requests"), recording=not recording)
            if recording:
                identity_path = observation.path / "identity.json"
                identity = json.loads(identity_path.read_bytes()) if identity_path.is_file() else {}
                isolation["harness_network_verified"] = identity.get("networks") == [network]
            else:
                captured = _admin(container, auth, "recordings/stop", "POST").get("mappings", [])
                try:
                    mappings = _static_mappings(captured, route, recording=True)
                    if route == RESPONSES_ROUTE:
                        retained["replay/source-mappings.json"] = _json(_static_mappings(captured, route))
                except ConfigError as exc:
                    capture_error = str(exc)
                    mappings = []
                    retained["replay/rejected-recordings.json"] = _json([{
                        "id": mapping.get("id"),
                        "request": mapping.get("request", {}).get("bodyPatterns"),
                        "response_body": mapping.get("response", {}).get("body"),
                        "response_status": mapping.get("response", {}).get("status"),
                    } for mapping in captured])
    except DockerError as exc:
        raise ConfigError(str(exc)) from exc

    fixture = _json(mappings)
    served = sum(row["matched"] and row["status"] == 200 for row in requests)
    expected_ids = Counter(mapping["id"] for mapping in mappings)
    served_ids = Counter(row["stub_id"] for row in requests if row["matched"] and row["status"] == 200)
    misses = len(requests) - served
    expected_bodies = Counter(hashlib.sha256(mapping["response"]["body"].encode("utf-8")).hexdigest()
                              for mapping in mappings)
    sent_bodies = Counter(row["response_body_sha256"] for row in requests if row["matched"] and row["status"] == 200)
    bodies_identical = bool(mappings) and sent_bodies == expected_bodies
    complete = bodies_identical and not misses and served == len(mappings)
    if recording:
        complete = complete and served_ids == expected_ids and isolation["harness_network_verified"]
    receipt = {
        "status": ("matched" if complete else "mismatch") if recording else ("recorded" if complete else "error"),
        "engine": "WireMock", "engine_version": "3.13.2", "engine_image_id": engine_id,
        "matching": "strict_json_with_codex_runtime_fields" if route == RESPONSES_ROUTE else "strict_json_body",
        "protocol": "openai_responses_streaming" if route == RESPONSES_ROUTE else "openai_chat_completions_streaming",
        "latency_injected": False,
        "expected": len(mappings), "served": served, "misses": misses, "response_bodies_identical": bodies_identical,
        "responses": [_response_frames(mapping["response"]["body"], route) for mapping in mappings],
        **({"capture_error": capture_error} if capture_error else {}),
        **isolation,
    }
    evidence = HarborTrialEvidence(
        config={"mode": f"wiremock_{mode}", "harness": agent, "harbor_version": "0.28.0",
                "agent_options": list(options), "changed_input": change_input,
                "collection": {"profile": collection_profile, "interval_ms": COLLECTION_INTERVALS[collection_profile]},
                **({"resources": {"cpu_millis": cpu_millis}} if cpu_millis is not None else {}),
                **({"batch": batch_context} if batch_context is not None else {})},
        inputs={"agent": agent, "agent_version": VERSIONS[agent], "model": model["name"], "recorded_model": model,
                "resolved_image": {"id": image.id}, "recording_reference": recording,
                **({"public_runtime": json.loads(files["runtime.json"])} if public else {}),
                "fixture_sha256": hashlib.sha256(fixture).hexdigest(),
                "task_files_sha256": {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}},
        receipt=receipt, files={
            **retained, FIXTURE: fixture, "replay/requests.json": _json(requests),
            "provider-usage.json": _json(_model_service_evidence(mappings, requests, route, mode)),
        },
    )
    experiment = batch_context["experiment_id"] if batch_context is not None else f"t10-{agent}-{mode}"
    outcome = import_harbor(trial, root, experiment_id=experiment, runtime=observation, replay_evidence=evidence)
    return {**outcome, "harbor_job_id": job, "harbor_exit_code": code}
