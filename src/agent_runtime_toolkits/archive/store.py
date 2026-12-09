from __future__ import annotations

from collections.abc import Iterator, Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from typing import Any
from uuid import uuid4

from agent_runtime_toolkits.archive.writer import writer_identity
from agent_runtime_toolkits.config import ConfigError, validate_id


class ArchiveError(ValueError):
    """An archive is missing, invalid or unsafe to read."""


_REQUIRED_FILES = {"config.resolved.json", "environment.json", "inputs.json", "result.json"}


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json_bytes(document: dict[str, Any]) -> bytes:
    return (json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def _replace_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary_path = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            temporary_path.replace(path)
        finally:
            stream.close()
            temporary_path.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class RunArchive:
    path: Path
    experiment_id: str
    run_id: str

    @classmethod
    def create(
        cls, data_root: Path, experiment_id: str, instances: list[dict[str, str]],
        *, backend: str = "host", daemon_id: str | None = None,
    ) -> RunArchive:
        validate_id(experiment_id, "experiment_id")
        now = datetime.now(timezone.utc)
        run_id = f"{now:%Y%m%dt%H%M%Sz}-{uuid4().hex}"
        archive = cls.open(data_root, f"{experiment_id}/{run_id}")
        archive.path.mkdir(parents=True, exist_ok=False)
        archive.write_json("manifest.json", {
            "schema_version": 1,
            "experiment_id": experiment_id,
            "run_id": run_id,
            "lifecycle": "created",
            "backend": backend,
            "daemon_id": daemon_id,
            "writer": writer_identity(),
            "phase_times": {},
            "created_at_utc": now.isoformat(),
            "clock_anchor": {"t_mono_ns": time.monotonic_ns(), "utc": now.isoformat()},
            "instances": instances,
            "artifacts": [],
            "coverage": {},
        })
        return archive

    @classmethod
    def open(cls, data_root: Path, reference: str) -> RunArchive:
        parts = reference.split("/")
        if len(parts) != 2:
            raise ConfigError("A run reference must be <experiment_id>/<run_id>")
        experiment_id = validate_id(parts[0], "experiment_id")
        run_id = validate_id(parts[1], "run_id")
        root = data_root.resolve()
        path = root / experiment_id / run_id
        if path.resolve() != path:
            raise ArchiveError("Run directory traverses a redirected path")
        return cls(path, experiment_id, run_id)

    @property
    def reference(self) -> str:
        return f"{self.experiment_id}/{self.run_id}"

    def _file(self, name: str) -> Path:
        parts = name.split("/")
        if "\\" in name or ":" in name or any(part in ("", ".", "..") for part in parts):
            raise ArchiveError(f"Invalid relative archive path: {name}")
        path = self.path.joinpath(*parts)
        if path.resolve() != path:
            raise ArchiveError(f"Archive file traverses a redirected path: {name}")
        return path

    def bind_daemon(self, daemon_id: str) -> None:
        manifest = self._manifest()
        if manifest.get("backend") != "docker" or manifest["lifecycle"] not in ("created", "preparing"):
            raise ArchiveError("Docker daemon identity must be set before the run starts")
        if not daemon_id or manifest.get("daemon_id") not in (None, daemon_id):
            raise ArchiveError("Invalid Docker daemon identity")
        manifest["daemon_id"] = daemon_id
        self.write_json("manifest.json", manifest)

    def transition(self, target: str) -> None:
        manifest = self._manifest()
        next_states = {
            "created": {"preparing", "finalizing"},
            "preparing": {"running", "finalizing"},
            "running": {"finalizing"},
        }
        current = manifest["lifecycle"]
        if target not in next_states.get(current, set()):
            raise ArchiveError(f"Invalid transition from {current} to {target}")
        manifest["lifecycle"] = target
        manifest.setdefault("phase_times", {})[target] = datetime.now(timezone.utc).isoformat()
        self.write_json("manifest.json", manifest)

    @contextmanager
    def jsonl(self, name: str) -> Iterator[Callable[[dict[str, Any]], int]]:
        path = self._file(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            sequence = 0

            def append(document: dict[str, Any]) -> int:
                nonlocal sequence
                entry = {**document, "seq": sequence + 1}
                data = json.dumps(entry, ensure_ascii=False, allow_nan=False).encode("utf-8")
                stream.write(data + b"\n")
                stream.flush()
                sequence += 1
                return sequence

            yield append

    def write_bytes(self, name: str, payload: bytes) -> None:
        _replace_bytes(self._file(name), payload)

    def write_json(self, name: str, document: dict[str, Any]) -> None:
        self.write_bytes(name, _json_bytes(document))

    def _read_json(self, name: str) -> dict[str, Any]:
        try:
            document = json.loads(self._file(name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ArchiveError(f"Cannot read {name}: {exc}") from exc
        if not isinstance(document, dict):
            raise ArchiveError(f"{name}: expected a JSON object")
        return document

    def _manifest(self) -> dict[str, Any]:
        manifest = self._read_json("manifest.json")
        if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
            raise ArchiveError("Unsupported manifest schema")
        if manifest.get("experiment_id") != self.experiment_id or manifest.get("run_id") != self.run_id:
            raise ArchiveError("Manifest identity differs from the run reference")
        if manifest.get("lifecycle") not in ("created", "preparing", "running", "finalizing", "sealed"):
            raise ArchiveError("Invalid manifest lifecycle")
        return manifest

    def seal(self, artifacts: tuple[str, ...], coverage: dict[str, Any]) -> None:
        manifest = self._manifest()
        if manifest.get("lifecycle") == "sealed":
            raise ArchiveError("Run is already sealed")
        names = set(artifacts)
        if not _REQUIRED_FILES.issubset(names) or names.intersection({"manifest.json", "checksums.sha256"}):
            raise ArchiveError("Invalid set of run artifacts")
        manifest.update(
            lifecycle="sealed",
            artifacts=sorted(names),
            coverage=coverage,
            sealed_at_utc=datetime.now(timezone.utc).isoformat(),
        )
        encoded = _json_bytes(manifest)
        checksums = [f"{_sha256_file(self._file(name))}  {name}" for name in sorted(names)]
        checksums.append(f"{hashlib.sha256(encoded).hexdigest()}  manifest.json")
        self.write_bytes("checksums.sha256", ("\n".join(checksums) + "\n").encode("utf-8"))
        self.write_bytes("manifest.json", encoded)

    def inspect(self) -> dict[str, Any]:
        manifest = self._manifest()
        has_result = self._file("result.json").is_file()
        if manifest.get("lifecycle") == "sealed" or has_result:
            result = self._read_json("result.json")
            if not isinstance(result.get("execution_status"), str) or not isinstance(
                result.get("validation_status"), str
            ):
                raise ArchiveError("Run result is missing execution or validation status")
        else:
            result = None
        return {"reference": self.reference, "manifest": manifest, "result": result}

    def verify(self) -> int:
        manifest = self._manifest()
        if manifest.get("lifecycle") != "sealed":
            raise ArchiveError("Run is not sealed")
        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, list) or not all(isinstance(name, str) for name in artifacts):
            raise ArchiveError("Invalid manifest artifact list")
        names = set(artifacts)
        if (
            len(names) != len(artifacts)
            or not _REQUIRED_FILES.issubset(names)
            or names.intersection({"manifest.json", "checksums.sha256"})
        ):
            raise ArchiveError("Invalid set of archived artifacts")
        expected = names | {"manifest.json"}
        paths = {name: self._file(name) for name in sorted(expected)}
        checksums: dict[str, str] = {}
        for line in self._file("checksums.sha256").read_text(encoding="utf-8").splitlines():
            digest, separator, name = line.partition("  ")
            if not separator or name in checksums or name not in expected:
                raise ArchiveError("Malformed checksum inventory")
            checksums[name] = digest
        if checksums.keys() != expected:
            raise ArchiveError("Checksum inventory differs from the manifest")
        for name, digest in checksums.items():
            if _sha256_file(paths[name]) != digest:
                raise ArchiveError(f"Checksum mismatch: {name}")
        return len(checksums)
