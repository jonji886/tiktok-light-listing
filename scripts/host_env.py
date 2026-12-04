# -*- coding: utf-8 -*-
"""宿主环境判定 + 选品找货默认通道。

设计原则（2026-12-04 更新）：
  LinkFox MCP 在 WorkBuddy 是内置连接器，在 Qoder 也已通过注册 streamable-http 连接器接通
  （`https://mcp-tool-gateway.linkfox.com/mcp/any-tool`，Authorization=<LINKFOX key>，见
  references/qoder-compat.md 第 2 节）。两宿主都能用 proxy_call，故 **找货默认通道两宿主一律 linkfox**。
  host 判定不再用于改道，仅用于 banner 提示与诊断。

前提：Qoder 侧必须已注册 linkfox 连接器（status=ready）且 `mcp__linkfox__proxy_call` 可见。
  若未注册/掉线，Agent 侧应显式 `--channel bailian`（脚本直连百炼、无需 MCP）或 TIKTOK_SOURCING_CHANNEL=bailian。

优先级（高 → 低）：
  1. CLI 显式 --channel（由各调用方保证，本模块不参与）
  2. 环境变量 TIKTOK_SOURCING_CHANNEL（强制指定通道，连接器掉线时的兜底改道）
  3. 否则 → linkfox（历史默认，两宿主通用）

Qoder 探针取自 Qoder Bash 子进程实际注入的稳定变量（2026-12-04 实测）：
  QODER_PRODUCT_ID / QODER_CONFIG_DIR / QODER_HOME / QODER_BUSINESS_PRODUCT /
  QODER_AGENT_SDK_VERSION / QODERCN_CLI。仅用于 banner 区分宿主，不影响通道判定。
"""
import os

VALID_CHANNELS = ("bailian", "linkfox", "aibuy")

_QODER_PROBES = (
    "QODER_PRODUCT_ID", "QODER_CONFIG_DIR", "QODER_HOME",
    "QODER_BUSINESS_PRODUCT", "QODER_AGENT_SDK_VERSION", "QODERCN_CLI",
)


def detect_host(environ=None):
    """返回 'qoder' | 'workbuddy'（仅用于 banner/诊断，不改通道）。environ 可注入以便测试。"""
    env = os.environ if environ is None else environ
    forced = (env.get("TIKTOK_AGENT_HOST") or "").strip().lower()
    if forced in ("qoder", "workbuddy"):
        return forced
    if any(k in env for k in _QODER_PROBES):
        return "qoder"
    return "workbuddy"


def channel_override(environ=None):
    """TIKTOK_SOURCING_CHANNEL 有效则返回之，否则空串。"""
    env = os.environ if environ is None else environ
    v = (env.get("TIKTOK_SOURCING_CHANNEL") or "").strip().lower()
    return v if v in VALID_CHANNELS else ""


def sourcing_channel_default(environ=None):
    """未显式传 --channel 时应当采用的通道。两宿主默认 linkfox；仅 override 才改道。"""
    return channel_override(environ) or "linkfox"


def banner(environ=None):
    """供脚本打到 stderr 的一行说明，让 Agent/人看清当前判定。"""
    env = os.environ if environ is None else environ
    host = detect_host(env)
    ch = sourcing_channel_default(env)
    if channel_override(env):
        why = "（通道由 TIKTOK_SOURCING_CHANNEL 强制）"
    elif host == "qoder":
        why = "（Qoder，LinkFox 连接器需已注册；proxy_call 不可用时用 --channel bailian 兜底）"
    else:
        why = ""
    return "[host] %s → 找货通道 %s%s" % (host, ch, why)


if __name__ == "__main__":
    print(banner())
