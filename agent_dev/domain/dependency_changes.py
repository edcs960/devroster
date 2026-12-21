"""Dependency changes in a task: declared packages added, removed or given another version.

Warnings only; nothing here blocks a review or a publish. Input is each dependency file's
text at the task's base commit and in its final working state. Rules read the common
manifest formats with the standard library (json, tomllib, xml.etree) and approximate the
script-like ones line by line (requirements*.txt, build.gradle, go.mod), so a declaration
written in an unusual way can be missed. Lock files, setup.py/setup.cfg and the settings of
install/build tools are only reported as changed. Whether the design allowed a dependency is
left to the human.

The work tree is written by AI roles, so every way out of a comparison is itself a warning:
a dependency file that changed but could not be read (too big, not UTF-8, broken, entity
declarations, a link) or was not read (budget, a cut name list), a new dependency file, a
lock file changed without its manifest, and a version whose source kind moved (registry to
git, URL, path or an npm alias). Nothing is cut here: the adapter masks whole values first.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, cast
from urllib.parse import urlsplit
from xml.etree import ElementTree

from agent_dev.domain.sensitive_paths import INSTALL_CONFIG_NAMES

MAX_NAMES = 50  # entries shown per list of one file
MAX_ITEMS = 200  # files shown

KIND_LABELS = {
    "npm": "npm (package.json)",
    "pyproject": "Python (pyproject.toml)",
    "requirements": "Python (requirements)",
    "pipfile": "Python (Pipfile)",
    "maven": "Maven (pom.xml)",
    "gradle": "Gradle",
    "gradle_catalog": "Gradle 버전 카탈로그",
    "go": "Go (go.mod)",
    "cargo": "Rust (Cargo.toml)",
    "lock": "잠금 파일",
    "tool_config": "설치·빌드 도구 설정",
    "python_setup": "Python 설치 스크립트",
    "excluded": "제외 폴더 안 선언 파일",
}
_NAMES = {
    "package.json": "npm",
    "pyproject.toml": "pyproject",
    "Pipfile": "pipfile",
    "pom.xml": "maven",
    "libs.versions.toml": "gradle_catalog",
    "go.mod": "go",
    "Cargo.toml": "cargo",
    "setup.py": "python_setup",
    "setup.cfg": "python_setup",
    ".yarnrc": "tool_config",
    ".yarnrc.yml": "tool_config",
    ".pnpmfile.cjs": "tool_config",
    "gradle-wrapper.properties": "tool_config",
    "maven-wrapper.properties": "tool_config",
    "pip.conf": "tool_config",
    "pip.ini": "tool_config",
}
_LOCKS = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock",
    "poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock", "Cargo.lock", "go.sum", "gradle.lockfile",
}  # fmt: skip
_LOCK_KINDS = {  # lock file -> the manifests it locks
    **dict.fromkeys(("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock"), ("npm",)),
    **dict.fromkeys(("poetry.lock", "uv.lock", "pdm.lock"), ("pyproject",)),
    "Pipfile.lock": ("pipfile",), "Cargo.lock": ("cargo",), "go.sum": ("go",), "gradle.lockfile": ("gradle", "gradle_catalog"),
}  # fmt: skip
NAME_ONLY = frozenset({"lock", "tool_config", "python_setup", "excluded"})  # changed or not; contents not read
_REQUIREMENTS = re.compile(r"(?:[\w.-]*[-_.])?requirements(?:[-_.][\w.-]*)?\.(?:txt|in)")
_NPM_SECTIONS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies", "bundleDependencies")
_NPM_HOOKS = ("preinstall", "install", "postinstall", "prepare", "preprepare", "postprepare", "prepublish")
_CARGO_SECTIONS = ("dependencies", "dev-dependencies", "build-dependencies")
_PEP508_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")
_URL = re.compile(r"^[A-Za-z][\w.+-]*://|^[./~]")
_SPACE = re.compile(r"\s+")
_USERINFO = re.compile(r"((?:(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*:)?//)[^/?#\s]*@", re.IGNORECASE)  # up to the last @ (a raw @ in a password)
_QUERY_PARAM = re.compile(r"([?&;]([\w.-]*)=)([^&#;?\s\"']+)")  # the name is checked apart: one pass, no backtracking
_SECRET_NAME = re.compile(r"token|password|passwd|secret|key|auth", re.IGNORECASE)
_TOKEN = re.compile(r"\b(?:gh[pousr]_|github_pat[_]|glpat-|npm_|pypi-|xox[abpr]-)[A-Za-z0-9_-]{20,}")  # real tokens are long; package names like pypi-attestations are not


@dataclass
class FileChange:
    """One dependency file from the base commit to the final state. ``old_text``/``new_text`` are
    None where that side does not exist (status A or D) or could not be read."""

    module: str
    path: str
    status: str  # A (new, untracked too), M, D, R, T
    old_path: str | None = None
    old_text: str | None = None
    new_text: str | None = None
    skipped: str = ""  # never read: "link", "private" (a secret name in its path), "excluded" (a folder of them)


@dataclass
class FileResult:
    change: FileChange
    kind: str
    added: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    removed: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    changed: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])
    unreadable: list[str] = field(default_factory=list[str])  # "old"/"new": not read or not parsed
    new_file: bool = False
    script_only: bool = False  # a script-like file (Gradle) changed with no entry found: read approximately


def kind_of(path: str | None) -> str | None:
    if not path:
        return None
    pure = PurePosixPath(path)
    name = pure.name
    if name in _LOCKS:
        return "lock"
    if name in _NAMES:
        return _NAMES[name]
    if name.endswith((".gradle", ".gradle.kts")):  # build/settings, apply-from files, convention plugins
        return "gradle"
    if name.lower() in INSTALL_CONFIG_NAMES:
        return "tool_config"
    if _REQUIREMENTS.fullmatch(name) or pure.parent.name == "requirements" and pure.suffix in {".txt", ".in"}:
        return "requirements"
    if pure.parent.name == ".cargo" and name in {"config", "config.toml"}:
        return "tool_config"
    return None


def hide_credentials(text: str) -> str:
    """Account details in URLs (user:password@, token@), secret-looking query values and common
    token shapes. Registered secrets are masked separately by the adapter."""
    text = _USERINFO.sub(r"\1****@", text)
    text = _QUERY_PARAM.sub(lambda m: m.group(1) + "****" if _SECRET_NAME.search(m.group(2)) else m.group(), text)
    return _TOKEN.sub("****", text)


def _clip(text: str) -> str:
    return _SPACE.sub(" ", text).strip()  # whitespace only: nothing is cut before masking


class _Entries(dict[str, str]):
    """Declared entries, remembering how often each key came, so numbering a repeat stays linear."""

    def __init__(self) -> None:
        super().__init__()
        self.repeats: dict[str, int] = {}


def _put(out: _Entries, key: str, value: str) -> None:
    """A key declared again is its own entry ("name (2)"), so each value is compared and shown."""
    key, value = _clip(key), _clip(value)
    if key in out:
        number = out.repeats.get(key, 1) + 1
        while f"{key} ({number})" in out:
            number += 1
        out.repeats[key] = number
        key = f"{key} ({number})"
    out[key] = value


def _python_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pep508(out: _Entries, prefix: str, requirement: object) -> None:
    if not isinstance(requirement, str):
        return
    # pip's --hash is not the version; other per-line options (--config-settings ...) stay in it
    text = re.sub(r"\s--hash[= ]\S+", "", " " + requirement).strip()
    found = _PEP508_NAME.match(text)
    if not found or _URL.match(text):
        _put(out, prefix + text, "")
        return
    _put(out, prefix + _python_name(found.group(1)), text[found.end() :])


def _dict(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in cast("dict[object, object]", value).items() if isinstance(k, str)}


def _list(value: object) -> list[object]:
    return list(cast("list[object]", value)) if isinstance(value, list) else []


def _get(data: object, *keys: str) -> object:
    for key in keys:
        data = _dict(data).get(key)
    return data


def _items(table: object) -> list[tuple[str, object]]:
    return list(_dict(table).items())


def _value(value: object) -> str:
    """A version string, or a whole table (features, git/path/registry sources) as sorted JSON."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _table(out: _Entries, prefix: str, table: object, python: bool = False) -> None:
    for name, value in _items(table):
        _put(out, prefix + (_python_name(name) if python and name != "python" else name), _value(value))


