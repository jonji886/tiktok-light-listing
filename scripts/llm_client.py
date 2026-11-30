#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""llm_client.py — 最小 LLM 调用客户端（Tier-2 语义诊断专用，2026-11-30）

设计约束（任务书 §13 + 审计结论「仓库无任何 LLM 基建」）：
  - 纯标准库；OpenAI 兼容 /chat/completions，支持 DeepSeek 等第三方模型；
  - **默认离线可跑**：无 key 或 TT_LLM_DISABLE=1 → available()=False，
    chat_json 返回 status="disabled"，调用方（recovery_diagnose）确定性降级转人工，
    绝不因 LLM 缺席而崩或编造结果；
  - 模型调用具备超时 + 有限重试（读语义：≤2 次退避）+ 降级（任何异常 → ok=False）；
  - 输出必须过 jsonschema_lite 校验，未通过的 JSON **不得**进入诊断链路；
  - 脱敏：请求体不进日志（只记 status/时长/model）；响应文本出日志前过 redact；
  - 安全边界：LLM 只产 JSON 诊断候选，不产可执行代码/命令；执行权在 recovery_tools。

transport 可注入（tests/evaluation 用它跑「Mock LLM」，真实网络零依赖）。
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agentlog  # noqa: E402
import jsonschema_lite as js  # noqa: E402

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT = 30.0


def conf():
    return {
        "base_url": (os.environ.get("TT_LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
        "model": os.environ.get("TT_LLM_MODEL") or DEFAULT_MODEL,
        "key": os.environ.get("TT_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or "",
        "timeout": float(os.environ.get("TT_LLM_TIMEOUT", DEFAULT_TIMEOUT)),
        "disabled": os.environ.get("TT_LLM_DISABLE") == "1",
    }


def available():
    c = conf()
    return bool(c["key"]) and not c["disabled"]


def extract_json(text):
    """从模型回复里取第一个平衡的 JSON 对象（容忍 ```json 围栏/前后解释文字）。
    取不到返回 None——解析失败由调用方按 schema_invalid 处理，绝不猜。"""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    start = s.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start:i + 1])
                except ValueError:
                    return None
    return None


def _default_transport(url, payload, headers, timeout):
    """urllib POST → (http_status, resp_text)。异常原样抛，由 retry 层分类。"""
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers=dict(headers, **{"Content-Type": "application/json"}),
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def chat_json(system, user, schema=None, model=None, temperature=0.0,
              max_tokens=1500, transport=None, stage="llm", product_id=None):
    """一次「必返 JSON」的对话调用。

    返回 dict: {ok, data, status, model, duration_ms, errors}
      status: ok | disabled | no_key | http_error | parse_error |
              schema_invalid | timeout | network_error
    **永远不抛异常**（降级是合同，不是选项）。
    """
    c = conf()
    mdl = model or c["model"]
    ctx = {"model_name": mdl, "model_version": mdl, "prompt_version": None}
    t0 = time.time()
    if c["disabled"]:
        return {"ok": False, "data": None, "status": "disabled", "model": mdl,
                "duration_ms": 0.0, "errors": []}
    if not c["key"]:
        return {"ok": False, "data": None, "status": "no_key", "model": mdl,
                "duration_ms": 0.0, "errors": []}
    url = "%s/chat/completions" % c["base_url"]
    payload = {"model": mdl, "temperature": temperature, "max_tokens": max_tokens,
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": user}]}
    headers = {"Authorization": "Bearer %s" % c["key"]}
    tr = transport or _default_transport

    def call_once():
        try:
            return tr(url, payload, headers, c["timeout"])
        except Exception as e:
            import urllib.error
            if isinstance(e, urllib.error.HTTPError):  # 4xx/5xx 转为状态码走降级分支
                return e.code, (e.read() or b"").decode("utf-8", "replace")
            raise

    try:
        # 读语义有限重试（≤2 次，退避）；写请求不存在于此客户端
        st, body = agentlog.retry_call(call_once,
                                       lambda e: agentlog.classify(e),
                                       is_write=False, max_attempts=2,
                                       base_delay=1.0, max_delay=6.0)
        if st != 200:
            out = {"ok": False, "data": None, "status": "http_error", "model": mdl,
                   "duration_ms": (time.time() - t0) * 1000,
                   "errors": ["HTTP %s" % st]}
        else:
            j = json.loads(body)
            content = j["choices"][0]["message"]["content"]
            data = extract_json(content)
            if data is None:
                out = {"ok": False, "data": None, "status": "parse_error", "model": mdl,
                       "duration_ms": (time.time() - t0) * 1000,
                       "errors": ["回复中无合法 JSON 对象"]}
            elif schema is not None:
                errs = js.validate(data, schema)
                out = {"ok": not errs, "data": data if not errs else None,
                       "status": "ok" if not errs else "schema_invalid",
                       "model": mdl, "duration_ms": (time.time() - t0) * 1000,
                       "errors": errs[:5]}
            else:
                out = {"ok": True, "data": data, "status": "ok", "model": mdl,
                       "duration_ms": (time.time() - t0) * 1000, "errors": []}
    except agentlog.UnknownResult as e:  # retry_call 写语义才会抛，此处理论不达，兜底
        out = {"ok": False, "data": None, "status": "timeout", "model": mdl,
               "duration_ms": (time.time() - t0) * 1000, "errors": [str(e)[:160]]}
    except (TimeoutError, OSError) as e:
        name = type(e).__name__
        stt = "timeout" if isinstance(e, TimeoutError) or "timed out" in str(e).lower() else "network_error"
        out = {"ok": False, "data": None, "status": stt, "model": mdl,
               "duration_ms": (time.time() - t0) * 1000, "errors": [agentlog.redact("%s: %s" % (name, e))[:160]]}
    except Exception as e:
        out = {"ok": False, "data": None, "status": "http_error", "model": mdl,
               "duration_ms": (time.time() - t0) * 1000,
               "errors": [agentlog.redact(str(e))[:160]]}
    # 轨迹：只记状态/时长/模型，prompt 与响应正文不落盘（响应可能含商品数据，交调用方决策）
    try:
        agentlog.event("llm_call", stage=stage, tool="llm_client",
                       status="success" if out["ok"] else ("failed" if out["status"] != "disabled" else "info"),
                       product_id=product_id, duration_ms=out["duration_ms"],
                       ctx={"model_name": out["model"], "model_version": out["model"]})
    except Exception:
        pass
    return out
