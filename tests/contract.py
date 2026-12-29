"""Validate the keywords used by the pinned request and response documents offline."""
import json
import math
import re
from pathlib import Path

# Also run a second validator when provided by the hosted image.
try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None


class Invalid(ValueError):
    pass


def require(condition, path, field):
    if not condition:
        raise Invalid(f"{path} violates {field}")


def same(a, b):
    return type(a) is type(b) and a == b


class Schema:
    def __init__(self, file):
        self.defs = json.loads(Path(file).read_text())["$defs"]
        self.validators = {}
        if Draft202012Validator:
            for name in self.defs:
                self.validators[name] = Draft202012Validator({"$defs": self.defs, "$ref": "#/$defs/" + name})

    def check(self, name, obj):
        self.visit(self.defs[name], obj, name)
        if self.validators and not self.validators[name].is_valid(obj):
            raise AssertionError("Host JSON Schema validator disagrees on " + name)

    def bad(self, name, obj):
        try:
            self.check(name, obj)
        except Invalid:
            if self.validators:
                assert not self.validators[name].is_valid(obj)
            return
        raise AssertionError("Invalid control was accepted for " + name)

    def visit(self, s, v, path):
        if isinstance(s, bool):
            require(s, path, "closed object")
            return
        supported = {"$ref", "const", "enum", "anyOf", "oneOf", "type", "additionalProperties", "properties",
                     "maxProperties", "patternProperties", "propertyNames", "required", "maxItems",
                     "minItems", "items", "prefixItems", "maxLength", "minLength", "minimum", "maximum",
                     "pattern", "title", "description", "default", "x-note", "x-open-enum"}
        assert not s.keys() - supported, (path, s.keys() - supported)
        if "$ref" in s:
            ref = s["$ref"]
            assert ref.startswith("#/$defs/")
            self.visit(self.defs[ref[8:]], v, path)
        if "type" in s:
            types = s["type"] if isinstance(s["type"], list) else [s["type"]]
            actual = {str: "string", list: "array", dict: "object", bool: "boolean",
                      float: "number", int: "integer", type(None): "null"}[type(v)]
            require(actual in types or actual == "integer" and "number" in types, path, "type")
        if "const" in s:
            require(same(s["const"], v), path, "const")
        if "enum" in s:
            require(any(same(option, v) for option in s["enum"]), path, "enum")
        for keyword in ("anyOf", "oneOf"):
            if keyword not in s:
                continue
            problems = []
            matches = 0
            for branch in s[keyword]:
                try:
                    self.visit(branch, v, path)
                    matches += 1
                except Invalid as e:
                    problems.append(str(e))
            if matches == 0:
                raise Invalid(" or ".join(problems))
            if keyword == "oneOf":
                require(matches == 1, path, keyword)
        if isinstance(v, dict):
            require(len(v) <= s.get("maxProperties", len(v)), path, "maxProperties")
            for key in s.get("required", []):
                require(key in v, path+"."+key, "required")
            for key, value in v.items():
                if "propertyNames" in s:
                    self.visit(s["propertyNames"], key, path+".<name>")
                checks = [schema for pattern, schema in s.get("patternProperties", {}).items()
                          if re.search(pattern, key)]
                if key in s.get("properties", {}):
                    checks.append(s["properties"][key])
                for child in checks or [s.get("additionalProperties", True)]:
                    self.visit(child, value, path+"."+key)
        if isinstance(v, list):
            require(s.get("minItems", 0) <= len(v) <= s.get("maxItems", len(v)), path, "array length")
            prefix = s.get("prefixItems", [])
            for i, value in enumerate(v):
                self.visit(prefix[i] if i < len(prefix) else s.get("items", True), value, f"{path}[{i}]")
        if isinstance(v, str):
            require(s.get("minLength", 0) <= len(v) <= s.get("maxLength", len(v)), path, "string length")
            if "pattern" in s:
                require(re.search(s["pattern"], v), path, "pattern")
        if type(v) in (int, float):
            require(math.isfinite(v) and s.get("minimum", v) <= v <= s.get("maximum", v), path, "range")
