import asyncio
import unittest
from unittest.mock import patch

from media import network

BODY = b"x" * 1_000_000


def proxy_tasks():
    """Running tasks with code of media/network.py."""
    return [t for t in asyncio.all_tasks() if t.get_coro().cr_code.co_filename == network.__file__]


class ProxyShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Stands in for the websites. Its side of each connection, by the request's path.
        self.sites = {}
        self.arrived = asyncio.Condition()
        self.writers = []
        self.server = await asyncio.start_server(self.site, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

        async def resolve(host, port):
            if host == "slow.test":
                await asyncio.Event().wait()
            return "127.0.0.1"  # only here; the real check refuses it

        resolving = patch.object(network, "_resolve_public_target", resolve)
        resolving.start()
        self.addCleanup(resolving.stop)
        self.proxy = network.LocalSSRFProxy(port=0)
        await self.proxy.start()

    async def asyncTearDown(self):
        for writer in self.writers:
            writer.transport.abort()
        self.server.close()
        await asyncio.sleep(0.05)  # the sockets close

    async def site(self, reader, writer):
        self.writers.append(writer)
        name = (await reader.readline()).split()[1].decode().strip("/")
        async with self.arrived:
            self.sites[name] = reader, writer
            self.arrived.notify_all()

    async def connect(self, request):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.proxy.port)
        self.writers.append(writer)
        writer.write(request)
        return reader, writer

    async def get(self, name):
        url = f"http://site.test:{self.port}/{name}"
        client = await self.connect(f"GET {url} HTTP/1.1\r\n\r\n".encode())
        async with asyncio.timeout(5), self.arrived:
            await self.arrived.wait_for(lambda: name in self.sites)
        return client

    async def tunnel(self, name):
        request = f"CONNECT site.test:{self.port} HTTP/1.1\r\n\r\n"
        reader, writer = await self.connect(request.encode())
        self.assertIn(b"200", await reader.readuntil(b"\r\n\r\n"))
        writer.write(f"GET /{name} HTTP/1.1\r\n".encode())
        async with asyncio.timeout(5), self.arrived:
            await self.arrived.wait_for(lambda: name in self.sites)
        return reader, writer

    async def fill(self, writer):
        """Sends until nothing gets through any more, as the other end does not read."""
        with self.assertRaises(TimeoutError):
            while True:
                writer.write(BODY)
                await asyncio.wait_for(writer.drain(), 0.3)

    async def assert_ended(self, reader):
        async with asyncio.timeout(5):
            try:
                while await reader.read(1 << 20):
                    pass
            except ConnectionError:
                pass

    async def test_close_ends_every_connection_and_its_task(self):
        clients = {
            "download": await self.get("download"),
            "tunnel": await self.tunnel("tunnel"),
            "stalled download": await self.get("stalled"),
            "stalled upload": await self.tunnel("upload"),
            "address lookup": await self.connect(b"CONNECT slow.test:443 HTTP/1.1\r\n\r\n"),
            "half a request": await self.connect(b"CONNECT site.test:443 HT"),
        }
        await asyncio.gather(
            self.fill(self.sites["stalled"][1]), self.fill(clients["stalled upload"][1])
        )
        self.assertGreater(len(proxy_tasks()), 6)
        clients["just connected"] = await self.connect(b"")

        port = self.proxy.port
        async with asyncio.timeout(3):
            await self.proxy.close()

        self.assertEqual(proxy_tasks(), [])
        for name, (reader, _) in clients.items():
            with self.subTest(name, side="downloader"):
                await self.assert_ended(reader)
        for name, (reader, _) in self.sites.items():
            with self.subTest(name, side="website"):
                await self.assert_ended(reader)
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", port)

    async def test_transfers_are_complete_and_leave_nothing_behind(self):
        for _ in range(2):  # the second time after a restart
            reader, _ = await self.get("file")
            site = self.sites.pop("file")[1]
            site.write(BODY)
            site.close()
            async with asyncio.timeout(5):
                self.assertEqual(len(await reader.read()), len(BODY))
                while proxy_tasks():
                    await asyncio.sleep(0.01)
            await self.proxy.close()
            await self.proxy.start()
        await self.proxy.close()


if __name__ == "__main__":
    unittest.main()
