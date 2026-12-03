"""Concrete GitHub, Figma, Playwright, Semgrep and ZAP boundaries."""

import json
import os
import signal
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from agent_dev.adapters.windows_launch import windows_command
from agent_dev.domain.errors import DomainError, ErrorCode


class ProcessOperation:
    def __init__(self, command, cwd, *, env=None, input_text=None):
        self.command, self.cwd, self.env, self.input_text = (
            list(command),
            Path(cwd),
            env,
            input_text,
        )

    def execute(self, timeout_seconds):
        try:
            process = subprocess.Popen(
                windows_command(self.command, cwd=self.cwd),
                cwd=self.cwd,
                env=self.env,
                text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError:
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE, "외부 도구를 실행하지 못했습니다. 설치 여부와 실행 권한을 확인한 뒤 다시 실행하세요."
            ) from None
        try:
            stdout, stderr = process.communicate(self.input_text, timeout=timeout_seconds)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise DomainError(
                ErrorCode.EXTERNAL_TRANSIENT, "외부 도구가 중단되었거나 제한시간을 넘겼습니다. 잠시 뒤 다시 실행하세요."
            ) from None
        if process.returncode:
            code = (
                ErrorCode.AUTH_REQUIRED
                if any(
                    s in (stdout + stderr).lower() for s in ("not logged in", "unauthorized", "401")
                )
                else ErrorCode.EXTERNAL_TRANSIENT
            )
            raise DomainError(code, "외부 도구 실행이 실패했습니다. 도구의 로그인·권한·입력을 확인한 뒤 다시 실행하세요.")
        if len(stdout) > 2_000_000:
            raise DomainError(ErrorCode.INVALID_INPUT, "외부 도구 응답이 너무 커서 쓰지 않았습니다. 조회 범위를 줄여 다시 실행하세요.")
        return stdout


class JsonReadOperation:
    def __init__(self, url, credential_ref, credential_resolver):
        self.url, self.ref, self.resolve = url, credential_ref, credential_resolver

    def execute(self, timeout_seconds):
        token = self.resolve(self.ref)
        if not token:
            raise DomainError(ErrorCode.AUTH_REQUIRED, "연결에 필요한 인증 값을 찾지 못했습니다. 연결 설정의 인증 값을 확인하세요.")
        request = urllib.request.Request(self.url, headers={"X-Figma-Token": token})
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                raw = response.read(2_000_001)
        except urllib.error.HTTPError as exc:
            raise DomainError(
                ErrorCode.AUTH_REQUIRED if exc.code in {401, 403} else ErrorCode.EXTERNAL_TRANSIENT,
                "디자인 서비스 요청이 실패했습니다. 파일 접근 권한과 인증 값을 확인하세요.",
            ) from None
        except OSError:
            raise DomainError(ErrorCode.EXTERNAL_TRANSIENT, "디자인 서비스에 연결하지 못했습니다. 잠시 뒤 다시 실행하세요.") from None
        if len(raw) > 2_000_000:
            raise DomainError(ErrorCode.INVALID_INPUT, "디자인 서비스 응답이 너무 커서 쓰지 않았습니다. 가져올 범위를 줄여 다시 실행하세요.")
        return json.loads(raw)


class ExternalToolAdapters:
    def __init__(self, gateway, cwd, credential_resolver=lambda ref: os.environ.get(ref, "")):
        self.gateway, self.cwd, self.credentials = gateway, Path(cwd), credential_resolver

    def github_read(self, connection, repository, endpoint="pulls"):
        if endpoint not in {"pulls", "actions/runs"} or "/" not in repository:
            raise DomainError(ErrorCode.INVALID_INPUT, "지원하지 않는 GitHub 조회입니다. 허용된 조회만 쓸 수 있습니다.")
        return self.gateway.call(
            connection,
            "github.read",
            repository,
            ProcessOperation(["gh", "api", f"repos/{repository}/{endpoint}"], self.cwd),
        )

    def figma_read(self, connection, file_key):
        if not file_key.isalnum():
            raise DomainError(ErrorCode.INVALID_INPUT, "Figma 파일 키 형식이 올바르지 않습니다. 파일 주소에서 키를 다시 확인하세요.")
        return self.gateway.call(
            connection,
            "design.read",
            file_key,
            JsonReadOperation(
                "https://api.figma.com/v1/files/" + file_key,
                connection.credential_ref,
                self.credentials,
            ),
        )

    def figma_write(self, connection, file_key, operation, approval_id, *, task_id, phase_id):
        return self.gateway.call(
            connection,
            "design.write",
            file_key,
            operation,
            approval_id=approval_id,
            task_id=task_id,
            phase_id=phase_id,
        )

    def playwright(self, connection, url, destination):
        destination = Path(destination).resolve()
        if not destination.is_relative_to(self.cwd.resolve()):
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "브라우저 증거는 작업 폴더 안에만 저장할 수 있습니다. 저장 경로를 작업 폴더 안으로 바꾸세요."
            )
        # Use an installed browser tool; never install code while running a task.
        return self.gateway.call(
            connection,
            "browser.test",
            url,
            ProcessOperation(["playwright", "screenshot", url, str(destination)], self.cwd),
            timeout_seconds=120,
        )

    def semgrep(self, connection, config="auto"):
        if config == "auto":
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "Semgrep에는 등록된 로컬 규칙 파일이 필요합니다. 보안 검사 설정에서 규칙 파일을 등록하세요."
            )
        rules = (self.cwd / config).resolve()
        if not rules.is_relative_to(self.cwd.resolve()) or not rules.is_file():
            raise DomainError(ErrorCode.INVALID_INPUT, "보안 규칙 파일을 찾지 못했습니다. 보안 검사 설정의 규칙 파일 경로를 확인하세요.")
        return self.gateway.call(
            connection,
            "security.sast",
            str(self.cwd.resolve()),
            ProcessOperation(
                ["semgrep", "scan", "--config", str(rules), "--json", "--error", "."], self.cwd
            ),
            timeout_seconds=300,
        )

    def zap(self, connection, url, approval_id, *, task_id, phase_id):
        return self.gateway.call(
            connection,
            "security.active_scan",
            url,
            ProcessOperation(["zap-cli", "quick-scan", "--self-contained", url], self.cwd),
            approval_id=approval_id,
            task_id=task_id,
            phase_id=phase_id,
            timeout_seconds=300,
        )
