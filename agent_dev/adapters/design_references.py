"""Read-only design bundles shared by Studio and workflow snapshots."""

import json
import time
from pathlib import Path

from agent_dev.adapters.integrations import Integrations
from agent_dev.adapters.project_setup import atomic_json
from agent_dev.domain.content import canonical, digest, redact
from agent_dev.domain.design_reference import (
    APPROVAL_ASSET_TOTAL,
    APPROVAL_POLICY,
    MAX_APPROVALS,
    approval_ids,
    extract_assets,
    figma_locator,
    screen_key,
    screen_links,
    stable,
    stitch_locator,
)
from agent_dev.domain.errors import DomainError, ErrorCode


class DesignReferences:
    def __init__(self, root, *, integrations=None):
        self.integrations = integrations or Integrations(root)
        self.root = self.integrations.root
        from agent_dev.adapters.workspace import configuration_root
        from agent_dev.adapters.workspace_locator import workspace_locations

        cache = workspace_locations(configuration_root(Path(self.root))).cache_root
        self.cache = cache
        self.directory = cache / "design-references"
        self.approvals = cache / "design-approvals"

    def _safe(self):
        if self.directory.is_symlink() or self.directory.parent.is_symlink():
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                "화면 참고 자료 폴더에 심볼릭 링크를 사용할 수 없습니다.",
            )

    def list(self):
        self._safe()
        if not self.directory.exists():
            return []
        return [self.get(path.stem) for path in sorted(self.directory.glob("*.json"))[:100]]

    def get(self, key):
        self._safe()
        if (
            not isinstance(key, str)
            or len(key) != 64
            or any(c not in "0123456789abcdef" for c in key)
        ):
            raise DomainError(ErrorCode.INVALID_INPUT, "참고 자료 ID를 확인해주세요.")
        path = self.directory / (key + ".json")
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 100_000:
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "참고 자료 캐시가 없습니다. 연결을 다시 검사해주세요.",
            )
        row = json.loads(path.read_text(encoding="utf-8"))
        if digest({k: v for k, v in row.items() if k != "id"}) != key:
            raise DomainError(ErrorCode.POLICY_VIOLATION, "참고 자료의 내용이 변경되었습니다.")
        return row

    def inspect(self, connection_id, locator):
        row = self.integrations.show(connection_id)
        if row["provider"] == "figma":
            location = figma_locator(locator)
            if row["transport"] == "api":
                operation, arguments = next(iter(row["operations"])), {}
            else:
                operation, arguments = (
                    "get_metadata",
                    {"fileKey": location["file_key"], "nodeId": location["node_id"] or "0:1"},
                )
            bundle = self.integrations.call(
                connection_id, operation, arguments, scope=location["file_key"]
            )
        elif row["provider"] == "stitch":
            if not isinstance(locator, dict):
                raise DomainError(ErrorCode.INVALID_INPUT, "Stitch 프로젝트/화면을 선택해주세요.")
            location = stitch_locator(locator.get("project_id", ""), locator.get("screen_id", ""))
            name = "projects/" + location["project_id"]
            if location["screen_id"]:
                name += "/screens/" + location["screen_id"]
            bundle = self.integrations.call(
                connection_id,
                "get_screen" if location["screen_id"] else "get_project",
                {"name": name},
                scope=location["project_id"],
            )
        else:
            raise DomainError(ErrorCode.INVALID_INPUT, "Stitch 또는 Figma 연결을 선택해주세요.")
        result = {
            "connection_id": connection_id,
            "locator": location,
            "source_digest": bundle["digest"],
            "fetched_at": bundle["fetched_at"],
            "trust": "untrusted_data",
            "content": bundle["content"],
            "truncated": bundle["truncated"],
            "policy": "참고 자료. 요구사항과 기존 디자인 시스템을 우선하며 원본을 수정하지 않습니다.",
        }
        result["id"] = digest(result)
        self._safe()
        atomic_json(self.directory / (result["id"] + ".json"), result)
        return result

    def bundle(self, ids):
        if not isinstance(ids, list) or len(ids) > 20:
            raise DomainError(ErrorCode.INVALID_INPUT, "참고 자료는 20개 이하로 선택해주세요.")
        rows = [self.get(key) for key in ids]
        total = 0
        for row in rows:
            available = max(0, 20_000 - total)
            encoded = canonical(row["content"])
            row["content"] = encoded[:available]
            row["truncated"] = row["truncated"] or len(encoded) > available
            total += len(row["content"])
        return rows

    def attach(self, studio_store, project_id, expected_version, ids):
        rows = self.bundle(ids)
        with studio_store.transaction() as db:
            studio_store.project(db, project_id, expected_version)
            studio_store.bump(
                db, project_id, "design.references", {"references": rows, "updated_at": time.time()}
            )
        return studio_store.detail(project_id)

    @staticmethod
    def attach_target(studio_store, project_id):
        """A planning project's version and the references attached now, read in one snapshot
        so the page can show exactly what an attach with that version replaces (T-24 U10)."""
        import contextlib

        with contextlib.closing(studio_store.connect()) as db:
            db.execute("BEGIN")
            project = studio_store.project(db, project_id, idle=False)
            row = db.execute(
                "SELECT payload FROM events WHERE project_id=? AND kind='design.references' "
                "ORDER BY id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            db.rollback()
        rows = json.loads(row["payload"])["references"] if row else []
        return {
            "project_id": project["id"],
            "title": project.get("title", ""),
            "version": project["version"],
            "references": [r.get("id") for r in rows if isinstance(r, dict)],
        }

    def profile_target(self, definitions):
        """The project version an apply-profile must name and the profile's current references,
        read in one statement like ``approved`` (T-24 U10)."""
        service = self._profile_service(definitions)
        found = service.store.db.rows(
            "SELECT p.version AS project_version, v.content_json "
            "FROM projects p JOIN project_profile_versions v ON v.project_id=p.id "
            "WHERE p.id=? ORDER BY v.version DESC LIMIT 1",
            (self.integrations.project,),
        )
        if not found:
            return None
        references = json.loads(found[0]["content_json"]).get("design_references", [])
        return {
            "project_id": self.integrations.project,
            "project_version": found[0]["project_version"],
            "design_references": references if isinstance(references, list) else [],
        }

    def apply_profile(self, ids, expected_version, definitions):
        """Store ``ids`` in the project profile. ``definitions(config_root)`` gives the workflow
        definitions (workflow_services.definitions); the runtime it builds imports this module."""
        self.bundle(ids)
        service = definitions(self.integrations.store.config)
        profile = service._profile(self.integrations.project)
        profile["design_references"] = ids
        return {
            "profile_version": service.store.revise_profile(
                self.integrations.project, profile, expected_version
            )
        }

    @staticmethod
    def studio_bundle(store, project_id):
        import contextlib

        with contextlib.closing(store.connect()) as db:
            row = db.execute(
                "SELECT payload FROM events WHERE project_id=? AND kind='design.references' ORDER BY id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return json.loads(row["payload"])["references"] if row else []

    # --- Approved designs (T-28 1/3) -------------------------------------------------------

    APPROVAL_LIMIT = 1_000_000

    def _approvals_safe(self):
        if self.cache.is_symlink() or self.approvals.is_symlink():
            raise DomainError(
                ErrorCode.POLICY_VIOLATION, "확정 디자인 폴더에 심볼릭 링크를 사용할 수 없습니다."
            )

    @staticmethod
    def _calls(row, locator):
        """Reads that make an approval: (operation, arguments, scope, structure?)."""
        if row["provider"] == "figma":
            node = locator.get("node_id", "")
            if not node:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    "확정할 Figma 자료는 프레임 링크(node-id)로 가져와야 합니다.",
                )
            key = locator["file_key"]
            if row["transport"] == "api":
                return [
                    ("get_nodes", {"ids": [node]}, key, True),
                    ("get_images", {"ids": [node], "format": "png", "scale": 2}, key, False),
                ]
            arguments = {"fileKey": key, "nodeId": node}
            return [
                ("get_design_context", arguments, key, True),
                ("get_variable_defs", arguments, key, True),
                ("get_screenshot", arguments, key, False),
            ]
        if not locator.get("screen_id"):
            raise DomainError(
                ErrorCode.INVALID_INPUT, "확정할 Stitch 자료는 화면 ID까지 지정해 가져와야 합니다."
            )
        name = "projects/" + locator["project_id"] + "/screens/" + locator["screen_id"]
        return [("get_screen", {"name": name}, locator["project_id"], True)]

    def _read(self, row, calls):
        """Run ``calls`` [(operation, arguments, scope, structure?)]. Each structure read is
        hashed in full (normalised, before any size cut) for change detection."""
        structure, found = {}, []
        for operation, arguments, scope, is_structure in calls:
            if operation not in row["operations"]:
                continue  # optional reads the connection does not grant
            full = {}

            def extract(content, operation=operation, full=full):
                safe, assets = extract_assets(row["provider"], operation, content)
                full["digest"] = digest(stable(safe))
                return safe, assets

            bundle = self.integrations.call(
                row["id"], operation, arguments, scope=scope, extract=extract, limit=300_000
            )
            structure[operation] = {
                "digest": bundle["digest"],
                "content": bundle["content"],
                "truncated": bundle["truncated"],
                "structure": is_structure,
                "stable_digest": full["digest"],
                "call": {"arguments": arguments, "scope": scope},
            }
            found += [dict(item, operation=operation) for item in bundle["extracted"]]
        if not any(entry["structure"] for entry in structure.values()):
            raise DomainError(
                ErrorCode.CAPABILITY_UNAVAILABLE, "이 연결로는 디자인 구조를 읽을 수 없습니다."
            )
        return structure, found

    @staticmethod
    def content_digest(structure):
        return digest(
            {op: entry["stable_digest"] for op, entry in structure.items() if entry["structure"]}
        )

    def _assets(self, provider, found, masks):
        from agent_dev.adapters import design_assets

        assets, warnings, total = [], [], 0
        for item in found:
            try:
                if "data" in item:
                    data, host = item["data"], ""
                else:
                    data, host = design_assets.fetch(provider, item["url"], item["kind"])
                if total + len(data) > APPROVAL_ASSET_TOTAL:
                    raise DomainError(ErrorCode.INVALID_INPUT, "디자인 자산 합계가 한도를 넘었습니다.")
                asset = design_assets.save(
                    self.cache, data, item["kind"], masks=masks, source_host=host or ""
                )
                total += asset["bytes"]
                assets.append(dict(asset, operation=item["operation"]))
            except DomainError as error:
                warnings.append(
                    {"operation": item["operation"], "kind": item["kind"], "message": str(error)}
                )
        return assets, warnings

    def approval(self, key):
        return read_approval(self.cache, key)

    @staticmethod
    def summary(record):
        return {
            key: record[key]
            for key in (
                "id",
                "reference_id",
                "provider",
                "locator",
                "screens",
                "note",
                "content_digest",
                "assets",
                "warnings",
                "approved_at",
            )
        }

    def _profile_service(self, definitions):
        return definitions(self.integrations.store.config)

    def approved(self, definitions):
        """Summaries of the project's approved designs (at most 50) with the project and profile
        versions, all read in one statement (one consistent database snapshot)."""
        service = self._profile_service(definitions)
        found = service.store.db.rows(
            "SELECT p.version AS project_version, v.version AS profile_version, v.content_json "
            "FROM projects p JOIN project_profile_versions v ON v.project_id=p.id "
            "WHERE p.id=? ORDER BY v.version DESC LIMIT 1",
            (self.integrations.project,),
        )
        if not found:
            raise DomainError(ErrorCode.INVALID_INPUT, "Unknown project.")
        rows = []
        for key in json.loads(found[0]["content_json"]).get("approved_designs", [])[:MAX_APPROVALS]:
            try:
                rows.append(self.summary(self.approval(key)))
            except DomainError as error:
                rows.append({"id": key, "error": str(error)})
        return {
            "approved": rows,
            "project_version": found[0]["project_version"],
            "profile_version": found[0]["profile_version"],
        }

    def approve(self, reference_id, screens, note, expected_version, definitions):
        """Freeze a saved reference as an approved design linked to screens (D-26 ①)."""
        from agent_dev.adapters.secrets import require_readable

        reference = self.get(reference_id)
        links = screen_links(screens)
        if not isinstance(note, str) or len(note) > 500:
            raise DomainError(ErrorCode.INVALID_INPUT, "메모는 500자 이하로 입력해주세요.")
        row = self.integrations.show(reference["connection_id"])
        masks = require_readable(self.integrations.store.config)
        structure, found = self._read(row, self._calls(row, reference["locator"]))
        assets, warnings = self._assets(row["provider"], found, masks)
        record = {
            "reference_id": reference_id,
            "connection_id": row["id"],
            "provider": row["provider"],
            "locator": reference["locator"],
            "screens": links,
            "note": redact(note, masks),
            "source_digest": reference["source_digest"],
            "content_digest": self.content_digest(structure),
            "structure": structure,
            "assets": assets,
            "warnings": warnings,
            "approved_at": time.time(),
            "trust": "untrusted_data",
            "policy": APPROVAL_POLICY,
        }
        record["id"] = digest(record)
        if len(canonical(record).encode()) > self.APPROVAL_LIMIT:
            raise DomainError(ErrorCode.INVALID_INPUT, "확정 디자인 자료가 너무 큽니다.")
        self._approvals_safe()
        atomic_json(self.approvals / (record["id"] + ".json"), record)
        new_keys = {screen_key(link) for link in links}

        def change(profile):
            current = approval_ids(profile.get("approved_designs", []))
            taken = {}
            for key in current:
                for link in self.approval(key)["screens"]:
                    taken[screen_key(link)] = key
            clash = sorted(k for k in new_keys if k in taken)
            if clash:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    "이미 다른 확정 디자인과 연결된 화면이 있습니다: "
                    + ", ".join(str(k[-1]) for k in clash),
                )
            if len(current) >= MAX_APPROVALS:
                raise DomainError(ErrorCode.INVALID_INPUT, "확정 디자인은 50개까지입니다.")
            return dict(profile, approved_designs=[*current, record["id"]])

        service = self._profile_service(definitions)
        profile_version = service.store.revise_profile_with(
            self.integrations.project, expected_version, change
        )
        # revise_profile_with checked expected_version and added one in the same transaction.
        return {
            "approval": self.summary(record),
            "profile_version": profile_version,
            "project_version": expected_version + 1,
        }

    def unapprove(self, approval_id, expected_version, definitions):
        """Take an approval out of the project profile. The record stays as evidence."""

        def change(profile):
            current = approval_ids(profile.get("approved_designs", []))
            if approval_id not in current:
                raise DomainError(ErrorCode.INVALID_INPUT, "확정 목록에 없는 디자인입니다.")
            return dict(profile, approved_designs=[k for k in current if k != approval_id])

        service = self._profile_service(definitions)
        return {
            "profile_version": service.store.revise_profile_with(
                self.integrations.project, expected_version, change
            ),
            "project_version": expected_version + 1,
        }

    def check(self, approval_id):
        """Read the source again and compare its structure (never changes the record)."""
        record = self.approval(approval_id)
        try:
            row = self.integrations.show(record["connection_id"])
            if not row["enabled"] or row["state"] != "ready":
                raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "연결이 준비되지 않았습니다.")
            # The same reads the approval made, not what the connection allows today.
            calls = [
                (operation, entry["call"]["arguments"], entry["call"]["scope"], True)
                for operation, entry in record["structure"].items()
                if entry["structure"]
            ]
            structure, _found = self._read(row, calls)
            if set(structure) != {c[0] for c in calls}:
                raise DomainError(
                    ErrorCode.CAPABILITY_UNAVAILABLE, "확정 때 쓴 읽기 권한이 연결에 없습니다."
                )
        except DomainError as error:
            return {"state": "unknown", "message": str(error), "checked_at": time.time()}
        changed = self.content_digest(structure) != record["content_digest"]
        return {"state": "changed" if changed else "same", "checked_at": time.time()}


def read_approval(cache_root, key):
    """An approved design record, checked against its digest name (T-28)."""
    cache = Path(cache_root)
    folder = cache / "design-approvals"
    if cache.is_symlink() or folder.is_symlink():
        raise DomainError(
            ErrorCode.POLICY_VIOLATION, "확정 디자인 폴더에 심볼릭 링크를 사용할 수 없습니다."
        )
    if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise DomainError(ErrorCode.INVALID_INPUT, "확정 디자인 ID를 확인해주세요.")
    path = folder / (key + ".json")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > DesignReferences.APPROVAL_LIMIT:
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "확정 디자인 기록이 없습니다.")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # unreadable, not UTF-8 or cut JSON: treat as changed
        raise DomainError(ErrorCode.POLICY_VIOLATION, "확정 디자인 기록이 변경되었습니다.") from None
    if not isinstance(record, dict) or digest({k: v for k, v in record.items() if k != "id"}) != key:
        raise DomainError(ErrorCode.POLICY_VIOLATION, "확정 디자인 기록이 변경되었습니다.")
    return record
