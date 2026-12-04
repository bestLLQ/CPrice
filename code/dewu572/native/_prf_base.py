#!/usr/bin/env python3
"""Pure-Python PRF v2: interpret the pre-decoded trace using capstone's operand info.
Branches no-op (PC fixed). csel evaluates condition from live flags.
This is the straight-line program transpilation."""
import struct, sys, json

# 预解码的指令 trace（仅 _prf_base.compute_prf_full 自检路径用）。
# 实际业务加密走 _prf_runner.run_branch_aware → base.step，不读 TRACE，
# 故文件缺失时降级为 None 即可，不要在 import 期崩溃整条 PRF 链路。
try:
    TRACE = json.load(open('/tmp/prf_decoded_v3.json'))  # [pc, mnemonic, op_str, insn_word]
except FileNotFoundError:
    TRACE = None

STACK_BASE = 0x7f000000
SP_INIT    = STACK_BASE + 0x80000
TLS_BASE   = 0x70000000
HEAP_BASE  = 0x60000000
OUT_BUF    = 0x53000000
KEY_BUF    = 0x600002e0
IV_BUF     = 0x52000000
MASK64 = 0xFFFFFFFFFFFFFFFF
MASK32 = 0xFFFFFFFF

class Mem:
    def __init__(self):
        self.pages = {}
    def _pg(self, addr):
        p = addr & ~0xFFF
        pg = self.pages.get(p)
        if pg is None:
            pg = bytearray(0x1000); self.pages[p] = pg
        return pg
    def read(self, addr, size):
        return bytes(self._pg(addr+i)[(addr+i)&0xFFF] for i in range(size))
    def write(self, addr, data):
        for i,b in enumerate(data):
            self._pg(addr+i)[(addr+i)&0xFFF] = b

class CPU:
    def __init__(self, mem):
        self.x = [0]*31
        self.sp = 0
        # NZCV as 4-bit: (N<<3)|(Z<<2)|(C<<1)|V. Unicorn starts Z=1 -> 0b0100.
        self.nzcv = 0x4
        self.mem = mem
    def r(self, idx, sf=True):
        # In data-processing ops (csel, add reg, etc), reg 31 = WZR/XZR = 0.
        # In load/store/add-sp/sub-sp, reg 31 = SP. Callers pass is_sp=True for those.
        if idx == 31:
            return 0
        v = self.x[idx]
        return v if sf else (v & MASK32)
    def r_sp(self, sf=True):
        v = self.sp
        return v if sf else (v & MASK32)
    def w(self, idx, val, sf=True):
        if idx == 31:
            self.sp = (val & MASK64) if sf else (val & MASK32)
        elif sf:
            self.x[idx] = val & MASK64
        else:
            # 32-bit write: zero-extend into 64-bit (matches AArch64 W-reg write)
            self.x[idx] = val & MASK32

def sext(v, bits):
    return v - (1<<bits) if v & (1<<(bits-1)) else v

def ror(v, amt, bits):
    amt %= bits; m=(1<<bits)-1; v&=m
    return ((v>>amt)|(v<<(bits-amt)))&m if amt else v

# Parse operands like "w19, w22, w19" or "[sp, #0x1e8]" or "w22, #0x9b27, lsl #16"
def parse_regs(ops):
    """Extract register indices and immediates from operand string."""
    pass  # We'll do targeted parsing in step()

def cond_true(nzcv, c):
    n=(nzcv>>3)&1; z=(nzcv>>2)&1; cc=(nzcv>>1)&1; v=nzcv&1
    return {
        0x0: z==1, 0x1: z==0, 0x2: cc==1, 0x3: cc==0,
        0x4: n==1, 0x5: n==0, 0x6: v==1, 0x7: v==0,
        0x8: cc==1 and z==0, 0x9: cc==0 or z==1,
        0xa: n==v, 0xb: n!=v, 0xc: z==0 and n==v, 0xd: z==1 or n!=v,
        0xe: True, 0xf: True
    }[c]

# Pre-build a dispatch table for each unique (mnemonic, operand-pattern)
# For simplicity, handle each mnemonic generically with re parsing.

import re

