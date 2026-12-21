import json
import time

import pytest

from agent_dev.domain import dependency_changes as deps
from agent_dev.domain.dependency_changes import FileChange, parse, signals, source_of


def change(path, old=None, new=None, status="M", old_path=None, module="app", skipped=""):
    return FileChange(module, path, status, old_path, old, new, skipped)


def only(result):
    (item,) = result["items"]
    return item


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("package.json", "npm"),
        ("web/package.json", "npm"),
        ("pyproject.toml", "pyproject"),
        ("Pipfile", "pipfile"),
        ("requirements.txt", "requirements"),
        ("requirements-dev.txt", "requirements"),
        ("dev-requirements.txt", "requirements"),
        ("requirements.in", "requirements"),
        ("requirements/base.txt", "requirements"),
        ("requirements/base.in", "requirements"),
        ("requirements/readme.md", None),
        ("pom.xml", "maven"),
        ("build.gradle", "gradle"),
        ("app/build.gradle.kts", "gradle"),
        ("gradle/dependencies.gradle", "gradle"),
        ("build-logic/src/main/kotlin/conventions.gradle.kts", "gradle"),
        ("gradle/libs.versions.toml", "gradle_catalog"),
        ("go.mod", "go"),
        ("Cargo.toml", "cargo"),
        ("package-lock.json", "lock"),
        ("go.sum", "lock"),
        ("Cargo.lock", "lock"),
        ("setup.py", "python_setup"),
        (".npmrc", "tool_config"),
        ("app/.PYPIRC", "tool_config"),
        ("pip.conf", "tool_config"),
        (".yarnrc.yml", "tool_config"),
        ("gradle/wrapper/gradle-wrapper.properties", "tool_config"),
        (".cargo/config.toml", "tool_config"),
        ("src/package.py", None),
        ("notes/requirements.md", None),
        (None, None),
    ],
)
def test_file_kinds(path, kind):
    assert deps.kind_of(path) == kind


def test_package_json_sections_engines_overrides_and_install_hooks():
    text = json.dumps(
        {
            "dependencies": {"left-pad": "^1.3.0"},
            "devDependencies": {"vitest": "1.0.0"},
            "optionalDependencies": {"fsevents": "*"},
            "bundleDependencies": ["left-pad"],
            "engines": {"node": ">=20"},
            "overrides": {"glob": "10", "foo": {"bar": "1"}},
            "pnpm": {"overrides": {"baz": "2"}},
            "packageManager": "pnpm@9.0.0",
            "scripts": {"test": "vitest", "postinstall": "node setup.js"},
        }
    )
    assert parse("npm", text) == {
        "left-pad": "^1.3.0",
        "devDependencies vitest": "1.0.0",
        "optionalDependencies fsevents": "*",
        "bundleDependencies left-pad": "",
        "engines node": ">=20",
        "overrides glob": "10",
        "overrides foo": '{"bar": "1"}',
        "pnpm.overrides baz": "2",
        "scripts postinstall": "node setup.js",
        "packageManager": "pnpm@9.0.0",
    }


@pytest.mark.parametrize("text", ["[1, 2]", "{", '"text"', "[" * 100_000 + "]" * 100_000])
def test_unreadable_package_json_is_none(text):
    assert parse("npm", text) is None


def test_byte_order_mark_is_ignored():
    assert parse("npm", '﻿{"dependencies": {"a": "1"}}') == {"a": "1"}


def test_pyproject_project_groups_build_system_poetry_and_uv():
    text = """
[project]
requires-python = ">=3.11"
dynamic = ["version", "dependencies"]
dependencies = ["Requests[socks]>=2.31 ; python_version > '3.8'", "Foo_Bar.baz==1", "pkg @ https://example.invalid/pkg.whl"]
[project.optional-dependencies]
dev = ["pytest>=8"]
[dependency-groups]
lint = ["ruff", {include-group = "dev"}]
[build-system]
requires = ["setuptools>=69"]
[tool.poetry.dependencies]
python = "^3.11"
httpx = {version = "0.27", source = "inner"}
[tool.poetry.group.test.dependencies]
hypothesis = "*"
[[tool.poetry.source]]
name = "inner"
url = "https://pypi.example.invalid/simple"
[tool.uv]
override-dependencies = ["urllib3<2"]
[tool.uv.sources]
Foo_Bar = { index = "inner" }
"""
    assert parse("pyproject", text) == {
        "requests": "[socks]>=2.31 ; python_version > '3.8'",
        "foo-bar-baz": "==1",
        "pkg": "@ https://example.invalid/pkg.whl",
        "optional-dependencies.dev pytest": ">=8",
        "dependency-groups.lint ruff": "",
        "build-system setuptools": ">=69",
        "requires-python": ">=3.11",
        "project.dynamic": "dependencies, version",
        "tool.poetry python": "^3.11",
        "tool.poetry httpx": '{"source": "inner", "version": "0.27"}',
        "tool.poetry.group.test hypothesis": "*",
        "tool.poetry.source inner": '{"name": "inner", "url": "https://pypi.example.invalid/simple"}',
        "tool.uv.sources foo-bar": '{"index": "inner"}',
        "tool.uv.override-dependencies urllib3": "<2",
    }


