#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mock_erp.py — Mock ERP Adapter（评测/测试/演示专用，绝不触网）

存在的意义（任务书 §5.3 / §9）：
  - 评测运行器与自动测试**不调真实发布接口、不碰真实店铺**；
  - 修复→重提→回查 这条链路的合同（超时=结果未知、先查远端、幂等）
    只有在可编程的假 ERP 上才能反复演练破坏性场景；
  - 真实适配层（scripts/erp_client.py）接口形态与本 adapter 对齐：
    评测通过 = 逻辑正确；真实集成接线是**部署期人工授权动作**（见 README）。

可编排行为（按 ttl_id 或全局）：
  fail_publish(error_text)   提交即失败（业务校验错误）
  timeout_after_create()     客户端超时但服务端已创建（场景 D 的陷阱）
  timeout_no_create()        超时且服务端未创建
  slow(n)                    前 n 次提交处于 processing
  on_sale_at(n)              第 n 次回查起 productStatus=ACTIVATE
"""
import copy


class TimeoutError_(Exception):
    pass


class MockErp:
    def __init__(self):
        self.items = {}          # ttl_id -> state dict
        self.script = {}         # ttl_id -> scenario dict
        self.calls = []          # [(api, ttl_id)] 审计：调用序列本身是断言对象
        self.publish_seq = {}    # ttl_id -> 第几次提交

    # ── 场景编排 ──
    def add_item(self, ttl_id, v2, status="draft"):
        self.items[ttl_id] = {"v2": copy.deepcopy(v2), "status": status,
                              "product_status": "INITIAL", "created": False}

    def script_for(self, ttl_id, **scenario):
        self.script[ttl_id] = scenario

    # ── ERP 接口面（与 erp_client 语义对齐的最小子集）──
    def get_item(self, ttl_id):
        self.calls.append(("get_item", ttl_id))
        return copy.deepcopy(self.items.get(ttl_id))

    def save_item(self, ttl_id, v2):
        self.calls.append(("save_item", ttl_id))
        if ttl_id not in self.items:
            return {"success": False, "errorMessage": "no such item"}
        self.items[ttl_id]["v2"] = copy.deepcopy(v2)
        return {"success": True}

    def query_state(self, ttl_id):
        """回查远端状态（幂等/超时后必调）：返回 {exists, product_status}。"""
        self.calls.append(("query_state", ttl_id))
        it = self.items.get(ttl_id)
        if not it:
            return {"exists": False, "product_status": None}
        sc = self.script.get(ttl_id, {})
        at = sc.get("on_sale_at")
        if at and self.publish_seq.get(ttl_id, 0) >= at:
            it["product_status"] = "ACTIVATE"
            it["created"] = True
        return {"exists": bool(it["created"]), "product_status": it["product_status"]}

    def publish(self, ttl_id, weight=None, dims=None):
        """提交发布。按剧本返回成功/失败/抛超时（超时=结果未知，不是失败）。"""
        self.calls.append(("publish", ttl_id))
        self.publish_seq[ttl_id] = self.publish_seq.get(ttl_id, 0) + 1
        sc = self.script.get(ttl_id, {})
        n = self.publish_seq[ttl_id]
        if sc.get("timeout") and n == sc["timeout"]:
            if sc.get("server_created", True):
                self.items[ttl_id]["created"] = True
                self.items[ttl_id]["product_status"] = "INITIAL"
            raise TimeoutError_("connection timed out")
        if sc.get("fail_until") and n < sc["fail_until"]:
            return {"success": False, "errorMessage": sc.get("fail_text", "校验失败")}
        if sc.get("fail_publish"):
            return {"success": False, "errorMessage": sc["fail_publish"]}
        it = self.items[ttl_id]
        it["created"] = True
        # ACTIVATE 延迟到位（平台审核），或按 on_sale_at 剧本
        if sc.get("on_sale_at") and n < sc["on_sale_at"]:
            it["product_status"] = "INITIAL"
        else:
            it["product_status"] = "ACTIVATE"
        it["last_publish"] = {"weight": weight, "dims": dims, "n": n}
        return {"success": True}
