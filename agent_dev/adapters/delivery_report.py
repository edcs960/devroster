"""The 시험 실행·수용 기준 근거 결과서 of one handoff import, assembled from records (no AI).

It shows what the records prove and nothing more (domain/test_evidence.py): acceptance criteria
count as proven only when the re-evaluated traceability link is verified, a gate skipped for an
unchanged repository is not a passed test, and review decisions are a decision history, not
acceptance tests. Everything is read from the workspace DB in one transaction (read-only), then
registered secret values are removed before anything is rendered.
"""

from __future__ import annotations

import html
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agent_dev.adapters import traceability
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.workspace_locator import configuration_root, workspace_locations
from agent_dev.domain import test_evidence as te
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode

REPORT_KIND = "시험 실행·수용 기준 근거 결과서"
LEVEL_ORDER = ["unit", "integration", "system", "check", te.UNCLASSIFIED]
VERDICT_ORDER = ["passed", "failed", te.SKIPPED_SCOPE, "missing_required", "not_run", "unknown"]
LIMITS = [
    "인수시험 기록(절차·입력·기대 결과·실제 결과)은 DevRoster에 없습니다. 코드·화면 검토 결정은 검토 결정 이력으로만 싣고 인수시험 통과로 보지 않습니다.",
    "수용 기준별 실행 입증은 지금 pytest 시험 대상에만 자동으로 남습니다. 다른 도구의 검증 명령은 명령 단위 결과만 있습니다.",
    "검증 명령의 실행 시간(소요 시간)은 기록되지 않습니다.",
    "검토 결정의 작성자는 기록된 값이며 인증된 서명이 아닙니다.",
    "작업에 마지막으로 저장된 검증 실행을 싣습니다. 그 실행이 지금 세대(generation)의 결과인지는 기록으로 단정할 수 없습니다.",
]


def _collect(conn, imported):
    """Tasks of the import's plan with their snapshot, last run, results, publishes and decisions."""
    tasks = []
    for task in conn.execute(
        "SELECT id,title,state,generation,snapshot_id FROM tasks WHERE plan_id=? ORDER BY rowid",
        (imported.get("plan_id"),),
    ).fetchall():
        snapshot = (
            conn.execute("SELECT resolved_json FROM input_snapshots WHERE id=?", (task["snapshot_id"],)).fetchone()
            if task["snapshot_id"]
            else None
        )
        commands = (
            json.loads(snapshot["resolved_json"]).get("verification", {}).get("commands", []) if snapshot else None
        )
        # The same "last run" the traceability proof uses: insertion order, not the timestamp.
        run = conn.execute(
            "SELECT id,state,created_at FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
            (task["id"],),
        ).fetchone()
        results = (
            [dict(r) for r in conn.execute(
                "SELECT gate,passed,required,exit_code,evidence FROM verification_results WHERE run_id=? ORDER BY rowid",
                (run["id"],),
            ).fetchall()]
            if run
            else []
        )  # fmt: skip
        tasks.append(
            {
                "id": task["id"],
                "title": task["title"],
                "state": task["state"],
                "generation": task["generation"],
                "commands": commands,
                "run": dict(run) if run else None,
                "results": results,
                "publishes": [
                    dict(r) for r in conn.execute(
                        "SELECT repository,branch,commit_sha,pr_number,ci_state,merge_state FROM publish_records WHERE task_id=? ORDER BY rowid",
                        (task["id"],),
                    ).fetchall()
                ],
                "decisions": [
                    dict(r) for r in conn.execute(
                        "SELECT kind,decision,actor,created_at,evidence_digest FROM review_decisions WHERE task_id=? ORDER BY created_at,rowid",
                        (task["id"],),
                    ).fetchall()
                ],
            }
        )  # fmt: skip
    # The profile the handoff pinned (task definitions), not today's settings.
    profiles = set()
    for row in conn.execute("SELECT definition_json FROM tasks WHERE plan_id=?", (imported.get("plan_id"),)):
        scope = json.loads(row["definition_json"] or "{}").get("handoff_scope") or {}
        if scope.get("profile_version") is not None:
            profiles.add((scope["profile_version"], str(scope.get("profile_digest", ""))))
    return {"tasks": tasks, "profiles": [{"version": v, "digest": d} for v, d in sorted(profiles)]}


