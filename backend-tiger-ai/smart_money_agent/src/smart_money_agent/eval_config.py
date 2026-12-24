"""Non-secret configuration evidence shared by the protected readiness probe and evaluator."""

import hashlib
from pathlib import Path

FIELDS = (
    "environment",
    "demo_mode",
    "input_guard_enabled",
    "unknown_fallback_enabled",
    "model_mode",
    "router_protocol",
    "router_model_id",
    "reasoner_model_id",
    "router_trust_env",
    "router_max_tokens",
    "reasoner_max_tokens",
    "reasoner_reasoning_effort",
    "request_timeout",
    "model_timeout",
    "router_timeout",
    "network_retries",
    "json_retries",
    "sql_timeout_ms",
    "data_max_age_hours",
    "snapshot_freshness_check_enabled",
    "minimum_closes",
    "max_tool_calls",
    "principal_rate_per_minute",
    "ip_rate_per_minute",
    "rag_mode",
    "rag_optimization_enabled",
    "rag_candidate_limit",
    "rag_min_style_similarity",
    "rag_min_cosine_similarity",
    "langfuse_enabled",
    "langfuse_capture_content",
    "langfuse_experiments_enabled",
    "langfuse_content_max_chars",
)


def evidence(settings):
    config = {key: getattr(settings, key) for key in FIELDS}
    for name in ("router_base_url", "reasoner_base_url"):
        config[name + "_hash"] = hashlib.sha256(getattr(settings, name).encode()).hexdigest()
    root = Path(__file__).parent
    # Hash names and bytes, including SQL, without reading environment files or secrets.
    h = hashlib.sha256()
    for path in sorted([*root.rglob("*.py"), *root.rglob("*.sql")]):
        h.update(str(path.relative_to(root)).encode())
        h.update(path.read_bytes())
    config["code_hash"] = h.hexdigest()
    return config
