# HIT-0007 · A finite witness for the dot accumulator

Run from the repository root with Python 3.10+, NumPy, z3-solver and a C11
compiler with libm. No GPU or Triton installation is required.

```sh
python eval/hit0007-rounding/check.py
```

The [archived pair](../../bug-report/triton/ttir-broad/HIT-0007) moves the
loop carry from an explicit float32 add into a zero-initialized dot. The
script checks the input hashes before interpreting the two specific TTIR
files. It compares their load and store maps over grid (32, 1, 1) and checks
the 30,752 active outputs. The interpreter handles only this pair.

## Concrete model

At output zero, activate channels 0, 16 and 17 with unit weights. The
nonzero products in successive tiles are [−1] and [1, 2⁻²⁵]. All others
are zero. With ascending channels and round-to-nearest-even, the separate
second dot rounds to 1, so the addition returns +0. Starting the dot at −1
cancels the 1 first and returns 2⁻²⁵, the exact mathematical result.

Expect bits `00000000` and `33000000` at address zero only. All seven proper
subsets agree. The witness survives when products round separately. Reversing
channel order makes both results +0. This last control matters because a
carried implementation need not preserve the small term.

## What follows independently of reduction order

Assume tile one returned −1 exactly and the second dot returns a binary32 x.
If x ≤ 1, the sum is nonpositive. The next float above 1 is 1 + 2⁻²³,
so a positive result cannot be as small as 2⁻²⁵. Z3 checks this for any
binary32 x under all five IEEE rounding modes, with reachable targets 0
and 2⁻²³ as controls. Solver seed is 0. An unknown answer fails the check.

The conclusion concerns an explicit, separately rounded addition. The
experiment does not establish Triton's permission to remove that rounding
step, prove whole-program equivalence, or prescribe a reduction order for
TF32x3. It leaves the validator's verdict policy unchanged.
