"""Run the upstream Mini-SWE Docker environment under toolkit lifecycle control."""

from hashlib import sha256
from pathlib import Path
import time

from minisweagent.environments.docker import DockerEnvironment
from minisweagent.exceptions import Submitted

from agent_runtime_toolkits.collectors.boundaries import byte_count, observer, request_snapshot


class ObservedDockerEnvironment(DockerEnvironment):
    def __init__(self, *, collection_ready_file: str, **kwargs):
        with observer.span("container_start"):
            super().__init__(**kwargs)
        with observer.span("wait_for_sampler"):
            ready = Path(collection_ready_file)
            deadline = time.monotonic() + self.config.timeout
            while not ready.is_file():
                if time.monotonic() >= deadline:
                    raise TimeoutError("Toolkit did not release the Mini-SWE task container")
                time.sleep(0.05)

    def cleanup(self):
        """The toolkit removes this labeled container after the final snapshot."""

    def _check_finished(self, output):
        # Capture the decoded, newline-normalized value before Mini turns submission into an exception.
        if observer.path and self._step is not None:
            data = output["output"].encode()
            self._step.update(output_bytes=len(data), output_sha256=sha256(data).hexdigest(),
                              returncode=output["returncode"])
        return super()._check_finished(output)

    def execute(self, action, cwd="", *, timeout=None):
        call_id = action.get("tool_call_id")
        with observer.span("tool_dispatch", tool_call_id=call_id, tool="bash") as dispatch:
            start = time.monotonic_ns()
            dispatch["before"] = request_snapshot()
            dispatch["before_wait_ns"] = time.monotonic_ns() - start
            try:
                with observer.span("tool_execute", tool_call_id=call_id, tool="bash",
                                   before=dispatch["before"], command_bytes=byte_count(action.get("command", ""))) as result:
                    self._step = None
                    if observer.path:
                        self._step = dict(argv=[*self.config.interpreter, action.get("command", "")],
                                          cwd=cwd or self.config.cwd, env=self.config.env,
                                          timeout_s=timeout or self.config.timeout, output_mode="merged_text")
                        result["exec_steps"] = [self._step]
                        result["argument_bytes"] = byte_count({"command": action.get("command", "")})
                    try:
                        output = super().execute(action, cwd, timeout=timeout)
                    except Submitted:
                        # Mini raises before appending the output, then pads observations with -1.
                        result.update(status="submitted", returncode=0,
                                      combined_output_bytes=(self._step or {}).get("output_bytes"))
                        dispatch["status"] = "submitted"
                        raise
                    code = output.get("returncode")
                    error = (output.get("extra") or {}).get("exception_type")
                    status = "timeout" if error == "TimeoutExpired" else "ok" if code == 0 else "error"
                    result.update(status=status, returncode=code, error_type=error,
                                  combined_output_bytes=byte_count(output.get("output", "")))
                    dispatch["status"] = status
                    return output
            finally:
                start = time.monotonic_ns()
                dispatch["after"] = request_snapshot()
                dispatch["after_wait_ns"] = time.monotonic_ns() - start