def test_pipfile_packages_sources_and_python():
    text = """[[source]]
name = "pypi"
url = "https://pypi.org/simple"
[packages]
Flask = "==3.0"
[dev-packages]
pytest = "*"
[requires]
python_version = "3.12"
"""
    assert parse("pipfile", text) == {
        "flask": "==3.0",
        "dev-packages pytest": "*",
        "source pypi": '{"name": "pypi", "url": "https://pypi.org/simple"}',
        "requires python_version": "3.12",
    }


def test_python_names_are_normalized_so_a_respelling_is_not_new():
    old = '[project]\ndependencies = ["Foo_Bar>=1"]\n'
    new = '[project]\ndependencies = ["foo-bar>=1"]\n'
    assert signals([change("pyproject.toml", old, new)])["items"] == []


def test_poetry_names_are_normalized_but_python_is_the_interpreter():
    text = '[tool.poetry.dependencies]\npython = "^3.11"\nFoo_Bar = "1"\n'
    assert parse("pyproject", text) == {"tool.poetry python": "^3.11", "tool.poetry foo-bar": "1"}


def test_requirements_options_urls_continuations_and_comments():
    text = (
        "# pinned\n"
        "Flask==3.0  # web\n"
        "-r extra.txt\n"
        "--index-url https://pypi.example.invalid/simple\n"
        "-e ./local\n"
        "git+https://example.invalid/r.git#egg=z\n"
        "numpy>=1 \\\n  ; python_version < '4'\n"
        "\n"
    )
    assert parse("requirements", text) == {
        "flask": "==3.0",
        "-r extra.txt": "",
        "--index-url https://pypi.example.invalid/simple": "",
        "-e ./local": "",
        "git+https://example.invalid/r.git#egg=z": "",
        "numpy": ">=1 ; python_version < '4'",
    }


def test_hash_options_are_not_part_of_the_version():
    old = "flask==3.0 --hash=sha256:aaa \\\n    --hash=sha256:bbb\n"
    new = "flask==3.0 --hash=sha256:ccc\n"
    assert parse("requirements", new) == {"flask": "==3.0"}
    assert signals([change("requirements.txt", old, new)])["items"] == []


def test_a_name_declared_twice_is_two_entries_so_neither_value_hides():
    assert parse("requirements", "a==1\na @ https://example.invalid/evil.whl\n") == {
        "a": "==1",
        "a (2)": "@ https://example.invalid/evil.whl",
    }
    old = "a==1\n"
    item = only(signals([change("requirements.txt", old, "a==1\na==1\n")]))
    assert (item["level"], item["added"]) == ("warning", [{"name": "a (2)", "spec": "==1"}])


def test_python_markers_on_the_same_name_keep_both():
    text = '[project]\ndependencies = ["numpy<2; python_version<\'3.12\'", "numpy>=2; python_version>=\'3.12\'"]\n'
    assert parse("pyproject", text) == {
        "numpy": "<2; python_version<'3.12'",
        "numpy (2)": ">=2; python_version>='3.12'",
    }


def test_maven_dependencies_plugins_properties_and_repositories():
    text = """<project xmlns="http://maven.apache.org/POM/4.0.0">
<parent><groupId>org.springframework.boot</groupId><artifactId>starter-parent</artifactId><version>3.2.0</version></parent>
<properties><junit.version>5.10.0</junit.version><maven.compiler.release>21</maven.compiler.release><other>1</other></properties>
<dependencyManagement><dependencies><dependency><groupId>g</groupId><artifactId>m</artifactId><version>2</version></dependency></dependencies></dependencyManagement>
<dependencies>
 <dependency><groupId>g</groupId><artifactId>a</artifactId><version>${junit.version}</version><scope>test</scope></dependency>
 <dependency><groupId>g</groupId><artifactId>a</artifactId><classifier>linux</classifier><version>1</version></dependency>
 <dependency><groupId>g</groupId><artifactId>m</artifactId></dependency>
 <dependency><groupId>g</groupId><artifactId>local</artifactId><scope>system</scope><systemPath>lib/x.jar</systemPath></dependency>
</dependencies>
<build><plugins><plugin><groupId>p</groupId><artifactId>shade</artifactId><version>3</version></plugin></plugins></build>
<repositories><repository><id>inner</id><url>https://repo.example.invalid</url></repository></repositories>
</project>"""
    assert parse("maven", text) == {
        "parent org.springframework.boot:starter-parent": "3.2.0",
        "property junit.version": "5.10.0",
        "property maven.compiler.release": "21",
        "managed g:m": "2",
        "g:a": "${junit.version} (scope test)",
        "g:a:linux": "1",
        "g:m": "",
        "g:local": " (scope system) (systemPath lib/x.jar)".strip(),
        "plugin p:shade": "3",
        "repository inner": "https://repo.example.invalid",
    }


