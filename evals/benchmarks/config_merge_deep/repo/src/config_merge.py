"""Deep dictionary merge utility for service configuration."""


def deep_merge(base: dict, override: dict) -> dict:
    result = base
    for key, value in override.items():
        if not value:
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result
