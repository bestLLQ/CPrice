import struct, json, re, sys, os
import _prf_base as base

MASK64 = 0xFFFFFFFFFFFFFFFF
MASK32 = 0xFFFFFFFF

class Mem(base.Mem): pass
class CPU(base.CPU): pass

# Load the full disassembly from the data file alongside this module.
INSNS = {}
_HERE = (os.environ.get("SZ_PRF_DATA_DIR")
         or os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(_HERE, 'e268_insns.json'), 'r') as _f:
    _raw = json.load(_f)
for _k, _v in _raw.items():
    INSNS[int(_k, 16)] = (tuple(_v) if isinstance(_v, list) else _v)

# Operand parsing helper
def split_ops(ops):
    if not ops: return []
    return [p.strip() for p in ops.split(',')]

def is64(name):
    return name.startswith('x') or name=='sp'

def regidx(name):
    if name in ('wzr','xzr'): return 31
    if name == 'sp': return 31
    n = name.lstrip('wx')
    return int(n) if n.isdigit() else 31

def parse_imm(s):
    s = s.strip()
    if s.startswith('#'): s = s[1:]
    if s.startswith('-'):
        return -int(s[1:].replace('0x',''), 16) if '0x' in s else -int(s[1:])
    return int(s.replace('0x',''), 16) if '0x' in s else int(s)

def srcval(cpu, name, sf=True):
    if name in ('wzr','xzr'): return 0
    if name == 'sp': return cpu.sp if sf else (cpu.sp & MASK32)
    return cpu.r(regidx(name), sf)

# Branch condition evaluation
def cond_true(nzcv, c):
    return base.cond_true(nzcv, c)

COND_MAP = {'eq':0,'ne':1,'cs':2,'hs':2,'cc':3,'lo':3,'mi':4,'pl':5,'vs':6,'vc':7,
           'hi':8,'ls':9,'ge':0xa,'lt':0xb,'gt':0xc,'le':0xd,'al':0xe,'nv':0xf}

# PLT stub -> libc function. The decrypt round (0xe908 -> bf1c) calls these GOT
# stubs (0xb00-0xbd0) which aren't in the insn map; the runtime GOT entries are
# obfuscated, so we implement the libc semantics natively and return to LR.
# Identities inferred from caller argument patterns (identify_plt.py): 3-arg with
# w2=#imm size and w1=wzr -> memset; w1!=wzr -> memcpy; 1-arg -> malloc/free/strlen.
PLT_FUNCS = {
    0xb80: 'memcpy', 0xb90: 'memset', 0xb10: '__stack_chk_fail',
    0xba0: 'malloc', 0xb70: 'free', 0xb00: 'strlen', 0xb20: 'free',
    0xb40: 'memcpy', 0xb50: 'memcpy', 0xb60: 'memset', 0xbb0: 'strcpy',
}

# Heap base for our malloc emulation (far from stack/buffers).
_HEAP_NEXT = [0x50000000]

def _call_plt(fn, cpu, mem):
    """Emulate a libc PLT function. LR is already set by the caller; we just
    perform the side effect and set x0 (return value)."""
    if fn == 'memcpy':
        dst = cpu.r(0); src = cpu.r(1); n = cpu.r(2)
        mem.write(dst, mem.read(src, n)); cpu.x[0] = dst
    elif fn == 'memset':
        dst = cpu.r(0); val = cpu.r(1) & 0xff; n = cpu.r(2)
        mem.write(dst, bytes([val]) * n); cpu.x[0] = dst
    elif fn == 'malloc':
        n = cpu.r(0)
        cpu.x[0] = _HEAP_NEXT[0]
        _HEAP_NEXT[0] += (n + 0xf) & ~0xf
    elif fn == 'free':
        pass
    elif fn == 'strlen':
        s = cpu.r(0); n = 0
        while mem.read(s + n, 1)[0] != 0:
            n += 1
        cpu.x[0] = n
    elif fn == '__stack_chk_fail':
        pass
    elif fn == 'strcpy':
        dst = cpu.r(0); src = cpu.r(1); n = 0
        while mem.read(src + n, 1)[0] != 0:
            n += 1
        mem.write(dst, mem.read(src, n + 1)); cpu.x[0] = dst

