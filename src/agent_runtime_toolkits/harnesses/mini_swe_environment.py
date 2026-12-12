"""Run the upstream Mini-SWE Docker environment under toolkit lifecycle control."""

from pathlib import Path
import time

from minisweagent.environments.docker import DockerEnvironment


class ObservedDockerEnvironment(DockerEnvironment):
    def __init__(self, *, collection_ready_file: str, **kwargs):
        super().__init__(**kwargs)
        ready = Path(collection_ready_file)
        deadline = time.monotonic() + self.config.timeout
        while not ready.is_file():
            if time.monotonic() >= deadline:
                raise TimeoutError("Toolkit did not release the Mini-SWE task container")
            time.sleep(0.05)

    def cleanup(self):
        """The toolkit removes this labeled container after the final snapshot."""
