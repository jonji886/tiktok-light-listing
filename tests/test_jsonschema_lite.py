# -*- coding: utf-8 -*-
"""schema 子集校验器行为钉死（LLM 输出合同的地基）。"""
import sys
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import jsonschema_lite as js  # noqa: E402


class TestTypes(unittest.TestCase):
    def test_scalar_types(self):
        self.assertEqual(js.validate(3, {"type": "integer"}), [])
        self.assertTrue(js.validate(True, {"type": "integer"}))   # bool 不算整数
        self.assertEqual(js.validate(3, {"type": "number"}), [])
        self.assertEqual(js.validate(None, {"type": ["string", "null"]}), [])
        self.assertTrue(js.validate(1, {"type": ["string"]}))

    def test_range(self):
        self.assertEqual(js.validate(0.5, {"type": "number", "minimum": 0, "maximum": 1}), [])
        self.assertTrue(js.validate(1.5, {"type": "number", "maximum": 1}))
        self.assertTrue(js.validate(-0.1, {"type": "number", "minimum": 0}))


class TestObjects(unittest.TestCase):
    S = {"type": "object", "required": ["a", "b"],
         "properties": {"a": {"type": "string"},
                        "b": {"type": "integer", "minimum": 0},
                        "c": {"enum": ["x", "y"]}}}

    def test_ok(self):
        self.assertEqual(js.validate({"a": "s", "b": 1}, self.S), [])

    def test_missing_required(self):
        errs = js.validate({"a": "s"}, self.S)
        self.assertTrue(any("缺必填键 b" in e for e in errs))

    def test_nested_path(self):
        errs = js.validate({"a": "s", "b": {"deep": 1}}, self.S)
        self.assertTrue(any(errs and e.startswith("$.b:") for e in errs))

    def test_enum(self):
        self.assertTrue(js.validate({"a": "s", "b": 1, "c": "z"}, self.S))

    def test_additional_properties_false(self):
        s = dict(self.S, additionalProperties=False)
        self.assertTrue(js.validate({"a": "s", "b": 1, "extra": 2}, s))


class TestArraysAndStrings(unittest.TestCase):
    def test_items(self):
        s = {"type": "array", "items": {"type": "string"}}
        self.assertEqual(js.validate(["a", "b"], s), [])
        self.assertTrue(js.validate(["a", 2], s))

    def test_min_items(self):
        self.assertTrue(js.validate([], {"type": "array", "minItems": 1}))

    def test_string_pattern_len(self):
        self.assertEqual(js.validate("12052250", {"type": "string",
                                                  "pattern": r"^1205\d{4}$"}), [])
        self.assertTrue(js.validate("abc", {"pattern": r"^\d+$"}))
        self.assertTrue(js.validate("ab", {"type": "string", "minLength": 3}))


if __name__ == "__main__":
    unittest.main()
