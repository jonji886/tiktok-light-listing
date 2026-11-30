# -*- coding: utf-8 -*-
"""llm_client 离线合同测试：默认降级、JSON 提取、schema 拒绝、prompt 不落盘。"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("TT_TRACE_DIR", os.path.join(tempfile.gettempdir(), "tll_test_trace"))

import llm_client as lc  # noqa: E402
import agentlog  # noqa: E402

SCHEMA = {"type": "object", "required": ["root_cause"],
          "properties": {"root_cause": {"type": "string"}}}


class TestExtract(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(lc.extract_json('{"a": 1}'), {"a": 1})

    def test_fenced(self):
        self.assertEqual(lc.extract_json('前置解释\n```json\n{"a": {"b": 2}}\n```\n后缀'),
                         {"a": {"b": 2}})

    def test_surrounding_text(self):
        self.assertEqual(lc.extract_json('答案是 {"x": "}"} 完毕'), {"x": "}"})

    def test_no_json(self):
        self.assertIsNone(lc.extract_json("纯文字没有对象"))
        self.assertIsNone(lc.extract_json(""))
        self.assertIsNone(lc.extract_json('{"unbalanced": '))


class TestDegradation(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in
                     ("TT_LLM_DISABLE", "TT_LLM_API_KEY", "DEEPSEEK_API_KEY")}

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_disabled_by_flag(self):
        os.environ["TT_LLM_DISABLE"] = "1"
        os.environ["TT_LLM_API_KEY"] = "sk-x" * 5
        out = lc.chat_json("s", "u", schema=SCHEMA)
        self.assertEqual(out["status"], "disabled")
        self.assertFalse(out["ok"])

    def test_no_key(self):
        os.environ.pop("TT_LLM_DISABLE", None)
        os.environ["TT_LLM_API_KEY"] = ""
        os.environ["DEEPSEEK_API_KEY"] = ""
        self.assertFalse(lc.available())
        out = lc.chat_json("s", "u", schema=SCHEMA)
        self.assertEqual(out["status"], "no_key")

    def _with_key(self):
        os.environ.pop("TT_LLM_DISABLE", None)
        os.environ["TT_LLM_API_KEY"] = "sk-test" + "x" * 20

    def test_ok_schema_pass(self):
        self._with_key()
        def tr(url, payload, headers, timeout):
            return 200, json.dumps({"choices": [{"message": {"content":
                '好的：{"root_cause": "库存超限"}'}}]})
        out = lc.chat_json("sys", "usr", schema=SCHEMA, transport=tr)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["data"]["root_cause"], "库存超限")

    def test_schema_invalid_returns_none_data(self):
        self._with_key()
        def tr(url, payload, headers, timeout):
            return 200, json.dumps({"choices": [{"message": {"content": '{"other": 1}'}}]})
        out = lc.chat_json("sys", "usr", schema=SCHEMA, transport=tr)
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "schema_invalid")
        self.assertIsNone(out["data"])

    def test_parse_error(self):
        self._with_key()
        def tr(url, payload, headers, timeout):
            return 200, json.dumps({"choices": [{"message": {"content": "抱歉，我无法"}}]})
        out = lc.chat_json("sys", "usr", schema=SCHEMA, transport=tr)
        self.assertEqual(out["status"], "parse_error")

    def test_http_error_status(self):
        self._with_key()
        calls = []
        def tr(url, payload, headers, timeout):
            calls.append(1)
            return 429, "rate limited"
        out = lc.chat_json("sys", "usr", schema=SCHEMA, transport=tr)
        self.assertEqual(out["status"], "http_error")
        self.assertLessEqual(len(calls), 2)  # 有限重试，不无限

    def test_timeout_degrades(self):
        self._with_key()
        def tr(url, payload, headers, timeout):
            raise TimeoutError("timed out")
        slept = []
        _s = __import__("time").sleep
        __import__("time").sleep = slept.append
        try:
            out = lc.chat_json("sys", "usr", schema=SCHEMA, transport=tr)
        finally:
            __import__("time").sleep = _s
        self.assertFalse(out["ok"])
        self.assertIn(out["status"], ("timeout", "network_error"))

    def test_prompt_never_in_trace(self):
        self._with_key()
        secret = "SECRET-PROMPT-" + "p" * 20
        def tr(url, payload, headers, timeout):
            return 200, json.dumps({"choices": [{"message": {"content":
                '{"root_cause": "%s"}' % secret}}]})
        tid = agentlog.new_task_id("tllm")
        os.environ["TT_TASK_ID"] = tid
        out = lc.chat_json("sys", secret, schema=SCHEMA, transport=tr)
        raw = open(agentlog.trace_path(tid), encoding="utf-8").read()
        self.assertNotIn(secret, raw)  # 响应正文与 prompt 都不落 trace
        os.environ.pop("TT_TASK_ID", None)


if __name__ == "__main__":
    unittest.main()