def _criterion_state(links):
    """One criterion from its test links: a single verified link proves it."""
    states = [link["state"] for link in links]
    for state in ("verified", "stale", "mapped"):
        if state in states:
            return state
    for state in ("historical", "retired", "unchanged_reference"):
        if state in states:
            return state
    return "missing"


def assemble(data, generated_at, version):
    """The report as plain data (pure: the same records give the same report)."""
    imported = data["import"]
    links = data["links"]
    requirements = []
    counts = dict.fromkeys(te.TRACE_VERDICTS, 0)
    for item in data["requirements"]:
        content = item["content"]
        acceptance = content.get("acceptance") or []
        ids = content.get("criteria_ids") or [f"{item['id']}:AC-{i + 1:02d}" for i in range(len(acceptance))]
        provenance = item.get("provenance") or {}
        mine = [link for link in links if link["requirement_id"] == item["id"]]
        criteria = []
        for index, criterion_id in enumerate(ids):
            tests = [link for link in mine if link["kind"] == "test" and criterion_id in link.get("criteria_ids", [])]
            state = provenance.get("state") if not provenance.get("current", True) else _criterion_state(tests)
            state = state or "missing"
            counts[state] = counts.get(state, 0) + 1
            criteria.append(
                {
                    "id": criterion_id,
                    "text": acceptance[index] if index < len(acceptance) else "",
                    "state": state,
                    "label": te.trace_verdict(state),
                    "proven": te.proven(state),
                    "tests": [
                        {"target": link["target_ref"], "state": link["state"], "label": te.trace_verdict(link["state"])}
                        for link in tests
                    ],
                }
            )
        requirements.append(
            {
                "id": item["id"],
                "title": content.get("title", ""),
                "current": provenance.get("current", True),
                "provenance": provenance.get("state", ""),
                "provenance_label": te.trace_verdict(provenance.get("state", "")),
                "criteria": criteria,
                "no_criteria": not ids,
                "other_links": [
                    {
                        "kind": link["kind"],
                        "target": link["target_ref"],
                        "state": link["state"],
                        "label": te.trace_verdict(link["state"]),
                    }
                    for link in mine
                    if not (link["kind"] == "test" and link.get("criteria_ids"))
                ],
            }
        )
    tasks, levels = [], {level: dict.fromkeys(VERDICT_ORDER, 0) for level in LEVEL_ORDER}
    extra = data["extra"] or []
    for task in extra.get("tasks", []) if isinstance(extra, dict) else extra:
        if task["commands"] is None:
            verdicts = None
        else:
            verdicts = te.gate_verdicts(task["commands"], task["results"])
            for gate in verdicts["tests"]:
                levels[gate["level"]][gate["verdict"]] += 1
                # Display text is fixed here: secret redaction later may rewrite any value.
                gate["level_label"] = te.LEVEL_LABELS[gate["level"]]
                gate["verdict_label"] = te.GATE_VERDICTS[gate["verdict"]]
            verdicts["other_rows"] = [
                [str(r.get("gate", "")), te.GATE_VERDICTS[te.gate_verdict(r)]]
                for r in verdicts["other"] + verdicts["internal"] + verdicts["hooks"]
            ]
        tasks.append(
            {
                "id": task["id"],
                "title": task["title"],
                "state": task["state"],
                "generation": task["generation"],
                "run": task["run"],
                "gates": verdicts,
                "publishes": task["publishes"],
                "decisions": te.decision_history(task["decisions"]),
            }
        )
    criteria_total = sum(len(r["criteria"]) for r in requirements)
    return {
        "kind": REPORT_KIND,
        "meta": {
            "import_id": imported["id"],
            "project_id": imported["project_id"],
            "studio_project": imported["source_studio_id"],
            "spec_digest": imported["spec_digest"],
            "mock_digest": imported["mock_digest"],
            "bundle_digest": imported.get("bundle_digest", ""),
            "profiles": extra.get("profiles", []) if isinstance(extra, dict) else [],
            "design_id": imported.get("design_id"),
            "plan_id": imported.get("plan_id"),
            "generated_at": generated_at,
            "devroster_version": version,
        },
        "summary": {
            "requirements": len(requirements),
            "criteria": criteria_total,
            "proven": counts.get("verified", 0),
            "states": {k: v for k, v in counts.items() if v},
            "tasks": len(tasks),
            "levels": {level: {k: v for k, v in row.items() if v} for level, row in levels.items() if any(row.values())},
            "level_rows": [
                [te.LEVEL_LABELS[level], *[str(levels[level][v]) for v in VERDICT_ORDER]]
                for level in LEVEL_ORDER
                if any(levels[level].values())
            ],
            "state_rows": [[te.trace_verdict(k), str(v)] for k, v in counts.items() if v],
        },
        "requirements": requirements,
        "tasks": tasks,
        "limits": LIMITS,
    }


