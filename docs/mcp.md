# Can this order still be returned?

[简体中文](mcp.zh-CN.md) · [Server](../signal_yard/mcp_server.py) · [Client tests](../tests/test_mcp_server.py)

An order arrived 21 days ago. The [sample policy](../examples/returns.md) gives the customer 14 days. The tool returns `eligible = false` and quotes line 3. It can't approve a return or print a label.

## Try both tools

Run this from the repository root with Python 3.11 or later. The [Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x) is optional.

```sh
python -m pip install ".[mcp]"
python -m unittest discover -s tests -p test_mcp_server.py -v
```

Save this as `check_return.py` and run `python check_return.py` in the same environment. The client starts and stops the server.

```python
import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def check():
    config = StdioServerParameters(
        command=sys.executable,
        args=["-m", "signal_yard.mcp_server",
              "--policy", str(Path("examples/returns.md").absolute()),
              "--allow", "lookup", "eligibility"],
    )
    async with stdio_client(config) as pipes, ClientSession(*pipes) as client:
        await client.initialize()
        print([tool.name for tool in (await client.list_tools()).tools])
        reply = await client.call_tool("eligibility", {"age_days": 21})
        if reply.isError:
            raise RuntimeError(reply.content[0].text)
        print(reply.structuredContent["eligible"], reply.structuredContent["citations"])

asyncio.run(check())
```

## Choose what the client can see

To register only search, have your [stdio client](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio) launch this command from the repository root. When run directly, it waits for protocol messages on stdin.

```sh
python -m signal_yard.mcp_server --policy examples/returns.md
```

- `lookup` takes a single-line `query` of 1–200 characters. Matching ignores case. Set `limit` from 1 to 10, default 5.
- Append `--allow eligibility` to expose only the date check or `--allow lookup eligibility` for both. `age_days` must be a whole number from 0 to 100,000. The last day counts. The check accepts the exact English sentence in the example with a 1–9,999 day window. An extra clause stops the check.
- Each [tool result](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#tool-result) includes the filename, a SHA-256 revision of the normalized text and matching line numbers and quotes. Restart the server after a policy change. Clients cannot choose another file.

Use this with a trusted local client and a stable directory. Anyone connected can look up the policy text. Review it before sharing. The server reads one visible UTF-8 Markdown file at startup, up to 128 KiB, 4,096 lines and 500 characters per line. It refuses links. A maximum of two worker processes run together, each with a three-second execution budget. The server opens no HTTP listener.
