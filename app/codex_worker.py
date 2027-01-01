"""Private, opt-in Codex research worker; no Grocy state or API credentials."""
import asyncio
import os
import shutil
import secrets
import signal
import tempfile
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.agent_search import build_agent_prompt
from app.config import settings
from app.models import LookupResult

MAX_OUTPUT_BYTES = 65536
LOCK = asyncio.Lock()
STATUS_LOCK = asyncio.Lock()
app = FastAPI(title="Private Codex product research worker", docs_url=None, redoc_url=None)


class ProductHint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=300)
    language: str | None = Field(default=None, max_length=16)
    brand: str | None = Field(default=None, max_length=180)
    quantity: str | None = Field(default=None, max_length=120)


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barcode: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._-]+$")
    fallback: ProductHint | None = None


def clean_environment(home: Path) -> dict[str, str]:
    # No inherited API keys, proxies, agent tokens, Grocy data, SSH, services,
    # or user-configured plugin paths. CLI owns its dedicated login directory.
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "CODEX_HOME": os.environ.get("CODEX_HOME", "/home/codex/.codex"),
        "TMPDIR": str(home),
        "LANG": "C.UTF-8",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
    }


# Verified in Codex CLI v0.122.0's configuration schema. This self-hosted
# research flow deliberately exposes hosted search, not local or account tools.
CODEX_CONFIG = (
    'forced_login_method="chatgpt"',
    'cli_auth_credentials_store="file"',
    'model_provider="openai"',
    'approval_policy="never"',
    'features.shell_tool=false',
    'features.unified_exec=false',
    'features.shell_snapshot=false',
    'features.js_repl=false',
    'features.include_apply_patch_tool=false',
    'features.request_permissions=false',
    'features.request_permissions_tool=false',
    'features.image_generation=false',
    'features.apps=false',
    'features.connectors=false',
    'features.plugins=false',
    'features.multi_agent=false',
    'features.memories=false',
    'features.memory_tool=false',
    'features.codex_hooks=false',
    'tools.view_image=false',
    'shell_environment_policy.inherit="none"',
    'mcp_servers={}',
    'history.persistence="none"',
    'web_search="cached"',
)


def codex_command(executable: str, workdir: Path, prompt: str) -> list[str]:
    command = [executable]
    for setting in CODEX_CONFIG:
        command.extend(["-c", setting])
    command.extend([
        "--model", settings.agent_search_model, "exec", "--ephemeral",
        "--ignore-user-config", "--sandbox", "read-only", "--skip-git-repo-check",
        "--cd", str(workdir), prompt,
    ])
    return command


async def capture_process(command: list[str], workdir: Path, timeout: int, *, merge_stderr: bool = False) -> tuple[int, bytes]:
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=workdir,
        env=clean_environment(workdir),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )

    async def bounded_read() -> tuple[int, bytes]:
        assert process.stdout is not None
        output = bytearray()
        while chunk := await process.stdout.read(8192):
            output.extend(chunk)
            if len(output) > MAX_OUTPUT_BYTES:
                raise ValueError("Codex output exceeded limit")
        return await process.wait(), bytes(output)

    try:
        return await asyncio.wait_for(bounded_read(), timeout)
    except BaseException:
        # Kill the whole subprocess group on timeout, cancellation or overflow.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        # A full stdout pipe can otherwise keep the asyncio process transport
        # paused after kill. Drain only the remaining buffered pipe data.
        await process.communicate()
        raise


async def subscription_available(executable: str, workdir: Path) -> bool:
    # Login status is a non-inference CLI operation; never read auth.json.
    try:
        code, output = await capture_process(
            [executable, "-c", 'forced_login_method="chatgpt"',
             "-c", 'cli_auth_credentials_store="file"', "login", "status"],
            workdir, 4, merge_stderr=True,
        )
        return code == 0 and "logged in using chatgpt" in output.decode(errors="replace").lower()
    except (OSError, TimeoutError, ValueError):
        return False


def require_worker_token(x_worker_token: str | None = Header(default=None)) -> None:
    expected = settings.agent_search_worker_token
    if not expected:
        raise HTTPException(503, "Configure the private worker token")
    if not x_worker_token or not secrets.compare_digest(x_worker_token, expected):
        raise HTTPException(403, "Private worker authentication failed")


@app.get("/status", dependencies=[Depends(require_worker_token)])
async def worker_status() -> dict[str, Any]:
    executable = shutil.which("codex", path="/usr/local/bin:/usr/bin:/bin")
    if not executable:
        return {"available": False, "auth": None}
    if STATUS_LOCK.locked():
        raise HTTPException(429, "Login status check already running")
    async with STATUS_LOCK:
        with tempfile.TemporaryDirectory(prefix="grocy-status-") as temp:
            available = await subscription_available(executable, Path(temp))
    return {"available": available, "auth": "chatgpt" if available else None}


class ResearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    found: bool
    name: str | None = Field(default=None, max_length=300)
    name_origin: str | None = Field(default=None, pattern=r"^(sourced_english|translated)$")
    original_name: str | None = Field(default=None, max_length=300)
    original_language: str | None = Field(default=None, max_length=16)
    brand: str | None = Field(default=None, max_length=180)
    quantity: str | None = Field(default=None, max_length=120)
    size: str | None = Field(default=None, max_length=120)
    count: int | None = Field(default=None, ge=0)
    variant: str | None = Field(default=None, max_length=120)
    image_url: str | None = Field(default=None, max_length=1024)
    barcode_verified: bool = False
    confidence: float = Field(default=0, ge=0, le=0.65)
    sources: list[str] = Field(default_factory=list, max_length=12)
    reasoning_summary: str | None = Field(default=None, max_length=1000)


@app.post("/research", dependencies=[Depends(require_worker_token)])
async def research(request: ResearchRequest) -> dict[str, Any]:
    # Reject even direct callers rather than permitting an unbounded job queue.
    if LOCK.locked():
        raise HTTPException(429, "Codex worker already running")
    async with LOCK:
        executable = shutil.which("codex", path="/usr/local/bin:/usr/bin:/bin")
        if not executable:
            raise HTTPException(503, "Codex CLI unavailable")
        with tempfile.TemporaryDirectory(prefix="grocy-research-") as temp:
            workdir = Path(temp)
            if not await subscription_available(executable, workdir):
                raise HTTPException(503, "ChatGPT subscription login required")
            hint = request.fallback
            fallback = LookupResult(
                barcode=request.barcode, name=hint.name, name_language=hint.language,
                brand=hint.brand, quantity=hint.quantity, source="public_product_hint", confidence=0,
            ) if hint else None
            prompt = build_agent_prompt(request.barcode, fallback)
            try:
                code, output = await capture_process(
                    codex_command(executable, workdir, prompt),
                    workdir, settings.agent_search_timeout_seconds,
                )
                if code != 0:
                    raise RuntimeError("Codex exited with failure")
                result = ResearchResult.model_validate_json(output)
                if result.found and (not result.name or not result.name_origin):
                    raise ValueError("Incomplete product")
            except (OSError, TimeoutError, ValueError, RuntimeError):
                # Do not leak CLI output or login details to the dashboard.
                raise HTTPException(502, "Codex research failed or returned invalid data") from None
        return {"result": result.model_dump(mode="json")}