def build(root, import_id, clock=time.time):
    """Read one import's records (read-only) and return the report with secrets removed."""
    root = configuration_root(Path(root))
    return redact(read(root, import_id, clock), registered_secrets(root))


def read(root, import_id, clock=time.time):
    """The report before masking: only for callers that mask everything they write themselves."""
    from agent_dev import __version__

    root = configuration_root(Path(root))
    path = workspace_locations(root).state_db
    if not path.is_file():
        raise DomainError(ErrorCode.INVALID_INPUT, "이 작업 공간에 개발 기록이 없습니다.")
    db = Database(path, read_only=True)
    data = traceability.evaluated_import(db, import_id, _collect)
    return assemble(data, clock(), __version__)


def _when(value):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value)) if isinstance(value, (int, float)) else "-"


def _lines(report) -> Iterator[tuple[str, Any]]:
    """The report as (kind, payload) blocks shared by the Markdown and HTML renderers."""
    meta, summary = report["meta"], report["summary"]
    yield "h1", report["kind"]
    yield "table", (
        ["항목", "값"],
        [
            ["인계", meta["import_id"]], ["프로젝트", meta["project_id"]], ["기획 프로젝트", meta["studio_project"]],
            ["명세 해시", meta["spec_digest"]], ["목업 해시", meta["mock_digest"]],
            ["설계·계획", f"{meta['design_id'] or '-'} · {meta['plan_id'] or '-'}"],
            ["인계 프로필", ", ".join(f"v{p['version']} {p['digest'][:12]}" for p in meta.get("profiles", [])) or "-"],
            ["만든 시각", _when(meta["generated_at"])], ["DevRoster", meta["devroster_version"]],
        ],
    )  # fmt: skip
    yield "h2", "요약"
    yield "table", (
        ["항목", "값"],
        [
            ["요구사항", str(summary["requirements"])],
            ["수용 기준", str(summary["criteria"])],
            ["실행으로 입증된 수용 기준", str(summary["proven"])],
            *summary["state_rows"],
            ["작업", str(summary["tasks"])],
        ],
    )
    yield "h2", "시험 단계별 검증 명령 결과"
    yield "p", "검증 명령 수를 셉니다(시험 사례 수가 아님). '검사'와 '미분류'는 시험 단계와 따로 봅니다."
    yield "table", (
        ["단계", *[te.GATE_VERDICTS[v] for v in VERDICT_ORDER]],
        summary["level_rows"],
    )
    yield "h2", "요구사항·수용 기준별 근거"
    for requirement in report["requirements"]:
        title = f"{requirement['id']} {requirement['title']}"
        if not requirement["current"]:
            title += f" ({requirement['provenance_label']})"
        yield "h3", title
        if requirement["no_criteria"]:
            yield "p", "수용 기준이 없는 요구사항입니다."
        else:
            yield "table", (
                ["수용 기준", "내용", "판정", "연결된 시험"],
                [
                    [c["id"], c["text"], c["label"], ", ".join(f"{t['target']} ({t['label']})" for t in c["tests"]) or "-"]
                    for c in requirement["criteria"]
                ],
            )
        if requirement["other_links"]:
            yield "table", (
                ["기타 근거", "대상", "상태"],
                [[link["kind"], link["target"], link["label"]] for link in requirement["other_links"]],
            )
    yield "h2", "작업별 검증 실행"
    for task in report["tasks"]:
        yield "h3", f"{task['id']} {task['title']}"
        run = task["run"]
        yield "p", (
            f"작업 상태 {task['state']} · 세대 {task['generation']} · "
            + (f"마지막 검증 실행 {run['state']} ({_when(run['created_at'])})" if run else "검증 실행 기록 없음")
        )
        if task["gates"] is None:
            yield "p", "승인 스냅샷이 없어 검증 명령과 시험 단계를 확정할 수 없습니다."
        else:
            yield "table", (
                ["검증 명령", "단계", "필수", "결과", "종료 코드"],
                [
                    [g["name"], g["level_label"], "예" if g["required"] else "아니오", g["verdict_label"],
                     "-" if g["exit_code"] is None else str(g["exit_code"])]
                    for g in task["gates"]["tests"]
                ],
            )  # fmt: skip
            if task["gates"]["other_rows"]:
                yield "table", (["기타 검증 결과", "결과"], task["gates"]["other_rows"])
        if task["publishes"]:
            yield "table", (
                ["저장소", "브랜치", "커밋", "PR", "CI", "병합 상태"],
                [[p["repository"], p["branch"], p["commit_sha"] or "-", p["pr_number"] or "-", p["ci_state"], p["merge_state"]]
                 for p in task["publishes"]],
            )  # fmt: skip
        if task["decisions"]:
            yield "p", "검토 결정 이력(인수시험 결과가 아님)"
            yield "table", (
                ["종류", "결정", "기록된 작성자", "시각"],
                [[d["kind"], d["decision"], d["actor"], _when(d["at"])] for d in task["decisions"]],
            )
    yield "h2", "확인하지 못한 것과 한계"
    yield "ul", report["limits"]


