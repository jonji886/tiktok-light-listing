#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jsonschema_lite.py — JSON Schema 子集校验器（零依赖，确定性，可单测）

存在意义：LLM 输出必须经过 Schema 校验才能进诊断链路（任务书 4.3）。
完整 jsonschema 库对本项目是过度工程（33 条知识、5 个 schema 子集就够）；
本模块只实现用到的关键字，**行为以 tests/test_jsonschema_lite.py 钉死**。

支持关键字：
  type        object/array/string/number/integer/boolean/null，或列表（any）
  required    必填键列表
  properties  子 schema 递归
  items       数组元素 schema（单 schema）
  enum        取值集合
  pattern     字符串正则（re.search）
  minimum/maximum   数值闭区间
  minLength/maxLength
  minItems
  additionalProperties: False（object 拒绝未知键）| True（默认容忍）

不实现：$ref/allOf/anyOf/oneOf/if-then——刻意收窄，schema 复杂了说明该拆模块。
"""

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _type_ok(value, t):
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "boolean":
        return isinstance(value, bool)
    return isinstance(value, _TYPES.get(t, object))


def validate(value, schema, path="$"):
    """返回错误列表；空列表 = 通过。errors 带 json-pointer 风格路径。"""
    errors = []
    t = schema.get("type")
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        if not any(_type_ok(value, x) for x in ts):
            errors.append("%s: 类型应为 %s，实为 %s" % (path, "/".join(ts),
                                                      type(value).__name__))
            return errors  # 类型都不对，后续检查无意义
    if "enum" in schema and value not in schema["enum"]:
        errors.append("%s: 取值 %r 不在 enum %s" % (path, value, schema["enum"]))
    if isinstance(value, str):
        if "pattern" in schema:
            import re
            if not re.search(schema["pattern"], value):
                errors.append("%s: 不匹配 pattern %s" % (path, schema["pattern"]))
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append("%s: 长度 < minLength" % path)
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append("%s: 长度 > maxLength" % path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append("%s: %r < minimum %r" % (path, value, schema["minimum"]))
        if "maximum" in schema and value > schema["maximum"]:
            errors.append("%s: %r > maximum %r" % (path, value, schema["maximum"]))
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errors.append("%s: 缺必填键 %s" % (path, k))
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for k in value:
                if k not in props:
                    errors.append("%s: 未知键 %s" % (path, k))
        for k, sub in props.items():
            if k in value:
                errors.extend(validate(value[k], sub, "%s.%s" % (path, k)))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append("%s: 元素数 < minItems" % path)
        items = schema.get("items")
        if items:
            for i, v in enumerate(value):
                errors.extend(validate(v, items, "%s[%d]" % (path, i)))
    return errors


def is_valid(value, schema):
    return not validate(value, schema)
