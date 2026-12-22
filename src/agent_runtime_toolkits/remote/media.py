"""Run-local ALFWorld PNG files, created only after the measured session closes."""

import base64
import re

from ..workloads.base import read

PNG = b"\x89PNG\r\n\x1a\n"
PREFIX = "data:image/png;base64,"


def images(value):
    """Yield the metadata object, payload field and prefix for MCP and Chat Completions."""
    if isinstance(value, list):
        for child in value:
            yield from images(child)
    elif isinstance(value, dict):
        if value.get("type") == "image" and value.get("mimeType") == "image/png":
            yield value, "data", ""
        elif value.get("type") == "image_url" and isinstance(value.get("image_url"), dict):
            yield value["image_url"], "url", PREFIX
        else:
            for child in value.values():
                if isinstance(child, (dict, list)):
                    yield from images(child)


def archive_images(run):
    """Replace payloads in the finished run, preserving message structure and byte counters."""
    media = run.folder / "media"
    frames = []
    for image, field, prefix in images([run.initial_image, run.tools, run.final, run.requests]):
        value = image.get(field)
        if not isinstance(value, str) or not value.startswith(prefix):
            continue
        data = value[len(prefix):]
        # Direct equality only. Identical frames may recur even on different environment steps.
        index = next((i for i, frame in enumerate(frames) if data == frame), len(frames))
        if index == len(frames):
            binary = base64.b64decode(data, validate=True)
            if not binary.startswith(PNG):
                raise ValueError("Invalid ALFWorld PNG")
            media.mkdir(exist_ok=True)
            (media / f"frame_{index:06d}.png").write_bytes(binary)
            frames.append(data)
        del image[field]
        image.update(image_ref=f"media/frame_{index:06d}.png", encoded_bytes=len(data), mimeType="image/png")
    return len(frames)


def check_images(root, requests, tools, count):
    """Validate local references without loading historical image payloads into messages."""
    if type(count) is not int or count < 0 or count != sum(1 for _ in (root / "media").glob("*.png")):
        raise ValueError("Unexpected PNG count")
    sizes = []
    for index in range(count):
        path = root / "media" / f"frame_{index:06d}.png"
        with path.open("rb") as stream:
            if stream.read(len(PNG)) != PNG:
                raise ValueError("Invalid archived PNG")
        sizes.append(4 * ((path.stat().st_size + 2) // 3))
    workload = root / "workload"
    for source in (requests, tools, read(workload / "task.json"), read(workload / "episode.json"),
                   read(workload / "native/input.json")):
        for image, field, prefix in images(source):
            if prefix and "image_ref" not in image and image.get(field, "").startswith(("http://", "https://")):
                continue  # Non-inline URL
            match = re.fullmatch(r"media/frame_([0-9]{6})\.png", image.get("image_ref", ""))
            if (not match or int(match[1]) >= count or field in image or image.get("mimeType") != "image/png"
                    or image.get("encoded_bytes") != sizes[int(match[1])]):
                raise ValueError("Invalid archived image reference")
