"""Durability boundaries for the host's run archives and dispatch index."""

import os


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_file(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)
    sync_directory(path.parent)


def commit_manifest(root, files, manifest):
    # Complete all payload writes before publishing the marker used by resume.
    # This runs after the measured session and before acknowledging the upload.
    directories = set()
    for name in files:
        path = root / name
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
        for parent in path.relative_to(root).parents:
            if parent.parts:
                directories.add(root / parent)
    for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        sync_directory(directory)
    sync_directory(root)
    replace_file(root / "manifest.json", manifest)
    sync_directory(root.parent)
    sync_directory(root.parent.parent)
