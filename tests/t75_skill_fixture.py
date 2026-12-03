"""Shared setup for the T-75 old-snapshot fixture: project skills with references and scripts."""

import hashlib
import json
import re
from itertools import pairwise

NODES = ("planner", "architect", "developer", "qa", "reviewer")


def graph():
    nodes = [
        {"id": "planner", "kind": "role", "role_id": "planner", "session": "analysis"},
        {"id": "architect", "kind": "role", "role_id": "architect", "session": "analysis"},
        {"id": "developer", "kind": "role", "role_id": "developer"},
        {"id": "qa", "kind": "role", "role_id": "qa"},
        {"id": "reviewer", "kind": "role", "role_id": "reviewer"},
    ]
    return {"schema_version": 1, "id": "skills", "name": "Skills", "nodes": nodes,
            "edges": [{"from": a["id"], "to": b["id"]} for a, b in pairwise(nodes)]}  # fmt: skip


def skill(root, name, description, roles="", body="", references=(), scripts=False):
    folder = root / ".ai" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    head = f"---\nname: {name}\ndescription: {description}\n" + (f"roles: [{roles}]\n" if roles else "") + "---\n\n"
    (folder / "SKILL.md").write_text(head + f"# {name}\n\n{body}\n", encoding="utf-8")
    for relative, text in references:
        path = folder / "references" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if scripts:
        (folder / "scripts").mkdir(exist_ok=True)
        (folder / "scripts" / "run.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    return folder


def write_skills(root):
    skill(root, "api-style", "API 설계 규칙", "architect, developer", "엔드포인트는 복수형. 자세한 것은 references/naming.md",
          references=[("naming.md", "# 이름 규칙\n복수형 명사를 쓴다.\n"), ("errors.txt", "오류 코드는 4자리.\n")], scripts=True)  # fmt: skip
    big = "가" * 10000  # 30,000 bytes: two of these pass the 48 KiB budget, so the second body is omitted
    skill(root, "big-one", "큰 본문 1", "", big)
    skill(root, "big-two", "큰 본문 2", "", big)
    skill(root, "qa-only", "QA 점검표", "qa", "점검표 1줄")


def normalized(text, tmp_path):
    text = text.replace(str(tmp_path), "<TMP>")
    return re.sub(r'("(?:snapshot_digest|base_commit)": ")[0-9a-f]{40,64}"', r'\1<V>"', text)


def prompts(runtime):
    from agent_dev.domain import session_output

    out = {node: runtime.artifacts.context("DAG", node) for node in NODES}
    out["session:analysis"] = runtime.artifacts.session_context("DAG", "analysis", ["planner", "architect"])
    for key in list(out):
        out["resumed:" + key] = session_output.resumed_context(out[key])
    return out


def hashes(runtime, tmp_path):
    return {k: hashlib.sha256(normalized(v, tmp_path).encode()).hexdigest() for k, v in prompts(runtime).items()}


def dump(value):
    return json.dumps(value, indent=1, sort_keys=True) + "\n"
