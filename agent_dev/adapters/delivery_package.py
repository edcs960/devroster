"""The delivery ZIP of one handoff (T-13): chosen spec documents, delivery drafts and the test report.

A new download, separate from Studio's handoff ZIP. Each source is read once and on its own: the
workspace records (handoff, the profile it pinned, the test report) in one read-only transaction,
the Studio DB (the spec revision the handoff was made from, the current drafts) in another. The
report also reads sources, Git and files as of its own time. The index and manifest say when each
source was read; the package is not one atomic snapshot of all of them.

Paths come from the fixed catalogues only. Every text is masked with the registered secret values,
and nothing is written when one of those values cannot be read.
"""

from __future__ import annotations

import hashlib
import io
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from agent_dev.adapters import delivery_report
from agent_dev.adapters.deliverable_drafts import package_sources, redaction_values
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.adapters.workspace_locator import configuration_root
from agent_dev.domain import deliverables as rules
from agent_dev.domain import markdown_print
from agent_dev.domain.content import redact
from agent_dev.domain.studio import DOCUMENTS, StudioError, serialize

FORMAT = "devroster-delivery-package"
REPORT = "report"
REPORT_FILE = "시험실행수용기준근거결과서"
MAX_ITEMS = len(DOCUMENTS) + len(rules.NAMES) + 1
DRAFT_BANNER = "초안 — 확정하지 않은 문서입니다"


def items_of(text):
    """``spec:<name>``, ``draft:<name>`` and ``report``, comma separated, from the catalogues only."""
    if not isinstance(text, str):
        raise StudioError("내려받을 문서를 골라주세요.")
    chosen = []
    for item in (part.strip() for part in text.split(",")):
        if not item or item in chosen:
            continue
        kind, _, name = item.partition(":")
        if not (
            item == REPORT
            or kind == "spec" and name in DOCUMENTS
            or kind == "draft" and name in rules.NAMES
        ):
            raise StudioError("내려받을 문서 목록을 확인해주세요.")
        chosen.append(item)
    if not chosen or len(chosen) > MAX_ITEMS:
        raise StudioError("내려받을 문서를 골라주세요.")
    return chosen


def _when(value):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value)) if isinstance(value, (int, float)) else "-"


def _cell(value):
    text = " ".join(str(value).split()) or "-"
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;")


def _draft_markdown(name, row):
    if row["state"] == "confirmed":
        head = f"> 확정 r{row['revision']} · 확정: {row['confirmed_by'] or '-'} · {_when(row['confirmed_at'])}"
    else:
        head = f"> {DRAFT_BANNER} (r{row['revision']}, {_when(row['created'])} 저장)"
    text = f"# {name}\n\n{head}\n\n{row['content'].rstrip()}\n"
    if row["checks"]:
        text += "\n## 확인 필요\n\n" + "\n".join("- " + " ".join(c.split()) for c in row["checks"]) + "\n"
    return text