def compute_prf_full(iv16, count=0x88):
    if TRACE is None:
        raise RuntimeError(
            "/tmp/prf_decoded_v3.json 不存在；该路径是旧的自检 trace，"
            "业务加密请用 dewu_prf.encrypt（走 _prf_runner.run_branch_aware）")
    mem = Mem()
    cpu = CPU(mem)
    mem.write(TLS_BASE+0x28, struct.pack("<Q", 0xdeadbeefcafebabe))
    mem.write(OUT_BUF, b'\x00'*0x200)
    mem.write(KEY_BUF, b'\x00'*0x200)
    mem.write(IV_BUF, iv16.ljust(32,b'\x00'))
    cpu.x[0]=OUT_BUF; cpu.x[1]=count; cpu.x[2]=KEY_BUF; cpu.x[3]=IV_BUF; cpu.sp=SP_INIT
    for pc, m, ops, insn in TRACE:
        step(cpu, mem, pc, m, ops, insn)
    return mem.read(KEY_BUF, 0x90)

def compute_prf(iv16, count=0x88):
    return compute_prf_full(iv16, count)[:16]

def regidx(name):
    """'w19'->19, 'x22'->22, 'wzr'->31, 'sp'->31"""
    if name in ('wzr','xzr'): return 31
    if name == 'sp': return 31
    n = name.lstrip('wx')
    return int(n) if n.isdigit() else 31

def is64(name):
    return name.startswith('x') or name=='sp'

def parse_imm(s):
    s = s.strip()
    if s.startswith('#'): s = s[1:]
    if s.startswith('-'):
        return -int(s[1:].replace('0x',''), 16) if '0x' in s else -int(s[1:])
    return int(s.replace('0x',''), 16) if '0x' in s else int(s)

# Decode bitmask immediate (for and/orr/eor #imm)
def decode_imm_bits(insn, sf):
    n = (insn>>22)&1; immr=(insn>>16)&0x3F; imms=(insn>>10)&0x3F
    bits = 64 if sf else 32
    # determine element size
    if bits==32:
        len_val = 5; imms &= 0x1F
    else:
        if n==1: len_val=6
        elif imms>>4==0: len_val=5
        elif imms>>3==0: len_val=4
        elif imms>>2==0: len_val=3
        elif imms>>1==0: len_val=2
        elif imms>>0==0: len_val=1
        else: return 0
    esize = 1 << len_val
    levels = esize - 1
    s = imms & levels; r = immr & levels
    if s == levels: return 0
    welem = (1 << (s+1)) - 1
    r = r % esize
    welem = ((welem >> r) | (welem << (esize-r))) & ((1<<esize)-1)
    imm = 0
    for i in range(0, bits, esize):
        imm |= welem << i
    return imm & ((1<<bits)-1)

def srcval(cpu, name, sf=True):
    """Read a register operand by name: 'sp'->sp, 'wzr'/'xzr'->0, 'w19'/'x22'->reg."""
    if name in ('wzr','xzr'):
        return 0
    if name == 'sp':
        return cpu.sp if sf else (cpu.sp & MASK32)
    return cpu.r(regidx(name), sf)

def set_flags_sub(cpu, a, b, result, bits):
    """Set NZCV for a subtraction (a - b). a,b are unsigned in bits-width."""
    n = 1 if result & (1<<(bits-1)) else 0
    z = 1 if result == 0 else 0
    # ARM subtraction: C = NOT borrow = 1 if a >= b (unsigned)
    c = 1 if a >= b else 0
    # V = signed overflow
    sa = a if a < (1<<(bits-1)) else a - (1<<bits)
    sb = b if b < (1<<(bits-1)) else b - (1<<bits)
    sr = sa - sb
    v = 1 if (sr < -(1<<(bits-1)) or sr > (1<<(bits-1))-1) else 0
    cpu.nzcv = (n<<3)|(z<<2)|(c<<1)|v

def set_flags_add(cpu, a, b, result, bits):
    """Set NZCV for an addition (a + b)."""
    n = 1 if result & (1<<(bits-1)) else 0
    z = 1 if result == 0 else 0
    c = 1 if (a + b) > ((1<<bits)-1) else 0
    sa = a if a < (1<<(bits-1)) else a - (1<<bits)
    sb = b if b < (1<<(bits-1)) else b - (1<<bits)
    sr = sa + sb
    v = 1 if (sr < -(1<<(bits-1)) or sr > (1<<(bits-1))-1) else 0
    cpu.nzcv = (n<<3)|(z<<2)|(c<<1)|v

