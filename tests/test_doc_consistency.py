# -*- coding: utf-8 -*-
"""doc_consistency 回归：文档与指标的单向绑定必须真的能拦住漂移。

覆盖五个坑（都是这类机制真正会失灵的地方）：
  1. 数字改了文档没改 → 必须 FAIL，而不是打印个 WARN 就过；
  2. write 之后必须自洽（幂等），否则「修完还是红」；
  3. 未知 key（拼错/指标改名）必须 FAIL，否则静默不校验；
  4. 必填绑定点被删 → 必须 FAIL，否则删掉 marker 就能绕过；
  5. 过期口径黑名单：断言要拦住，讨论旧口径要放行（否则变更记录自己把自己判死）。
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import doc_consistency as DC  # noqa: E402

VALS = {"L0/首次发布成功率": "92.5%（86/93）",
        "L0/端到端在售率": "99.4%（162/163）",
        "n/tests": "456"}

CLAIMS = """
forbidden.1: 27 款;;;旧口径
required.1: L0/首次发布成功率
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tll_doc_")
        self._root, self._docs, self._claims = DC.ROOT, DC.DOCS, DC.CLAIMS
        DC.ROOT = self.tmp
        DC.DOCS = ["README.md"]
        DC.CLAIMS = os.path.join(self.tmp, "claims.yaml")
        os.makedirs(os.path.join(self.tmp, "config"), exist_ok=True)
        open(DC.CLAIMS, "w", encoding="utf-8").write(CLAIMS)

    def tearDown(self):
        DC.ROOT, DC.DOCS, DC.CLAIMS = self._root, self._docs, self._claims
        shutil.rmtree(self.tmp, ignore_errors=True)

    def readme(self, text):
        p = os.path.join(self.tmp, "README.md")
        open(p, "w", encoding="utf-8").write(text)
        return p

    def txt(self):
        return open(os.path.join(self.tmp, "README.md"), encoding="utf-8").read()


class TestDetection(Base):
    def test_matching_binding_passes(self):
        self.readme("| 成功 | <!--v:L0/首次发布成功率-->92.5%（86/93）<!--/v--> |")
        self.assertEqual(DC.check(vals=VALS), 0)

    def test_stale_value_fails(self):
        """核心用例：文档写 90%，指标是 92.5% → 必须退出码 1。"""
        self.readme("| 成功 | <!--v:L0/首次发布成功率-->90.0%（85/93）<!--/v--> |")
        self.assertEqual(DC.check(vals=VALS), 1)

    def test_unknown_key_fails(self):
        """指标改名/拼错不能静默通过。"""
        self.readme("<!--v:L0/不存在的指标-->1%<!--/v-->")
        self.assertEqual(DC.check(vals=VALS), 1)

    def test_no_binding_at_all_fails(self):
        """marker 被删光 → 永远绿，所以必须判失败。"""
        self.readme("# 只有文字的 README\n没有任何绑定点\n")
        self.assertEqual(DC.check(vals=VALS), 1)


class TestRequired(Base):
    def test_missing_required_key_fails(self):
        """必填绑定点不在文档里 → FAIL（防删 marker 逃避）。"""
        self.readme("| 在售 | <!--v:L0/端到端在售率-->99.4%（162/163）<!--/v--> |")
        self.assertEqual(DC.check(vals=VALS), 1)

    def test_required_present_passes(self):
        self.readme("| 成功 | <!--v:L0/首次发布成功率-->92.5%（86/93）<!--/v--> |")
        self.assertEqual(DC.check(vals=VALS), 0)


class TestWrite(Base):
    def test_write_fixes_then_idempotent(self):
        self.readme("| 成功 | <!--v:L0/首次发布成功率-->90.0%（85/93）<!--/v--> |\n"
                    "| 在售 | <!--v:L0/端到端在售率-->0<!--/v--> |")
        self.assertEqual(DC.check(vals=VALS), 1)
        DC.write(vals=VALS)
        self.assertEqual(DC.check(vals=VALS), 0)
        before = self.txt()
        DC.write(vals=VALS)                     # 再写一次不应有任何改动
        self.assertEqual(before, self.txt())
        self.assertIn("92.5%（86/93）", before)

    def test_write_keeps_unknown_key_untouched(self):
        """未知 key 不猜测替换，原样留着让 check 报错。"""
        self.readme("<!--v:L0/不存在-->保留我<!--/v-->")
        DC.write(vals=VALS)
        self.assertIn("<!--v:L0/不存在-->保留我<!--/v-->", self.txt())


class TestClaims(Base):
    def test_forbidden_phrase_fails(self):
        self.readme("<!--v:L0/首次发布成功率-->92.5%（86/93）<!--/v-->\n"
                    "全店 27 款在售。\n")
        self.assertEqual(DC.check(vals=VALS), 1)

    def test_allow_token_exempts_discussion_line(self):
        """变更记录里说「27 款 → 162 款」是讨论，不是断言，必须放行。"""
        self.readme("<!--v:L0/首次发布成功率-->92.5%（86/93）<!--/v-->\n"
                    "修正：27 款 → 162 款 <!--allow:claims-->\n")
        self.assertEqual(DC.check(vals=VALS), 0)

    def test_broken_regex_is_reported_not_crash(self):
        open(DC.CLAIMS, "w", encoding="utf-8").write(
            "forbidden.1: 未闭合(;;;坏正则\nrequired.1: L0/首次发布成功率\n")
        self.readme("<!--v:L0/首次发布成功率-->92.5%（86/93）<!--/v-->")
        self.assertEqual(DC.check(vals=VALS), 1)


class TestCanon(unittest.TestCase):
    def test_percent_carries_denominator(self):
        m = dict(value=0.925, unit="%", num=86, den=93)
        self.assertEqual(DC.canon(m), "92.5%（86/93）")

    def test_insufficient_is_not_zero(self):
        self.assertEqual(DC.canon(dict(value=None, unit="%", num=0, den=0)),
                         "INSUFFICIENT_DATA")

    def test_min_and_ratio_format(self):
        self.assertEqual(DC.canon(dict(value=5.68, unit="min", num=5.68, den=4)), "5.68")
        self.assertEqual(DC.canon(dict(value=4.0, unit="x", num=4.0, den=2)), "4.00×")


if __name__ == "__main__":
    unittest.main()
