"""Run-specific Docker start hint. Only EnvironmentRequest can authorize release."""
import select
import subprocess


class StartWatch:
    def __init__(self, run_id, since, start, deadline):
        self.run_id = run_id
        self.since = since
        self.process = None
        # Even a live events stream can miss a start. Leave time for verification.
        self.interval = min(5.0, (deadline - start) / 4)
        self.next_check = start + self.interval
        self.retry = 0.15

    def __enter__(self):
        try:
            self.process = subprocess.Popen(
                ["docker", "events", "--since", str(self.since),
                 "--filter", "type=container", "--filter", "event=start",
                 "--filter", f"label=agent-runtime-toolkits.run={self.run_id}",
                 "--format", "{{.Actor.ID}}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            )
        except OSError:
            self.next_check = 0
        return self

    def due(self, now):
        if self.process is not None:
            # Any output or EOF warrants a real query. Never block on a partial line.
            try:
                ready = select.select([self.process.stdout], [], [], 0)[0]
            except (OSError, ValueError):
                ready = True
            if ready:
                self.close()
                self.next_check = 0
        if now < self.next_check:
            return False
        if self.process is None:
            self.next_check = now + min(self.interval, self.retry)
            self.retry = min(2.0, self.retry * 2)
        else:
            self.next_check = now + self.interval
        return True

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        process.stdout.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def __exit__(self, *exc):
        self.close()
