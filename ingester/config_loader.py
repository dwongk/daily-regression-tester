"""Load and validate a regression-tester config (config/<sut>.yaml).

Shared by prepare.py, pipeline/run_leg.py, and the tester unit tests so the
config schema and the changed-area mapping live in exactly one place.
"""

import pathlib

import yaml


class ConfigError(ValueError):
    pass


def load_config(path):
    cfg = yaml.safe_load(pathlib.Path(path).read_text())
    if not isinstance(cfg, dict):
        raise ConfigError("config root must be a mapping")
    sut = cfg.get("sut") or {}
    if not sut.get("name") or not sut.get("repo"):
        raise ConfigError("config requires sut.name and sut.repo")
    configs = cfg.get("configurations") or []
    if not configs:
        raise ConfigError("config requires at least one configuration")
    names = set()
    for entry in configs:
        for field in ("name", "settings_file", "deployed_url"):
            if not entry.get(field):
                raise ConfigError(f"configuration missing {field}: {entry!r}")
        if entry["name"] in names:
            raise ConfigError(f"duplicate configuration name: {entry['name']}")
        names.add(entry["name"])
    correlation = cfg.get("correlation") or {}
    for rule in correlation.get("area_map") or []:
        if not rule.get("prefix") or not rule.get("area"):
            raise ConfigError(f"area_map rule requires prefix and area: {rule!r}")
    return cfg


def get_configuration(cfg, name):
    for entry in cfg["configurations"]:
        if entry["name"] == name:
            return entry
    known = ", ".join(e["name"] for e in cfg["configurations"])
    raise ConfigError(f"unknown configuration {name!r}; known: {known}")


def area_for_file(cfg, path):
    """Longest matching area_map prefix wins; fallback_area otherwise."""
    correlation = cfg.get("correlation") or {}
    best = None
    for rule in correlation.get("area_map") or []:
        prefix = rule["prefix"]
        if path.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, rule["area"])
    if best is not None:
        return best[1]
    return correlation.get("fallback_area", "build-config")


def changed_areas(cfg, files):
    return sorted({area_for_file(cfg, f) for f in files})