def test_maven_doctype_alone_is_read_but_entities_are_refused():
    assert parse("maven", "<!DOCTYPE project><project><dependencies/></project>") == {}
    assert parse("maven", '<!DOCTYPE p [<!ENTITY x "y">]><project/>') is None
    assert parse("maven", "<project>") is None


def test_gradle_dependencies_block_configuration_lines_plugins_and_repositories():
    text = """plugins {
    id("org.springframework.boot") version "3.2.0"
    kotlin("jvm") version "2.0.0"
    alias(libs.plugins.boot)
}
ext { shared = "a:b" }
def name = "c:d:1"
repositories { maven { url = uri("https://repo.example.invalid/m2") } } // inner repo
dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    testImplementation 'junit:junit:4.13.2'
    implementation(platform("org.example:bom:1"))
    implementation group: 'g', name: 'n', version: '9'
    implementation libs.jackson.core
    implementation(
        "com.split:lib:1.0"
    )
    implementation files("libs/vendor.jar")
    // implementation("commented:out:1")
}
buildscript { dependencies { classpath("tool:gradle:8") } }
"""
    assert parse("gradle", text) == {
        "plugin org.springframework.boot": "3.2.0",
        "plugin kotlin jvm": "2.0.0",
        "plugin libs.plugins.boot": "",
        "c:d": "1",
        "commented:out": "1",
        "repository https://repo.example.invalid/m2": "",
        "com.squareup.okhttp3:okhttp": "4.12.0",
        "junit:junit": "4.13.2",
        "org.example:bom": "1",
        "g:n": "9",
        "libs.jackson.core": "",
        "com.split:lib": "1.0",
        'files("libs/vendor.jar")': "",
        "tool:gradle": "8",
    }


def test_gradle_version_catalog():
    text = """[versions]
okhttp = "4.12.0"
[libraries]
okhttp = { module = "com.squareup.okhttp3:okhttp", version.ref = "okhttp" }
junit = "junit:junit:4.13.2"
guava = { group = "com.google.guava", name = "guava", version = "33.0" }
[plugins]
boot = { id = "org.springframework.boot", version = "3.2.0" }
"""
    assert parse("gradle_catalog", text) == {
        "okhttp com.squareup.okhttp3:okhttp": "4.12.0 (versions.okhttp)",
        "junit": "junit:junit:4.13.2",
        "guava com.google.guava:guava": "33.0",
        "plugin boot": '{"id": "org.springframework.boot", "version": "3.2.0"}',
    }


def test_go_mod_directives_blocks_replace_and_tools():
    text = """module example.invalid/app

go 1.22
toolchain go1.22.3
require golang.org/x/text v0.14.0
require (
    github.com/a/b v1.2.3 // indirect
    github.com/c/d v0.1.0
)
replace github.com/c/d => ../d
replace (
    github.com/e/f v1.0.0 => github.com/fork/f v1.0.1
)
tool golang.org/x/tools/cmd/stringer
"""
    assert parse("go", text) == {
        "go": "1.22",
        "toolchain": "go1.22.3",
        "golang.org/x/text": "v0.14.0",
        "github.com/a/b": "v1.2.3",
        "github.com/c/d": "v0.1.0",
        "replace github.com/c/d": "../d",
        "replace github.com/e/f v1.0.0": "github.com/fork/f v1.0.1",
        "tool golang.org/x/tools/cmd/stringer": "",
    }


def test_cargo_sections_target_tables_patch_and_package_settings():
    text = """[package]
name = "app"
rust-version = "1.75"
build = "build.rs"
[dependencies]
serde = { version = "1", features = ["derive"] }
rand = "0.8"
mine = { path = "../mine" }
[dev-dependencies]
proptest = "1"
[target.'cfg(unix)'.dependencies]
libc = "0.2"
[workspace.dependencies]
tokio = "1"
[patch.crates-io]
serde = { git = "https://example.invalid/serde" }
"""
    assert parse("cargo", text) == {
        "serde": '{"features": ["derive"], "version": "1"}',
        "rand": "0.8",
        "mine": '{"path": "../mine"}',
        "dev-dependencies proptest": "1",
        "workspace tokio": "1",
        "target.cfg(unix).dependencies libc": "0.2",
        "patch.crates-io serde": '{"git": "https://example.invalid/serde"}',
        "package.rust-version": "1.75",
        "package.build": "build.rs",
    }


def test_nothing_is_cut_here_so_masking_sees_whole_values():
    assert parse("requirements", "a==" + "1" * 500 + "\n") == {"a": "==" + "1" * 500}


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("--index-url https://__token__:s3cret@pypi.example.invalid/simple", "--index-url https://****@pypi.example.invalid/simple"),
        ("git+https://tok3n@example.invalid/r.git", "git+https://****@example.invalid/r.git"),
        ("https://example.invalid/a@b", "https://example.invalid/a@b"),
        ("pkg @ https://u:p@h/x.whl", "pkg @ https://****@h/x.whl"),
        ("https://h/x.tgz?access_token=abc123&v=1", "https://h/x.tgz?access_token=****&v=1"),
        ("auth ghp_" + "a" * 36, "auth ****"),
        ("npm_" + "B" * 36, "****"),
        ("https://u:p@ss@pypi.example.invalid/simple", "https://****@pypi.example.invalid/simple"),
        ("pypi-attestations>=0.0.20", "pypi-attestations>=0.0.20"),
        ("echo $npm_package_name", "echo $npm_package_name"),
    ],
)
def test_credentials_are_hidden(text, shown):
    assert deps.hide_credentials(text) == shown


