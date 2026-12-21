"""Run sample tool commands inside DevRoster's verification isolation and record what happens.

The public CI runs this on macOS and Linux runners (job ``sandbox-probe``) so that what the
isolation does to real toolchains is measured, not assumed: the JVM notice ``JAVA_TOOL_OPTIONS``
prints before ``java -version``, Mockito's inline mock maker attaching to the running JVM, and
Chromium's start-up socket with and without ``MAC_CHROMIUM_TMPDIR``. A failing sample is a result,
never a failed job: the script exits 0 unless it cannot run at all.

Everything is written under one short folder (``--work``, default /private/tmp/drp*): the projects,
the isolation's caches and temporary folders, and the home and temporary folder of the runs outside
the isolation (``plain``, ``gradle wrapper``). Each project folder holds its own build settings, so
a build tool never looks further up for another one. Commands that fetch dependencies run only
with ``--network``. The report is rewritten after every sample, so a cut-short run keeps what it
measured.

    python scripts/sandbox_probe.py --out probe.json [--network] [--playwright-module DIR] [--only ID]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # this checkout's agent_dev

TAIL = 4000
SECRETS_KEPT_OUT = "only the variables the isolation adds are recorded"
RECORDED = ("MAC_CHROMIUM_TMPDIR", "JAVA_TOOL_OPTIONS", "TMPDIR")
MOCKITO_FAILURE = "Could not initialize inline Byte Buddy mock maker"
PASSED_TEXT = "probe-ok"

POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>probe</groupId><artifactId>probe</artifactId><version>1</version>
  <properties><maven.compiler.release>17</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
  <dependencies>
    <dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version>
      <scope>test</scope></dependency>
    <dependency><groupId>org.mockito</groupId><artifactId>mockito-core</artifactId><version>5.14.2</version>
      <scope>test</scope></dependency>
  </dependencies>
</project>
"""
GRADLE = """plugins { id 'java' }
repositories { mavenCentral() }
dependencies {
    testImplementation 'junit:junit:4.13.2'
    testImplementation 'org.mockito:mockito-core:5.14.2'
}
"""
JAVA_TEST = """import static org.junit.Assert.assertEquals;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import org.junit.Test;

public class ProbeTest {
    static final class Clock { String now() { return "real"; } }

    @Test public void mocksAFinalClass() {  // a final class needs the inline mock maker
        Clock clock = mock(Clock.class);
        when(clock.now()).thenReturn("mocked");
        assertEquals("mocked", clock.now());
    }
}
"""
LAUNCH = """const { chromium } = require(process.argv[2]);
(async () => {
  const [channel, executablePath] = [process.argv[3], process.argv[4]];
  const options = executablePath ? { executablePath } : channel && channel !== '-' ? { channel } : {};
  const browser = await chromium.launch(options);
  const page = await browser.newPage();
  await page.setContent('<p id="x">probe-ok</p>');
  console.log(await page.textContent('#x'));
  await browser.close();
})().catch(error => { console.error(String(error)); process.exit(1); });
"""


@dataclasses.dataclass(frozen=True)
class Sample:
    id: str
    tools: tuple
    command: tuple
    network: bool = False
    timeout: int = 180
    files: tuple = ()  # (relative path, text)
    plain: bool = True  # also run outside the isolation, for comparison


def samples(playwright_module: str = "", browser: str = "") -> list:
    java_project = (("src/test/java/ProbeTest.java", JAVA_TEST),)
    found = [
        Sample("java-version", ("java",), ("java", "-version")),  # its first line is what scripts read
        Sample("mvn-version", ("mvn",), ("mvn", "-v")),
        Sample("gradle-version", ("gradle",), ("gradle", "--version")),
        Sample("gradlew-version", ("gradle",), ("./gradlew", "--version"), network=True, timeout=300, plain=True,
               files=(("settings.gradle", "rootProject.name = 'probe'\n"),)),
        Sample("mockito-maven", ("mvn", "java"), ("mvn", "-B", "-q", "test"), network=True, timeout=480,
               files=(("pom.xml", POM), *java_project)),
        Sample("mockito-gradle", ("gradle", "java"), ("gradle", "--no-daemon", "-q", "test"), network=True,
               timeout=480, files=(("build.gradle", GRADLE), ("settings.gradle", "rootProject.name = 'probe'\n"),
                                   *java_project)),
    ]  # fmt: skip
    channels = (("browser", "-", browser),) if browser else (("headless-shell", "-", ""), ("chromium", "chromium", ""))
    for label, channel, executable in channels:  # Playwright's headless shell, its full browser, or a given one
        name = "playwright-" + label
        command = ("node", "launch.cjs", playwright_module, channel, *((executable,) if executable else ()))
        found.append(Sample(name, ("node",) if playwright_module else ("node", "playwright"), command,
                            files=(("launch.cjs", LAUNCH),)))  # fmt: skip
    return found


