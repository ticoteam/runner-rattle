"""Validate the fields supplied by provider workers on supervised completions."""
def validate_completion(row):
    assert "thread_id" not in row and "error" not in row
    assert row["outcome"] in ("completed", "failed", "interrupted")
    assert type(row["last_seq"]) is int and row["last_seq"] >= 0
    if "limited" in row:
        assert type(row["limited"]) is bool
    for key in ("tokens_in", "tokens_out"):
        if row.get(key) is not None:
            assert type(row[key]) is int and row[key] >= 0
    if row.get("session") is not None:
        session = row["session"]
        assert set(session) <= {"kind", "why", "detail"}
        assert session["kind"] in ("new", "resumed")
        for field, cap in [("why", 60), ("detail", 500)]:
            if session.get(field) is not None:
                assert type(session[field]) is str and len(session[field]) <= cap
    if row.get("notes") is not None:
        assert set(row["notes"]) <= {"pipeline", "stage"}
        assert all(v in ("given", "held", "retracted", None) for v in row["notes"].values())
    if row.get("usage") is None:
        return
    usage = row["usage"]
    fields = dict(effort=60, harness=60, runtime=60, model=120, profile_used=80)
    counts = ("input_tokens", "cached_tokens", "output_tokens", "cache_write_tokens", "cache_write_1h_tokens")
    assert set(usage) <= set(fields) | set(counts) | {"billing", "requests"}
    assert usage.get("billing", "api") in ("api", "subscription")
    for name, size in fields.items():
        if name in usage and not (name == "profile_used" and usage[name] is None):
            assert type(usage[name]) is str and len(usage[name]) <= size
    for name in counts:
        if name in usage and not (name.startswith("cache_write") and usage[name] is None):
            assert type(usage[name]) is int and 0 <= usage[name] <= 10**12
    if usage.get("requests") is not None:
        assert isinstance(usage["requests"], list) and len(usage["requests"]) <= 2000
        for req in usage["requests"]:
            assert isinstance(req, list) and len(req) in (3, 4)
            assert all(type(n) is int and 0 <= n <= 10**9 for n in req[:3])
            if len(req) == 4:
                assert type(req[3]) is int and req[3] in (0, 1)