def run_branch_aware(cpu, mem, start_pc, entry_lr, keybuf_addr, outbuf_addr, iv_addr, count, insns=None, max_instrs=20_000_000):
    """Run 0xe268 with proper branch resolution. keybuf/outbuf/iv already written.

    `insns` is optional; defaults to the module-level INSNS map.
    """
    if insns is None:
        insns = INSNS
    pc = start_pc
    instr_count = 0
    STOP = 0xdead0000
    while instr_count < max_instrs:
        if pc == STOP or pc == entry_lr:
            break
        rec = insns.get(pc)
        if rec is None:
            # Outside our map — likely a bl to another function that we handle specially
            # For now, if it's a bl target, set LR and continue (the target should be in map)
            # Actually, if pc not in INSNS, we may have stepped into data or outside.
            # This happens for bl to functions OUTSIDE [0xbd0,0xf000).
            # We handle bl specially (see below).
            break
        m, ops, insn = rec
        instr_count += 1
        
        # Handle branches
        if m == 'bl':
            tgt = parse_imm(ops)
            # PLT stub? emulate the libc function and return to pc+4.
            fn = PLT_FUNCS.get(tgt)
            if fn is not None:
                cpu.x[30] = (pc + 4) & MASK64
                _call_plt(fn, cpu, mem)
                pc = cpu.x[30]
                continue
            # call: set LR = pc+4, jump to target. Target should be in INSNS.
            cpu.x[30] = (pc + 4) & MASK64
            pc = tgt
            continue
        if m == 'ret':
            pc = cpu.x[30]
            continue
        if m == 'br':
            # br xn
            rn = regidx(split_ops(ops)[0])
            pc = cpu.r(rn)
            continue
        if m == 'blr':
            rn = regidx(split_ops(ops)[0])
            # blr to a function not in our map? e.g. __stack_chk_fail or similar
            target = cpu.r(rn)
            if target not in insns:
                # can't emulate — but maybe it's the stack guard check at end.
                # Just skip (return to LR)
                pc = cpu.x[30]
                continue
            cpu.x[30] = (pc+4) & MASK64
            pc = target
            continue
        if m == 'b':
            tgt = parse_imm(ops)
            pc = tgt
            continue
        if m.startswith('b.'):
            cond = COND_MAP[m[2:]]
            tgt = parse_imm(ops)
            if cond_true(cpu.nzcv, cond):
                pc = tgt
            else:
                pc = pc + 4
            continue
        if m in ('cbz','cbnz'):
            parts = split_ops(ops)
            rn = regidx(parts[0]); is64r = is64(parts[0])
            val = cpu.r(rn, is64r)
            bits = 64 if is64r else 32
            tgt = parse_imm(parts[1])
            zero = (val & ((1<<bits)-1)) == 0
            taken = zero if m=='cbz' else (not zero)
            pc = tgt if taken else pc+4
            continue
        if m in ('tbz','tbnz'):
            parts = split_ops(ops)
            rn = regidx(parts[0]); is64r = is64(parts[0])
            val = cpu.r(rn, is64r)
            bits = 64 if is64r else 32
            # tbz xn, #bit, #target
            bit = parse_imm(parts[1])
            tgt = parse_imm(parts[2])
            bitset = (val >> bit) & 1
            taken = (not bitset) if m=='tbz' else bitset
            pc = tgt if taken else pc+4
            continue
        
        # Non-branch: use base.step()
        base.step(cpu, mem, pc, m, ops, insn)
        pc = pc + 4
    
    return instr_count

if __name__ == '__main__':
    # self-test: run the business case, compare to unicorn
    import pickle
    st = pickle.load(open('/tmp/e268_entry_state.pkl','rb'))
    COUNT = 0x248
    cap_kb = bytes.fromhex("7b2261624b657973223a5b226162746573745f6465766963655f6c6f67696e5f3230323274657374222c22707573685f7765636861745f6c6f67696e5f66697273745f616274657374225d2c226163636f756e745369676e223a223262333063633735313463326464386239316331666262333961616462616563222c226163636f756e7454696d657374616d70223a")
    cap_iv = bytes.fromhex("19b6be1101f92c05f9299cb80529f92c")
    
    mem = Mem(); cpu = CPU(mem)
    mem.write(0x70000000+0x28, struct.pack('<Q', 0xdeadbeefcafebabe))
    mem.write(st['sp'] & ~0xFFF, st['sp_mem'])
    cpu.x[0]=st['x0']; cpu.x[1]=COUNT; cpu.x[2]=st['x2']; cpu.x[3]=st['x3']
    cpu.sp=st['sp']; cpu.x[30]=0xdead0000
    mem.write(st['x0']&~0xFFF, st['x0_mem'])
    mem.write(st['x0'], cap_kb.ljust(COUNT, b'\x00'))
    mem.write(st['x2']&~0xFFF, st['x2_mem'])
    mem.write(st['x3']&~0xFFF, st['x3_mem'])
    mem.write(st['x3'], cap_iv.ljust(32,b'\x00'))
    
    n = run_branch_aware(cpu, mem, 0xe268, 0xdead0000, st['x0'], st['x2'], st['x3'], COUNT)
    out = mem.read(st['x2'], 8)
    print('branch-aware: %d instrs, block0=%s %s' % (n, out.hex(), 'MATCH' if out.hex()=='006fe9b9240f1ff3' else 'NO'))
