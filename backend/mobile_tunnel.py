from __future__ import annotations

import asyncio
import logging
import re
import shutil

logger = logging.getLogger(__name__)

QUICK_TUNNEL_HOST_SUFFIX = ".trycloudflare.com"
_QUICK_TUNNEL_URL = re.compile(
    r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.trycloudflare\.com"
    r"(?![\w./?=&#%-])",
    re.IGNORECASE,
)
_RESERVED_TUNNEL_HOSTS = {"api", "www"}


def extract_quick_tunnel_url(text: str) -> str | None:
    """Find the public HTTPS address in cloudflared output.

    Error messages can contain the Cloudflare API address
    (https://api.trycloudflare.com/tunnel). Only accept the short
    random host name that cloudflared prints for the tunnel itself.
    """
    for match in _QUICK_TUNNEL_URL.finditer(text):
        label = match.group(1).lower()
        if label in _RESERVED_TUNNEL_HOSTS:
            continue
        return f"https://{label}.trycloudflare.com"
    return None


def is_quick_tunnel_host(hostname: str | None) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    return (
        host.endswith(QUICK_TUNNEL_HOST_SUFFIX)
        and len(host) > len(QUICK_TUNNEL_HOST_SUFFIX)
    )


def tunnel_command(target_url: str, binary: str = "cloudflared") -> list[str]:
    return [
        binary,
        "tunnel",
        "--url",
        target_url,
        "--no-autoupdate",
        "--loglevel",
        "info",
    ]


class CloudflareQuickTunnel:
    """Run a local cloudflared quick tunnel and keep its HTTPS address."""

    def __init__(
        self,
        target_url: str,
        *,
        binary: str | None = None,
        startup_timeout: float = 30.0,
    ) -> None:
        self.target_url = target_url
        self.binary = binary
        self.startup_timeout = startup_timeout
        self.url: str | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._drain_task: asyncio.Task[None] | None = None
        self._recent_output: list[str] = []

    def _output_tail(self) -> str:
        return " | ".join(self._recent_output[-4:])

    async def start(self) -> str:
        binary_path = shutil.which(self.binary or "cloudflared") or ""
        if not binary_path:
            raise RuntimeError(
                "cloudflared is not installed on the attendance host. "
                "Install it once, or set MOBILE_TUNNEL=off."
            )

        process = await asyncio.create_subprocess_exec(
            *tunnel_command(self.target_url, binary_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self._process = process
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.startup_timeout
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    tail = self._output_tail()
                    raise TimeoutError(
                        "Cloudflare tunnel did not become ready in time."
                        + (f" cloudflared said: {tail}" if tail else "")
                    )
                assert process.stdout is not None
                raw_line = await asyncio.wait_for(
                    process.stdout.readline(), timeout=remaining
                )
                if not raw_line:
                    exit_code = await process.wait()
                    tail = self._output_tail()
                    raise RuntimeError(
                        "cloudflared stopped before the tunnel was ready "
                        f"(exit code {exit_code})."
                        + (f" cloudflared said: {tail}" if tail else "")
                    )
                line = raw_line.decode("utf-8", errors="replace").rstrip()
                self._recent_output.append(line)
                self._recent_output = self._recent_output[-8:]
                url = extract_quick_tunnel_url(line)
                if url:
                    self.url = url
                    self._drain_task = asyncio.create_task(self._drain())
                    return url
        except BaseException:
            await self.stop()
            raise

    async def _drain(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            while await process.stdout.readline():
                pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Stopped reading cloudflared output.", exc_info=True)

    async def stop(self) -> None:
        process = self._process
        self._process = None
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        drain_task = self._drain_task
        self._drain_task = None
        if drain_task is not None and not drain_task.done():
            drain_task.cancel()
            try:
                await drain_task
            except asyncio.CancelledError:
                pass
