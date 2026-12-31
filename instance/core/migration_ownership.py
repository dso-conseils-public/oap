"""Keep package and unmanaged tables out of OAP autogeneration."""


def include_object(obj, name, type_, reflected, compare_to):
    if name in {"apscheduler_jobs", "tenant_identity"}:
        return False
    if type_ == "table":
        if any(getattr(table, "info", {}).get("oap_external_package") for table in (obj, compare_to)):
            return False
        if reflected and compare_to is None:
            return False
    return True