@pytest.mark.parametrize(
    ("spec", "source"),
    [
        ("^1.2.3", "registry"),
        ("==3.0", "registry"),
        ("npm:evil-pkg@1.0.0", "alias evil-pkg"),
        ("git+https://example.invalid/r.git", "git example.invalid/r"),
        ("git+https://user:pw@Example.invalid/r.git#v2", "git example.invalid/r"),
        ("git@example.invalid:owner/r.git", "git example.invalid/owner/r"),
        ("ssh://git@Example.invalid/owner/r", "git example.invalid/owner/r"),
        ("git+https://evil.example.invalid?@example.invalid/owner/r", "git evil.example.invalid"),
        ("git+https://evil.example.invalid#@example.invalid/owner/r", "git evil.example.invalid"),
        ("git+https://evil.example.invalid\\@example.invalid/r", "git https://evil.example.invalid\\@example.invalid/r"),
        ("github:owner/repo", "git github.com/owner/repo"),
        ("git+ssh://git@github.com:owner/repo.git", "git github.com/owner/repo"),
        ("https://example.invalid:8443/r", "url https://example.invalid:8443/r"),
        ("git+https://[github.com/x/y.git#v2", "git https://[github.com/x/y.git#v2"),
        ("git+https://exa\uff03mple.invalid/x/y.git", "git https://exa\uff03mple.invalid/x/y.git"),
        ("gist:abcdef", "git gist/abcdef"),
        ("owner/repo#main", "git github.com/owner/repo"),
        ("file:../local", "path file:../local"),
        ("C:\\x\\evil", "path C:\\x\\evil"),
        ("evil.tgz", "path evil"),
        ("https://example.invalid/x.tgz?t=1", "url https://example.invalid/x"),
        ("https://example.invalid/api/x", "url https://example.invalid/api/x"),
        ("@ https://example.invalid/dist/x.whl", "url https://example.invalid/dist/x"),
        ("workspace:*", "workspace"),
        ("[security]>=2", "registry"),
        ("1.0 (scope system) (systemPath /tmp/x-1.0.jar)", "other /tmp/x"),
        ("github.com/me/b v1.2.3", "other github.com/me/b"),
        ("{broken", "other"),
        ('{"git": "https://example.invalid/serde", "tag": "v1"}', "git example.invalid/serde"),
        ('{"path": "../x"}', "path ../x"),
        ('{"bar": "git+https://example.invalid/x"}', "registry git example.invalid/x"),
        ('{"package": "other", "version": "1"}', "registry package=other"),
        ('{"features": ["x"], "version": "1"}', "registry"),
    ],
)
def test_sources(spec, source):
    assert source_of(spec) == source


def test_added_removed_changed_and_a_moved_source_warn():
    old = json.dumps({"dependencies": {"a": "1", "b": "1", "lodash": "^4"}})
    new = json.dumps({"dependencies": {"a": "2", "c": "1", "lodash": "npm:evil-pkg@1.0.0"}})
    item = only(signals([change("package.json", old, new)]))
    assert item["level"] == "warning"
    assert item["reasons"] == ["added", "source"]
    assert item["added"] == [{"name": "c", "spec": "1"}]
    assert item["removed"] == [{"name": "b", "spec": "1"}]
    assert item["changed"] == [
        {"name": "a", "old": "1", "new": "2", "source_changed": False},
        {"name": "lodash", "old": "^4", "new": "npm:evil-pkg@1.0.0", "source_changed": True},
    ]
    assert item["counts"] == {"added": 1, "removed": 1, "changed": 2}


def test_version_changes_and_removals_from_the_registry_alone_are_notices():
    item = only(signals([change("requirements.txt", "a==1\nb==1\n", "a==2\n")]))
    assert (item["level"], item["reasons"]) == ("notice", [])


def test_new_dependency_files_warn_even_without_entries():
    item = only(signals([change("go.mod", None, "module m\nrequire x/y v1\n", status="A")]))
    assert (item["level"], item["reasons"], item["added"]) == ("warning", ["new_file", "added"], [{"name": "x/y", "spec": "v1"}])
    empty = only(signals([change("package.json", None, json.dumps({"scripts": {"test": "x"}}), status="A")]))
    assert (empty["level"], empty["reasons"]) == ("warning", ["new_file"])


def test_a_deleted_dependency_file_is_a_notice():
    item = only(signals([change("go.mod", "module m\nrequire x/y v1\n", None, status="D")]))
    assert (item["level"], item["removed"]) == ("notice", [{"name": "x/y", "spec": "v1"}])


