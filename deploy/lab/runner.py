"""Local socket for the bot. Source access is limited to the persistent draft."""

import asyncio
import json
import os
import signal
from pathlib import Path

from freehand import session
from freehand.runtime import auth
from model import complete

SOCKET = Path("/run/lab/worker.sock")
guard = asyncio.Semaphore(4)
model_guard = asyncio.Semaphore(2)


async def invoke(command, data, cwd, timeout, callback=""):
    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        env={**os.environ, "MORROW_SOCKET": callback},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(data.encode()), timeout)
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
    if proc.returncode:
        # Keep command output, source content and prompts out of logs.
        import re

        classes = re.findall(rb"(?:^|\n)([\w.]+(?:Error|Exception))\b", err)
        reason = classes[-1].decode() if classes else f"exit {proc.returncode}"
        raise RuntimeError(reason)
    return out.decode().strip()


async def handle(reader, writer):
    try:
        request = json.loads(await asyncio.wait_for(reader.readline(), 5))
        if request["operation"] == "model":
            async with model_guard:
                result = await asyncio.to_thread(complete, request)
        elif request["operation"] == "freehand":
            if guard.locked():
                raise RuntimeError("FreeHand busy")
            async with guard:
                result = await invoke(
                    [
                        "freehand",
                        "--provider",
                        "openai-responses",
                        "--model",
                        os.environ.get("MORROW_MODEL") or session.DEFAULT_MODEL,
                        "--effort",
                        "medium",
                        "-p",
                        "-",
                    ],
                    request["task"],
                    "/work",
                    830,
                    request.get("callback", ""),
                )
                if not result:
                    raise RuntimeError("empty FreeHand result")
        else:
            raise ValueError("unknown operation")
        reply = {"result": result}
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print("worker_failure", reason, flush=True)
        reply = {"error": reason}
    writer.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")
    await writer.drain()
    writer.close()


async def main():
    os.umask(0o077)
    if not auth.Store().has_login():
        raise RuntimeError("Sign in first with docker compose run --rm login")
    for folder in ("services", "projects", "db"):
        Path(folder).mkdir(exist_ok=True)
    SOCKET.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle, SOCKET, limit=20_000_000)
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
