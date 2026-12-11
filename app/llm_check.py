"""Is the optional model layer working? One call, no secrets printed.

    python3 -m app.llm_check

Prints the provider, the model, the endpoint, and either the model's text or the
exact error the provider returned. Use it before blaming the agent's answers on
the agent.
"""
from __future__ import annotations

import sys

from . import llm


def main() -> int:
    print(f"mode:      {llm.mode()}")
    print(f"provider:  {llm.provider() or '(none configured)'}")
    if not llm.available():
        print("no key: set OPENAI_API_KEY or ANTHROPIC_API_KEY (HNP_LLM=auto)")
        return 2
    which = llm.provider()
    if which != "stub":
        print(f"endpoint:  {llm._base(which)}")
        print(f"model:     {__import__('os').environ.get('HNP_LLM_MODEL') or '(provider default)'}")
    evidence = [("Shipping › Delivery windows",
                 "Standard shipping arrives in 3–5 business days after dispatch.")]
    draft = "Standard shipping arrives in 3–5 business days after dispatch.\n\nSource: Shipping › Delivery windows."
    text, meta = llm.polish("How long does standard shipping take?", draft, evidence)
    if meta.get("accepted"):
        print(f"\naccepted:  {text}")
        return 0
    print("\nnot accepted:", "; ".join(meta.get("reasons") or []))
    if llm.LAST_ERROR:
        print("provider said:", llm.LAST_ERROR)
    return 1


if __name__ == "__main__":
    sys.exit(main())