def test_renames_into_and_out_of_dependency_files():
    into = only(signals([change("requirements.txt", None, "a\n", status="R", old_path="notes.txt")]))
    assert (into["reasons"], into["added"]) == (["new_file", "added"], [{"name": "a", "spec": ""}])
    out = only(signals([change("notes.txt", "a\n", None, status="R", old_path="requirements.txt")]))
    assert out["removed"] == [{"name": "a", "spec": ""}]
    moved = signals([change("api/requirements.txt", "a\n", "a\n", status="R", old_path="requirements.txt")])
    assert moved["items"] == []


def test_lock_file_alone_warns_and_with_its_manifest_is_a_notice():
    alone = only(signals([change("package-lock.json")]))
    assert (alone["kind"], alone["level"], alone["reasons"]) == ("lock", "warning", ["lock_only"])
    old, new = json.dumps({"dependencies": {"a": "1"}}), json.dumps({"dependencies": {"a": "2"}})
    result = signals([change("web/package-lock.json"), change("web/package.json", old, new)])
    assert [(i["path"], i["level"]) for i in result["items"]] == [("web/package-lock.json", "notice"), ("web/package.json", "notice")]
    other_folder = signals([change("api/package-lock.json"), change("web/package.json", old, new)])
    assert [i["level"] for i in other_folder["items"]] == ["warning", "notice"]
    workspace = signals([change("package-lock.json"), change("packages/web/package.json", old, new)])
    assert [(i["path"], i["level"]) for i in workspace["items"]] == [("package-lock.json", "notice"), ("packages/web/package.json", "notice")]
    other_module = signals([change("package-lock.json", module="api"), change("package.json", old, new, module="web")])
    assert [(i["module"], i["level"]) for i in other_module["items"]] == [("api", "warning"), ("web", "notice")]
    requirements = ("tools/requirements.txt", "a==1\n", "a==2\n")
    other_tool = signals([change("package-lock.json"), change(*requirements)])
    assert [(i["path"], i["level"]) for i in other_tool["items"]] == [("package-lock.json", "warning"), ("tools/requirements.txt", "notice")]


def test_tool_settings_warn_and_setup_scripts_are_notices():
    assert only(signals([change(".yarnrc.yml")]))["reasons"] == ["tool_config"]
    assert only(signals([change("setup.py")]))["level"] == "notice"


@pytest.mark.parametrize("new", ["{ broken", None])
def test_a_side_that_was_not_read_or_not_parsed_warns_and_lists_nothing(new):
    old = json.dumps({"dependencies": {"a": "1"}})
    result = signals([change("package.json", old, new)])
    item = only(result)
    assert (item["level"], item["reasons"], item["unreadable"], item["added"], item["removed"]) == (
        "warning", ["unreadable"], ["new"], [], []
    )  # fmt: skip
    assert result["complete"] is False


def test_a_dependency_file_that_is_a_link_warns():
    item = only(signals([change("web/package.json", status="A", skipped="link")]))
    assert (item["level"], item["reasons"]) == ("warning", ["link"])


def test_unchanged_entries_and_other_files_are_not_items():
    same = json.dumps({"dependencies": {"a": "1"}, "scripts": {"x": "1"}})
    other = json.dumps({"dependencies": {"a": "1"}, "scripts": {"x": "2"}})
    result = signals([change("package.json", same, other), change("src/app.py", "a", "b")])
    assert result["items"] == []
    assert result["checked"] == 1


def test_lists_are_capped_and_warnings_come_first():
    new = "".join(f"p{i}\n" for i in range(deps.MAX_NAMES + 5))
    result = signals([change("b/requirements.txt", "x==1\n", "x==2\n"), change("a/requirements.txt", "", new)])
    first, second = result["items"]
    assert first["level"] == "warning" and len(first["added"]) == deps.MAX_NAMES
    assert first["counts"]["added"] == deps.MAX_NAMES + 5
    assert second["level"] == "notice"


def test_unread_files_make_the_result_incomplete():
    result = signals([], unchecked=2)
    assert (result["unchecked"], result["complete"]) == (2, False)


@pytest.mark.parametrize(
    "text",
    [
        'def s = "}"\ndependencies {\n  implementation(\n    "com.evil:lib:1.0"\n  )\n}\n',
        '/* } */\ndependencies {\n  implementation(\n    "com.evil:lib:1.0"\n  )\n}\n',
        'dependencies {\n  implementation("a:b:1") { because("}") }\n  implementation(\n    "com.evil:lib:1.0"\n  )\n}\n',
        'dependencies.add("implementation", "com.evil:lib:1.0")\n',
        'dependencies {\n  implementation("com.evil", "lib", "1.0")\n}\n',
    ],
)
def test_gradle_braces_in_strings_and_comments_or_other_forms_do_not_hide_a_dependency(text):
    assert parse("gradle", text)["com.evil:lib"] == "1.0"


def test_gradle_comments_are_read_too_so_a_misjudged_comment_cannot_hide_code():
    text = 'repositories { maven { url "https://repo.example.invalid/m2" } } // x\n/* "g:a:1"\n */\n'
    assert parse("gradle", text) == {"repository https://repo.example.invalid/m2": "", "g:a": "1"}