def _requirements_list(out: _Entries, prefix: str, value: object) -> None:
    for requirement in _list(value):
        _pep508(out, prefix, requirement)


def _npm(text: str) -> dict[str, str]:
    loaded: object = json.loads(text)
    if not isinstance(loaded, dict):
        raise TypeError("not an object")
    data, out = _dict(cast("object", loaded)), _Entries()
    for section in _NPM_SECTIONS:
        prefix = "" if section == "dependencies" else section + " "
        block = _get(data, section)
        names = _list(block)
        if names:  # bundleDependencies may be a list of names
            for name in names:
                if isinstance(name, str):
                    _put(out, prefix + name, "")
        else:
            _table(out, prefix, block)
    workspaces = _get(data, "workspaces")
    for folder in _list(workspaces) or _list(_get(workspaces, "packages")):  # more package.json files to install
        if isinstance(folder, str):
            _put(out, "workspaces " + folder, "")
    _table(out, "engines ", _get(data, "engines"))
    _table(out, "overrides ", _get(data, "overrides"))
    _table(out, "resolutions ", _get(data, "resolutions"))
    _table(out, "pnpm.overrides ", _get(data, "pnpm", "overrides"))
    for hook in _NPM_HOOKS:  # run by npm install itself
        script = _get(data, "scripts", hook)
        if isinstance(script, str):
            _put(out, "scripts " + hook, script)
    manager = _get(data, "packageManager")
    if isinstance(manager, str):
        _put(out, "packageManager", manager)
    return out


