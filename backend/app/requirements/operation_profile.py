"""Server-selected, versioned LLM configuration for a comparison operation.

Never persist credentials or mutate global settings. Legacy jobs without a
profile retain their historical configuration and checkpoint fingerprints.
The resumable cumulative token budget lives in OperationJob.params separately.
"""
from app.core.config import settings

# Bump if any request-producing contract changes. Never silently replay a
# saved operation under incompatible prompts or dispatch rules.
PROFILE_VERSION = 1
PINNED_FIELDS = (
    "deepseek_model", "deepseek_thinking", "deepseek_max_tokens",
    "deepseek_timeout_seconds", "deepseek_connect_attempts", "requirements_llm_max_calls",
    "requirements_llm_parallelism", "requirements_grouped_context_tokens",
    "requirements_grouped_output_target",
    "requirements_llm_atomization_calls", "requirements_semantic_atomization_enabled",
    "requirements_source_recovery_enabled", "requirements_llm_source_recovery_calls",
)


def new_profile(mode="standard", *, use_tools=False, use_targeted_tools=False):
    if mode not in ("standard", "expert") or (use_tools and mode != "expert"):
        raise ValueError("Unsupported comparison profile")
    config = {field: getattr(settings, field) for field in PINNED_FIELDS}
    config["deepseek_thinking"] = "enabled" if mode == "expert" else "disabled"
    config["deepseek_connect_attempts"] = 1
    if mode == "expert":
        config["requirements_grouped_output_target"] = settings.grouped_output_target
        config["deepseek_max_tokens"] = settings.requirements_expert_max_tokens
        config["deepseek_timeout_seconds"] = max(settings.deepseek_timeout_seconds,
                                                 settings.requirements_expert_timeout_seconds)
    return {"version": PROFILE_VERSION, "mode": mode, "use_tools": bool(use_tools),
            "use_targeted_tools": bool(use_targeted_tools), "evidence_version": 2, "config": config}


def profile_config(profile):
    if profile is None:
        return settings
    if profile.get("version") != PROFILE_VERSION or set(profile.get("config", {})) != set(PINNED_FIELDS):
        raise ValueError("Unsupported saved comparison profile")
    # Values originate only from server settings when the operation is queued.
    # The live API key and endpoint remain deployment settings, not job data.
    return settings.model_copy(update=profile["config"])
