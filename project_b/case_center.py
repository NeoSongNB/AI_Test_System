"""Case Center workflows built on the existing versioned catalog."""

from uuid import uuid4

from .assertions import json_value
from .catalog import suite_definition
from .checks import check_definitions
from .data import CLASSIFICATION, identifier, normalize_case, suite_metadata, text, version_id
from .store import ApiError, conflict, fields, fingerprint, invalid, missing, now, read_json, write_json


SOURCES = ("offline", "manual", "feedback", "online")
REVIEW_STATES = ("pending", "approved", "rejected")
EVIDENCE_FIELDS = ("input", "output", "turns", "trace", "execution", "error", "failure_reason",
                   "case_status", "checks", "environment_id", "data_kind")
CREDENTIAL_KEYS = {"authorization", "apikey", "password", "secret", "accesstoken", "refreshtoken",
                   "clientsecret", "cookie", "setcookie", "privatekey"}


def standards(case):
    return {key: case[key] for key in ("case_id", "case_version", "expected", "checks", "expected_behavior",
                                     "expected_outcome", "rubric_refs", "explainability") if key in case}


def clean(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()
                if key.lower().replace("_", "").replace("-", "") not in CREDENTIAL_KEYS}
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value


def sample_key(case):
    task = [case["input"], case.get("turns", []), case.get("context", {}), case.get("environment", {})]
    return fingerprint(task)


def matches_suite(suite, filters):
    return all(value in suite["tags"] if key == "tag" else suite[key] == value for key, value in filters.items())