def _pyproject(text: str) -> dict[str, str]:
    data = tomllib.loads(text)
    out = _Entries()
    _requirements_list(out, "", _get(data, "project", "dependencies"))
    for extra, requirements in _items(_get(data, "project", "optional-dependencies")):
        _requirements_list(out, f"optional-dependencies.{extra} ", requirements)
    for group, requirements in _items(_get(data, "dependency-groups")):
        _requirements_list(out, f"dependency-groups.{group} ", requirements)
    _requirements_list(out, "build-system ", _get(data, "build-system", "requires"))
    python = _get(data, "project", "requires-python")
    if isinstance(python, str):
        _put(out, "requires-python", python)
    dynamic = [d for d in _list(_get(data, "project", "dynamic")) if isinstance(d, str)]
    if dynamic:  # dependencies computed by the build backend (setup.py ...)
        _put(out, "project.dynamic", ", ".join(sorted(dynamic)))
    poetry = _get(data, "tool", "poetry")
    _table(out, "tool.poetry ", _get(poetry, "dependencies"), python=True)
    _table(out, "tool.poetry.dev-dependencies ", _get(poetry, "dev-dependencies"), python=True)
    for group, body in _items(_get(poetry, "group")):
        _table(out, f"tool.poetry.group.{group} ", _get(body, "dependencies"), python=True)
    for source in _list(_get(poetry, "source")):
        _put(out, "tool.poetry.source " + str(_get(source, "name")), _value(source))
    uv = _get(data, "tool", "uv")
    for index in _list(_get(uv, "index")):
        _put(out, "tool.uv.index " + str(_get(index, "name")), _value(index))
    _table(out, "tool.uv.sources ", _get(uv, "sources"), python=True)
    for key in ("override-dependencies", "constraint-dependencies", "dev-dependencies"):
        _requirements_list(out, f"tool.uv.{key} ", _get(uv, key))
    return out


def _pipfile(text: str) -> dict[str, str]:
    data = tomllib.loads(text)
    out = _Entries()
    _table(out, "", _get(data, "packages"), python=True)
    _table(out, "dev-packages ", _get(data, "dev-packages"), python=True)
    for source in _list(_get(data, "source")):
        _put(out, "source " + str(_get(source, "name")), _value(source))
    _table(out, "requires ", _get(data, "requires"))
    return out


def _requirements(text: str) -> dict[str, str]:
    out = _Entries()
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(?:^|\s)#.*", "", line).strip()
        if not line:
            continue
        if line.startswith("-"):  # -r/-c includes, -e, --index-url ...: the whole line is the entry
            _put(out, line, "")
        else:
            _pep508(out, "", line)
    return out


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _maven(text: str) -> dict[str, str]:
    if re.search(r"<!ENTITY", text, re.IGNORECASE):
        raise ValueError("entity")  # never expand entities from the work tree (expat skips external DTDs)
    root = ElementTree.fromstring(text)
    out = _Entries()
    managed = {
        id(inner)
        for outer in root.iter()
        if _local(outer.tag) in {"dependencyManagement", "pluginManagement"}
        for inner in outer.iter()
    }
    for node in root.iter():
        kind = _local(node.tag)
        if kind == "properties":  # versions kept as ${name.version} properties
            for prop in node:
                name = _local(prop.tag)
                if name.lower().endswith("version") or name.startswith("maven.compiler."):
                    _put(out, "property " + name, (prop.text or "").strip())
            continue
        if kind in {"repository", "pluginRepository"}:
            fields = {_local(child.tag): (child.text or "").strip() for child in node}
            _put(out, "repository " + fields.get("id", ""), fields.get("url", ""))
            continue
        if kind not in {"dependency", "plugin", "extension", "parent"}:
            continue
        fields = {_local(child.tag): (child.text or "").strip() for child in node}
        if "artifactId" not in fields:
            continue
        key = f"{fields.get('groupId', '')}:{fields['artifactId']}"
        for extra in ("classifier", "type"):
            if fields.get(extra):
                key += f":{fields[extra]}"
        value = fields.get("version", "")
        for extra in ("scope", "systemPath"):
            if fields.get(extra):
                value += f" ({extra} {fields[extra]})"
        label = ("managed " if id(node) in managed else "") + ("" if kind == "dependency" else kind + " ")
        _put(out, label + key, value)
    return out


