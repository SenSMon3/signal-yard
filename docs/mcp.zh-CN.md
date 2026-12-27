# 签收 21 天了，还能退货吗？

[English](mcp.md) · [服务端](../signal_yard/mcp_server.py) · [客户端测试](../tests/test_mcp_server.py)

[示例手册](../examples/returns.md)写的是签收后 14 天内可以退货。传入 21 天，工具返回 `eligible = false`，并附上手册第 3 行的原文。它没有审批和打印面单的权限。

## 试一下

在仓库根目录用 Python 3.11 或更新版本运行。只有用到 MCP 时才需要安装 [Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)。

```sh
python -m pip install ".[mcp]"
python -m unittest discover -s tests -p test_mcp_server.py -v
```

把下面的代码保存为 `check_return.py`，在同一环境里运行 `python check_return.py`。客户端会自动启动并关闭服务端。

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

## 只让客户端查原文

让 [stdio 客户端](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio)在仓库根目录执行下面的命令。直接在终端运行时，程序会等客户端发来协议消息。

```sh
python -m signal_yard.mcp_server --policy examples/returns.md
```

- 默认只开放 `lookup`。传入单行 `query`，长度为 1 到 200 个字符，匹配时忽略大小写。`limit` 默认是 5，可以设成 1 到 10。
- 追加 `--allow eligibility` 就只查退货资格。追加 `--allow lookup eligibility` 可以同时用两项工具。`age_days` 只接受 0 到 100,000 的整数。第 14 天仍然可以退。工具只认示例里那种英文句式，期限可以是 1 到 9,999 天。文件里多写一条例外规则，工具就会停下来。
- [工具返回结果](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#tool-result)包含文件名、规范化正文的 SHA-256 摘要，以及命中的行号和原文。修改手册后要重启服务。客户端不能换文件。

请使用受信任的本机客户端，启动时保持目录稳定。能调用工具的人可以查阅手册内容，请先检查文件。服务端启动时只读一份可见的 UTF-8 Markdown 文件，最多 128 KiB、4,096 行，每行最多 500 个字符。它拒绝链接文件，最多同时运行两个子进程，每个子进程最多执行 3 秒。服务端不监听 HTTP 端口。
