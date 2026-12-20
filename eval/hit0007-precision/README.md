# HIT-0007 · Compare dot accumulation on H100

Does moving the loop carry into the dot affect the compiled result when
starting from TTIR? For [this pair](../../bug-report/triton/ttir-broad/HIT-0007)
the answer depends on the input precision. The reference uses a separate
addition. The candidate starts the dot with the running sum.

## Recorded device results

| TTIR precision | Bounded pairs with different bits | Reference MAE | Candidate MAE | Sparse output zero |
|---|---:|---:|---:|---|
| TF32x3 | 0 / 246,016 | 2.7861e-7 | 2.7861e-7 | +0 vs +0 |
| IEEE | 211,674 / 246,016 | 2.8326e-7 | 5.9315e-7 | +0 vs 2⁻²⁵ |

For IEEE the candidate had 2.094× the mean absolute error (MAE) of the
reference across eight seeds, with higher MAE on each seed. The candidate
nevertheless returned the exact mathematical answer on the sparse input.
A bit difference by itself says nothing about which result is more accurate.

The original measurements used two H100 allocations with the same toolchain.
Both included the same archived GPU IR controls, whose output bits and
binaries were stable across jobs. In the IEEE TTIR pair the generated PTX
contained 128 scalar FMAs per kernel and eight vs zero explicit float32
adds. In the TF32x3 pair both versions added the running sum after the
warp-group dots. Both emitted six TF32 matrix instructions.

The comparison starts at TTIR and bypasses the Python frontend. It covers
one transposed convolution and 30,752 of 984,064 positions per launch.
The precision setting alone does not establish a requirement to preserve
the separate rounding step. This is a numerical regression experiment,
not a verdict about the general legality of the rewrite.

## Reproduce

Use Python 3.10+ with NumPy. Check input generation without a GPU first.

```sh
python eval/hit0007-precision/run.py --check-inputs
```

For device execution, use an H100 with PyTorch and the Triton and LLVM
revisions in [h100.json](h100.json). The original environment used Python
3.12.3, PyTorch 2.9.0a0+145a3a7bda.nv25.10, NumPy 2.1.0 and ptxas 12.9.86.
Inputs were frozen with NumPy 2.2.6. Use a fresh directory per process.
Allow about 1.5 GB for the two runs.

```sh
out=$(mktemp -d)
for n in 1 2; do
  TRITON_CACHE_DIR="$out/cache-$n" CUDA_CACHE_PATH="$out/cuda-$n" \
    python eval/hit0007-precision/run.py --run "$out/run-$n"
done
python eval/hit0007-precision/run.py --review "$out/run-1" "$out/run-2"
```

This portable runner collects both TTIR precisions in one allocation.
It omits the archived TTGIR controls. Each process records compiler output,
environment, and five complete buffers per arm and input. Review checks
replica stability, inactive positions, 8,192 guard slots, finite values and
per-arm hashes before accepting the recorded observations. Keep the output
directory for diagnosis if a check fails. Other toolchains may produce
different results.

## Inputs and oracle

Only the TTIR input precision attribute changes between the two precision
settings. Seeds 11, 23, 37, 53, 71, 89, 107 and 127 use NumPy PCG64,
drawing signed int32 values in [−65536, 65536] for the input then weights
and scaling by 2⁻¹⁶. An independent spatial convolution accumulates int64
products and scales the sum by 2⁻³². All sums fit exactly in binary64.
Each seed has equal weight. Repeats test stability and do not add samples.

Seed 0 denotes a deterministic witness with products [−1] then [1, 2⁻²⁵]
in successive tiles. It is excluded from the means. The recorded SHA-256
digests cover contiguous little-endian float32 bytes in reference, candidate
order, with outputs in ascending written-address order. The archived
observations were recomputed from both processes of each job.