def skip_reason(sample: Sample, *, network: bool, which=shutil.which, playwright_module: str = "") -> str:
    """Why a sample does not run here, or ''."""
    if sample.network and not network:
        return "fetches dependencies: run with --network"
    if sample.id.startswith("playwright-") and not playwright_module:
        return "no Playwright module (--playwright-module)"
    missing = [tool for tool in sample.tools if tool != "playwright" and not which(tool)]
    return f"not installed: {', '.join(missing)}" if missing else ""


def drop_variable(argv, name: str):
    """The isolation's command without one variable it sets (``K=V`` between ``/usr/bin/env`` and
    the ``/bin/sh`` it starts): the same run with and without ``MAC_CHROMIUM_TMPDIR``."""
    argv = list(argv)
    if "/usr/bin/env" not in argv:
        return argv, False
    start = argv.index("/usr/bin/env")
    end = argv.index("/bin/sh", start) if "/bin/sh" in argv[start:] else len(argv)
    for index in range(start + 1, end):
        if argv[index].startswith(name + "="):
            return argv[:index] + argv[index + 1 :], True
    return argv, False


def added_variables(argv) -> dict:
    """The variables in ``RECORDED`` that the isolation sets on the command (``K=V`` on macOS,
    ``--setenv K V`` for bubblewrap)."""
    found, argv = {}, [str(part) for part in argv]
    for index, part in enumerate(argv):
        key, sep, value = part.partition("=")
        if sep and key in RECORDED and key not in found:
            found[key] = value
        elif part == "--setenv" and index + 2 < len(argv) and argv[index + 1] in RECORDED:  # bubblewrap
            found.setdefault(argv[index + 1], argv[index + 2])
    return found


def classify(sample_id: str, returncode, output: str) -> dict:
    lines = [line for line in output.splitlines() if line.strip()]
    first = lines[0] if lines else ""
    passed = returncode == 0
    if sample_id.startswith("playwright-"):
        passed = passed and PASSED_TEXT in output
    return {
        "status": "passed" if passed else "failed",
        "first_line": first[:300],
        "picked_up_first": first.startswith("Picked up"),
        "mockito_inline_failed": MOCKITO_FAILURE in output,
    }


def test_report_causes(folder: Path, limit: int = 1500) -> str:
    """The cause lines of failed JUnit tests (Gradle ``build/test-results``, Maven
    ``target/surefire-reports``): a build prints only "tests failed", the reason is in the report."""
    found = []
    for pattern in ("build/test-results/**/*.xml", "target/surefire-reports/*.txt", "target/surefire-reports/*.xml"):
        for report in sorted(folder.glob(pattern)):
            for line in report.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if (line.startswith("Caused by") or MOCKITO_FAILURE in line) and line not in found:
                    found.append(line)
    return tail("\n".join(found), limit)


def tail(text: str, limit: int = TAIL) -> str:
    return text if len(text) <= limit else "…" + text[-limit:]


def summary(report: dict) -> str:
    rows = ["| sample | variant | status | first line |", "|---|---|---|---|"]
    for item in report["results"]:
        first = (item.get("first_line") or item.get("skip_reason") or "").replace("|", "\\|")
        rows.append(f"| {item['id']} | {item['variant']} | {item['status']} | {first[:120]} |")
    head = f"Sandbox probe on {report['platform']} ({report['isolation_tool'] or 'no isolation tool'})"
    return f"### {head}\n\n" + "\n".join(rows) + "\n"


# A runner's JDK newer than the probe's Mockito/Byte Buddy (JDK 25, T-127) fails Mockito with or
# without the isolation; Byte Buddy's own switch lets it try, so the sample measures the isolation.
BYTEBUDDY = "-Dnet.bytebuddy.experimental=true"


def _child_env(work: Path) -> dict:
    """What the commands get: where the tools are, nothing else of this shell, and an empty home
    under ``work``. Option variables (MAVEN_OPTS, GRADLE_OPTS) and the user's own tool settings
    (~/.gradle/gradle.properties, init scripts) may hold credentials that a failing tool prints."""
    keep = ("PATH", "LANG", "LC_ALL", "JAVA_HOME", "PLAYWRIGHT_BROWSERS_PATH", "TMPDIR")  # fmt: skip
    home = work / "probe-home"
    home.mkdir(parents=True, exist_ok=True)
    # A JVM takes its home from the account, not HOME: Maven would read ~/.m2/settings.xml. The
    # isolation appends its own temporary folder to this variable.
    return {**{key: os.environ[key] for key in keep if os.environ.get(key)}, "HOME": str(home),
            "JAVA_TOOL_OPTIONS": f"-Duser.home={home} {BYTEBUDDY}"}  # fmt: skip