_GRADLE_LINE = re.compile(r"^\s*([A-Za-z_]\w*)\b")
_GRADLE_BLOCK = re.compile(r"\bdependencies\s*\{")
_GRADLE_COORD = re.compile(r"""(["'])([A-Za-z][\w.\-]*):([A-Za-z0-9][\w.\-]*)(?::([^"'\s]*))?\1""")
# anywhere in the text: three parts and a version-like third ("-Xlint:x", "HH:mm", "jdbc:x://" are not)
_GRADLE_FULL = re.compile(r"""(["'])([A-Za-z][\w.\-]*):([A-Za-z0-9][\w.\-]*):([0-9\[+$][^"'\s]*)\1""")
# anywhere too: a group with a dot ("com.evil:lib", "com.evil:lib:latest.release"); "-Xlint:x", "HH:mm" have none
_GRADLE_DOTTED = re.compile(r"""(["'])([A-Za-z][\w\-]*\.[\w.\-]+):(?!\d+(?:\1|:))([A-Za-z0-9][\w.\-]*)(?::([^"'\s]*))?\1""")  # not host:port
_GRADLE_KEYVAL = r"""\b\w+\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[\w.]+)"""
_GRADLE_NAMED = re.compile(  # named arguments joined by commas (group, name, version and any others), in any order
    _GRADLE_KEYVAL + r"(?:\s*,\s*" + _GRADLE_KEYVAL + r"){1,11}"
)
_GRADLE_PAIR = re.compile(r"""\b(group|name|version)\s*[:=]\s*["']([^"'\n]*)["']""")
_GRADLE_CALL = re.compile(  # a configuration call's first argument, over lines: implementation(\n "g:a")
    r"""\b([A-Za-z_]\w*)[\s(]*(["'])([A-Za-z][\w.\-]*):([A-Za-z0-9][\w.\-]*)(?::([^"'\s]*))?\2"""
)
_GRADLE_PLUGIN = re.compile(
    r"""\b(id|kotlin)[\s(]*["']([^"'\n]+)["'][\s)]*(?:version[\s(]*["']([^"'\n]+)["'])?"""
)
_GRADLE_ARGS = re.compile(
    r"""\b([A-Za-z_]\w*)\s*\(\s*["']([^"':\n]+)["']\s*,\s*["']([^"':\n]+)["']\s*(?:,\s*["']([^"'\n]+)["']\s*)?\)"""
)
_GRADLE_FILES = re.compile(r"\b(files|fileTree)\s*\(([^)\n]{0,500})\)")
_GRADLE_CATALOG_REF = re.compile(r"\b(libs\.(?!plugins\.|versions\.)[\w.]+)")
_GRADLE_REPO = re.compile(  # maven("x") / url = uri("x"), never a quoted "maven" or "url" (a name, a property)
    r"""(?<![\w"'\-])(?:maven|url)[\s({=]+(?:url[\s=(]*)?(?:uri[\s(]*)?["']((?!jdbc:)[^"'\n]+(?<![\s+,]))["']"""
)
_GRADLE_CONFIGS = (  # configuration names end like these: testImplementation, debugApi, kapt, ...
    "implementation", "api", "compileonly", "runtimeonly", "annotationprocessor", "kapt", "ksp",
    "classpath", "compile", "runtime", "developmentonly", "platform",
)  # fmt: skip