class CaseCenter:
    def __init__(self, backend, root):
        self.backend = backend
        self.catalog = backend.catalog
        self.directory = root / "case-candidates"
        self.directory.mkdir(exist_ok=True)
        self.candidates = {path.stem: read_json(path) for path in self.directory.glob("*.json")}

    def create_suite(self, payload, validate=False):
        suite = self.catalog.resolve_suite(payload)
        if validate:
            return 200, suite_definition(suite)
        suite["lifecycle"] = "draft"
        self.backend.ensure_rule_set(suite["workflow"])
        return self.catalog.save_suite(suite)

    def list_suites(self, filters):
        suites = [suite_metadata(row) for row in self.catalog.suites.values()]
        return sorted((row for row in suites if matches_suite(row, filters)),
                      key=lambda row: (row["suite_id"], -int(row["suite_version"])))

    def suite(self, identity, version):
        if not version_id(version):
            raise invalid("评测集版本须为正整数字符串。")
        return self.backend.suite(identity, version)

    def suite_export(self, identity, version):
        return suite_definition(self.suite(identity, version))

    def suite_members(self, identity, version):
        suite = self.suite(identity, version)
        linked = set(suite["catalog_case_ids"])
        return {"items": [{"case_id": case["case_id"], "case_version": case["case_version"],
                           "title": case["title"], "linked": case["case_id"] in linked}
                          for case in suite["cases"]]}

    def change_members(self, identity, version, payload):
        fields(payload, ("action", "case_id", "case_version"))
        case_id, case_version = payload["case_id"], payload["case_version"]
        if not identifier(case_id) or not version_id(case_version):
            raise invalid("请指定 Case ID 与版本。")
        suite = self.suite(identity, version)
        if suite.get("lifecycle") != "draft":
            raise conflict("SUITE_NOT_DRAFT", "仅草稿可修改 Case 成员。")
        if payload["action"] == "add":
            existing = next((case for case in suite["cases"] if case["case_id"] == case_id), None)
            if existing and existing["case_version"] == case_version and case_id in suite["catalog_case_ids"]:
                return 200, self.suite_members(identity, version)
            case = normalize_case(self.catalog.case(case_id, case_version)["definition"])
            updated = self.append_case(suite, case)
        elif payload["action"] == "remove":
            cases = [row for row in suite["cases"] if (row["case_id"], row["case_version"]) != (case_id, case_version)]
            if len(cases) == len(suite["cases"]):
                raise missing("指定的评测集 Case 版本")
            updated = {**suite, "cases": cases, "updated_at": now(),
                       "catalog_case_ids": [key for key in suite["catalog_case_ids"] if key != case_id]}
        else:
            raise invalid("成员操作须为 add 或 remove。")
        self.catalog.write_suite(identity, {**self.catalog.suite_versions(identity), version: updated})
        return 200, self.suite_members(identity, version)

    def suite_diff(self, identity, base, version):
        before, after = [suite_definition(self.suite(identity, revision)) for revision in (base, version)]
        previous, current = ({case["case_id"]: case for case in row.pop("cases")} for row in (before, after))
        metadata_fields = ("title", "description", "domain", *CLASSIFICATION)
        return {"base_version": base, "suite_version": version,
                "metadata": {key: {"before": before.get(key), "after": after.get(key)}
                             for key in metadata_fields if before.get(key) != after.get(key)},
                "added": [row for key, row in current.items() if key not in previous],
                "removed": [row for key, row in previous.items() if key not in current],
                "changed": [{"case_id": key, "before": previous[key], "after": current[key],
                             "fields": sorted(field for field in previous[key].keys() | current[key].keys()
                                              if previous[key].get(field) != current[key].get(field))}
                            for key in sorted(previous.keys() & current.keys()) if previous[key] != current[key]],
                "order_changed": [key for key in previous if key in current] != [key for key in current if key in previous]}

    def publish(self, identity, version, payload):
        fields(payload, ())
        suite = self.suite(identity, version)
        if suite.get("lifecycle") == "published":
            return 200, suite_metadata(suite)
        if suite.get("lifecycle") != "draft":
            raise conflict("SUITE_NOT_DRAFT", "请从历史评测集派生草稿后发布。")
        cases = [case for case in suite["cases"] if case["enabled"]]
        if not cases:
            raise invalid("发布前至少添加一道启用的 Case。")
        for case in cases:
            if not any(check.get("applicable", True) for check in check_definitions(case)):
                raise invalid(f"Case {case['case_id']} 须配置至少一项适用的评测检查。")
        rule_ids = {ref["rule_version_id"] for case in suite["cases"] for ref in case.get("rubric_refs", [])}
        rules = {identity: self.backend.rule_version(identity) for identity in sorted(rule_ids)}
        stamp = now()
        published = {**suite, "lifecycle": "published", "published_at": stamp, "updated_at": stamp,
                     "scoring_snapshot": {"cases": [standards(case) for case in suite["cases"]], "rules": rules}}
        self.catalog.write_suite(identity, {**self.catalog.suite_versions(identity), version: published})
        return 200, suite_metadata(published)

    def case_batch(self, payload, validate=False):
        raw = payload if isinstance(payload, list) else [payload]
        if not 1 <= len(raw) <= 50:
            raise invalid("每次导入 1–50 道 Case。")
        cases, changes, identities = [], {}, set()
        for index, item in enumerate(raw, 1):
            try:
                case = normalize_case(item)
            except ApiError as exc:
                error = exc.body["error"]
                raise ApiError(exc.status, error["code"], f"第 {index} 道 Case：{error['message']}",
                               error["details"]) from None
            identity, version = case["case_id"], case["case_version"]
            if (identity, version) in identities:
                raise invalid(f"同一批次重复提供 {identity}@{version}。")
            identities.add((identity, version))
            result, versions = self.catalog.case_write(case, versions=changes.get(identity))
            if result == 201:
                changes[identity] = versions
            cases.append(case)
        if not validate and changes:
            self.catalog.commit({f"cases/{key}.json": value for key, value in changes.items()})
            self.catalog.cases.update(changes)
        return (201 if not validate and changes else 200), {"items": cases}

    def candidate_detail(self, identity):
        if identity not in self.candidates:
            raise missing("候选 Case")
        row = self.candidates[identity]
        return {**row, "duplicates": self.duplicates(row["case"], identity)}

    def list_candidates(self, filters):
        rows = sorted(self.candidates.values(), key=lambda row: (row["created_at"], row["id"]), reverse=True)
        return [{key: row[key] for key in ("id", "status", "source", "created_at", "updated_at", "revision")}
                | {"title": row["case"]["title"], "case_type": row["case"]["case_type"]}
                for row in rows if all((row["source"]["kind"] if key == "source" else row[key]) == value
                                       for key, value in filters.items())]

    def duplicates(self, case, excluded=None):
        key = sample_key(case)
        found = [{"candidate_id": row["id"]} for row in self.candidates.values()
                 if row["id"] != excluded and row["status"] == "pending" and key == sample_key(row["case"])]
        found.extend({"case_id": identity, "case_version": version}
                     for identity, versions in self.catalog.cases.items() for version, row in versions.items()
                     if key == sample_key(row["definition"]))
        return found

    def offline_sample(self, payload):
        fields(payload, ("source", "run_id", "case_id", "repeat_index"), ("trace_id",))
        if type(payload["repeat_index"]) is not int or payload["repeat_index"] < 0:
            raise invalid("请选择有效的执行轮次。")
        run_id, case_id, index = (payload[key] for key in ("run_id", "case_id", "repeat_index"))
        status = self.backend.run_status(run_id)
        record_run = status.get("record_source_run_id") or run_id
        row = self.backend.case_result(run_id, case_id, index)
        if row.get("data_kind", status.get("data_kind")) not in ("submitted", "external_http"):
            raise invalid("仅支持从已记录的外部执行或提交记录中挖掘，Fixture 和模拟记录不能作为来源。")
        path = self.backend.runs / run_id / "suite.json"
        if not path.is_file():
            raise conflict("RUN_SNAPSHOT_MISSING", "此历史运行未保存 Case 快照，请从外部记录人工导入。")
        suite = read_json(path)
        frozen = next((case for case in suite_definition(suite)["cases"] if case["case_id"] == case_id), None)
        if frozen is None:
            raise missing("运行 Case 快照")
        original = self.backend.case_result(record_run, case_id, index) if record_run != run_id else row
        trial_id = original.get("trial_id") or original.get("source_task_id")
        trace = original.get("trace", [])
        trace_refs = row.get("trace_refs", original.get("trace_refs", []))
        legacy_trace_ids = [event["data"]["trace_id"] for event in trace
                            if isinstance(event.get("data"), dict) and text(event["data"].get("trace_id"))]
        trace_ids = list(dict.fromkeys([*(ref["trace_id"] for ref in trace_refs), *legacy_trace_ids]))
        if "trace_id" in payload and payload["trace_id"] not in trace_ids:
            raise invalid("当前执行中未找到该 Trace ID。")
        source = {"kind": "offline", "run_id": run_id, "record_run_id": record_run, "case_id": case_id,
                  "repeat_index": index, "trial_id": trial_id, "trace_id": payload.get("trace_id") or
                  (trace_ids[0] if len(trace_ids) == 1 else None), "trace_ids": trace_ids}
        kind = {"pass": "good", "fail": "bad"}.get(row.get("case_status"), "challenge")
        evidence = {key: original[key] for key in EVIDENCE_FIELDS if key in original}
        evidence.update(input=original.get("input", frozen["input"]), checks=row.get("checks", []),
                        case_status=row.get("case_status"), trace_event_ids=[event["id"] for event in trace])
        if trace_refs:
            evidence.update(trace_refs=trace_refs,
                            trace_snapshot_id=row.get("trace_snapshot_id", original.get("trace_snapshot_id")))
        environment = {**frozen.get("environment", {}), "source_environment_id": original.get("environment_id")}
        return {**frozen, "case_type": kind, "environment": environment}, source, evidence

    def imported_sample(self, payload):
        fields(payload, ("source", "case", "evidence"), ("reference",))
        if not isinstance(payload["evidence"], dict):
            raise invalid("evidence 须为包含原始样本的 JSON 对象。")
        record = payload["evidence"]
        if record.get("data_kind") in ("fixture", "mock", "synthetic", "ai_generated"):
            raise invalid("Fixture、模拟或 AI 生成记录不能作为真实样本来源。")
        if "output" not in record and not any(record.get(field) for field in ("error", "failure_reason", "trace")):
            raise invalid("须提供实际输出、错误、失败原因或 Trace 作为证据。")
        reference = payload.get("reference", {})
        fields(reference, (), ("run_id", "trial_id", "trace_id", "description"))
        if not all(text(value) for value in reference.values()):
            raise invalid("来源标识或说明须为非空文本。")
        source = {"kind": payload["source"], **reference}
        return payload["case"], source, {key: record[key] for key in EVIDENCE_FIELDS if key in record}

    def add_candidate(self, payload):
        kind = payload.get("source") if isinstance(payload, dict) else None
        if kind not in SOURCES:
            raise invalid("请选择离线运行、人工导入、用户反馈或在线抽样来源。")
        raw, source, evidence = self.offline_sample(payload) if kind == "offline" else self.imported_sample(payload)
        json_value(evidence, 1536 * 1024, "evidence")
        case = normalize_case(raw)
        if kind != "offline" and case["provenance"].get("kind") == "ai_generated":
            raise invalid("AI 生成的 Case 不能作为挖掘证据。")
        identity = uuid4().hex
        clean_case = {**case, **{key: clean(case[key]) for key in ("input", "turns", "context")},
                      "provenance": source}
        if kind == "offline":
            clean_case.update(case_id="mined-" + identity[:16], case_version="1")
            selection = ("kind", "run_id", "case_id", "repeat_index", "trace_id")
            for existing in self.candidates.values():
                saved = existing["source"]
                if all(saved.get(key) == source[key] for key in selection):
                    return 200, self.candidate_detail(existing["id"])
        stamp = now()
        row = {"id": identity, "status": "pending", "case": normalize_case(clean_case), "source": source,
               "evidence": evidence, "created_at": stamp, "updated_at": stamp, "revision": 1, "review": None}
        write_json(self.directory / f"{identity}.json", row)
        self.candidates[identity] = row
        return 201, self.candidate_detail(identity)

    def review(self, identity, payload):
        fields(payload, ("action", "revision"), ("case", "reason", "duplicate_reason", "suite"))
        row = self.candidate_detail(identity)
        row.pop("duplicates")
        action, revision = payload["action"], payload["revision"]
        if action not in ("save", "approve", "reject") or type(revision) is not int or revision < 1:
            raise invalid("审核操作或修订号无效。")
        receipt = fingerprint(payload)
        if row.get("review_receipt") == receipt:
            return 200, self.candidate_detail(identity)
        if row["status"] != "pending" or row["revision"] != revision:
            raise conflict("CANDIDATE_CHANGED", "候选已被审核或更新，请重新读取详情。")
        case = payload.get("case", row["case"])
        if action != "reject":
            case = normalize_case(case)
            case["provenance"] = row["source"]
        reason = payload.get("reason")
        if (reason is not None or action == "reject") and not text(reason):
            raise invalid("请填写 1–512 字符的审核说明。")
        duplicate_reason = payload.get("duplicate_reason")
        if duplicate_reason is not None and not text(duplicate_reason):
            raise invalid("重复保留理由须为 1–512 字符的说明。")
        changes, versions, updated_suite = {}, None, None
        case_id, version = row["case"]["case_id"], row["case"]["case_version"]
        if action == "approve":
            if not any(check.get("applicable", True) for check in check_definitions(case)):
                raise invalid("审核通过前须配置至少一项适用的评测检查。")
            if self.duplicates(case, identity) and not duplicate_reason:
                raise conflict("DUPLICATE_SAMPLE", "发现相同输入及环境的样本，请填写仍需保留的理由。")
            case_id, version = case["case_id"], case["case_version"]
            result, versions = self.catalog.case_write(case)
            if result == 201:
                changes[f"cases/{case_id}.json"] = versions
            if "suite" in payload:
                target = payload["suite"]
                fields(target, ("suite_id", "suite_version"))
                if not isinstance(target["suite_id"], str):
                    raise invalid("评测集 ID 无效。")
                suite = self.suite(target["suite_id"], target["suite_version"])
                updated_suite = self.append_case(suite, case)
                changes[f"suite-catalog/{suite['suite_id']}.json"] = {
                    **self.catalog.suite_versions(suite["suite_id"]), suite["suite_version"]: updated_suite}
        if action != "save":
            row.update(status="approved" if action == "approve" else "rejected",
                       review={"reason": reason, "duplicate_reason": duplicate_reason,
                               "suite": payload.get("suite") if action == "approve" else None, "reviewed_at": now()})
        row.update(case=row["case"] if action == "reject" else case, updated_at=now(), revision=revision + 1,
                   review_receipt=receipt)
        changes[f"case-candidates/{identity}.json"] = row
        self.catalog.commit(changes)
        if versions is not None:
            self.catalog.cases[case_id] = versions
        if updated_suite:
            self.catalog.suites[updated_suite["suite_id"], updated_suite["suite_version"]] = updated_suite
        self.candidates[identity] = row
        return 200, self.candidate_detail(identity)

    @staticmethod
    def append_case(suite, case):
        if suite.get("lifecycle") != "draft":
            raise conflict("SUITE_NOT_DRAFT", "审核通过的 Case 只能加入草稿。")
        if len(suite["cases"]) >= 50 or any(row["case_id"] == case["case_id"] for row in suite["cases"]):
            raise conflict("SUITE_CASE_CONFLICT", "草稿已满或已包含该 Case ID。")
        ref = f"{suite['suite_id']}@{suite['suite_version']}/{case['case_id']}"
        return {**suite, "updated_at": now(), "cases": [*suite["cases"], {**case, "input_ref": ref}],
                "catalog_case_ids": [*suite["catalog_case_ids"], case["case_id"]]}
