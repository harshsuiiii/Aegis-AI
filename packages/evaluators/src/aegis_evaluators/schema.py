import json

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import JsonValue


def validate_schema(schema: dict[str, JsonValue]) -> None:
    # Permit structural constraints only. No network references or regex evaluation.
    def visit(node: object, depth: int) -> None:
        allowed = {
            "type",
            "properties",
            "required",
            "additionalProperties",
            "items",
            "minLength",
            "maxLength",
            "minimum",
            "maximum",
            "enum",
        }
        if depth > 6 or not isinstance(node, dict) or node.keys() - allowed:
            raise ValueError("Unsupported schema")
        properties = node.get("properties", {})
        if not isinstance(properties, dict) or not isinstance(
            node.get("additionalProperties", True), bool
        ):
            raise ValueError("Invalid object schema")  # noqa: TRY004 - Pydantic validation error
        for child in properties.values():
            visit(child, depth + 1)
        if "items" in node:
            visit(node["items"], depth + 1)

    if len(json.dumps(schema, allow_nan=False)) > 8192:
        raise ValueError("Schema too large")
    visit(schema, 0)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError("Invalid schema") from exc