CREDENTIAL = re.compile(
    r"(?i)((?:pass(?:word|wd)?|secret|token|api[_-]?key|credential|auth)[\w.-]*[\"']?\s*[=:]\s*[\"']?)[^\s,;\"']+"
)
SCHEME = re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{6,}")


def clean(text: str) -> str:
    """Output as recorded: anything shaped like a credential masked (``…Password=x``, ``token: x``
    and the key shapes DevRoster masks everywhere)."""
    from agent_dev.domain.content import redact

    return CREDENTIAL.sub(r"\1****", SCHEME.sub(r"\1 ****", redact(text)))  # the scheme's value first


def _plain_env(env: dict, work: Path, *, jvm: bool = False) -> dict:
    """The runs outside the isolation get a home, a temporary folder and build caches under
    ``work``, so they leave nothing in the user's own (a Chromium profile, ~/.gradle, ~/.m2). A
    JVM takes its home from the account, not HOME: ``jvm`` also sets ``user.home`` and the JVM's
    temporary folder (it then prints the same ``Picked up`` notice as inside the isolation)."""
    home, tmp = work / "plain-home", work / "plain-tmp"
    for folder in (home, tmp):
        folder.mkdir(parents=True, exist_ok=True)
    found = {**env, "HOME": str(home), "TMPDIR": str(tmp), "MAC_CHROMIUM_TMPDIR": str(tmp),
             "GRADLE_USER_HOME": str(home / ".gradle"),
             "MAVEN_OPTS": f"-Dmaven.repo.local={home / '.m2' / 'repository'}"}  # fmt: skip
    if jvm:
        found["JAVA_TOOL_OPTIONS"] = f"-Duser.home={home} -Djava.io.tmpdir={tmp} {BYTEBUDDY}"
    else:  # the version samples read no settings: their first line is compared as the JVM prints it
        found.pop("JAVA_TOOL_OPTIONS", None)
    return found


def describe(error: BaseException) -> str:
    """An error as its kind and short reason, never the command (which may hold credentials)."""
    if isinstance(error, subprocess.TimeoutExpired):
        return f"TimeoutExpired: no end within {error.timeout} seconds"
    reason = getattr(error, "strerror", None) or ""
    return f"{type(error).__name__}: {reason}".rstrip(": ")


def _tool_versions() -> dict:
    found = {}
    for tool in ("java", "mvn", "gradle", "node"):
        path = shutil.which(tool)
        found[tool] = {"path": path} if path else None
    return found


def _project(work: Path, sample: Sample) -> Path:
    """The sample's working folder; its source repository (``work/src``) sits beside it, as a
    task's worktree sits beside the project it came from."""
    (work / "src" / ".git").mkdir(parents=True, exist_ok=True)
    folder = work / sample.id
    (folder / ".mvn").mkdir(parents=True, exist_ok=True)  # Maven looks no further up for .mvn
    for stop in (work / "settings.gradle", folder / "settings.gradle"):  # nor Gradle for settings
        if not stop.exists():
            stop.write_text("", encoding="utf-8")
    for relative, text in sample.files:
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return folder


def _run(argv, *, cwd, env, timeout):
    from agent_dev.adapters.bounded_process import run_bounded

    started = time.monotonic()
    try:
        done = run_bounded(argv, cwd=cwd, env=env, timeout=timeout, limit=4_000_000, tail=TAIL * 4,
                           watch_parent=True)  # fmt: skip
    except Exception as error:  # noqa: BLE001 — a sample that cannot start or times out is a result
        return None, describe(error), time.monotonic() - started
    return done.returncode, done.output.decode("utf-8", errors="replace"), time.monotonic() - started


