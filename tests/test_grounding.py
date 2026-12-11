"""Tests for the optional LLM layer and its grounding check.

Run:  python3 tests/test_grounding.py        (standard library only, no network)

The point of these tests is the *refusal* path: a model that invents a number, a
citation or a claim must never reach the customer, and the answer must fall back
to the deterministic template instead.
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import compose, llm                                   # noqa: E402
from app.agent import Agent, Session                           # noqa: E402
from app.retrieval import PolicyIndex                          # noqa: E402


EVIDENCE = [
    ("Shipping › Shipping costs",
     "Shipping costs are refunded only when the return is caused by our error "
     "(wrong item, damaged item, or a manufacturing fault)."),
    ("Shipping › Shipping costs",
     "Standard shipping is 5.95 USD, free on orders over 75 USD."),
]
DRAFT = ("Shipping costs are refunded only when the return is caused by our error "
         "(wrong item, damaged item, or a manufacturing fault).\n\n"
         "Source: Shipping › Shipping costs.")


class GroundingCheck(unittest.TestCase):
    def test_verbatim_answer_passes(self):
        ok, reasons = llm.check(DRAFT, EVIDENCE)
        self.assertTrue(ok, reasons)

    def test_polite_rewrite_passes(self):
        text = ("Of course — here is the rule: shipping costs are refunded only when "
                "the return is caused by our error, for example a wrong or damaged item. "
                "Source: Shipping › Shipping costs.")
        ok, reasons = llm.check(text, EVIDENCE)
        self.assertTrue(ok, reasons)

    def test_invented_number_is_rejected(self):
        text = ("Shipping costs are refunded within 90 days when the return is caused "
                "by our error. Source: Shipping › Shipping costs.")
        ok, reasons = llm.check(text, EVIDENCE)
        self.assertFalse(ok)
        self.assertTrue(any("90" in r for r in reasons), reasons)

    def test_invented_citation_is_rejected(self):
        text = DRAFT.replace("Shipping › Shipping costs", "Returns › Refund window")
        ok, reasons = llm.check(text, EVIDENCE)
        self.assertFalse(ok)
        self.assertTrue(any("citation" in r for r in reasons), reasons)

    def test_unsupported_claim_is_rejected(self):
        text = ("We also price-match any competitor and cover return postage worldwide. "
                "Source: Shipping › Shipping costs.")
        ok, reasons = llm.check(text, EVIDENCE)
        self.assertFalse(ok, reasons)

    def test_claim_stitched_from_scattered_words_is_rejected(self):
        # every word appears somewhere in the evidence, the claim does not
        text = ("Free items are caused by our error and costs are over 5.95. "
                "Source: Shipping › Shipping costs.")
        ok, reasons = llm.check(text, EVIDENCE)
        self.assertFalse(ok, reasons)

    def test_structured_facts_are_allowed_numbers(self):
        fact = "Order ORD-1017 total 42.50 USD, refund approved for 42.50 USD"
        text = "Your refund of 42.50 USD is approved. Source: Shipping › Shipping costs."
        ok, _ = llm.check(text, EVIDENCE)
        self.assertFalse(ok)
        ok, reasons = llm.check(text, EVIDENCE, facts=(fact,))
        self.assertTrue(ok, reasons)


def draft_and_chunks():
    """A draft taken from the retrieved evidence, the way the agent builds one."""
    idx = PolicyIndex()
    chunks = idx.search("do you refund the shipping cost on a return", k=4, boost_doc="Shipping")
    top = chunks[0]
    draft = f"{top.text}\n\nSource: {top.citation()}."
    return draft, chunks


class LayerBehaviour(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def test_no_model_returns_the_template(self):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ["HNP_LLM"] = "off"
        draft, chunks = draft_and_chunks()
        text, meta = compose.maybe_polish("do you refund the shipping cost", draft, chunks)
        self.assertEqual(text, draft)
        self.assertFalse(meta["accepted"])

    def test_hallucinating_model_falls_back_to_the_template(self):
        os.environ["HNP_LLM"] = "stub"
        os.environ["HNP_LLM_STUB"] = "hallucinate"
        draft, chunks = draft_and_chunks()
        text, meta = compose.maybe_polish("do you refund the shipping cost", draft, chunks)
        self.assertEqual(text, draft)
        self.assertFalse(meta["accepted"])
        self.assertNotIn("90 days", text)

    def test_stub_rewrite_is_accepted(self):
        os.environ["HNP_LLM"] = "stub"
        os.environ.pop("HNP_LLM_STUB", None)
        draft, chunks = draft_and_chunks()
        text, meta = compose.maybe_polish("do you refund the shipping cost", draft, chunks)
        self.assertTrue(meta["accepted"], meta.get("reasons"))
        self.assertNotEqual(text, draft)


class EndToEnd(unittest.TestCase):
    def test_agent_never_sends_an_ungrounded_rewrite(self):
        os.environ["HNP_LLM"] = "stub"
        os.environ["HNP_LLM_STUB"] = "hallucinate"
        agent = Agent()
        turn = agent.handle("How long does standard shipping take?", Session())
        self.assertEqual(turn.kind, "answer")
        self.assertNotIn("90 days", turn.text)
        self.assertIn("3–5 business days", turn.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