def set_flags_logic(cpu, result, bits):
    """Set NZCV for logical ops (and/orr/eor). C=0, V=0."""
    n = 1 if result & (1<<(bits-1)) else 0
    z = 1 if result == 0 else 0
    cpu.nzcv = (n<<3)|(z<<2)|0|0

def step(cpu, mem, pc, m, ops, insn):
    # Branches: no-op for PC (trace already has the sequence), but bl sets LR
    if m == 'bl':
        cpu.x[30] = (pc + 4) & MASK64
        return
    if m in ('b','b.eq','b.ne','b.ge','b.lt','b.gt','b.le','b.cs','b.cc','b.hi','b.ls','b.mi','b.pl','b.vs','b.vc','b.al','ret','br','blr','b.eq','b.hs','b.lo'):
        return
    
    # Determine operand size. For most ops bit31=sf, but for load/store the size
    # field differs; capstone's operand name (w/x) is authoritative there.
    if m in ('str','strh','strb','stur','sturh','sturb','stp',
             'ldr','ldrh','ldrb','ldur','ldurh','ldurb','ldp','ldrsw','ldrsb','ldrsh'):
        # Use the FIRST register operand's width. ldrsw/ldrsb/ldrsh are sign-extended loads
        # (destination is always X reg). strb/strh are sized by mnemonic.
        first_reg = split_ops(ops)[0]
        sf = is64(first_reg)
        if m in ('ldrsw','ldrsb','ldrsh'):
            sf = True
        bits = 64 if sf else 32
    else:
        sf = (insn >> 31) & 1
        bits = 64 if sf else 32

    # cmp (subs wzr) - set flags only
    if m == 'cmp':
        parts = split_ops(ops)
        rn = regidx(parts[0]); is64a = is64(parts[0])
        b = parts[1]
        a = cpu.r(rn, is64a) & ((1<<bits)-1)
        if b.startswith('#'):
            imm = parse_imm(b) & ((1<<bits)-1)
            result = (a - imm) & ((1<<bits)-1)
            set_flags_sub(cpu, a, imm, result, bits)
        else:
            # could be "w22" or "w22, lsl #N" etc - simplified
            rm = regidx(b); bval = cpu.r(rm, is64(b)) & ((1<<bits)-1)
            result = (a - bval) & ((1<<bits)-1)
            set_flags_sub(cpu, a, bval, result, bits)
        return

    # subs - set flags + write result
    if m == 'subs':
        parts = split_ops(ops)
        rd = regidx(parts[0]); is64d=is64(parts[0])
        rn = regidx(parts[1]); is64n=is64(parts[1])
        a = cpu.r(rn, is64n) & ((1<<bits)-1)
        b = parts[2]
        if b.startswith('#'):
            imm = parse_imm(b) & ((1<<bits)-1)
            result = (a - imm) & ((1<<bits)-1)
            set_flags_sub(cpu, a, imm, result, bits)
        else:
            rm = regidx(b); bval = cpu.r(rm, is64(b)) & ((1<<bits)-1)
            result = (a - bval) & ((1<<bits)-1)
            set_flags_sub(cpu, a, bval, result, bits)
        if rd != 31: cpu.w(rd, result, is64d)
        return
    
    # csel/csinc
    if m in ('csel','csinc'):
        parts = split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        rm=regidx(parts[2]); b=cpu.r(rm,is64(parts[2]))
        cond_str = parts[3]
        cond_map={'eq':0,'ne':1,'cs':2,'hs':2,'cc':3,'lo':3,'mi':4,'pl':5,'vs':6,'vc':7,'hi':8,'ls':9,'ge':0xa,'lt':0xb,'gt':0xc,'le':0xd,'al':0xe}
        cond = cond_map[cond_str]
        if cond_true(cpu.nzcv, cond):
            result = a
        elif m == 'csinc':
            result = (b+1) & ((1<<bits)-1)
        else:
            result = b
        cpu.w(rd, result, is64d)
        return
    
    # cinc/cinv (aliases: CINC increments when cond TRUE; CINV inverts when cond TRUE)
    if m == 'cinc':
        parts = split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        cond_str=parts[2]
        cond_map={'eq':0,'ne':1,'lt':0xb,'ge':0xa,'gt':0xc,'le':0xd,'cs':2,'cc':3,'lo':3,'hs':2,'mi':4,'pl':5,'vs':6,'vc':7,'hi':8,'ls':9,'al':0xe}
        cond=cond_map[cond_str]
        result = (a+1)&((1<<bits)-1) if cond_true(cpu.nzcv,cond) else a
        cpu.w(rd, result, is64d)
        return
    if m == 'cinv':
        parts = split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        cond_str=parts[2]
        cond_map={'eq':0,'ne':1,'lt':0xb,'ge':0xa,'gt':0xc,'le':0xd,'cs':2,'cc':3,'lo':3,'hs':2,'mi':4,'pl':5,'vs':6,'vc':7,'hi':8,'ls':9,'al':0xe}
        cond=cond_map[cond_str]
        result = (~a)&((1<<bits)-1) if cond_true(cpu.nzcv,cond) else a
        cpu.w(rd, result, is64d)
        return

    # cset (alias of csinc with rm=31)
    if m in ('cset','csetm'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        cond_str=parts[1]
        cond_map={'eq':0,'ne':1,'lt':0xb,'ge':0xa,'gt':0xc,'le':0xd,'cs':2,'cc':3,'lo':3,'hs':2,'mi':4,'pl':5,'vs':6,'vc':7,'hi':8,'ls':9,'al':0xe}
        cond=cond_map[cond_str]
        if m=='cset':
            result = 1 if cond_true(cpu.nzcv,cond) else 0
        else:
            result = 0 if cond_true(cpu.nzcv,cond) else ((1<<bits)-1)
        cpu.w(rd, result, is64d)
        return
    
    # mov (register) / mov (immediate = movz)
    if m == 'mov':
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        b=parts[1]
        if b.startswith('#'):
            cpu.w(rd, parse_imm(b) & ((1<<bits)-1), is64d)
        elif b in ('wzr','xzr'):
            cpu.w(rd, 0, is64d)
        elif b.startswith('w') or b.startswith('x') or b=='sp':
            cpu.w(rd, cpu.r(regidx(b), is64(b)), is64d)
        else:
            # could be special reg
            pass
        return
    
    # movz/movn
    if m in ('movz','movn'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        imm=parse_imm(parts[1])
        shift=0
        if len(parts)>2 and 'lsl' in parts[2]:
            shift=parse_imm(parts[2].split('#')[1])
        if m=='movz': cpu.w(rd, (imm<<shift)&((1<<bits)-1), is64d)
        else: cpu.w(rd, (~(imm<<shift))&((1<<bits)-1), is64d)
        return
    
    # movk
    if m == 'movk':
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        imm=parse_imm(parts[1])
        shift=0
        if len(parts)>2 and 'lsl' in parts[2]:
            shift=parse_imm(parts[2].split('#')[1])
        cur=cpu.r(rd,is64d)
        mask=0xFFFF<<shift
        cpu.w(rd, (cur & ~mask) | ((imm<<shift)&mask), is64d)
        return
    
    # add/sub immediate  (only when the 2nd operand starts with '#')
    _parts_a = split_ops(ops)
    if m in ('add','adds','sub') and len(_parts_a)>2 and _parts_a[2].strip().startswith('#'):
        parts=_parts_a
        rd=regidx(parts[0]); is64d=is64(parts[0])
        a=srcval(cpu, parts[1], is64(parts[1]))
        b=parts[2]
        imm=parse_imm(b)
        if m.startswith('add'):
            result=(a+imm)&((1<<bits)-1)
        else:
            result=(a-imm)&((1<<bits)-1)
        if m=='adds':
            if m.startswith('add'): set_flags_add(cpu, a, imm, result, bits)
            else: set_flags_sub(cpu, a, imm, result, bits)
        cpu.w(rd, result, is64d)
        return
    
    # add/sub register (shifted/extended)
    if m in ('add','sub'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        a=srcval(cpu, parts[1], is64(parts[1]))
        # the second operand may be split across parts[2:], e.g. "x20, lsl #1" or "w19, uxth"
        b_str = ', '.join(parts[2:])
        if 'lsl' in b_str:
            comps = re.split(r'[,\s]+', b_str)
            rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1])
            bval=(bval<<sh)&((1<<bits)-1)
        elif 'lsr' in b_str:
            comps = re.split(r'[,\s]+', b_str)
            rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1])
            bval=(bval>>sh)&((1<<bits)-1)
        elif 'asr' in b_str:
            comps = re.split(r'[,\s]+', b_str)
            rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1])
            bval=(sext(bval,bits)>>sh)&((1<<bits)-1)
        elif 'uxth' in b_str or 'uxtw' in b_str or 'sxtw' in b_str or 'uxtb' in b_str or 'sxth' in b_str:
            comps = re.split(r'[,\s]+', b_str)
            rm_name=comps[0]; bval=srcval(cpu, rm_name, True)
            ext=comps[-1] if 'lsl' not in comps[-1] else ''
            if 'uxth' in b_str: bval=(bval&0xFFFF)
            elif 'uxtw' in b_str: bval=(bval&MASK32)
            elif 'uxtb' in b_str: bval=(bval&0xFF)
            elif 'sxtw' in b_str: bval=sext(bval&MASK32,32)&MASK64
            elif 'sxth' in b_str: bval=sext(bval&0xFFFF,16)&MASK64
        else:
            bval=srcval(cpu, b_str, is64(b_str))
        if m=='add': result=(a+bval)&((1<<bits)-1)
        else: result=(a-bval)&((1<<bits)-1)
        cpu.w(rd, result, is64d)
        return
    
    # and/orr/eor/ands immediate
    parts0 = split_ops(ops)
    if m in ('and','orr','eor','ands','bic','orn') and any(p.strip().startswith('#') for p in parts0[1:]):
        parts=parts0
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        imm=decode_imm_bits(insn, sf)
        if m=='and': result=a&imm
        elif m=='orr': result=a|imm
        elif m=='eor': result=a^imm
        elif m=='ands':
            result=a&imm
            set_flags_logic(cpu, result, bits)
        cpu.w(rd, result&((1<<bits)-1), is64d)
        return

    # and/orr/eor register (shifted)
    if m in ('and','orr','eor','bic','orn','ands'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        # the third operand may be split across parts[2:] e.g. "w22, lsr #7"
        b_str = ', '.join(parts[2:])
        if 'lsr' in b_str:
            comps=re.split(r'[,\s]+',b_str); rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1]); bval=(bval>>sh)&((1<<bits)-1)
        elif 'lsl' in b_str:
            comps=re.split(r'[,\s]+',b_str); rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1]); bval=(bval<<sh)&((1<<bits)-1)
        elif 'asr' in b_str:
            comps=re.split(r'[,\s]+',b_str); rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1]); bval=(sext(bval,bits)>>sh)&((1<<bits)-1)
        elif 'ror' in b_str:
            comps=re.split(r'[,\s]+',b_str); rm_name=comps[0]; bval=srcval(cpu, rm_name, is64(rm_name))
            sh=parse_imm(comps[-1].split('#')[-1]); bval=ror(bval,sh,bits)
        else:
            bval=srcval(cpu, b_str, is64(b_str))
        if m=='and': result=a&bval
        elif m=='orr': result=a|bval
        elif m=='eor': result=a^bval
        elif m=='ands':
            result=a&bval
            set_flags_logic(cpu, result, bits)
        cpu.w(rd, result&((1<<bits)-1), is64d)
        return
    
    # lsl/lsr/asr/ror immediate (alias of ubfm)
    if m in ('lsl','lsr','asr','ror'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        sh=parse_imm(parts[2])
        if m=='lsl': result=(a<<sh)&((1<<bits)-1)
        elif m=='lsr': result=(a>>sh)&((1<<bits)-1)
        elif m=='asr': result=(sext(a,bits)>>sh)&((1<<bits)-1)
        else: result=ror(a,sh,bits)
        cpu.w(rd, result, is64d)
        return
    
    # ubfx/sbfx/bfi/bfxil/bfm/ubfm/sbfm
    if m in ('ubfx','sbfx','bfi','bfxil','bfm','ubfm','sbfm'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        if m in ('ubfx','sbfx','ubfm','sbfm'):
            # ubfx/sbfx rd, rn, #lsb, #width
            lsb=parse_imm(parts[2]); width=parse_imm(parts[3])
            if m in ('ubfx','ubfm'):
                result=(a>>lsb)&((1<<width)-1)
            else:
                val=(a>>lsb)&((1<<width)-1)
                result=sext(val,width)&((1<<bits)-1)
        elif m in ('bfi','bfxil','bfm'):
            # capstone bfi: rd, rn, #lsb, #width  (width, not msb)
            # bfxil: rd, rn, #lsb, #width
            lsb=parse_imm(parts[2]); width=parse_imm(parts[3])
            msb = lsb + width - 1
            mask=(((1<<(msb+1))-1)&~((1<<lsb)-1))&((1<<bits)-1)
            result=(cpu.r(rd,is64d)&~mask)|((a<<lsb)&mask)
        cpu.w(rd, result&((1<<bits)-1), is64d)
        return
    
    # sxtw/uxtw/uxth/sxth (alias of sbfm/ubfm)
    if m in ('sxtw','uxtw','uxth','uxtb','sxth','sxtb','sxtx','uxtx'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        if m=='uxtw': result=a&MASK32
        elif m=='uxth': result=a&0xFFFF
        elif m=='uxtb': result=a&0xFF
        elif m=='sxtw': result=sext(a&MASK32,32)&MASK64
        elif m=='sxth': result=sext(a&0xFFFF,16)&MASK64
        elif m=='sxtb': result=sext(a&0xFF,8)&MASK64
        else: result=a
        cpu.w(rd, result, is64d)
        return
    
    # mul/madd/msub/udiv/sdiv
    if m in ('mul','madd','msub','umull','smull'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        if m=='mul':
            rn=regidx(parts[1]); rm=regidx(parts[2])
            result=cpu.r(rn,is64(parts[1]))*cpu.r(rm,is64(parts[2]))
        elif m=='madd':
            rn=regidx(parts[1]); rm=regidx(parts[2]); ra=regidx(parts[3])
            result=cpu.r(ra,is64(parts[3]))+cpu.r(rn,is64(parts[1]))*cpu.r(rm,is64(parts[2]))
        elif m=='msub':
            rn=regidx(parts[1]); rm=regidx(parts[2]); ra=regidx(parts[3])
            result=cpu.r(ra,is64(parts[3]))-cpu.r(rn,is64(parts[1]))*cpu.r(rm,is64(parts[2]))
        cpu.w(rd, result&((1<<bits)-1), is64d)
        return
    if m in ('udiv','sdiv'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); rm=regidx(parts[2])
        a=cpu.r(rn,is64(parts[1]))&((1<<bits)-1)
        b=cpu.r(rm,is64(parts[2]))&((1<<bits)-1)
        if m=='udiv':
            result=(a//b) if b else 0
        else:
            sa=sext(a,bits); sb=sext(b,bits)
            # truncated division toward zero
            q=abs(sa)//abs(sb) if sb else 0
            if (sa<0) != (sb<0): q=-q
            result=q & ((1<<bits)-1)
        cpu.w(rd, result, is64d)
        return
    
    # neg/mvn (aliases of sub/subs with first operand = xzr)
    if m in ('neg','negs','mvn'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        b=parts[1]
        if b.startswith('#'):
            imm=parse_imm(b)
        else:
            imm=srcval(cpu, b, is64(b))
        if m=='mvn':
            result=(~imm)&((1<<bits)-1)
        else:
            result=(-imm)&((1<<bits)-1)
            if m=='negs':
                set_flags_sub(cpu, 0, imm, result, bits)
        cpu.w(rd, result, is64d)
        return

    # rev/rev16/rbit/clz
    if m in ('rev','rev16','rev32','rbit','clz','cls'):
        parts=split_ops(ops)
        rd=regidx(parts[0]); is64d=is64(parts[0])
        rn=regidx(parts[1]); a=cpu.r(rn,is64(parts[1]))
        if m=='rev':
            if bits==32: result=int.from_bytes(struct.pack("<I",a&MASK32),'big')
            else: result=int.from_bytes(struct.pack("<Q",a),'big')
        elif m=='rev16':
            if bits==32:
                h0=a&0xFFFF; h1=(a>>16)&0xFFFF
                result=(int.from_bytes(struct.pack("<H",h0),'big')<<16)|int.from_bytes(struct.pack("<H",h1),'big')
            else:
                result=int.from_bytes(struct.pack("<Q",a),'big')  # simplified
        elif m=='clz':
            cnt=0
            for i in range(bits-1,-1,-1):
                if a&(1<<i): break
                cnt+=1
            result=cnt
        else: result=a
        cpu.w(rd, result, is64d)
        return
    
    # === Load/Store ===
    if m in ('str','strh','strb','stur','sturh','sturb','stp'):
        do_store(cpu, mem, m, ops, sf, bits, insn)
        return
    if m in ('ldr','ldrh','ldrb','ldur','ldurh','ldurb','ldp','ldrsw','ldrsw','ldrsb','ldrsh','ldrxt'):
        do_load(cpu, mem, m, ops, sf, bits, insn)
        return
    
    # mrs
    if m == 'mrs':
        parts=split_ops(ops)
        rd=regidx(parts[0])
        cpu.w(rd, TLS_BASE, True)
        return
    
    # unknown
    sys.stderr.write("UNKNOWN 0x%05x: %s %s (insn=0x%08x)\n" % (pc, m, ops, insn))
    raise ValueError("unknown %s" % m)

def split_ops(ops):
    """Split operand string on commas, respecting [] brackets."""
    parts = []
    depth = 0
    cur = ''
    for ch in ops:
        if ch == '[':
            depth += 1; cur += ch
        elif ch == ']':
            depth -= 1; cur += ch
        elif ch == ',' and depth == 0:
            parts.append(cur.strip()); cur = ''
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts

def do_store(cpu, mem, m, ops, sf, bits, insn):
    parts=split_ops(ops)
    rt=regidx(parts[0])
    if m == 'stp':
        # stp rt1, rt2, [Rn, #imm]   (also [Rn, #imm]! pre-index, [Rn], #imm post-index)
        rt2=regidx(parts[1])
        # The memory operand may span parts[2:] for post-index: [sp], #0x60
        mem_str = ', '.join(parts[2:])
        scale = 8 if sf else 4
        addr, post_update, post_val, base_reg = resolve_mem_pair(cpu, mem_str, scale)
        val  = cpu.r(rt,  sf)
        val2 = cpu.r(rt2, sf)
        if sf:
            mem.write(addr,   struct.pack("<Q", val))
            mem.write(addr+8, struct.pack("<Q", val2))
        else:
            mem.write(addr,   struct.pack("<I", val  & MASK32))
            mem.write(addr+4, struct.pack("<I", val2 & MASK32))
        if post_update:
            cpu.w(base_reg, post_val, True)
        return
    # generic single register store: str/strh/strb/stur/sturh/sturb
    mem_str = parts[1]
    addr = resolve_mem(cpu, mem_str)
    val = cpu.r(rt, sf)
    if m in ('strb','sturb'): mem.write(addr, bytes([val&0xFF]))
    elif m in ('strh','sturh'): mem.write(addr, struct.pack("<H",val&0xFFFF))
    elif m in ('str','stur'):
        if sf: mem.write(addr, struct.pack("<Q",val))
        else: mem.write(addr, struct.pack("<I",val&MASK32))

def do_load(cpu, mem, m, ops, sf, bits, insn):
    parts=split_ops(ops)
    rt=regidx(parts[0])
    if m == 'ldp':
        rt2=regidx(parts[1])
        # The memory operand may span parts[2:] for post-index: [sp], #0x60
        mem_str=', '.join(parts[2:])
        scale=8 if sf else 4
        addr, post_update, post_val, base_reg = resolve_mem_pair(cpu, mem_str, scale)
        if sf:
            cpu.w(rt,  int.from_bytes(mem.read(addr,8),'little'), True)
            cpu.w(rt2, int.from_bytes(mem.read(addr+8,8),'little'), True)
        else:
            cpu.w(rt,  int.from_bytes(mem.read(addr,4),'little'), False)
            cpu.w(rt2, int.from_bytes(mem.read(addr+4,4),'little'), False)
        if post_update:
            cpu.w(base_reg, post_val, True)
        return
    # generic single register load
    mem_str = parts[1]
    addr = resolve_mem(cpu, mem_str)
    if m in ('ldrb','ldurb','ldrsb'):
        v=mem.read(addr,1)[0]
        if m=='ldrsb': v=sext(v,8)&MASK64
        cpu.w(rt,v,False if m!='ldrsb' else True)
    elif m in ('ldrh','ldurh','ldrsh'):
        v=int.from_bytes(mem.read(addr,2),'little')
        if m=='ldrsh': v=sext(v,16)&MASK64
        cpu.w(rt,v,False if m!='ldrsh' else True)
    elif m in ('ldr','ldur'):
        if sf: v=int.from_bytes(mem.read(addr,8),'little'); cpu.w(rt,v,True)
        else: v=int.from_bytes(mem.read(addr,4),'little'); cpu.w(rt,v,False)
    elif m=='ldrsw':
        v=int.from_bytes(mem.read(addr,4),'little'); cpu.w(rt, sext(v,32)&MASK64, True)

def resolve_mem(cpu, mem_str):
    """Parse [Rn, #imm] / [Rn] / [Rn, Rm, (lsl|sxtw...) (#N)?] -> address."""
    inner = mem_str[mem_str.index('[')+1:mem_str.rindex(']')]
    comps = [c.strip() for c in inner.split(',')]
    base = srcval(cpu, comps[0], True)
    if len(comps)==1:
        return base & MASK64
    second = comps[1]
    if second.startswith('#'):
        return (base + parse_imm(second)) & MASK64
    # register index, optional shift/extend in comps[2]
    idx = srcval(cpu, second, True)
    if len(comps) > 2:
        ext = comps[2]
        if 'sxtw' in ext:
            idx = sext(idx & MASK32, 32) & MASK64
        elif 'uxtw' in ext:
            idx = idx & MASK32
        elif 'sxth' in ext:
            idx = sext(idx & 0xFFFF, 16) & MASK64
        elif 'uxth' in ext:
            idx = idx & 0xFFFF
        elif 'sxtb' in ext:
            idx = sext(idx & 0xFF, 8) & MASK64
        elif 'uxtb' in ext:
            idx = idx & 0xFF
        if 'lsl' in ext:
            sh = parse_imm(ext.split('lsl')[1].split('#')[1]) if '#' in ext else 0
            idx = (idx << sh) & MASK64
        elif '#' in ext:  # "sxtw #1" style
            sh = parse_imm(ext.split('#')[1])
            idx = (idx << sh) & MASK64
    return (base + idx) & MASK64

def resolve_mem_pair(cpu, mem_str, scale):
    """For stp/ldp. Returns (addr, post_update, post_val, base_reg)."""
    # post-index: [Rn], #imm
    if '], #' in mem_str:
        bracket = mem_str.split('],')[0] + ']'
        inner = bracket[bracket.index('[')+1:bracket.rindex(']')]
        base_reg = regidx(inner.strip())
        post_imm = parse_imm(mem_str.split('#')[-1])
        base = srcval(cpu, inner.strip(), True)
        return base & MASK64, True, (base + post_imm) & MASK64, base_reg
    bang = mem_str.endswith('!')
    inner = mem_str[1:mem_str.rindex(']')]   # strip the outer [ ... ]
    if bang:
        inner = mem_str[1:mem_str.rindex('!')-1]
    comps = [c.strip() for c in inner.split(',')]
    base_reg = regidx(comps[0])
    base = srcval(cpu, comps[0], True)
    if len(comps) > 1 and comps[1].startswith('#'):
        offset = parse_imm(comps[1])
        addr = (base + offset) & MASK64
        if bang:
            cpu.w(base_reg, addr, True)
        return addr, False, 0, base_reg
    return base & MASK64, False, 0, base_reg

if __name__ == '__main__':
    iv = bytes.fromhex("1122334402f8785b877ee143f85b7802")
    try:
        result = compute_prf_full(iv)
    except Exception as e:
        sys.stderr.write("Error: %s\n" % e)
        import traceback; traceback.print_exc()
        sys.exit(1)
    for i in range(9):
        blk = result[i*16:(i+1)*16]
        print('  block%d: %s %s' % (i, blk[:8].hex(), blk[8:].hex()))
    exp0 = "1379dbead6f4f033"
    exp8 = "1ace9fb324171018"
    print("block0 PRF: %s  expected=%s  %s" % (result[:8].hex(), exp0, "PASS" if result[:8].hex()==exp0 else "FAIL"))
    print("block8 PRF: %s  expected=%s  %s" % (result[0x80:0x88].hex(), exp8, "PASS" if result[0x80:0x88].hex()==exp8 else "FAIL"))
