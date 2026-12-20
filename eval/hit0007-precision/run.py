"""HIT-0007 TTIR precision comparison. Run on SM90 or review saved buffers on CPU."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
CASE = HERE.parents[1] / 'bug-report/triton/ttir-broad/HIT-0007'
ARMS = ('reference', 'candidate')
MODES = ('tf32x3', 'ieee')
SEEDS = (11, 23, 37, 53, 71, 89, 107, 127)
ADDR = np.arange(984064).reshape(32, 32, 31, 31)[:2, :16].ravel()
SIZE = 984064 + 8192
UNTOUCHED = np.ones(SIZE, dtype=bool)
UNTOUCHED[ADDR] = False
SENTINEL = -12345
OPTIONS = dict(num_warps=4, enable_fp_fusion=False, enable_reflect_ftz=False)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inputs(seed):
    sizes = (524288, 18432)
    if seed == 0:
        x, w = (np.zeros(n, np.float32) for n in sizes)
        for c, v in [(0, -1), (16, 1), (17, 2**-25)]:
            x[256*c], w[288*c + 4] = v, 1
        return (x, w), None
    rng = np.random.Generator(np.random.PCG64(seed))
    raw = [rng.integers(-65536, 65537, n, dtype=np.int32) for n in sizes]
    values = [a.astype(np.float32) * np.float32(2**-16) for a in raw]
    # Scatter exact products into a padded stride-2 transposed convolution.
    # At most 256 terms of magnitude <= 2**32 contribute at each output.
    x = raw[0].astype(np.int64).reshape(32, 64, 16, 16)[:2]
    w = raw[1].astype(np.int64).reshape(64, 32, 3, 3)[:, :16]
    padded = np.zeros((2, 16, 33, 33), dtype=np.int64)
    for y in range(3):
        for z in range(3):
            padded[:, :, y:y+32:2, z:z+32:2] += np.einsum('bchw,co->bohw', x, w[:, :, y, z])
    return values, padded[:, :, 1:-1, 1:-1].ravel().astype(np.float64) * 2**-32


def source(arm, precision):
    data = (CASE / (arm + '.ttir')).read_bytes()
    require(data.count(b'inputPrecision = tf32x3') == 1, 'unexpected dot count')
    return data.replace(b'inputPrecision = tf32x3', b'inputPrecision = ' + precision.encode())


def active(buffer):
    require(buffer.size == SIZE, 'buffer length')
    require(np.all(buffer[UNTOUCHED] == SENTINEL), 'guard or inactive output changed')
    values = buffer[ADDR]
    require(np.isfinite(values).all(), 'nonfinite output')
    return values


def collect(dest):
    import torch
    import triton
    from triton.backends.compiler import GPUTarget

    require(torch.cuda.get_device_capability() == (9, 0), 'requires SM90')
    dest.mkdir(parents=True, exist_ok=False)
    env = dict(command=sys.argv, host=platform.platform(), python=sys.version, numpy=np.__version__,
               triton=triton.__version__, torch=torch.__version__, cuda=torch.version.cuda,
               gpu=torch.cuda.get_device_name(), options=OPTIONS, grid=[32, 1, 1], repeats=5)
    (dest / 'environment.json').write_text(json.dumps(env, indent=2) + '\n')
    for mode in MODES:
        for arm in ARMS:
            folder = dest / mode / arm
            folder.mkdir(parents=True)
            ir = folder / (arm + '.ttir')
            ir.write_bytes(source(arm, mode))
            kernel = triton.compile(str(ir), target=GPUTarget('cuda', 90, 32), options=OPTIONS)
            for stage in ('ttgir', 'llir', 'ptx', 'cubin'):
                data = kernel.asm[stage]
                (folder / ('kernel.' + stage)).write_bytes(data if isinstance(data, bytes) else data.encode())
            output = torch.empty(SIZE, device='cuda', dtype=torch.float32)
            for seed in (0, *SEEDS):
                host, _ = inputs(seed)
                args = [torch.from_numpy(a).cuda() for a in host]
                for i in range(5):
                    output.fill_(SENTINEL)
                    kernel[(32, 1, 1)](*args, output)
                    torch.cuda.synchronize()
                    data = output.cpu().numpy()
                    data.tofile(folder / f'{seed}-{i}.bin')
                    active(data)
                for original, actual in zip(host, args):
                    require(original.tobytes() == actual.cpu().numpy().tobytes(), 'input mutated')


def measure(a, b, exact):
    row = dict(different=int(np.count_nonzero(a.view('<u4') != b.view('<u4'))),
               hashes=[digest(v.tobytes()) for v in (a, b)])
    if exact is None:
        row['first_bits'] = [f'{v.view("<u4")[0]:08x}' for v in (a, b)]
    else:
        row['mae'] = [float(np.abs(v - exact).mean()) for v in (a, b)]
    return row


def review(folders):
    require(len({f.resolve() for f in folders}) == 2, 'two separate runs required')
    result = {}
    for mode in MODES:
        rows = {}
        for seed in (0, *SEEDS):
            _, exact = inputs(seed)
            pair = []
            for arm in ARMS:
                first = None
                for folder in folders:
                    path = folder / mode / arm
                    require((path / (arm + '.ttir')).read_bytes() == source(arm, mode), 'source drift')
                    for i in range(5):
                        raw = (path / f'{seed}-{i}.bin').read_bytes()
                        if first is None:
                            first = raw
                        require(raw == first, f'unstable output {path}, seed {seed}, repeat {i}')
                pair.append(active(np.frombuffer(first, '<f4')))
            rows[str(seed)] = measure(*pair, exact)
        result[mode] = rows
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--run', type=Path, metavar='NEW_DIR')
    action.add_argument('--review', type=Path, nargs=2, metavar=('FIRST', 'SECOND'))
    action.add_argument('--check-inputs', action='store_true')
    args = parser.parse_args()
    record = json.loads((HERE / 'h100.json').read_text())
    for mode in MODES:
        for arm in ARMS:
            require(digest(source(arm, mode)) == record['ir'][mode][arm], 'TTIR mismatch')
    for seed in (0, *SEEDS):
        values, _ = inputs(seed)
        require([digest(v.tobytes()) for v in values] == record['inputs'][str(seed)], 'input mismatch')
    if args.run:
        collect(args.run)
    elif args.review:
        observed = review(args.review)
        print(json.dumps(observed, indent=2, allow_nan=False))
        require(observed == record['outputs'], 'results differ from recorded H100 observations')
    else:
        print('Four TTIR hashes and nine input pairs verified.')


if __name__ == '__main__':
    main()
