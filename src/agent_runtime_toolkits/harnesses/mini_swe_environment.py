"""Run the upstream Mini-SWE Docker environment under toolkit lifecycle control."""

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

    def execute(self, action, cwd="", *, timeout=None):
        call_id = action.get("tool_call_id")
        with observer.span("tool_dispatch", tool_call_id=call_id, tool="bash") as dispatch:
            start = time.monotonic_ns()
            dispatch["before"] = request_snapshot()
            dispatch["before_wait_ns"] = time.monotonic_ns() - start
            try:
                with observer.span("tool_execute", tool_call_id=call_id, tool="bash",
                                   before=dispatch["before"], command_bytes=byte_count(action.get("command", ""))) as result:
                    try:
                        output = super().execute(action, cwd, timeout=timeout)
                    except Submitted:
                        # Mini raises before appending the output, then pads observations with -1.
                        result.update(status="submitted", returncode=0)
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