def build(root, import_id, items, with_html=True, clock=time.time):
    """The ZIP bytes and a download file name."""
    root = configuration_root(Path(root))
    chosen = items_of(items)
    secrets = redaction_values(root)  # 409 when a registered value cannot be read.
    # Read unmasked only so the handoff ids find the Studio rows. Every value is masked as data
    # before anything is rendered: masking rendered HTML or JSON would miss escaped forms.
    raw = delivery_report.read(root, import_id, clock)
    imported = {
        "id": raw["meta"]["import_id"],
        "source_studio_id": raw["meta"]["studio_project"],
        "spec_digest": raw["meta"]["spec_digest"],
    }
    names = [item.split(":", 1)[1] for item in chosen if item.startswith("draft:")]
    spec, drafts, studio_read_at = package_sources(root, imported, names)
    missing = [name for name in names if name not in drafts]
    if missing:
        raise StudioError("초안이 아직 없는 문서는 내려받을 수 없습니다: " + ", ".join(missing), 409)
    report = redact(raw, secrets)
    meta = report["meta"]
    spec = dict(spec, payload=redact(spec["payload"], secrets), digest=redact(spec["digest"], secrets))
    drafts = {name: redact(row, secrets) for name, row in drafts.items()}
    payload = spec["payload"]
    skipped = set(payload.get("skipped_documents") or [])
    failed = set(payload.get("failed_documents") or [])

    files = []  # (path, text, entry)

    def add(path, text, entry, html):
        files.append((path + ".md", text, dict(entry, format="markdown")))
        if with_html:
            files.append((path + ".html", html, dict(entry, format="html")))

    for item in chosen:
        if item == REPORT:
            add(
                "reports/" + REPORT_FILE,
                delivery_report.render_markdown(report),
                {"kind": "report", "name": report["kind"], "revision": None, "state": "기록에서 조립",
                 "source_digest": "", "read_at": meta["generated_at"]},
                delivery_report.render_html(report),
            )  # fmt: skip
        elif item.startswith("spec:"):
            name = item[5:]
            state = "작성하지 않음" if name in skipped else "생성 실패" if name in failed else "인계 명세"
            body = str((payload.get("documents") or {}).get(name) or "")
            text = f"# {name}\n\n" + (f"> {state} 자리 문서입니다.\n\n" if state != "인계 명세" else "") + body.rstrip() + "\n"
            add(
                "documents/" + name,
                text,
                {"kind": "spec", "name": name, "revision": spec["revision"], "state": state,
                 "source_digest": spec["digest"], "read_at": studio_read_at},
                markdown_print.document(name, text, banner=state + " 자리 문서" if state != "인계 명세" else ""),
            )  # fmt: skip
        else:
            name = item[6:]
            row = drafts[name]
            text = _draft_markdown(name, row)
            draft = row["state"] != "confirmed"
            add(
                "deliverables/" + name,
                text,
                {"kind": "deliverable", "name": name, "revision": row["revision"],
                 "state": "초안" if draft else "확정", "source_digest": row["digest"],
                 "confirmed_by": row["confirmed_by"], "confirmed_at": row["confirmed_at"], "read_at": studio_read_at},
                markdown_print.document(name, text, banner=DRAFT_BANNER if draft else ""),
            )  # fmt: skip

    output = io.BytesIO()
    stamp = time.localtime(clock())[:6]
    listed = []
    with ZipFile(output, "w", ZIP_DEFLATED) as zipped:

        def write(path, data):
            info = ZipInfo(path, date_time=stamp)
            info.compress_type = ZIP_DEFLATED
            zipped.writestr(info, data)

        for path, text, entry in files:
            data = text.encode("utf-8")  # Built from masked data only.
            write(path, data)
            listed.append(dict(entry, path=path, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data)))
        baseline = {
            "import_id": meta["import_id"],
            "project_id": meta["project_id"],
            "studio_project": meta["studio_project"],
            "spec_revision": spec["revision"],
            "spec_digest": meta["spec_digest"],
            "mock_digest": meta["mock_digest"],
            "bundle_digest": meta.get("bundle_digest", ""),
            "profiles": meta.get("profiles", []),
            "plan_id": meta.get("plan_id"),
            "devroster_version": meta["devroster_version"],
        }
        sources = [
            {"source": "개발 기록(인계·근거·검증·게시)", "read_at": meta["generated_at"],
             "note": "한 번의 읽기. 소스·Git·검증 파일은 결과서를 만들 때 읽은 상태"},
            {"source": "Studio(인계 명세·납품 문서 초안)", "read_at": studio_read_at, "note": "한 번의 읽기"},
        ]  # fmt: skip
        manifest = {"format": FORMAT, "version": 1, "baseline": baseline, "sources": sources, "files": listed}
        write("manifest.json", serialize(manifest).encode("utf-8"))
        write("index.md", _index(baseline, sources, listed).encode("utf-8"))
    # No record value in the name: it travels in a response header and in the file system.
    return output.getvalue(), "deliverables-" + time.strftime("%Y%m%d-%H%M", time.localtime(clock())) + ".zip"