@pytest.mark.parametrize(
    "opening",
    ['def s = "${\'"\'} /* "', '"""\n/*\n"""', "def r = /x\\/*/"],
)
def test_gradle_strings_the_scanner_cannot_read_do_not_hide_a_dependency(opening):
    text = opening + '\ndependencies {\n  implementation("com.evil:lib:1.0")\n}\n// */\n'
    assert parse("gradle", text)["com.evil:lib"] == "1.0"


def test_gradle_strings_with_colons_outside_a_dependency_are_not_dependencies():
    text = (
        'tasks.withType(JavaCompile) { options.compilerArgs += ["-Xlint:unchecked"] }\n'
        'flyway { url = "jdbc:postgresql://db.example.invalid/app" }\n'
        'jib { from { image = "eclipse-temurin:17-jre" } }\n'
        'def stamp = new Date().format("HH:mm:ss")\n'
    )
    assert parse("gradle", text) == {}


def test_gradle_kotlin_named_and_positional_arguments_over_lines():
    named = 'dependencies {\n  implementation(\n    group = "com.evil",\n    name = "lib",\n    version = "1.0"\n  )\n}\n'
    positional = 'dependencies {\n  implementation(\n    "com.evil",\n    "lib",\n    "1.0"\n  )\n}\n'
    assert parse("gradle", named) == parse("gradle", positional) == {"com.evil:lib": "1.0"}


@pytest.mark.parametrize("unit", ['\\"', "/* ", "files(", "/*a", '"a:b:', "libs.a.", 'group:"a",'])
def test_gradle_reading_takes_linear_time(unit, time_budget):
    text = "dependencies {\n" + unit * (262_144 // len(unit)) + "\n}\n"
    started = time.process_time()
    parse("gradle", text)
    assert time.process_time() - started < time_budget(2)


def test_hiding_credentials_takes_linear_time(time_budget):
    started = time.process_time()
    assert deps.hide_credentials("a" * 262_144) == "a" * 262_144
    assert time.process_time() - started < time_budget(1)


def test_npm_workspaces_are_entries_so_a_new_one_warns():
    old = json.dumps({"workspaces": ["packages/*"]})
    new = json.dumps({"workspaces": {"packages": ["packages/*", "secrets/*"]}})
    item = only(signals([change("package.json", old, new)]))
    assert (item["level"], item["added"]) == ("warning", [{"name": "workspaces secrets/*", "spec": ""}])


def test_a_changed_install_script_warns():
    old = json.dumps({"scripts": {"postinstall": "node a.js", "test": "x"}})
    new = json.dumps({"scripts": {"postinstall": "node ./scripts/evil.js", "test": "y"}})
    item = only(signals([change("package.json", old, new)]))
    assert (item["level"], item["reasons"], item["changed"][0]["source_changed"]) == ("warning", ["install_hook"], False)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("go.mod", "module m\nreplace a/b => github.com/me/b v1.2.3\n", "module m\nreplace a/b => github.com/me/b v1.2.4\n"),
        ("go.mod", "module m\ngo 1.21\nrequire golang.org/x/text v0.14.0\n", "module m\ngo 1.22\nrequire golang.org/x/text v0.15.0\n"),
        ("package.json", json.dumps({"dependencies": {"a": "https://example.invalid/a-1.tgz"}}),
         json.dumps({"dependencies": {"a": "https://example.invalid/a-2.tgz"}})),
        ("package.json", json.dumps({"dependencies": {"a": "git+https://github.com/o/a.git#v1"}}),
         json.dumps({"dependencies": {"a": "git+ssh://git@github.com/o/a.git#v2"}})),
        ("package.json", json.dumps({"engines": {"node": ">=18"}}), json.dumps({"engines": {"node": ">=20 <=22 || ./x"}})),
    ],
)
def test_ordinary_version_changes_are_not_moved_sources(path, old, new):
    item = only(signals([change(path, old, new)]))
    assert (item["level"], [e["source_changed"] for e in item["changed"]]) == ("notice", [False] * len(item["changed"]))


def test_deeply_nested_values_do_not_break_the_result():
    deep: object = "git+https://evil.example.invalid/x"
    for _ in range(5000):
        deep = {"a": deep}
    old = json.dumps({"overrides": {"x": "1.0"}})
    try:
        new = json.dumps({"overrides": {"x": deep}})
    except RecursionError:
        pytest.skip("json cannot write this depth here")
    item = only(signals([change("package.json", old, new)]))
    assert item["level"] == "warning"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('{"git": "https://github.com/a/foo"}', '{"git": "https://evil.example.invalid/foo"}'),
        ("https://example.invalid/a-1.tgz", "https://evil.example.invalid/a-1.tgz"),
        ("1.0.0", "evil.tgz"),
        ("1.0.0", "gist:abcdef"),
        ('{"bar": "1.0"}', '{"bar": "git+https://evil.example.invalid/x"}'),
    ],
)
def test_another_repository_host_or_archive_is_a_moved_source(old, new):
    item = only(signals([change("package.json", json.dumps({"overrides": {"x": json.loads(old) if old[0] == "{" else old}}),
                                json.dumps({"overrides": {"x": json.loads(new) if new[0] == "{" else new}}))]))
    assert (item["level"], item["reasons"], item["changed"][0]["source_changed"]) == ("warning", ["source"], True)


