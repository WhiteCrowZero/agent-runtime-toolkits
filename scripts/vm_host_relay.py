"""Run on Windows for WSL loopback services. Limit both interface and VM peer."""

import argparse
import asyncio
import tomllib
from pathlib import Path


async def pump(source, target):
    while data := await source.read(65536):
        target.write(data)
        await target.drain()
    target.write_eof()


async def relay(reader, writer, peer, offset):
    upstream = None
    try:
        address = writer.get_extra_info("peername")
        if not address or address[0] != peer:
            return
        port = writer.get_extra_info("sockname")[1]
        remote, upstream = await asyncio.open_connection("127.0.0.1", port - offset)
        # A reset cancels the other pump. Normal EOF still allows a reply.
        async with asyncio.TaskGroup() as pumps:
            pumps.create_task(pump(reader, upstream))
            pumps.create_task(pump(remote, writer))
    except* OSError:
        pass
    finally:
        streams = [writer] if upstream is None else [writer, upstream]
        for stream in streams:
            stream.close()
        await asyncio.gather(*(s.wait_closed() for s in streams), return_exceptions=True)


async def main(args):
    server = tomllib.loads(args.config.read_text(encoding="utf-8"))["deployment"]["server"]
    ports = [server[k + "_port"] for k in ("control", "model", "fixture")]
    listeners = []
    active = set()
    closing = False

    def accept(reader, writer):
        if closing:
            writer.close()
            return
        # Keep ownership even after the inbound protocol drops its task.
        task = asyncio.create_task(relay(reader, writer, args.peer, args.offset))
        active.add(task)
        task.add_done_callback(active.discard)

    try:
        for p in ports + list(server["ports"].values()):
            listeners.append(await asyncio.start_server(accept, args.bind, p + args.offset))
        print("VM relay ready", flush=True)
        await asyncio.Future()
    finally:
        closing = True
        for listener in listeners:
            listener.close()
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        await asyncio.gather(*(s.wait_closed() for s in listeners))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("--bind", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--offset", type=int, default=1000)
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
