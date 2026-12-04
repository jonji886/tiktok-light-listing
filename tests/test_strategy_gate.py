# -*- coding: utf-8 -*-
"""strategy_gate 回归（2026-12-04 P0-1）：三触发判定 + 重估放行语义。

纯离线：monkeypatch 数据源到 tmp 文件，不触网、不读真实 erp_data。
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import strategy_gate as sg  # noqa: E402


BF_COLS = ["ttl_id", "region", "publish_date", "t2_exposure", "t7_exposure",
           "t20_orders", "verdict"]


def _setup(tmp_path, monkeypatch, rows, obs=(), index=(), decisions=(), affiliate=False):
    bf = tmp_path / "backflow.csv"
    with open(bf, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=BF_COLS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in BF_COLS})
    obsf = tmp_path / "obs.jsonl"
    obsf.write_text("".join(json.dumps(o, ensure_ascii=False) + "\n" for o in obs),
                    encoding="utf-8")
    dec = tmp_path / "strategy_decisions.jsonl"
    dec.write_text("".join(json.dumps(d, ensure_ascii=False) + "\n" for d in decisions),
                   encoding="utf-8")
    monkeypatch.setattr(sg, "BACKFLOW", str(bf))
    monkeypatch.setattr(sg, "OBS", str(obsf))
    monkeypatch.setattr(sg, "DECISIONS", str(dec))
    monkeypatch.setattr(sg, "read_index", lambda: list(index))
    tg = {"shelf_zero_index_days": 20.0, "t20_zero_orders_ratio": 0.80,
          "target_skus_no_first_order": 150.0, "affiliate_enabled": affiliate}
    monkeypatch.setattr(sg, "load_triggers", lambda: tg)
    monkeypatch.setattr(sg, "load_config", lambda: {"index_exposure_min": 100})


def _row(i, pub="2026-11-19", **kw):
    r = {"ttl_id": str(i), "region": "MY", "publish_date": pub}
    r.update(kw)
    return r


def test_trigger_c_blocks_without_reevaluation(tmp_path, monkeypatch):
    # 150 款 0 单 → C 满足；未重估 → BLOCKED rc=1
    rows = [_row(i) for i in range(150)]
    _setup(tmp_path, monkeypatch, rows)
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["triggers"]["C_target_no_first_order"]["status"] == "SATISFIED"
    assert ev["verdict"] == "BLOCKED" and ev["rc"] == 1


def test_reevaluated_passes_with_decision_and_switch(tmp_path, monkeypatch):
    rows = [_row(i) for i in range(150)]
    _setup(tmp_path, monkeypatch, rows, affiliate=True,
           decisions=[{"at": "2026-12-04", "decision": "开联盟聚焦主推款"}])
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["verdict"] == "PASS_REEVALUATED" and ev["rc"] == 0


def test_decision_alone_without_switch_still_blocks(tmp_path, monkeypatch):
    # 重估 = 决策留痕 + affiliate_enabled 两者齐备，缺一仍阻断
    rows = [_row(i) for i in range(150)]
    _setup(tmp_path, monkeypatch, rows, affiliate=False,
           decisions=[{"at": "2026-12-04", "decision": "x"}])
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["verdict"] == "BLOCKED"


def test_trigger_a_zero_index_20_days(tmp_path, monkeypatch):
    rows = [_row(1, pub="2026-11-01", t2_exposure="3", t7_exposure="29")]
    _setup(tmp_path, monkeypatch, rows)
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["triggers"]["A_shelf_zero_index"]["status"] == "SATISFIED"


def test_trigger_b_unknown_when_t20_empty(tmp_path, monkeypatch):
    rows = [_row(i) for i in range(150)]
    _setup(tmp_path, monkeypatch, rows)
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["triggers"]["B_t20_zero_orders"]["status"] == "UNKNOWN"


def test_first_order_breaks_trigger_c(tmp_path, monkeypatch):
    # 40 款有单：C 破零 NOT_MET，B 零成交占比 110/150=73% < 80% 也 NOT_MET
    rows = [_row(i, t20_orders="0") for i in range(110)] + \
           [_row(1000 + i, t20_orders="1") for i in range(40)]
    _setup(tmp_path, monkeypatch, rows)
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["triggers"]["C_target_no_first_order"]["status"] == "NOT_MET"
    assert ev["triggers"]["B_t20_zero_orders"]["status"] == "NOT_MET"
    assert ev["verdict"] == "PASS_NOT_TRIGGERED" and ev["rc"] == 0


def test_obs_orders_count_toward_first_order(tmp_path, monkeypatch):
    rows = [_row(i) for i in range(150)]
    obs = [{"region": "MY", "metrics": {"orders": 1.0, "exposure": 5.0}}]
    _setup(tmp_path, monkeypatch, rows, obs=obs)
    ev = sg.evaluate("MY", today="2026-12-04")
    assert ev["triggers"]["C_target_no_first_order"]["status"] == "NOT_MET"