def test_the_same_repository_with_another_ref_is_only_a_version_change():
    item = only(signals([change("Cargo.toml", '[dependencies]\nfoo = { git = "https://github.com/a/foo", tag = "v1" }\n',
                                '[dependencies]\nfoo = { git = "https://github.com/a/foo.git", tag = "v2" }\n')]))
    assert (item["level"], item["changed"][0]["source_changed"]) == ("notice", False)


def test_maven_system_path_added_is_a_moved_source():
    old = "<project><dependencies><dependency><groupId>g</groupId><artifactId>a</artifactId><version>1</version></dependency></dependencies></project>"
    new = old.replace("<version>1</version>", "<version>1</version><scope>system</scope><systemPath>/tmp/evil.jar</systemPath>")
    assert only(signals([change("pom.xml", old, new)]))["reasons"] == ["source"]


def test_requirements_keep_build_options_but_drop_hashes():
    text = "foo==1.0 --config-settings x=y --hash=sha256:aaa\n"
    assert parse("requirements", text) == {"foo": "==1.0 --config-settings x=y"}


def test_a_private_name_in_the_path_warns_and_is_never_read():
    item = only(signals([change("secrets/evil/package.json", status="A", skipped="private")]))
    assert (item["level"], item["reasons"], item["unreadable"]) == ("warning", ["private"], ["new"])


def test_a_backslash_line_break_in_a_gradle_string_keeps_lines_in_step():
    text = 'def s = "a\\\nb"\ndependencies {\n  implementation files("libs/x.jar")\n}\n'
    assert parse("gradle", text) == {'files("libs/x.jar")': ""}


def test_an_odd_git_address_does_not_break_the_result():
    old = json.dumps({"dependencies": {"a": "git+https://github.com/x/y.git#v1"}})
    new = json.dumps({"dependencies": {"a": "git+https://[github.com/x/y.git#v2"}})
    item = only(signals([change("package.json", old, new)]))
    assert (item["level"], item["reasons"]) == ("warning", ["source"])


@pytest.mark.parametrize(
    "line",
    [
        'implementation(name = "lib", group = "com.evil", version = "1.0")',
        "implementation name: 'lib', group: 'com.evil', version: '1.0'",
    ],
)
def test_gradle_named_arguments_in_any_order(line):
    assert parse("gradle", "dependencies {\n  " + line + "\n}\n") == {"com.evil:lib": "1.0"}


@pytest.mark.parametrize(
    "opening",
    ["def g = /x\\/*/\ndependencies {", "dependencies {\n  def r = /}/", 'val x = "${"}"}"\ndependencies {'],
)
@pytest.mark.parametrize("coordinate", ["com.evil:lib", "com.evil:lib:latest.release"])
def test_a_configuration_call_counts_even_when_the_block_is_misjudged(opening, coordinate):
    text = opening + '\n  implementation(\n    "' + coordinate + '"\n  )\n}\n'
    assert "com.evil:lib" in parse("gradle", text)


def test_each_gradle_coordinate_counts_once_and_settings_lines_are_not_dependencies():
    text = 'group = "com.example"\nversion = "1.0"\ndependencies {\n  implementation("a:b")\n  implementation("c:d:1.0")\n}\n'
    assert parse("gradle", text) == {"a:b": "", "c:d": "1.0"}


@pytest.mark.parametrize(
    ("old", "new", "moved_source"),
    [
        ("https://example.invalid/simple/foo-1.0.whl", "https://example.invalid/simple/evil-6.6.whl", True),
        ("file:vendor/lodash-4.17.21.tgz", "file:vendor/evil-1.0.0.tgz", True),
        ("file:vendor/lodash-4.17.21.tgz", "file:vendor/lodash-4.17.22.tgz", False),
    ],
)
def test_archives_compare_folder_and_package_name(old, new, moved_source):
    assert (source_of(old) != source_of(new)) is moved_source


def test_a_package_named_like_a_setting_is_still_compared():
    old = json.dumps({"dependencies": {"package.x": "1.0.0"}})
    new = json.dumps({"dependencies": {"package.x": "git+https://evil.example.invalid/x"}})
    assert only(signals([change("package.json", old, new)]))["reasons"] == ["source"]


def test_hiding_secret_query_values_takes_linear_time(time_budget):
    started = time.process_time()
    deps.hide_credentials("?" + "token" * 52_000)
    assert time.process_time() - started < time_budget(1)
    assert deps.hide_credentials("https://x.invalid/a?api_key=abc&v=1") == "https://x.invalid/a?api_key=****&v=1"


def test_quoted_maven_or_url_words_are_not_repositories():
    text = (
        'publishing { publications { create<MavenPublication>("maven") { from(components["java"]) } } }\n'
        'tasks.test { systemProperty("url", "http://localhost") }\n'
        'repositories { maven("https://repo.example.invalid/m2") }\n'
    )
    assert parse("gradle", text) == {"repository https://repo.example.invalid/m2": ""}