def _gradle_code(text: str) -> list[str]:
    """Each line without strings and comments, in one linear pass; used only to count braces and
    find ``dependencies {``. Matching reads the original text, so code this pass takes for a
    comment (Groovy slashy strings, "${'"'}" ...) still has its declarations found."""
    lines, code, quote, comment, i = list[str](), list[str](), "", "", 0
    while i < len(text):
        char = text[i]
        if char == "\n":
            lines.append("".join(code))
            code, comment = [], "" if comment == "line" else comment
            quote = quote if len(quote) == 3 else ""
            i += 1
        elif comment == "block" and text.startswith("*/", i):
            comment, i = "", i + 2
        elif comment:
            i += 1
        elif quote:
            if char == "\\":
                i += 1 if text.startswith("\\\n", i) else 2  # a line break is still counted below
            elif text.startswith(quote, i):
                i, quote = i + len(quote), ""
            else:
                i += 1
        elif text.startswith(('"""', "'''"), i):
            quote, i = text[i : i + 3], i + 3
        elif char in "\"'":
            quote, i = char, i + 1
        elif text.startswith(("//", "/*"), i):
            comment, i = "line" if text[i + 1] == "/" else "block", i + 2
        else:
            code.append(char)
            i += 1
    return [*lines, "".join(code)]


def _gradle(text: str) -> dict[str, str]:
    """Approximate. Full coordinates ("group:name:version"), named group/name/version arguments in
    any order, any coordinate or positional ("g", "a", "v") arguments right after a configuration
    name, and catalog references count anywhere in the text, comments included: a declaration
    split over lines, passed to ``dependencies.add`` or held whole in a variable is seen, and so is
    a commented-out one. Other two-part coordinates and files() count inside a ``dependencies { }``
    block or on a configuration line; braces are counted outside strings and comments, never below
    zero. Each quoted coordinate counts once."""
    out, seen = _Entries(), set[int]()  # seen: where a counted coordinate's quote starts
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for line in text.split("\n"):
        head = _GRADLE_LINE.match(line)
        for plugin in _GRADLE_PLUGIN.finditer(line) if head and head.group(1) in {"id", "kotlin", "plugins"} else ():
            name = plugin.group(2) if plugin.group(1) == "id" else "kotlin " + plugin.group(2)
            _put(out, "plugin " + name, plugin.group(3) or "")
    for ref in re.finditer(r"\balias\s*\(\s*(libs\.[\w.]+)", text):
        _put(out, "plugin " + ref.group(1), "")
    for coord in _GRADLE_FULL.finditer(text):
        seen.add(coord.start())
        _put(out, f"{coord.group(2)}:{coord.group(3)}", coord.group(4))
    for coord in _GRADLE_DOTTED.finditer(text):
        if coord.start() not in seen:
            seen.add(coord.start())
            _put(out, f"{coord.group(2)}:{coord.group(3)}", coord.group(4) or "")
    for run in _GRADLE_NAMED.finditer(text):
        pairs = {pair.group(1): pair.group(2) for pair in _GRADLE_PAIR.finditer(run.group())}
        if "group" in pairs and "name" in pairs:
            _put(out, f"{pairs['group']}:{pairs['name']}", pairs.get("version", ""))
    for call in _GRADLE_CALL.finditer(text):
        if call.group(1).lower().endswith(_GRADLE_CONFIGS) and call.start(2) not in seen:
            seen.add(call.start(2))
            _put(out, f"{call.group(3)}:{call.group(4)}", call.group(5) or "")
    for args in _GRADLE_ARGS.finditer(text):
        if args.group(1).lower().endswith(_GRADLE_CONFIGS):
            _put(out, f"{args.group(2)}:{args.group(3)}", args.group(4) or "")
    for ref in _GRADLE_CATALOG_REF.finditer(text):
        _put(out, ref.group(1), "")
    for repository in _GRADLE_REPO.finditer(text):
        _put(out, "repository " + repository.group(1), "")  # "x.url", "y" ends at the comma: no address
    depth, block, offset = 0, -1, 0  # block: the depth a dependencies { } block opened at, -1 when outside
    for line, code in zip(text.split("\n"), _gradle_code(text), strict=True):  # same line count by construction; a mismatch fails as unreadable
        if block < 0 and _GRADLE_BLOCK.search(code):
            block = depth
        head = _GRADLE_LINE.match(line)
        if block >= 0 or head and head.group(1).lower().endswith(_GRADLE_CONFIGS):
            for coord in _GRADLE_COORD.finditer(line):
                if offset + coord.start() not in seen:
                    _put(out, f"{coord.group(2)}:{coord.group(3)}", coord.group(4) or "")
            for files in _GRADLE_FILES.finditer(line):
                _put(out, f"{files.group(1)}({files.group(2).strip()})", "")
        depth = max(0, depth + code.count("{") - code.count("}"))
        if block >= 0 and depth <= block:
            block = -1
        offset += len(line) + 1
    return out


