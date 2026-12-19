"""Offline analysis of one runtime's monotonic spans and memory samples."""
import argparse
import json
from pathlib import Path

from .context_links import context_report
from .tools import tool_pipeline
from .lifecycle import MemorySeries, lifecycle


def analyze(events, memory):
    return {"lifecycle": lifecycle(events, memory), "tools": tool_pipeline(events, memory),
            "context_memory": context_report(events, memory)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--anchor-ns", type=int, default=0)
    args = parser.parse_args()
    with args.events.open() as stream:
        events = [json.loads(line) for line in stream]
    report = analyze(events, MemorySeries.load(args.samples, args.anchor_ns))
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
