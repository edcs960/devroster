"""scripts/sandbox_probe.py: the pure parts of the isolation probe the public CI runs (T-57)."""

import importlib.util
import sys
from pathlib import Path

from agent_dev.adapters.sandbox_env import darwin_prefix

ROOT = Path(__file__).resolve().parents[1]


def probe():
    spec = importlib.util.spec_from_file_location("sandbox_probe", ROOT / "scripts" / "sandbox_probe.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["sandbox_probe"] = module  # its dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


P = probe()


def test_one_variable_is_dropped_from_the_isolations_own_prefix_only():
    prefix = darwin_prefix({"TMPDIR": "/t", "MAC_CHROMIUM_TMPDIR": "/t", "JAVA_TOOL_OPTIONS": "-Dx"})
    argv = ["sandbox-exec", "-p", "x", *prefix, "node", "MAC_CHROMIUM_TMPDIR=/kept-for-the-program"]
    without, dropped = P.drop_variable(argv, "MAC_CHROMIUM_TMPDIR")
    assert dropped and "MAC_CHROMIUM_TMPDIR=/t" not in without
    assert without[-1] == "MAC_CHROMIUM_TMPDIR=/kept-for-the-program" and "TMPDIR=/t" in without
    assert P.drop_variable(["node", "x"], "MAC_CHROMIUM_TMPDIR") == (["node", "x"], False)
    assert P.added_variables(argv) == {"TMPDIR": "/t", "MAC_CHROMIUM_TMPDIR": "/t", "JAVA_TOOL_OPTIONS": "-Dx"}


def test_samples_without_their_tool_network_or_browser_are_skipped_with_the_reason():
    found = {sample.id: sample for sample in P.samples("/pw")}
    nothing = lambda tool: None
    everything = lambda tool: "/bin/" + tool
    assert "not installed: mvn" in P.skip_reason(found["mvn-version"], network=True, which=nothing)
    assert "--network" in P.skip_reason(found["mockito-maven"], network=False, which=everything)
    assert P.skip_reason(found["mockito-maven"], network=True, which=everything) == ""
    assert "Playwright" in P.skip_reason(found["playwright-chromium"], network=False, which=everything)
    assert P.skip_reason(found["playwright-chromium"], network=False, which=everything, playwright_module="/pw") == ""
    assert [s.id for s in P.samples("/pw", "/chrome") if s.id.startswith("playwright-")] == ["playwright-browser"]


def test_a_failing_java_is_not_hidden_behind_a_pipe():
    java = next(sample for sample in P.samples() if sample.id == "java-version")
    assert java.command == ("java", "-version")  # its own exit code, not head's
    assert P.classify("java-version", 42, "Error: boom")["status"] == "failed"


def test_results_say_what_the_isolation_did_to_the_output():
    notice = "Picked up JAVA_TOOL_OPTIONS: -Djava.io.tmpdir=/t\nopenjdk version \"21\""
    java = P.classify("java-version", 0, notice)
    assert java["status"] == "passed" and java["picked_up_first"] and java["first_line"].startswith("Picked up")
    assert P.classify("mockito-maven", 1, P.MOCKITO_FAILURE)["mockito_inline_failed"]
    assert P.classify("playwright-chromium", 0, "no text")["status"] == "failed"
    assert P.classify("playwright-chromium", 0, "probe-ok\n")["status"] == "passed"
    assert P.tail("x" * 10, 4) == "…xxxx" and P.tail("abc") == "abc"
    report = {"platform": "Darwin", "isolation_tool": "sandbox-exec",
              "results": [{"id": "java-version", "variant": "isolated", "status": "passed", "first_line": "a|b"}]}
    assert "| java-version | isolated | passed | a\\|b |" in P.summary(report)


def test_the_probe_job_only_records_results_on_the_public_repository():
    text = (ROOT / ".github" / "workflows" / "refactor-quality.yml").read_text(encoding="utf-8")
    job = text[text.index("  sandbox-probe:") :]
    assert "continue-on-error: true" in job and "    if: ${{ !github.event.repository.private }}\n" in job
    assert "workflow_dispatch" not in job  # never on a private repository, not even by hand
    assert "scripts/sandbox_probe.py --network" in job and "actions/upload-artifact" in job


def test_each_project_stops_build_tools_looking_further_up(tmp_path):
    sample = next(s for s in P.samples() if s.id == "gradlew-version")
    assert ("settings.gradle", "rootProject.name = 'probe'\n") in sample.files  # gradle wrapper needs a build
    folder = P._project(tmp_path, sample)
    assert (folder / "settings.gradle").exists() and (folder / ".mvn").is_dir()
    assert (tmp_path / "settings.gradle").read_text() == "" and (tmp_path / "src" / ".git").is_dir()
    plain = P._plain_env({"PATH": "/bin", "HOME": "/real"}, tmp_path)
    assert plain["HOME"] == str(tmp_path / "plain-home") and plain["TMPDIR"] == str(tmp_path / "plain-tmp")


def test_bubblewrap_variables_are_recorded_too():
    argv = ["bwrap", "--setenv", "TMPDIR", "/tmp/p", "--setenv", "HOME", "/h", "--", "x"]
    assert P.added_variables(argv) == {"TMPDIR": "/tmp/p"}


def test_one_broken_sample_keeps_the_report(tmp_path, monkeypatch):
    def broken(sample, work, **options):
        if sample.id == "java-version":
            raise FileNotFoundError("gone")
        return [{"id": sample.id, "variant": "-", "status": "skipped"}]

    monkeypatch.setattr(P, "run_sample", broken)
    out = tmp_path / "probe.json"
    assert P.main(["--out", str(out), "--work", str(tmp_path / "w"), "--only", "java-version", "--only", "mvn-version"]) == 0
    report = __import__("json").loads(out.read_text())
    assert [item["status"] for item in report["results"]] == ["error", "skipped"]
    assert "FileNotFoundError" in report["results"][0]["skip_reason"]


def test_a_failed_tests_cause_comes_from_the_junit_report(tmp_path):
    report = tmp_path / "build" / "test-results" / "test" / "TEST-ProbeTest.xml"
    report.parent.mkdir(parents=True)
    report.write_text("<failure>x\nCaused by: org.mockito.exceptions.base.MockitoInitializationException: \n"
                      f"{P.MOCKITO_FAILURE}.\n</failure>", encoding="utf-8")
    causes = P.test_report_causes(tmp_path)
    assert "Caused by: org.mockito" in causes and P.classify("mockito-gradle", 1, causes)["mockito_inline_failed"]
    assert P.test_report_causes(tmp_path / "none") == ""


def test_errors_and_options_never_carry_credentials(tmp_path, monkeypatch):
    import subprocess

    timeout = subprocess.TimeoutExpired(["mvn", "-Dtoken=SECRET-VALUE"], 5)
    assert "SECRET" not in P.describe(timeout) and "5 seconds" in P.describe(timeout)
    assert P.describe(FileNotFoundError(2, "No such file", "/x/SECRET")) == "FileNotFoundError: No such file"
    monkeypatch.setenv("MAVEN_OPTS", "-Dtoken=SECRET-VALUE")
    monkeypatch.setenv("GRADLE_USER_HOME", "/real/.gradle")
    env = P._child_env(tmp_path)
    assert "MAVEN_OPTS" not in env and "GRADLE_USER_HOME" not in env
    assert env["HOME"] == str(tmp_path / "probe-home")  # never the user's own tool settings
    assert env["JAVA_TOOL_OPTIONS"] == f"-Duser.home={tmp_path / 'probe-home'} {P.BYTEBUDDY}"  # nor the JVM's
    plain = P._plain_env(env, tmp_path, jvm=True)
    assert plain["GRADLE_USER_HOME"].startswith(str(tmp_path)) and str(tmp_path) in plain["MAVEN_OPTS"]
    assert f"-Duser.home={tmp_path / 'plain-home'}" in plain["JAVA_TOOL_OPTIONS"]
    assert plain["MAC_CHROMIUM_TMPDIR"] == plain["TMPDIR"] == str(tmp_path / "plain-tmp")
    shown = P.clean("Error: -Djavax.net.ssl.trustStorePassword=SECRET-VALUE password: hunter2secret")
    assert "SECRET-VALUE" not in shown and "hunter2secret" not in shown and "trustStorePassword=****" in shown
    quoted = P.clean('password="quoted-secret-1" "apiKey": "quoted-secret-2" Authorization: Bearer abcdef123456')
    assert "quoted-secret" not in quoted and "abcdef123456" not in quoted, quoted
    assert "JAVA_TOOL_OPTIONS" not in P._plain_env(env, tmp_path)  # version samples compare first lines