def _gradle_catalog(text: str) -> dict[str, str]:
    data = tomllib.loads(text)
    out = _Entries()
    versions = _get(data, "versions")
    for name, value in _items(_get(data, "libraries")):
        if isinstance(value, str):
            _put(out, name, value)
            continue
        module = _get(value, "module") or f"{_get(value, 'group')}:{_get(value, 'name')}"
        version = _get(value, "version")
        ref = _get(version, "ref") or _get(value, "version.ref")
        if isinstance(ref, str):
            version = f"{_get(versions, ref)} (versions.{ref})"
        _put(out, f"{name} {module}", _value(version) if version is not None else "")
    for name, value in _items(_get(data, "plugins")):
        _put(out, f"plugin {name}", _value(value))
    return out


def _go(text: str) -> dict[str, str]:
    out = _Entries()
    block = ""
    for raw in text.splitlines():
        line = re.sub(r"//.*", "", raw).strip()
        if not line:
            continue
        if block:
            if line == ")":
                block = ""
                continue
            words = [block, *line.split()]
        else:
            words = line.split()
            if len(words) == 2 and words[1] == "(" and words[0] in {"require", "replace", "exclude", "retract", "tool"}:
                block = words[0]
                continue
        directive, rest = words[0], words[1:]
        if directive in {"go", "toolchain"} and rest:
            _put(out, directive, rest[0])
        elif directive == "require" and rest:
            _put(out, rest[0], " ".join(rest[1:2]))
        elif directive == "tool" and rest:
            _put(out, "tool " + rest[0], "")
        elif directive in {"replace", "exclude"} and rest:
            left, _, right = " ".join(rest).partition("=>")
            _put(out, f"{directive} {left.strip()}", right.strip())
    return out


def _cargo(text: str) -> dict[str, str]:
    data = tomllib.loads(text)
    out = _Entries()
    for section in _CARGO_SECTIONS:
        prefix = "" if section == "dependencies" else section + " "
        _table(out, prefix, _get(data, section))
        _table(out, "workspace " + prefix, _get(data, "workspace", section))
    for target, body in _items(_get(data, "target")):
        for section in _CARGO_SECTIONS:
            _table(out, f"target.{target}.{section} ", _get(body, section))
    for registry, body in _items(_get(data, "patch")):
        _table(out, f"patch.{registry} ", body)
    _table(out, "replace ", _get(data, "replace"))
    for key in ("rust-version", "edition", "build"):
        value = _get(data, "package", key)
        if isinstance(value, str):
            _put(out, "package." + key, value)
    return out


_PARSERS = {
    "npm": _npm,
    "pyproject": _pyproject,
    "pipfile": _pipfile,
    "requirements": _requirements,
    "maven": _maven,
    "gradle": _gradle,
    "gradle_catalog": _gradle_catalog,
    "go": _go,
    "cargo": _cargo,
}


def parse(kind: str, text: str) -> dict[str, str] | None:
    """Declared entries (key -> version text), or None when the text cannot be read as that kind."""
    parser = _PARSERS.get(kind)
    if parser is None:
        return None
    try:
        return parser(text.removeprefix("﻿"))
    except (ValueError, TypeError, RecursionError, ElementTree.ParseError):  # JSON/TOML errors are ValueError
        return None


_SHORTHANDS = {"github:": "github.com/", "gitlab:": "gitlab.com/", "bitbucket:": "bitbucket.org/"}


def _place(text: str) -> str:
    """A git/URL location as host and path (no scheme, account, ref, query or ``.git``): the same
    repository with another ref, or over ssh instead of https, is the same place."""
    text = text.strip().lower().removeprefix("git+")
    if "://" in text:
        try:
            parts = urlsplit(text)
        except ValueError:  # an unmatched [ or a character NFKC turns into # / ? @: compare as written
            return text
        host = parts.netloc.rpartition("@")[2]
        if "\\" in parts.netloc or "@" in host or not host:  # never guess the host of an odd address
            return text
        host = re.sub(r":(?!\d+$)", "/", host, count=1).removesuffix(":22")  # ssh://git@host:owner/repo, ssh port 22
        place = host + parts.path
    else:  # git@host:owner/repo, github:owner/repo
        place = re.sub(r"^[^@/:\s]*@", "", re.split(r"[#?]", text, maxsplit=1)[0])
        for short, host in _SHORTHANDS.items():
            place = host + place[len(short) :] if place.startswith(short) else place
        place = re.sub(r"^([^/:]+):(?!//)", r"\1/", place)
    return place.removesuffix("/").removesuffix(".git")


