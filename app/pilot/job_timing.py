"""Shared timeout configuration for customer job runners and monitoring."""
from collections.abc import Mapping


def job_timeout_seconds(env: Mapping[str, str]) -> int:
    try:
        seconds = int(env.get("CUSTOMER_JOB_TIMEOUT_SECONDS", "3600"))
        if seconds > 0:
            return seconds
    except ValueError:
        pass
    raise ValueError("CUSTOMER_JOB_TIMEOUT_SECONDS must be a positive integer.")
