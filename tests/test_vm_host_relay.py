"""Loopback and disconnect checks for the Windows VM relay."""

import asyncio
import gc
import unittest
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from scripts import vm_host_relay as relay


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_half_close_preserves_response(self):
        finished = asyncio.Event()

        async def respond(reader, writer):
            data = await reader.read()
            writer.write(data[::-1])
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async def forward(reader, writer):
            try:
                await relay.relay(reader, writer, "127.0.0.1", offset)
            finally:
                finished.set()

        async with asyncio.timeout(10):
            async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
                async with await asyncio.start_server(forward, "127.0.0.1", 0) as proxy:
                    port = proxy.sockets[0].getsockname()[1]
                    offset = port - server.sockets[0].getsockname()[1]
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    data = bytes(range(256)) * 1025
                    writer.write(data)
                    await writer.drain()
                    writer.write_eof()
                    self.assertEqual(await reader.read(), data[::-1])
                    writer.close()
                    await writer.wait_closed()
                    await finished.wait()

    async def test_reset_stops_opposite_pump_and_closes_both_streams(self):
        waiting = asyncio.Event()
        stopped = asyncio.Event()

        async def blocked(_):
            waiting.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        async def reset(_):
            await waiting.wait()
            raise ConnectionResetError

        client, upstream = Mock(wait_closed=AsyncMock()), Mock(wait_closed=AsyncMock())
        client.get_extra_info.side_effect = [("vm", 111), ("host", 211)]
        with patch.object(asyncio, "open_connection", return_value=(Mock(read=blocked), upstream)):
            async with asyncio.timeout(5):
                await relay.relay(Mock(read=reset), client, "vm", 100)
        self.assertTrue(stopped.is_set())
        for writer in (client, upstream):
            writer.close.assert_called_once()
            writer.wait_closed.assert_awaited_once()

    async def test_pending_connection_survives_gc_and_is_joined_on_shutdown(self):
        started = asyncio.Event()
        tasks = []

        async def pending(*args):
            tasks.append(weakref.ref(asyncio.current_task()))
            started.set()
            await asyncio.Future()

        config = Mock()
        config.read_text.return_value = (
            "[deployment.server]\ncontrol_port=1\nmodel_port=2\nfixture_port=3\nports={}"
        )
        args = SimpleNamespace(config=config, bind="host", offset=100, peer="vm")
        server = Mock(wait_closed=AsyncMock())
        with patch.object(asyncio, "start_server", return_value=server) as listen, \
                patch.object(relay, "relay", pending), patch("builtins.print"):
            main = asyncio.create_task(relay.main(args))
            await asyncio.sleep(0)
            listen.call_args.args[0](Mock(), Mock())
            await asyncio.wait_for(started.wait(), 2)
            gc.collect()
            task = tasks[0]()
            self.assertIsNotNone(task)
            main.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await main
            self.assertTrue(task.cancelled())
            self.assertEqual(server.wait_closed.await_count, 3)
