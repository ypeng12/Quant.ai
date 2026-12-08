import os

# Existing runner tests exercise the 5-minute policy-artifact path. The production
# default is gap_continuation_v1, which has its own tests (test_gap_continuation.py).
os.environ.setdefault("QUANT_STRATEGY", "quant_policy")
