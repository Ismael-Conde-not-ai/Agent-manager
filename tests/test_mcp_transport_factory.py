
import sys
import unittest

from integrations.transport_factory import MCPTransportFactory
from integrations.transports.stdio_transport import StdioTransport
from integrations.transports.http_transport import StreamableHTTPTransport


class TestMCPTransportFactory(unittest.TestCase):

    def test_create_legacy_stdio_transport(self):
        config = {
            "name": "local_server",
            "command": "python",
            "args": ["server.py"],
            "cwd": "project"
        }

        transport = MCPTransportFactory.create(config)

        self.assertIsInstance(transport, StdioTransport)
        # A bare "python" runs the API's own interpreter (P10).
        self.assertEqual(transport.server.command, sys.executable)
        self.assertEqual(transport.server.args, ["server.py"])
        self.assertEqual(transport.server.cwd, "project")

    def test_create_nested_stdio_transport(self):
        config = {
            "name": "local_server",
            "transport": {
                "type": "stdio",
                "command": "python",
                "args": ["server.py"]
            }
        }

        transport = MCPTransportFactory.create(config)

        self.assertIsInstance(transport, StdioTransport)
        self.assertEqual(transport.server.command, sys.executable)

    def test_bare_python_names_resolve_to_this_interpreter(self):
        for command in ("python", "python3", "Python.exe", " python3.exe "):
            with self.subTest(command=command):
                transport = StdioTransport(command=command)
                self.assertEqual(transport.server.command, sys.executable)

    def test_other_commands_are_kept_as_written(self):
        for command in ("node", "/usr/bin/python3", r"C:\Python311\python.exe", "python3.11", "uvx"):
            with self.subTest(command=command):
                transport = StdioTransport(command=command)
                self.assertEqual(transport.server.command, command)

    def test_create_http_transport(self):
        config = {
            "name": "http_server",
            "transport": {
                "type": "streamable-http",
                "url": "http://127.0.0.1:8080/mcp"
            }
        }

        transport = MCPTransportFactory.create(config)

        self.assertIsInstance(
            transport,
            StreamableHTTPTransport
        )
        self.assertEqual(
            transport.url,
            "http://127.0.0.1:8080/mcp"
        )

    def test_unsupported_transport(self):
        config = {
            "name": "invalid_server",
            "transport": {
                "type": "websocket"
            }
        }

        with self.assertRaisesRegex(ValueError, "Unsupported"):
            MCPTransportFactory.create(config)


if __name__ == "__main__":
    unittest.main()
