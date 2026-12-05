#!/usr/bin/env python3

import os, struct, glob, unicorn, unicorn.arm64_const as ac
from unicorn import (Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_CODE,
                     UC_HOOK_MEM_FETCH_UNMAPPED, UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED)

_HERE = os.path.dirname(os.path.abspath(__file__))
_DUMP = os.path.join(_HERE, 'resources', 'runtime_dump')

IMG_BASE   = 0x721ce80000
IMG_SIZE   = 0x2C0000
STACK      = 0x7f000000
STACK_SZ   = 0x100000
TLS        = 0x70000000
ARENA      = 0x63000000
ARENA_SZ   = 0x2000000
STOP       = 0xdead0000

ENVELOPE   = 0x17520
CERT_OFF   = 0x20b24
INIT_FUNCS = (0x2bc0, 0x5a54, 0x8e1c, 0xbb34, 0x1976c)

PLT = {0xb00: 'atoi', 0xb10: 'stack_chk', 0xb20: 'free', 0xb30: 'nopt',
       0xb40: 'sprintf', 0xb50: 'memcpy', 0xb60: 'strlen', 0xb70: 'malloc',
       0xb80: 'memcpy', 0xb90: 'memset', 0xba0: 'free', 0xbb0: 'strcpy', 0xbc0: 'nopt'}


class IVEmu:

    def __init__(self):
        img = open(os.path.join(_DUMP, 'snap26528.bin'), 'rb').read()
        heaps = [(int(f.rsplit('_', 1)[1].split('.')[0], 16), open(f, 'rb').read())
                 for f in sorted(glob.glob(os.path.join(_DUMP, 'snap26528_heap_*.bin')))]
        mu = self.mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        mu.mem_map(IMG_BASE, IMG_SIZE, UC_PROT_ALL); mu.mem_write(IMG_BASE, img)
        for a, d in heaps:
            mu.mem_map(a & ~0xFFF, (len(d) + 0xFFF) & ~0xFFF, UC_PROT_ALL); mu.mem_write(a, d)
        mu.mem_map(STACK, STACK_SZ, UC_PROT_ALL)
        mu.mem_map(TLS, 0x2000, UC_PROT_ALL)
        mu.mem_write(TLS + 0x28, struct.pack('<Q', 0xCAFE5AFE5A5A5A5A))
        mu.mem_map(ARENA, ARENA_SZ, UC_PROT_ALL)
        self.brk = ARENA + 0x10000
        self._iv = None
        mu.hook_add(UC_HOOK_CODE, self._on_code, begin=IMG_BASE + 0xb00, end=IMG_BASE + 0xc04)
        mu.hook_add(UC_HOOK_CODE, self._on_d8f0, begin=IMG_BASE + 0xd8f0, end=IMG_BASE + 0xd8f4)
        mu.hook_add(UC_HOOK_MEM_FETCH_UNMAPPED, self._fetch)
        mu.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED, self._bad)
        for fv in INIT_FUNCS:
            self._start(0, (), timeout_ms=25000, steps=8000000)


    def rd(self, a, n): return bytes(self.mu.mem_read(a, n))
    def wr(self, a, b): self.mu.mem_write(a, b)
    def alloc(self, n):
        n = (n + 15) & ~15
        p = self.brk; self.brk += n; return p

    def _cstr(self, a, lim=8192):
        out = b''
        if not a: return out
        while len(out) < lim:
            try: c = self.rd(a + len(out), 1)
            except Exception: return out
            if c == b'\x00': break
            out += c
        return out


    def _on_code(self, uc, addr, size, user):
        off = addr - IMG_BASE
        name = PLT.get(off)
        if not name: return
        R = uc.reg_read; W = uc.reg_write
        x0, x1, x2 = R(ac.UC_ARM64_REG_X0), R(ac.UC_ARM64_REG_X1), R(ac.UC_ARM64_REG_X2)
        x30 = R(ac.UC_ARM64_REG_X30)
        if name == 'strlen':
            W(ac.UC_ARM64_REG_X0, 0 if x0 == 0 else len(self._cstr(x0)))
        elif name == 'memset':
            self.wr(x0, bytes([x1 & 0xFF]) * x2); W(ac.UC_ARM64_REG_X0, x0)
        elif name == 'memcpy':
            self.wr(x0, self.rd(x1, x2)); W(ac.UC_ARM64_REG_X0, x0)
        elif name == 'strcpy':
            s = self._cstr(x1); self.wr(x0, s + b'\x00'); W(ac.UC_ARM64_REG_X0, x0)
        elif name == 'malloc':
            W(ac.UC_ARM64_REG_X0, self.alloc(max(x0, 16)))
        elif name in ('free', 'nopt', 'stack_chk'):
            pass
        elif name == 'atoi':
            try: W(ac.UC_ARM64_REG_X0, int(self._cstr(x0).strip() or b'0'))
            except Exception: W(ac.UC_ARM64_REG_X0, 0)
        elif name == 'sprintf':
            self._sprintf(x0, x1, x2, x30)
        W(ac.UC_ARM64_REG_PC, x30)

    def _sprintf(self, dest, fmtp, a2, x30):
        import re
        R = self.mu.reg_read
        fmt = self._cstr(fmtp, 256)
        args = [a2, R(ac.UC_ARM64_REG_X3), R(ac.UC_ARM64_REG_X4), R(ac.UC_ARM64_REG_X5)]
        sp = R(ac.UC_ARM64_REG_SP)
        out = b''; ai = 0; j = 0
        while j < len(fmt):
            if fmt[j:j + 1] != b'%':
                out += fmt[j:j + 1]; j += 1; continue
            m = re.match(rb'%(-?0?\d*)([dsxXc])', fmt[j:])
            if not m:
                out += fmt[j:j + 1]; j += 1; continue
            j += len(m.group(0)); typ = m.group(2)
            try:
                v = args[ai] if ai < len(args) else struct.unpack('<Q', self.rd(sp + (ai - 4) * 8, 8))[0]
            except Exception:
                v = 0
            ai += 1
            if typ == b's':   out += self._cstr(v)
            elif typ == b'c': out += bytes([v & 0xFF])
            elif typ == b'd': out += b'%d' % (v - (1 << 32) if 0 < v < (1 << 33) else v)
            else:
                hx = b'%x' % (v & 0xFFFFFFFF); out += hx.upper() if typ == b'X' else hx
        self.wr(dest, out + b'\x00')

    def _on_d8f0(self, uc, addr, size, user):
        x3 = uc.reg_read(ac.UC_ARM64_REG_X3)
        try: self._iv = self.rd(x3, 16)
        except Exception: pass

    def _fetch(self, m, access, a, size, value, u):
        pg = a & ~0xFFF
        if IMG_BASE <= pg < IMG_BASE + IMG_SIZE: return False
        try:
            m.mem_map(pg, 0x1000, UC_PROT_ALL)
            m.mem_write(pg, struct.pack('<I', 0xD65F03C0) * 0x400)
            return True
        except Exception:
            return False

    def _bad(self, m, access, a, size, value, u):
        pg = a & ~0xFFF
        if 0x60000000 <= a < 0x8000000000:
            try:
                m.mem_map(pg, 0x1000, UC_PROT_ALL); return True
            except Exception:
                pass
        return a < 0x1000000


    def _start(self, fv, args=(), timeout_ms=20000, steps=2000000):
        R = self.mu.reg_read; W = self.mu.reg_write
        for i, a in enumerate(args):
            W(getattr(ac, 'UC_ARM64_REG_X%d' % i), a)
        W(ac.UC_ARM64_REG_SP, STACK + STACK_SZ - 0x8000)
        W(ac.UC_ARM64_REG_TPIDR_EL0, TLS)
        W(ac.UC_ARM64_REG_X30, STOP)
        try:
            self.mu.emu_start(IMG_BASE + fv, STOP, timeout=timeout_ms * 1000, count=steps)
            return 'ok'
        except Exception as e:
            return 'ERR %s' % e

    def iv(self, uuid_str: str, plaintext: bytes = b'', timeout_ms: int = 60000):
        self.brk = ARENA + 0x10000
        self._iv = None
        plat = self.alloc(32); self.wr(plat, b'android\x00')
        ptp = self.alloc(0x1000); self.wr(ptp, plaintext)
        up = self.alloc(64); self.wr(up, uuid_str.encode() + b'\x00')
        o4 = self.alloc(64); o5 = self.alloc(64)
        certp = IMG_BASE + CERT_OFF
        self._start(ENVELOPE, (plat, ptp, len(plaintext), up, o4, o5, certp, 0),
                    timeout_ms=timeout_ms, steps=200000000)
        return self._iv


