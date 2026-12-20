"""Specialize only the two checksum-pinned TTIR modules to the archived grid.

Interpret integer/mask/pointer SSA and loop carries. Represent a floating tile
as a sequence of dot steps so a single address trace serves many input sets.
Only the two accumulator forms in this pair are accepted.
"""
import ctypes
from dataclasses import dataclass
import re

import numpy as np


def require(ok, message):
    if not ok:
        raise ValueError(message)


def operands(line):
    return re.findall(r'%\w+', line)


def shape(line):
    return tuple(map(int, re.findall(r'tensor<([0-9x]+)x[!if]', line)[-1].split('x')))


def parse(lines):
    code = []
    for line in lines:
        if line == '}':
            return code
        if ' = scf.for ' in line:
            code.append((line, parse(lines)))
        else:
            code.append((line, None))
    raise ValueError('unclosed block')


@dataclass(frozen=True)
class Step:
    left: np.ndarray
    right: np.ndarray
    carry: bool


def quotient(a, b):
    require(np.all(b != 0), 'zero divisor')
    return np.sign(a) * np.sign(b) * (np.abs(a) // np.abs(b))


BINARY = {
    'addi': np.add, 'subi': np.subtract, 'muli': np.multiply,
    'divsi': quotient, 'remsi': lambda a, b: a - b * quotient(a, b),
    'andi': np.bitwise_and, 'cmpi slt': np.less, 'cmpi sge': np.greater_equal,
}


def interpret(code, env, pid, sizes):
    for line, body in code:
        if line.startswith('scf.yield'):
            return env[operands(line)[0]]
        if line.startswith('tt.store'):
            ptr, trace, mask = (env[v] for v in operands(line))
            require(ptr[0] == 2 and len(trace) == 16, 'unexpected store or trip count')
            return np.where(mask, ptr[1], -1), trace
        dst, rhs = line.split(' = ', 1)
        op = rhs.split()[0]
        if body is not None:
            iv, lo, hi, stride, acc, init = operands(rhs)
            value = env[init]
            for i in range(env[lo], env[hi], env[stride]):
                value = interpret(body, {**env, iv: np.int64(i), acc: value}, pid, sizes)
        elif op == 'arith.constant':
            if 'xf32' in rhs:
                require('dense<0.000000e+00>' in rhs, 'nonzero float initializer')
                value = ()  # empty trace means +0
            elif 'dense<' in rhs:
                value = np.full(shape(rhs), int(rhs.split('<')[1].split('>')[0]), np.int64)
            else:
                value = np.int64(rhs.split()[1])
        elif op == 'tt.get_program_id':
            value = np.int64(pid['xyz'.index(rhs.split()[1])])
        elif op == 'tt.make_range':
            end, start = map(int, re.findall(r'= (\d+) : i32', rhs))
            value = np.arange(start, end, dtype=np.int64)
        else:
            args = [env[v] for v in operands(rhs)]
            x = args[0]
            if op.startswith('arith.') and op != 'arith.addf':
                key = op.removeprefix('arith.')
                if key == 'cmpi':
                    key += ' ' + rhs.split()[1].rstrip(',')
                value = BINARY[key](*args)
                require(np.all((value >= -2**31) & (value < 2**31)), 'i32 overflow')
            elif op in ('tt.splat', 'tt.broadcast'):
                value = x if isinstance(x, str) else np.broadcast_to(x, shape(rhs))
            elif op == 'tt.expand_dims':
                value = np.expand_dims(x, int(re.search(r'axis = (\d+)', rhs)[1]))
            elif op == 'tt.addptr':
                value = (int(x), args[1])
            elif op == 'tt.load':
                base, offset = x
                require(args[2] == () and base in (0, 1), 'unexpected load')
                active = offset[args[1]]
                require(np.all((0 <= active) & (active < sizes[base])), 'load outside allocation')
                value = (base, np.where(args[1], offset, -1).astype(np.int32))
            elif op == 'tt.dot':
                a, b, initial = args
                require((a[0], b[0]) == (0, 1), 'bad dot operands')
                value = initial + (Step(a[1], b[1], True),)
            elif op == 'arith.addf':
                fresh = args[1]
                require(len(fresh) == 1, 'expected dot with zero initializer')
                value = x + (Step(fresh[0].left, fresh[0].right, False),)
            else:
                raise ValueError(line)
        env[dst] = value
    raise ValueError('missing store or yield')


def specialize(source, spec):
    lines = [s.strip() for s in source.splitlines() if s.strip()]
    code = parse(iter(lines[2:]))
    sizes = [a['n'] for a in spec['args'][:3]]
    env = {f'%arg{i}': str(i) for i in range(3)}
    plan = [interpret(code, env.copy(), pid, sizes) for pid in np.ndindex(*spec['grid'])]
    written = np.concatenate([addr[addr >= 0] for addr, _ in plan])
    require(len(np.unique(written)) == len(written), 'colliding stores')
    require(np.all(written < sizes[2]), 'out-of-bounds store')
    return plan


def native(path):
    fn = ctypes.CDLL(str(path.resolve())).dot
    def tile(rows):
        return np.ctypeslib.ndpointer(dtype=np.float32, shape=(rows, 16), flags='C_CONTIGUOUS')
    fn.argtypes = [tile(64), tile(16), tile(64), tile(64), ctypes.c_int]
    fn.restype = ctypes.c_int
    return fn


def evaluate(plan, inputs, dot, control=0):
    # The last element is the masked-load fallback, selected by index -1.
    a, b = [np.append(x, np.float32(0)) for x in inputs]
    zero = np.zeros((64, 16), dtype=np.float32)
    tiles = []
    with np.errstate(invalid='ignore', over='ignore', under='ignore'):
        for addr, trace in plan:
            acc = zero
            for step in trace:
                result = np.empty_like(zero)
                err = dot(a[step.left], b[step.right], acc if step.carry else zero, result, control)
                require(err == 0, 'host rounding mode is not nearest-even')
                acc = result if step.carry else np.add(acc, result)
            tiles.append(acc[addr >= 0])
    return np.concatenate(tiles)
