"""CPU-only replay for the archived HIT-0007 pair and a scalar Z3 check."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

import numpy as np
import z3

from ttir import evaluate, native, require, specialize

HERE = Path(__file__).resolve().parent
CASE = HERE.parents[1] / 'bug-report/triton/ttir-broad/HIT-0007'
HASHES = {
    'reference.ttir': 'd7af33a341e535a63c7ddf79eb136af34542829f9ff906b8d672c4e780d86695',
    'candidate.ttir': 'd5a5884c99c36488a66284979d3575577805bc627ea993d317e7a574f9aea91c',
    'spec.json': '7f098351ab308d86e64265fef268b3896e99a4bf199b358d2aaca6efbf74b0e9',
}
TINY = 2**-25


def scalar_checks():
    """Allow any binary32 result for the second tile, even NaN or infinity."""
    fp = z3.Float32()
    x = z3.FP('tile', fp)
    neg = z3.FPVal(-1, fp)
    for mode in (z3.RNE(), z3.RNA(), z3.RTP(), z3.RTN(), z3.RTZ()):
        for target, expected in [(TINY, z3.unsat), (0, z3.sat), (2**-23, z3.sat)]:
            solver = z3.Solver()
            solver.set(random_seed=0, timeout=30000)
            solver.add(z3.fpEQ(z3.fpAdd(mode, neg, x), z3.FPVal(target, fp)))
            actual = solver.check()
            require(actual == expected, (mode, target, actual, expected))
        print(mode, 'target unreachable, both controls reachable')


def plans_for_pair():
    sources = {}
    for name, digest in HASHES.items():
        data = (CASE / name).read_bytes()
        require(hashlib.sha256(data).hexdigest() == digest, 'changed input ' + name)
        sources[name] = data.decode()
    spec = json.loads(sources['spec.json'])
    plans = [specialize(sources[k + '.ttir'], spec) for k in ('reference', 'candidate')]
    for (out, left), (other, right) in zip(*plans, strict=True):
        require(np.array_equal(out, other), 'different store maps')
        for a, b in zip(left, right, strict=True):
            require(not a.carry and b.carry, 'unexpected initializers')
            require(np.array_equal(a.left, b.left) and np.array_equal(a.right, b.right),
                    'different load maps')
    addresses = np.concatenate([o[o >= 0] for o, _ in plans[0]])
    expected = np.arange(984064).reshape(32, 32, 31, 31)[:2, :16].ravel()
    require(np.array_equal(np.sort(addresses), expected), 'coverage mismatch')
    return plans, addresses, [a['n'] for a in spec['args'][:2]]


def witness(sizes, mask):
    x, w = [np.zeros(n, np.float32) for n in sizes]
    for bit, (channel, value) in enumerate(((0, -1), (16, 1), (17, TINY))):
        if mask & (1 << bit):
            x[channel * 256] = value
            w[channel * 288 + 4] = 1
    return x, w


def concrete_checks(dot):
    plans, addresses, sizes = plans_for_pair()
    pos = np.flatnonzero(addresses == 0).item()
    for mode, label in [(0, 'ordered FMA'), (2, 'separate multiply and add')]:
        for mask in range(8):
            inputs = witness(sizes, mask)
            a, b = [evaluate(plan, inputs, dot, mode).view(np.uint32) for plan in plans]
            require(addresses[a != b].tolist() == ([0] if mask == 7 else []), (label, mask))
        require((a[pos], b[pos]) == (0, 0x33000000), 'unexpected witness bits')
        print(f'{label}: {a[pos]:08x} vs {b[pos]:08x}, all seven proper subsets agree')
    # Same terms but the small addend reaches -1 before cancellation.
    reverse = [evaluate(plan, witness(sizes, 7), dot, 1).view(np.uint32) for plan in plans]
    require(np.array_equal(*reverse) and reverse[0][pos] == 0, 'reverse-order control')


if __name__ == '__main__':
    scalar_checks()
    with tempfile.TemporaryDirectory() as tmp:
        library = Path(tmp) / 'dot.so'
        subprocess.run(['cc', '-std=c11', '-O2', '-ffp-contract=off', '-fno-fast-math',
                        '-fPIC', '-shared', str(HERE / 'dot.c'), '-lm', '-o', str(library)],
                       check=True)
        concrete_checks(native(library))