def iv_for(uuid_str: str, plaintext: bytes = b'') -> bytes:
    return IVEmu().iv(uuid_str, plaintext)


if __name__ == '__main__':
    import sys, time
    pairs = [("8f69cefd-ea7c-4493-9357-912963f631a8", "1266049d9034eeed0a9a4a7eb4c1e15d"),
             ("64d27285-042e-4392-85fb-bcd77e2ec91d", "b2bb671b5bec0af080cd9345c93bb14b"),
             ("c121fc1b-abca-4ee3-821d-801305be08d9", "242fd0b8757cbd8b85bdaf677f5ff34c"),
             ("160c705f-a4e0-4b44-aa95-aa8200208ba7", "a36e02591d8c128e9a989cb008d78264"),
             ("2f65d00a-406e-427c-b9b0-893fecb762ae", "686306e7e775a4147725506abe553869"),
             ("fe6473a5-a82a-44cb-a602-a31739f9592a", "f6a5738b123ba6b7dd0d4eb9cbbe5668")]
    ok = True
    for u, wv in pairs:
        t0 = time.time(); iv = iv_for(u); dt = time.time() - t0
        good = iv is not None and iv.hex() == wv
        ok &= good
        print("%-40s %s  %s  (%.2fs)" % (u, wv, 'PASS' if good else 'FAIL', dt))
    print('ALL PASS' if ok else 'FAILED')
    sys.exit(0 if ok else 1)