def run_sample(sample: Sample, work: Path, *, network: bool, playwright_module: str) -> list:
    from agent_dev.adapters import gate_sandbox

    reason = skip_reason(sample, network=network, playwright_module=playwright_module)
    if reason:
        return [{"id": sample.id, "variant": "-", "network": sample.network, "status": "skipped",
                 "skip_reason": reason}]  # fmt: skip
    folder = _project(work, sample)
    env = _child_env(work)
    jvm = sample.network  # the builds: their plain run keeps the JVM's home under work too
    plain_env = _plain_env(env, work, jvm=jvm)
    if sample.id == "gradlew-version":  # the wrapper is made outside, so only ./gradlew runs inside
        code, output, _ = _run(["gradle", "wrapper", "-q", "--no-daemon"], cwd=folder, env=plain_env, timeout=300)
        if code != 0 or not (folder / "gradlew").exists():
            return [{"id": sample.id, "variant": "-", "network": True, "status": "error",
                     "skip_reason": "gradle wrapper failed: " + tail(clean(output), 600)}]  # fmt: skip
    plain_folder = folder
    if sample.plain and sample.network:  # a build's own outputs would mix: the plain run gets a copy
        plain_folder = work / f"{sample.id}-plain"
        shutil.copytree(folder, plain_folder, symlinks=True)
    spec = gate_sandbox.spec_for({"verification": {"sandbox": "require"}},
                                 bindings={"probe": {"worktree": str(folder), "path": str(work / "src"),
                                                     "common_dir": str(work / "src" / ".git")}},
                                 home=work / "probe-home", management=work / "management",
                                 default_home=work / "apphome",
                                 network=sample.network, timeout=sample.timeout)  # fmt: skip
    variants = []
    try:
        wrapped = gate_sandbox.wrap(list(sample.command), spec, env=env, cwd=folder)
        variants.append(("isolated", wrapped.argv, wrapped.isolation))
        if sample.id.startswith("playwright-") and "MAC_CHROMIUM_TMPDIR" in added_variables(wrapped.argv):
            without, dropped = drop_variable(wrapped.argv, "MAC_CHROMIUM_TMPDIR")
            if dropped:
                variants.append(("isolated-no-mac-tmpdir", without, wrapped.isolation))
    except gate_sandbox.SandboxUnavailable as error:
        variants.append(("isolated", None, {"state": "unavailable", "reason": str(error)}))
    if sample.plain:
        plain = gate_sandbox.wrap(list(sample.command), dataclasses.replace(spec, mode="off"), env=env,
                                  cwd=plain_folder)  # fmt: skip
        variants.append(("plain", plain.argv, plain.isolation))
    results = []
    for variant, argv, isolation in variants:
        item = {"id": sample.id, "variant": variant, "network": sample.network, "isolation": isolation,
                "command": list(sample.command), "added": added_variables(argv or [])}  # fmt: skip
        if argv is None:
            results.append({**item, "status": "error", "skip_reason": isolation.get("reason", "")})
            continue
        where = plain_folder if variant == "plain" else folder
        code, output, seconds = _run(argv, cwd=where, env=plain_env if variant == "plain" else env,
                                     timeout=sample.timeout)  # fmt: skip
        causes = test_report_causes(where) if code else ""
        output, causes = clean(output), clean(causes)
        item.update(returncode=code, seconds=round(seconds, 1), output_tail=tail(output), test_causes=causes)
        item.update(classify(sample.id, code, output + "\n" + causes) if code is not None else {"status": "error"})
        results.append(item)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--work", default="")
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--network", action="store_true")
    parser.add_argument("--playwright-module", default="")
    parser.add_argument("--browser", default="", help="a browser executable instead of Playwright's own")
    parser.add_argument("--keep", action="store_true")
    options = parser.parse_args(argv)
    base = "/private/tmp" if os.path.isdir("/private/tmp") else None  # socket paths stay short
    work = Path(options.work or tempfile.mkdtemp(prefix="drp", dir=base)).resolve()
    for name, sub in (("DEVROSTER_SANDBOX_CACHE", "cache"), ("DEVROSTER_SANDBOX_TMP", "t")):
        (work / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(work / sub, 0o700)  # the isolation refuses a temporary folder others can enter
        os.environ[name] = str(work / sub)  # never the user's own caches or temporary folders
    os.environ["DEVROSTER_SANDBOX_FILL"] = "off"
    from agent_dev.adapters import gate_sandbox

    tool, reason = gate_sandbox.available()
    report = {"schema": 1, "platform": f"{platform.system()} {platform.release()}", "python": platform.python_version(),
              "isolation_tool": tool, "reason": reason, "sha": os.environ.get("GITHUB_SHA", ""),
              "tools": _tool_versions(), "note": SECRETS_KEPT_OUT, "results": []}  # fmt: skip
    for sample in samples(options.playwright_module, options.browser):
        if options.only and sample.id not in options.only:
            continue
        try:
            report["results"] += run_sample(sample, work, network=options.network,
                                            playwright_module=options.playwright_module)  # fmt: skip
        except Exception as error:  # noqa: BLE001 — one broken sample never loses the others
            report["results"].append({"id": sample.id, "variant": "-", "network": sample.network,
                                      "status": "error", "skip_reason": describe(error)})  # fmt: skip
        Path(options.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(options.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary(report))
    print(summary(report))
    if not options.keep and not options.work:
        subprocess.run(["/bin/chmod", "-R", "u+rwx", str(work)], check=False)
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
