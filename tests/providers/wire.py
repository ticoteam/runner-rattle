"""Validate provider wire fields against the pinned runner request contract."""


def validate_start(row):
    assert set(row) <= {"thread_id", "harness_allocated", "load_snapshot"}
    assert type(row["thread_id"]) is str and 1 <= len(row["thread_id"]) <= 200
    assert type(row.get("harness_allocated", False)) is bool


def validate_events(batch):
    assert set(batch) == {"events"}
    assert isinstance(batch["events"], list) and 1 <= len(batch["events"]) <= 100
    for event in batch["events"]:
        assert set(event) == {"seq", "kind", "payload"}
        assert event["kind"] in ("delta", "message", "tokens", "status", "error", "tool", "diagnostic", "goal")
        assert type(event["seq"]) is int and event["seq"] >= 1
        assert isinstance(event["payload"], dict)


def validate_completion(row):
    assert set(row) <= {
        "auth_rejected", "burst_checkout", "continues", "failure", "fallback", "last_seq",
        "limit_resets_at", "limited", "load_snapshot", "notes", "outcome", "parent_message_id",
        "primary_held", "primary_limited", "profile_used", "pushes", "retryable", "rotated",
        "session", "source_continuation", "subscription_unavailable", "text", "timings", "tokens_in",
        "tokens_out", "undelivered", "usage", "yielded",
    }
    assert row["outcome"] in ("completed", "failed", "interrupted")
    assert type(row["last_seq"]) is int and row["last_seq"] >= 0
    for name in ("continues", "limited", "primary_held", "primary_limited", "retryable", "yielded"):
        assert type(row.get(name, False)) is bool
    for name, cap in [("fallback", 80), ("profile_used", 80), ("limit_resets_at", 40), ("parent_message_id", 200)]:
        if row.get(name) is not None:
            assert type(row[name]) is str and len(row[name]) <= cap
            if name == "parent_message_id":
                assert row[name]
    assert row.get("burst_checkout") in (None, "mismatch", "unpublished")
    assert type(row.get("text", "")) is str and len(row.get("text", "")) <= 200000
    missing = row.get("undelivered", [])
    assert type(missing) is list and len(missing) <= 100
    assert all(type(k) is str and 1 <= len(k) <= 200 for k in missing)
    if row.get("failure") is not None:
        failure = row["failure"]
        assert set(failure) <= {"kind", "code", "retryable", "capacity"}
        assert failure["kind"] in ("usage_limit", "provider_error", "transport_error",
                                   "permission_error", "validation_error", "turn_memory_limit")
        assert type(failure.get("capacity", False)) is bool
        assert failure.get("retryable") is None or type(failure["retryable"]) is bool
        assert failure.get("code") is None or (type(failure["code"]) is str and len(failure["code"]) <= 80)
    if row.get("auth_rejected") is not None:
        failure = row["auth_rejected"]
        assert set(failure) <= {"runtime", "reason"}
        assert type(failure["runtime"]) is str and len(failure["runtime"]) <= 100
        assert type(failure.get("reason", "")) is str and len(failure.get("reason", "")) <= 300
    if row.get("subscription_unavailable") is not None:
        failure = row["subscription_unavailable"]
        assert set(failure) == {"profile", "runtime", "problem"}
        assert type(failure["profile"]) is str and 1 <= len(failure["profile"]) <= 80
        assert type(failure["runtime"]) is str and len(failure["runtime"]) <= 80
        assert type(failure["problem"]) is str and 1 <= len(failure["problem"]) <= 500
    if row.get("source_continuation") is not None:
        source = row["source_continuation"]
        assert set(source) <= {"runtime", "harness", "thread_id", "epoch", "model", "profile", "reasoning_effort"}
        for name, cap in [("runtime", 80), ("harness", 80), ("thread_id", 1000)]:
            assert type(source[name]) is str and 1 <= len(source[name]) <= cap
        for name, cap in [("model", 200), ("profile", 80), ("reasoning_effort", 80)]:
            assert type(source.get(name, "")) is str and len(source.get(name, "")) <= cap
        if source.get("epoch") is not None:
            epoch = source["epoch"]
            assert type(epoch) is list and len(epoch) == 2 and type(epoch[0]) is str and type(epoch[1]) is int
    if row.get("rotated") is not None:
        rotation = row["rotated"]
        assert set(rotation) == {"reason", "tokens", "turns", "limit"}
        assert rotation["reason"] in ("turns", "tokens")
        assert all(type(rotation[k]) is int and rotation[k] >= 0 for k in ("tokens", "turns", "limit"))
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
    usage = row["usage"].copy()
    parts = usage.pop("segments")
    assert type(parts) is list and 1 <= len(parts) <= 2
    assert "requests" not in usage
    for part in parts + [usage]:
        validate_part(part)
    for key in ("input_tokens", "cached_tokens", "output_tokens"):
        assert usage[key] == min(10**12, sum(p[key] for p in parts))
    for key in ("billing", "effort", "harness", "model", "profile_used", "runtime"):
        assert usage[key] == parts[-1][key]


def validate_part(usage):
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
