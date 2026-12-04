# -*- coding: utf-8 -*-
"""host_env 回归：LinkFox 连接器两宿主通用 → 默认通道恒为 linkfox，仅 override 改道。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import host_env as he  # noqa: E402

QODER_ENV = {"QODER_PRODUCT_ID": "qoder-cn", "QODER_HOME": "/x"}
WB_ENV = {"HOME": "/x", "PATH": "/y"}  # 无 Qoder 探针


def test_both_hosts_default_linkfox():
    # LinkFox MCP 已在两宿主接通，默认通道恒为 linkfox
    assert he.detect_host(WB_ENV) == "workbuddy"
    assert he.sourcing_channel_default(WB_ENV) == "linkfox"
    assert he.detect_host(QODER_ENV) == "qoder"
    assert he.sourcing_channel_default(QODER_ENV) == "linkfox"


def test_host_force_override():
    assert he.detect_host({"TIKTOK_AGENT_HOST": "workbuddy", **QODER_ENV}) == "workbuddy"
    assert he.detect_host({"TIKTOK_AGENT_HOST": "qoder", **WB_ENV}) == "qoder"
    # 非法值忽略，回落探针判定
    assert he.detect_host({"TIKTOK_AGENT_HOST": "vscode", **QODER_ENV}) == "qoder"
    # 但宿主判定不影响通道：恒 linkfox
    assert he.sourcing_channel_default({"TIKTOK_AGENT_HOST": "qoder"}) == "linkfox"


def test_channel_override_beats_host():
    assert he.sourcing_channel_default({"TIKTOK_SOURCING_CHANNEL": "aibuy", **QODER_ENV}) == "aibuy"
    assert he.sourcing_channel_default({"TIKTOK_SOURCING_CHANNEL": "bailian", **QODER_ENV}) == "bailian"
    # 非法通道值忽略 → 回落默认 linkfox
    assert he.channel_override({"TIKTOK_SOURCING_CHANNEL": "xxx"}) == ""
    assert he.sourcing_channel_default({"TIKTOK_SOURCING_CHANNEL": "xxx", **QODER_ENV}) == "linkfox"


def test_override_beats_host_force():
    # 通道覆盖优先级高于宿主覆盖
    assert he.sourcing_channel_default(
        {"TIKTOK_AGENT_HOST": "workbuddy", "TIKTOK_SOURCING_CHANNEL": "bailian"}) == "bailian"


def test_real_shell_under_qoder():
    # 在 Qoder Bash 里跑时宿主判为 qoder，但通道仍默认 linkfox（连接器已注册）
    if not any(k in os.environ for k in he._QODER_PROBES):
        return
    assert he.detect_host() == "qoder"
    assert he.sourcing_channel_default() == "linkfox"
