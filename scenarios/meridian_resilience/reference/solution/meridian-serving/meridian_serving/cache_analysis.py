"""Output-neutral cache measurements."""
def improvement(baseline,optimized): return baseline-optimized
def improved(baseline,optimized,correctness): return correctness and baseline>optimized>0
