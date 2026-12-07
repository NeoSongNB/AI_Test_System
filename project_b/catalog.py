"""Persist versioned suites and standalone case definitions."""

from datetime import datetime, timezone

from .data import SUITE_FIELDS, classification, identifier, normalize_case, normalize_suite, suite_metadata, version_id
from .store import conflict, invalid, missing, now, read_json, write_json


def suite_definition(suite):
    return {**{key: suite[key] for key in SUITE_FIELDS if key in suite}, "cases": [
        {key: value for key, value in case.items() if key != "input_ref"} for case in suite["cases"]
    ]}


class Catalog:
    def __init__(self, root):
        self.root = root
        self.suite_directory = root / "suite-catalog"
        self.case_directory = root / "cases"
        self.suite_directory.mkdir(exist_ok=True)
        self.case_directory.mkdir(exist_ok=True)
        self.journal = root / ".case-center-transaction.json"
        self.recover_transaction()
        self.suites = {}
        for path in (root / "suites").glob("suite-*.json"):
            suite = normalize_suite(read_json(path))
            timestamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            suite.update(created_at=timestamp, updated_at=timestamp, catalog_case_ids=[])
            self.suites[suite["suite_id"], suite["suite_version"]] = suite
        for path in sorted(self.suite_directory.glob("*.json")):
            self.replace_index(path.stem, read_json(path))
        self.cases = {}
        for path in sorted(self.case_directory.glob("*.json")):
            self.cases[path.stem] = read_json(path)

    def recover_transaction(self):
        if self.journal.exists():
            for name, value in read_json(self.journal).items():
                write_json(self.root / name, value)
            self.journal.unlink()

    def commit(self, files):
        if len(files) == 1:
            path, value = next(iter(files.items()))
            write_json(self.root / path, value)
        else:
            write_json(self.journal, files)
            self.recover_transaction()

    def replace_index(self, suite_id, versions):
        for identity in list(self.suites):
            if identity[0] == suite_id:
                del self.suites[identity]
        self.suites.update({(suite_id, version): suite for version, suite in versions.items()})

    def suite_versions(self, suite_id):
        return {version: suite for (identity, version), suite in self.suites.items() if identity == suite_id}

    def latest_suite(self, suite_id):
        versions = self.suite_versions(suite_id)
        if not versions:
            raise missing("测试集")
        return versions[max(versions, key=int)]

    def suite_detail(self, suite_id, version, statuses):
        versions = self.suite_versions(suite_id)
        if not versions or (version is not None and version not in versions):
            raise missing("测试集版本" if version else "测试集")
        selected = versions[version] if version else self.latest_suite(suite_id)
        counts = {}
        for status in statuses:
            if status["suite_id"] == suite_id:
                number = status["suite_version"]
                counts[number] = counts.get(number, 0) + 1
        return {**suite_metadata(selected), "run_count": counts.get(selected["suite_version"], 0),
                "versions": [{**suite_metadata(row), "run_count": counts.get(ver, 0),
                              "frozen": ver in counts or row.get("lifecycle") == "published"}
                             for ver, row in sorted(versions.items(), key=lambda item: int(item[0]), reverse=True)]}

    def resolve_suite(self, payload):
        if not isinstance(payload, dict):
            raise invalid("测试集须为对象。")
        definition = dict(payload)
        has_ids = "case_ids" in definition
        has_refs = "case_refs" in definition
        supplied = definition.pop("case_ids", None)
        pinned = definition.pop("case_refs", None)
        linked = []
        if has_ids and (has_refs or "cases" in definition):
            raise invalid("case_ids 请单独使用，或使用 case_refs 指定版本。")
        if has_ids:
            if not isinstance(supplied, list) or len(supplied) > 50 or not all(identifier(key) for key in supplied):
                raise invalid("case_ids 须为用例 ID 列表。")
            definition["cases"] = [self.case(key)["definition"] for key in supplied]
            linked = supplied
        if has_refs:
            if not isinstance(pinned, list) or len(pinned) > 50 or any(
                not isinstance(ref, dict) or set(ref) != {"case_id", "case_version"}
                or not identifier(ref["case_id"]) or not version_id(ref["case_version"]) for ref in pinned
            ):
                raise invalid("case_refs 须为包含 case_id 和 case_version 的引用列表。")
            embedded = definition.setdefault("cases", [])
            if not isinstance(embedded, list):
                raise invalid("cases 须为数组。")
            definition["cases"] = [*embedded, *(self.case(ref["case_id"], ref["case_version"])["definition"] for ref in pinned)]
            linked = [ref["case_id"] for ref in pinned]
        definition.setdefault("cases", [])
        suite = normalize_suite(definition)
        suite["catalog_case_ids"] = linked
        return suite

    def save_suite(self, suite, replace=False):
        suite_id, version = suite["suite_id"], suite["suite_version"]
        versions = self.suite_versions(suite_id)
        existing = versions.get(version)
        comparable = None
        if existing:
            comparable = {**normalize_suite(suite_definition(existing)),
                          **{key: value for key, value in existing.items() if key not in {"created_at", "updated_at", "cases"}},
                          **classification(existing)}
        if existing and comparable == suite:
            return 200, suite_metadata(existing)
        if existing and (not replace or existing.get("lifecycle") == "published"):
            raise conflict("SUITE_VERSION_EXISTS", "此套题版本已存在，修改内容时请使用新版本号或更新未使用的版本。")
        stamp = now()
        suite.update(created_at=existing["created_at"] if existing else stamp, updated_at=stamp)
        versions[version] = suite
        self.write_suite(suite_id, versions)
        return (200 if existing else 201), suite_metadata(suite)

    def change_suite(self, suite_id, payload, statuses, new_version=False, managed=False):
        if not isinstance(payload, dict):
            raise invalid("测试集须为对象。")
        latest = self.latest_suite(suite_id)
        versions = self.suite_versions(suite_id)
        payload = dict(payload)
        base_version = payload.pop("base_version", latest["suite_version"]) if new_version else latest["suite_version"]
        if not version_id(base_version) or base_version not in versions:
            raise missing("基础测试集版本")
        version = payload.get("version", payload.get("suite_version"))
        if version is None:
            version = str(int(latest["suite_version"]) + 1) if new_version else latest["suite_version"]
        if not version_id(version) or payload.get("suite_version", version) != version:
            raise invalid("测试集版本无效或不一致。")
        if payload.get("suite_id", suite_id) != suite_id:
            raise invalid("suite_id 与路径不一致。")
        if new_version and version in versions:
            raise conflict("SUITE_VERSION_EXISTS", "测试集版本已存在。")
        if not new_version and version not in versions:
            raise missing("测试集版本")
        if not new_version and any(row["suite_id"] == suite_id and row["suite_version"] == version for row in statuses):
            raise conflict("SUITE_FROZEN", "该版本已被运行引用，请创建新版本。")
        base = versions[base_version if new_version else version]
        if not new_version and base.get("lifecycle") == "published":
            raise conflict("SUITE_FROZEN", "已发布版本不可修改，请派生新版本。")
        definition = suite_definition(base)
        if "name" in payload and "title" not in payload:
            definition.pop("title")
        if "case_ids" in payload or ("case_refs" in payload and "cases" not in payload):
            definition.pop("cases")
        definition.update(payload, suite_version=version)
        suite = self.resolve_suite(definition)
        if not {"cases", "case_ids", "case_refs"} & payload.keys():
            suite["catalog_case_ids"] = base["catalog_case_ids"]
        if managed or base.get("lifecycle") in {"published", "draft"}:
            suite["lifecycle"] = "draft"
        if new_version and suite.get("lifecycle") == "draft":
            suite["base_version"] = base_version
        elif "base_version" in base:
            suite["base_version"] = base["base_version"]
        return self.save_suite(suite, replace=not new_version)

    def delete_suite(self, suite_id, version, statuses):
        versions = self.suite_versions(suite_id)
        if not versions or (version is not None and version not in versions):
            raise missing("测试集版本")
        if (any(row["suite_id"] == suite_id and (version is None or row["suite_version"] == version) for row in statuses)
                or any(row.get("lifecycle") == "published" and (version is None or revision == version)
                       for revision, row in versions.items())):
            raise conflict("SUITE_FROZEN", "已被运行引用的测试集版本不能删除。")
        removed = list(versions) if version is None else [version]
        for value in removed:
            del versions[value]
        self.write_suite(suite_id, versions)
        return {"suite_id": suite_id, "deleted_versions": removed}

    def write_suite(self, suite_id, versions):
        write_json(self.suite_directory / f"{suite_id}.json", versions)
        self.replace_index(suite_id, versions)

    def case(self, identity, version=None):
        if version is not None and not version_id(version):
            raise invalid("用例版本须为正整数字符串。")
        versions = self.cases.get(identity)
        if not versions or (version is not None and version not in versions):
            raise missing("用例版本" if version else "用例")
        return versions[version if version else max(versions, key=int)]

    def case_frozen(self, identity, version, statuses=()):
        return (any(identity in suite["catalog_case_ids"]
                    and any(case["case_id"] == identity and case["case_version"] == version for case in suite["cases"])
                    for suite in self.suites.values())
                or any(row.get("catalog_case_versions", {}).get(identity) == version for row in statuses))

    def case_detail(self, identity, version=None, statuses=()):
        entry = self.case(identity, version)
        revision = entry["definition"]["case_version"]
        return {**entry, "frozen": self.case_frozen(identity, revision, statuses),
                "versions": sorted(self.cases[identity], key=int, reverse=True)}

    def list_cases(self, statuses):
        return [self.case_detail(identity, statuses=statuses) for identity in sorted(self.cases)]

    def save_case(self, payload, identity=None, statuses=()):
        if not isinstance(payload, dict):
            raise invalid("用例须为对象。")
        if identity is not None:
            prior = self.case(identity, payload.get("case_version"))
            definition = prior["definition"]
            if payload.get("case_id", identity) != identity:
                raise invalid("case_id 与路径不一致。")
            version = definition["case_version"]
            if self.case_frozen(identity, version, statuses):
                raise conflict("CASE_FROZEN", "该用例版本已进入测试集快照。可用 POST 创建新版本。")
            payload = {**definition, **payload}
        case = normalize_case(payload)
        status, versions = self.case_write(case, replace=identity is not None)
        case_id, version = case["case_id"], case["case_version"]
        if status == 201 or identity is not None:
            write_json(self.case_directory / f"{case_id}.json", versions)
            self.cases[case_id] = versions
        return status, versions[version]

    def case_write(self, case, replace=False, versions=None):
        case_id, version = case["case_id"], case["case_version"]
        versions = dict(self.cases.get(case_id, {}) if versions is None else versions)
        previous = versions.get(version)
        if not replace and previous:
            if normalize_case(previous["definition"]) == case:
                return 200, versions
            raise conflict("CASE_VERSION_EXISTS", "该用例版本已存在。")
        stamp = now()
        entry = {"definition": case, "created_at": previous["created_at"] if previous else stamp, "updated_at": stamp}
        versions[version] = entry
        return (200 if previous else 201), versions