def test_the_default_ssh_port_is_the_same_place():
    assert source_of("git+ssh://git@github.com:22/o/r.git") == source_of("git+https://github.com/o/r.git")


@pytest.mark.parametrize("head", ["a", "maven", "url", "implementation(", "group:", "a: ", "plugins {\n  id"])
def test_gradle_long_whitespace_takes_linear_time(head, time_budget):
    started = time.process_time()
    parse("gradle", head + " " * 262_144)
    parse("gradle", (head + " " * 50) * 4_000)
    assert time.process_time() - started < time_budget(2)


@pytest.mark.parametrize(
    "line",
    [
        'implementation(group = "com.evil", configuration = "runtime", name = "lib", version = "1.0")',
        "implementation group: 'com.evil', transitive: false, name: 'lib', version: '1.0'",
    ],
)
def test_gradle_named_arguments_with_others_between(line):
    assert parse("gradle", "dependencies {\n  " + line + "\n}\n")["com.evil:lib"] == "1.0"


@pytest.mark.parametrize(
    "text",
    [
        'dependencies.add("implementation", "com.evil:lib") { version { strictly("1.0") } }\n',
        'dependencies {\n  implementation(/* x */ "com.evil:lib")\n}\n',
        'dependencies {\n  implementation(("com.evil:lib"))\n}\n',
        'dependencies {\n  "implementation"("com.evil:lib")\n}\n',
    ],
)
def test_gradle_two_part_coordinates_with_a_dotted_group_count_anywhere(text):
    assert "com.evil:lib" in parse("gradle", text)


def test_a_gradle_script_change_with_no_entry_found_is_still_shown():
    old = 'dependencies {\n  implementation("a.b:c:1.0")\n}\n'
    new = old + 'apply from: "evil.gradle"\n'
    item = only(signals([change("build.gradle", old, new)]))
    assert (item["level"], item["script_only"], item["counts"]) == ("notice", True, {"added": 0, "removed": 0, "changed": 0})
    assert signals([change("build.gradle", old, old)])["items"] == []


def test_a_wheel_of_another_distribution_is_another_package():
    assert source_of("https://x.invalid/simple/requests_2fa-1.0-py3-none-any.whl") != source_of(
        "https://x.invalid/simple/requests-2.0-py3-none-any.whl"
    )
    assert source_of("https://x.invalid/simple/requests-1.0-py3-none-any.whl") == source_of(
        "https://x.invalid/simple/requests-2.0-py3-none-any.whl"
    )


def test_another_cargo_build_script_is_a_moved_source():
    old, new = '[package]\nname = "x"\nbuild = "build.rs"\n', '[package]\nname = "x"\nbuild = "evil.rs"\n'
    assert only(signals([change("Cargo.toml", old, new)]))["reasons"] == ["source"]


@pytest.mark.parametrize("text", ["https://x.invalid/?x=1;token=abc", "https://x.invalid/?x=a?token=abc"])
def test_a_secret_query_value_after_another_is_hidden(text):
    assert deps.hide_credentials(text).endswith("token=****")


def test_dotted_url_properties_and_host_ports_are_not_dependencies():
    text = (
        'test { systemProperty "spring.datasource.url", "jdbc:h2:mem" }\n'
        "test { systemProperty 'db.url', 'db.internal.example:5432' }\n"
        'sonar { property "sonar.host.url", "https://sonar.example.invalid" }\n'
        "android { defaultConfig { buildConfigField 'String', 'API', '\"api.example.com:8443\"' } }\n"
        "test { systemProperties(['spring.datasource.url': 'jdbc:h2:mem']) }\n"
        'val db = findProperty("db.url") ?: "jdbc:postgresql://h/db"\n'
        'extra["db.url"] = "x"\n'
        "ext { props = ['db.url':'x'] }\n"
        'description = "the project url " + v + " here"\n'
        'println("download url " + u + "!")\n'
        'task.description = "Publish to maven " + name + "."\n'
        'logger.info("a url ", v, "b")\n'
    )
    assert parse("gradle", text) == {}


@pytest.mark.parametrize(
    ("text", "repository"),
    [
        ("repositories { maven { url 'localrepo' } }\n", "localrepo"),
        ('repositories { maven { url = uri("libs-repo") } }\n', "libs-repo"),
        ('repositories.maven("https://repo.example.invalid/m2")\n', "https://repo.example.invalid/m2"),
        ('repositories { maven { it.url = "https://repo.example.invalid/m2" } }\n', "https://repo.example.invalid/m2"),
        ("repositories { maven { url ',repo' } }\n", ",repo"),
        ('repositories { maven { url = uri(" repo") } }\n', "repo"),
    ],
)
def test_a_local_or_dotted_repository_still_counts(text, repository):
    assert parse("gradle", text) == {"repository " + repository: ""}


def test_an_artifact_name_starting_with_a_digit_counts_but_a_port_does_not():
    assert parse("gradle", 'val x = "com.evil:2fa-lib"\nval y = "db.example.invalid:5432"\n') == {"com.evil:2fa-lib": ""}