def _folder(text: str) -> str:
    """An archive's folder and package name (the file name before its version): another version of
    the same package is no move; another folder or package is."""
    if not text.lower().endswith(_ARCHIVES):
        return text
    folder, slash, name = text.rpartition("/")
    ext = next(e for e in _ARCHIVES if name.lower().endswith(e))
    name = name[: -len(ext)].lower()
    package = name.split("-", 1)[0] if ext == ".whl" else re.split(r"[-_](?=v?[0-9])", name, maxsplit=1)[0]
    return folder + slash + package  # a wheel's distribution name ends at its first "-"


def _leaves(value: object) -> list[str]:
    """Every string inside a table or list (iterative: depth is not limited by recursion)."""
    leaves, stack = list[str](), [value]
    while stack:
        part = stack.pop()
        if isinstance(part, str):
            leaves.append(part)
        else:
            stack.extend([*_dict(part).values(), *_list(part)])
    return leaves


def _table_source(loaded: object) -> str:
    table = _dict(loaded)
    for key, kind in {"git": "git", "path": "path", "url": "url", "file": "path"}.items():
        if key in table:
            return f"{kind} {_place(str(table[key])) if kind != 'path' else table[key]}"
    if "workspace" in table:
        return "workspace"
    named = [f"{k}={table[k]}" for k in ("package", "registry", "registry-index", "index", "source") if k in table]
    inner = sorted({source_of(leaf) for leaf in _leaves(loaded)} - {"registry"})  # nested overrides
    return " ".join(["registry", *named, *inner])


_ARCHIVES = (".tgz", ".tar.gz", ".tar", ".zip", ".whl", ".jar")
_NOT_SOURCES = ("scripts ", "engines ", "workspaces ", "property ")  # settings sections, not packages
_SETTINGS = frozenset({"go", "toolchain", "requires-python", "project.dynamic", "package.rust-version", "package.edition"})


def moved(name: str, old: str, new: str) -> bool:
    """A version whose source moved; settings that are no package (scripts, engines ...) never move."""
    if name == "package.build":  # a build script path: any other script is another source
        return old != new
    settings = name in _SETTINGS or name.startswith(_NOT_SOURCES)
    return not settings and source_of(old) != source_of(new)


def source_of(spec: str) -> str:
    """Where a version comes from: the registry, or a git repository / URL / path / workspace /
    alias, with its place, so moving to another repository or host is a change of source too."""
    text = spec.strip()
    if text.startswith(("{", "[")):  # a table (a Python "[extra]>=1" is not JSON and reads on)
        try:
            loaded: object = json.loads(text)
        except (ValueError, RecursionError):
            if text.startswith("{"):
                return "other"
        else:
            return _table_source(loaded)
    lower = text.lower()
    if lower.startswith("npm:"):
        return "alias " + lower[4:].rsplit("@", 1)[0]
    if lower.startswith(("git+", "git:", "git@", "github:", "gitlab:", "bitbucket:", "gist:", "ssh://", "@ git+")):
        return "git " + _place(text.removeprefix("@ "))
    if lower.startswith(("file:", "link:", "portal:", "./", "../", "/", "~/", "\\")) or re.match(r"[a-z]:[\\/]", lower):
        return "path " + _folder(text)
    if lower.startswith("workspace:"):
        return "workspace"
    if "://" in lower or lower.startswith("@ "):
        return "url " + _folder(re.split(r"[#?]", text.removeprefix("@ ").strip(), maxsplit=1)[0])
    if re.fullmatch(r"[\w.-]+/[\w.-]+(?:#.*)?", text):  # npm "owner/repo" means GitHub
        return "git github.com/" + _place(text)
    if lower.endswith(_ARCHIVES):
        return "path " + _folder(text)  # a local archive (npm reads "x.tgz" as a file)
    if "/" in text or "\\" in text:  # (systemPath /x.jar), a Go replace target: the places, not the version
        return "other " + " ".join(_folder(word.strip("()")) for word in text.split() if "/" in word or "\\" in word)
    return "registry"


