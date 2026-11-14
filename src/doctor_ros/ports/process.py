"""Platform-neutral, argv-only process execution."""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from typing import Mapping, Sequence


@dataclass(frozen=True)
class ProcessResult:
    executable: str
    argv: tuple[str, ...] = ()
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float | None = None
    timed_out: bool = False
    canceled: bool = False
    missing_executable: bool = False

    @property
    def succeeded(self) -> bool:
        return (
            self.exit_code == 0
            and not self.timed_out
            and not self.canceled
            and not self.missing_executable
        )

    @property
    def display_command(self) -> str:
        return shlex.join((self.executable, *self.argv))


class ProcessRunner:
    """Run an executable without invoking a shell or constructing command strings."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> ProcessResult:
        values = tuple(os.fspath(value) for value in argv)
        if not values:
            raise ValueError("argv must contain an executable")
        executable, arguments = values[0], values[1:]
        started = time.monotonic()
        merged_env = None if env is None else {**os.environ, **dict(env)}
        try:
            completed = subprocess.run(
                values,
                cwd=cwd,
                env=merged_env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            return ProcessResult(
                executable=executable,
                argv=arguments,
                stderr=str(exc),
                duration_seconds=time.monotonic() - started,
                missing_executable=True,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or ""
            stderr = exc.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode(errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode(errors="replace")
            return ProcessResult(
                executable=executable,
                argv=arguments,
                stdout=stdout,
                stderr=stderr,
                duration_seconds=time.monotonic() - started,
                timed_out=True,
            )
        except KeyboardInterrupt:
            return ProcessResult(
                executable=executable,
                argv=arguments,
                duration_seconds=time.monotonic() - started,
                canceled=True,
            )
        return ProcessResult(
            executable=executable,
            argv=arguments,
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            duration_seconds=time.monotonic() - started,
        )


# Explicit alias documents the concrete implementation at call sites.
SubprocessProcessRunner = ProcessRunner

__all__ = ["ProcessResult", "ProcessRunner", "SubprocessProcessRunner"]
