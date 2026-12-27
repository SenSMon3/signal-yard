"""Loopback services for the two-order dispatch experiment."""

import asyncio
import os
import secrets
import shutil
import socket
import subprocess
from contextlib import ExitStack, asynccontextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

_STARTUP_S = 5
_SHUTDOWN_S = 3


@asynccontextmanager
async def serve(app):
    import uvicorn

    class LocalServer(uvicorn.Server):
        def capture_signals(self):
            return nullcontext()  # The caller owns interrupts.

    # Uvicorn runs the app's lifespan in a separate task. Its graceful timeout
    # covers requests, but not a lifespan stuck in startup or shutdown.
    lifespan = None

    async def tracked(scope, receive, send):
        nonlocal lifespan
        if scope["type"] == "lifespan":
            lifespan = asyncio.current_task()
        await app(scope, receive, send)

    server = LocalServer(
        uvicorn.Config(
            tracked,
            loop="asyncio",
            ws="none",
            lifespan="on",
            timeout_graceful_shutdown=2,
            access_log=False,
            log_config=None,
        )
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(_STARTUP_S):
                while not server.started:
                    if task.done():
                        task.result()
                        raise RuntimeError("Local HTTP server exited during startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            running = {t for t in (task, lifespan) if t is not None}
            try:
                _, pending = await asyncio.wait(
                    running, timeout=_SHUTDOWN_S if server.started else 0
                )
            finally:
                for owned in running:
                    if not owned.done():
                        owned.cancel()
                _, stuck = await asyncio.wait(running, timeout=1)
                if stuck:
                    raise RuntimeError("Local HTTP server ignored cancellation")
            if pending and server.started:
                raise TimeoutError("Local HTTP server did not shut down")
            if not task.cancelled():
                task.result()


def checkout(root: Path) -> Path:
    """An explicit, trusted queue checkout. No downloading or installing dependencies."""
    queue = root.resolve(strict=True) / "redis-inference-queue"
    for name in ("src/api.ts", "src/worker.ts", "node_modules/@redis/client/package.json"):
        file = queue / name
        if not file.is_file() or file.resolve() != file:
            raise ValueError("Check the queue directory and run npm ci there first")
    return queue


def _stop(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


def _start(stack, directory, binary, *args, config=None, env=None, stdout=subprocess.DEVNULL):
    path = shutil.which(binary)
    if not path:
        raise RuntimeError(f"{binary} is required on PATH for the live dispatch experiment")
    clean = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TMP", "TEMP") if k in os.environ}
    process = subprocess.Popen(
        [path, *args],
        cwd=directory,
        env={**clean, **(env or {})},
        stdin=subprocess.PIPE if config else subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.DEVNULL,
    )
    stack.callback(_stop, process)
    if config:
        with process.stdin as pipe:
            pipe.write(config.encode("ascii"))
    return process


async def _wait_for_redis(process, port, password):
    async with asyncio.timeout(12):
        while process.poll() is None:
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.05)
                continue
            try:
                writer.write(f"AUTH {password}\r\n".encode("ascii"))
                await writer.drain()
                if await reader.readline() != b"+OK\r\n":
                    raise RuntimeError("Could not authenticate the temporary Redis instance")
                return
            finally:
                writer.close()
                async with asyncio.timeout(1):
                    await writer.wait_closed()
        raise RuntimeError("Redis exited during startup")


@asynccontextmanager
async def job_api(queue, ferry):
    import httpx

    with ExitStack() as stack:
        tmp = stack.enter_context(TemporaryDirectory(prefix="dispatch-"))
        with socket.socket() as api, socket.socket() as db:
            for sock in (api, db):
                sock.bind(("127.0.0.1", 0))
            port = api.getsockname()[1]
            redis_port = db.getsockname()[1]
        password = secrets.token_hex(24)
        redis = _start(
            stack,
            tmp,
            "redis-server",
            "-",
            config=(
                f"bind 127.0.0.1\nport {redis_port}\nrequirepass {password}\n"
                'protected-mode yes\nsave ""\nappendonly no\n'
            ),
        )
        await _wait_for_redis(redis, redis_port, password)
        env = {
            "REDIS_URL": f"redis://:{password}@127.0.0.1:{redis_port}",
            "PORT": str(port),
            "QUEUE_NAMESPACE": "dispatch-" + secrets.token_hex(12),
            "OPENAI_BASE_URL": ferry + "/v1",
            "OPENAI_MODEL": "return-agent",
            "CONCURRENCY": "2",
            "REQUEST_TIMEOUT_MS": "10000",
            "MAX_ATTEMPTS": "1",
        }
        # The Node server binds its own port. Wait for *our* listening message
        # before connecting in case another process acquired the released port.
        ready = Path(tmp) / "api.log"
        log = stack.enter_context(ready.open("wb"))
        api_process = _start(stack, tmp, "node", queue / "src/api.ts", env=env, stdout=log)

        def start_worker():
            return _start(stack, tmp, "node", queue / "src/worker.ts", env=env)

        url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=3) as client:
            async with asyncio.timeout(10):
                while api_process.poll() is None and redis.poll() is None:
                    if f"Job API listening at {url}" not in ready.read_text("utf-8"):
                        await asyncio.sleep(0.05)
                        continue
                    health = (await client.get("/health")).raise_for_status().json()
                    if (
                        health["status"] != "ok"
                        or any(health["totals"].values())
                        or any(health["queue"].values())
                    ):
                        raise RuntimeError("Expected an empty disposable inference queue")
                    break
                else:
                    raise RuntimeError("The job API or Redis exited during startup")
            yield client, start_worker
