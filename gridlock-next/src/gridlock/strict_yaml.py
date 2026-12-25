"""YAML without the readings of YAML 1.1 that silently change an experiment."""

import re
from pathlib import Path
from typing import Any

import yaml

from gridlock.errors import ExperimentError


class _StrictLoader(yaml.SafeLoader):
    """Refuses duplicate keys and reads numbers the way YAML 1.2 does.

    PyYAML reads `1e-6` as text, `0:15` as 15 and the postcode `01067` as octal 567,
    and keeps only the last of two equal keys.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        """Build a mapping, refusing a key that appears twice."""
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                line = key_node.start_mark.line + 1
                raise yaml.YAMLError(f"key '{key}' appears twice (line {line})")
            seen.add(key)
        return super().construct_mapping(node, deep)


_INT, _FLOAT = "tag:yaml.org,2002:int", "tag:yaml.org,2002:float"
_StrictLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag not in (_INT, _FLOAT)]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_StrictLoader.add_implicit_resolver(
    _INT, re.compile(r"^[-+]?(0|[1-9][0-9]*)$"), list("-+0123456789")
)
_StrictLoader.add_implicit_resolver(
    _FLOAT,
    re.compile(r"^[-+]?((\d+\.\d*|\.\d+)([eE][-+]?\d+)?|\d+[eE][-+]?\d+)$", re.ASCII),
    list("-+.0123456789"),
)


def read_yaml(path: Path) -> dict[str, Any]:
    """Read a file whose top level is a mapping."""
    try:
        content = yaml.load(path.read_text(encoding="utf-8"), _StrictLoader)
    except OSError as error:
        raise ExperimentError([f"{path}: {error.strerror}"]) from error
    except (yaml.YAMLError, ValueError) as error:
        raise ExperimentError([f"{path}: not valid YAML: {error}"]) from error
    if not isinstance(content, dict):
        raise ExperimentError([f"{path}: expected a mapping at the top level"])
    return content