_MARKDOWN = str.maketrans({c: "\\" + c for c in "\\`*_[]{}()#+!|~>"})


def _md_text(value):
    """Plain text in Markdown: one line, markup characters escaped, HTML tags shown as text."""
    text = " ".join(str(value).split())
    return text.translate(_MARKDOWN).replace("<", "&lt;")


def render_markdown(report) -> str:
    out = []
    for kind, payload in _lines(report):
        if kind in {"h1", "h2", "h3"}:
            out.append("#" * int(kind[1]) + " " + _md_text(payload) + "\n")
        elif kind == "p":
            out.append(_md_text(payload) + "\n")
        elif kind == "ul":
            out.append("\n".join("- " + _md_text(item) for item in payload) + "\n")
        else:
            head, rows = payload
            out.append("| " + " | ".join(map(_md_text, head)) + " |")
            out.append("|" + "---|" * len(head))
            out.extend("| " + " | ".join(map(_md_text, row)) + " |" for row in rows)
            out.append("")
    return "\n".join(out)


STYLE = (
    "body{font-family:-apple-system,'Segoe UI','Apple SD Gothic Neo','Malgun Gothic',sans-serif;"
    "margin:32px;color:#1f2933;line-height:1.5}table{border-collapse:collapse;width:100%;margin:8px 0 16px}"
    "th,td{border:1px solid #c5ccd3;padding:4px 8px;text-align:left;vertical-align:top;font-size:13px}"
    "th{background:#eef1f4}h1{font-size:22px}h2{font-size:18px;margin-top:28px}h3{font-size:15px}"
    "@media print{body{margin:12mm}h2{break-after:avoid}tr{break-inside:avoid}}"
)


def render_html(report) -> str:
    """A standalone, printable document: every value escaped, no scripts, no external resources."""
    esc = html.escape
    out = ['<!doctype html><html lang="ko"><meta charset="utf-8">',
           f"<title>{esc(report['kind'])}</title><style>{STYLE}</style><body>"]  # fmt: skip
    for kind, payload in _lines(report):
        if kind in {"h1", "h2", "h3", "p"}:
            out.append(f"<{kind}>{esc(payload)}</{kind}>")
        elif kind == "ul":
            out.append("<ul>" + "".join(f"<li>{esc(item)}</li>" for item in payload) + "</ul>")
        else:
            head, rows = payload
            out.append(
                "<table><thead><tr>" + "".join(f"<th>{esc(str(h))}</th>" for h in head) + "</tr></thead><tbody>"
                + "".join("<tr>" + "".join(f"<td>{esc(str(c))}</td>" for c in row) + "</tr>" for row in rows)
                + "</tbody></table>"
            )
    out.append("</body></html>")
    return "\n".join(out)
