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
        if writer.get_extra_info("peername")[0] == peer:
            port = writer.get_extra_info("sockname")[1]
            remote, upstream = await asyncio.open_connection("127.0.0.1", port - offset)
            await asyncio.gather(pump(reader, upstream), pump(remote, writer))
    except OSError:
        pass
    finally:
        writer.close()
        if upstream:
            upstream.close()


async def main(args):
    server = tomllib.loads(args.config.read_text())["deployment"]["server"]
    ports = [server[k + "_port"] for k in ("control", "model", "fixture")]
    listeners = [
        await asyncio.start_server(
            lambda r, w: relay(r, w, args.peer, args.offset), args.bind, p + args.offset
        )
        for p in ports + list(server["ports"].values())
    ]
    print("VM relay ready", flush=True)
    await asyncio.gather(*(s.serve_forever() for s in listeners))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("--bind", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--offset", type=int, default=1000)
    asyncio.run(main(parser.parse_args()))