def compare(change: FileChange) -> FileResult | None:
    """The entries one file gained, lost or re-versioned; None for a file that is no dependency file."""
    if change.skipped == "excluded":  # path: a build/install folder holding changed dependency files
        return FileResult(change, "excluded", unreadable=["new"])
    old_kind = kind_of(change.old_path or change.path) if change.status != "A" else None
    new_kind = kind_of(change.path) if change.status != "D" else None
    kind = new_kind or old_kind
    if kind is None:
        return None
    result = FileResult(change, kind, new_file=new_kind is not None and old_kind is None)
    if change.skipped:
        result.unreadable = ["new"]
        return result
    if kind in NAME_ONLY or {old_kind, new_kind} & NAME_ONLY:
        result.kind = next(k for k in (new_kind, old_kind, kind) if k in NAME_ONLY)
        return result
    sides: dict[str, dict[str, str]] = {"old": {}, "new": {}}
    for side, side_kind, text in (("old", old_kind, change.old_text), ("new", new_kind, change.new_text)):
        if side_kind is None:
            continue  # this side is not a dependency file (added, deleted, renamed in or out)
        parsed = parse(side_kind, text) if text is not None else None
        if parsed is None:
            result.unreadable.append(side)
        else:
            sides[side] = parsed
    if result.unreadable:
        return result  # half a comparison would call every entry new or removed
    old, new = sides["old"], sides["new"]
    result.added = sorted((k, v) for k, v in new.items() if k not in old)
    result.removed = sorted((k, v) for k, v in old.items() if k not in new)
    result.changed = sorted((k, old[k], v) for k, v in new.items() if k in old and old[k] != v)
    result.script_only = (
        result.kind == "gradle" and not (result.added or result.removed or result.changed) and change.old_text != change.new_text
    )
    return result


def _beside(lock: FileChange, manifests: set[tuple[str, str, str]]) -> bool:
    """A manifest of the lock file's own tool changed in the same module, in the lock file's folder
    or below it (workspaces)."""
    folder, kinds = str(PurePosixPath(lock.path).parent), _LOCK_KINDS.get(PurePosixPath(lock.path).name, ())
    return any(
        module == lock.module and kind in kinds and (folder == "." or path == folder or path.startswith(folder + "/"))
        for module, path, kind in manifests
    )


def _reasons(result: FileResult, manifests: set[tuple[str, str, str]]) -> list[str]:
    """Why a file is a warning; none means a notice."""
    change, reasons = result.change, list[str]()
    if change.skipped:
        return [change.skipped]
    if result.unreadable:
        reasons.append("unreadable")
    if result.kind == "lock":
        if not _beside(change, manifests):
            reasons.append("lock_only")
        return reasons
    if result.kind == "tool_config":
        return ["tool_config"]
    if result.kind == "python_setup":
        return reasons
    if result.new_file:
        reasons.append("new_file")
    if result.added:
        reasons.append("added")
    if any(moved(name, old, new) for name, old, new in result.changed):
        reasons.append("source")
    if any(name.startswith("scripts ") for name, _, _ in result.changed):
        reasons.append("install_hook")  # code npm install runs is different now
    return reasons


def signals(changes: list[FileChange], unchecked: int = 0) -> dict[str, Any]:
    """Per-file items, warnings first. ``unchecked``: dependency files not read (budget) plus a cut
    name list; any makes the whole result a warning ("일부만 검사")."""
    results = [r for r in map(compare, changes) if r is not None]
    manifests = {
        (r.change.module, str(PurePosixPath(r.change.path).parent), r.kind)
        for r in results
        if r.kind not in NAME_ONLY and (r.added or r.removed or r.changed or r.unreadable or r.new_file or r.script_only)
    }
    items: list[dict[str, Any]] = []
    for result in results:
        change = result.change
        if result.kind not in NAME_ONLY and not (
            result.added or result.removed or result.changed or result.unreadable or result.new_file or result.script_only
        ):
            continue
        reasons = _reasons(result, manifests)
        items.append(
            {
                "module": change.module,
                "path": change.path,
                "old_path": change.old_path,
                "status": change.status,
                "kind": result.kind,
                "label": KIND_LABELS[result.kind],
                "level": "warning" if reasons else "notice",
                "reasons": reasons,
                "added": [{"name": n, "spec": s} for n, s in result.added[:MAX_NAMES]],
                "removed": [{"name": n, "spec": s} for n, s in result.removed[:MAX_NAMES]],
                "changed": [
                    {"name": n, "old": o, "new": v, "source_changed": moved(n, o, v)}
                    for n, o, v in result.changed[:MAX_NAMES]
                ],
                "counts": {"added": len(result.added), "removed": len(result.removed), "changed": len(result.changed)},
                "unreadable": result.unreadable,
                "script_only": result.script_only,
            }
        )
    items.sort(key=lambda item: (item["level"] != "warning", str(item["module"]), str(item["path"])))
    warnings = sum(1 for item in items if item["level"] == "warning")
    return {
        "items": items[:MAX_ITEMS],
        "warnings": warnings,
        "notices": len(items) - warnings,
        "checked": len(results),
        "unchecked": unchecked,
        "complete": not unchecked and not any(item["unreadable"] for item in items),
        "truncated": len(items) > MAX_ITEMS,
    }