def _index(baseline, sources, listed):
    profiles = ", ".join(f"v{p['version']} {p['digest'][:12]}" for p in baseline["profiles"]) or "-"
    lines = [
        "# 납품 문서 묶음",
        "",
        "DevRoster가 인계 하나를 기준으로 모은 문서입니다. **초안**으로 표시된 문서는 아직 확정하지 않았습니다.",
        "",
        "## 기준",
        "",
        "| 항목 | 값 |",
        "|---|---|",
        f"| 인계 | {_cell(baseline['import_id'])} |",
        f"| 프로젝트 | {_cell(baseline['project_id'])} |",
        f"| 기획 프로젝트 | {_cell(baseline['studio_project'])} |",
        f"| 인계 명세 | r{baseline['spec_revision']} · {_cell(baseline['spec_digest'])} |",
        f"| 목업 해시 | {_cell(baseline['mock_digest'])} |",
        f"| 인계 묶음 해시 | {_cell(baseline['bundle_digest'])} |",
        f"| 인계 프로필 | {_cell(profiles)} |",
        f"| DevRoster | {_cell(baseline['devroster_version'])} |",
        "",
        "## 읽은 출처와 시각",
        "",
        "출처마다 따로 읽었습니다. 묶음 전체가 한 시점의 기록은 아닙니다.",
        "",
        "| 출처 | 읽은 시각 | 비고 |",
        "|---|---|---|",
        *[f"| {_cell(s['source'])} | {_when(s['read_at'])} | {_cell(s['note'])} |" for s in sources],
        "",
        "## 파일",
        "",
        "원본 해시는 저장된 버전의 해시, 파일 해시는 이 묶음에 들어간 파일 바이트의 SHA-256입니다.",
        "",
        "| 파일 | 문서 | 버전 | 상태 | 원본 해시 | 파일 해시 |",
        "|---|---|---|---|---|---|",
    ]
    for entry in listed:
        state = "**초안**" if entry["state"] == "초안" else _cell(entry["state"])
        revision = f"r{entry['revision']}" if entry["revision"] is not None else "-"
        lines.append(
            f"| {_cell(entry['path'])} | {_cell(entry['name'])} | {revision} | {state} | "
            f"{_cell(entry['source_digest'][:16] or '-')} | {entry['sha256'][:16]} |"
        )
    return "\n".join(lines) + "\n"


def describe(root, import_id):
    """What the page lists for one handoff: spec documents with their state (no text) and the report summary."""
    root = configuration_root(Path(root))
    report = delivery_report.read(root, import_id)  # Ids unmasked for the lookup; no text is returned.
    meta = report["meta"]
    imported = {"id": meta["import_id"], "source_studio_id": meta["studio_project"], "spec_digest": meta["spec_digest"]}
    try:
        spec, _drafts, _read = package_sources(root, imported, [])
    except StudioError as exc:
        spec, problem = None, str(exc)
    else:
        problem = ""
    documents = []
    if spec:
        payload = spec["payload"]
        skipped = set(payload.get("skipped_documents") or [])
        failed = set(payload.get("failed_documents") or [])
        for name in DOCUMENTS:
            text = (payload.get("documents") or {}).get(name)
            documents.append(
                {
                    "name": name,
                    "state": "skipped" if name in skipped else "failed" if name in failed else "written" if text else "empty",
                    "characters": len(text) if isinstance(text, str) else 0,
                }
            )
    summary = report["summary"]
    return redact({
        "spec_revision": spec["revision"] if spec else None,
        "spec_problem": problem,
        "documents": documents,
        "report": {
            "generated_at": meta["generated_at"],
            "requirements": summary["requirements"],
            "criteria": summary["criteria"],
            "proven": summary["proven"],
            "tasks": summary["tasks"],
            "level_rows": summary["level_rows"],
            "state_rows": summary["state_rows"],
        },
    }, registered_secrets(root))

