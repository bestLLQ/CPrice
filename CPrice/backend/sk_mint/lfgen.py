#!/usr/bin/env python3

import os, sys, io, json, struct, random, argparse, contextlib, zlib

def _find_sk_mint_dir():
    env_dir = (os.environ.get('SZ_MINT_DIR') or '').strip()
    base = os.path.dirname(os.path.abspath(__file__))
    root = getattr(sys, '_MEIPASS', '')
    candidates = [c for c in (env_dir, base) if c]
    if root:
        candidates.append(os.path.join(root, 'backend', 'sk_mint'))
    for c in candidates:
        if os.path.isfile(os.path.join(c, 'assets', 'libszstone.so')):
            return c
    return base


HERE = _find_sk_mint_dir()
if HERE not in sys.path:
    sys.path.insert(0, HERE)
D = os.path.join(HERE, 'assets')
for k, v in [('SZ_VFS', os.path.join(D, 'vfs.json')),
             ('SZ_POPEN', os.path.join(D, 'popen.json')),
             ('SZ_PROPS', os.path.join(D, 'props.json'))]:
    os.environ.setdefault(k, v)

from harness import Sz
from unicorn.arm64_const import *
from unicorn import UC_HOOK_CODE


def _pairs(buf):
    out = []
    for ent in buf.split(b'\x1d'):
        if not ent:
            continue
        n, _, v = ent.partition(b'\x1c')
        out.append((n.decode('latin1'), v.decode('latin1')))
    return out


def patch_field(buf, name, newval):
    key = b'\x1d' + name.encode() + b'\x1c'
    i = buf.find(key)
    if i < 0:

        head = name.encode() + b'\x1c'
        if buf.startswith(head):
            i, key = 0, head
        else:
            raise SystemExit('field %s not found in ARG' % name)
    s = i + len(key)
    e = buf.find(b'\x1d', s)
    if e < 0:
        e = len(buf)
    old = buf[s:e]
    nv = newval.encode('latin1')
    if len(nv) != len(old):
        nv = (nv + b'0' * len(old))[:len(old)]
    return buf[:s] + nv + buf[e:]


def identity_md5(ssaid, dbra, dmf, dme):
    import hashlib
    h = hashlib.md5((ssaid + dbra + dmf + dme).encode('latin1')).hexdigest()
    return h[:16], h[16:32]


def set_identity(argbuf, ssaid, *, tkuid=None, dcm=None, dcmn=None, dsenm=None,
                 smid=None, sk=None):
    f = dict(_pairs(argbuf))
    dmc, nmc = identity_md5(ssaid, f.get('dbra', ''), f.get('dmf', ''), f.get('dme', ''))
    for k, v in (('ifaid', ssaid), ('iaid', ssaid), ('dmc', dmc)):
        try:
            argbuf = patch_field(argbuf, k, v)
        except SystemExit:
            pass
    info = {'ssaid': ssaid, 'dmc': dmc, 'nmc': nmc}
    for k, v in (('tkuid', tkuid), ('dcm', dcm), ('dcmn', dcmn), ('dsenm', dsenm),
                 ('smid', smid), ('bssm', smid), ('sk', sk)):
        if v is None:
            continue
        try:
            argbuf = patch_field(argbuf, k, v)
            info[k] = v
        except SystemExit:
            pass
    return argbuf, info


def gen(argbuf, dump_pt=False):
    sz = Sz(); sz.run_init_array()
    arr = sz.new_array(argbuf)
    S = {}
    def h(uc, addr, size, ud):
        if addr == 0xfc42c:
            x28 = uc.reg_read(UC_ARM64_REG_X28)
            S['len'] = struct.unpack('<Q', uc.mem_read(x28 + 0x3f0, 8))[0]
            S['in'] = bytes(sz.rd(struct.unpack('<Q', uc.mem_read(x28 + 0x3f8, 8))[0], S['len']))
        elif addr == 0x16b200:
            sp = uc.reg_read(UC_ARM64_REG_SP); x27 = uc.reg_read(UC_ARM64_REG_X27)
            S['L1'] = struct.unpack('<I', uc.mem_read(sp + 0x10b0, 4))[0]
            S['L2'] = struct.unpack('<I', uc.mem_read(sp + 0x107c, 4))[0]
            S['osrc'] = struct.unpack('<Q', uc.mem_read(x27 + 0xfa0, 8))[0]
    ks = [sz.uc.hook_add(UC_HOOK_CODE, h, begin=a, end=a)
          for a in ((0xfc42c, 0x16b200) if dump_pt else (0x16b200,))]
    with contextlib.redirect_stdout(io.StringIO()):
        sz.call(0x152430, [sz.env, 0x4000, arr, 1, 0, 0], count=300000000)
    for k in ks:
        sz.uc.hook_del(k)
    body = bytes(sz.rd(S['osrc'], S['L1'] + S['L2'] + 8))
    pt = None
    if dump_pt and 'in' in S:
        try:
            pt = zlib.decompress(S['in'])
        except Exception:
            pt = None
    return body, pt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sk', required=True, help='要写进 CT.sk 的令牌（92 字符）')
    ap.add_argument('--smid', default='', help='可选：一并写进 CT 的 smid/bssm（62 字符，如 AVD 的 sp_smid）')
    ap.add_argument('--arg', default=os.environ.get('ARG_FILE', os.path.join(D, 'dev_lfarg_0.bin')))
    ap.add_argument('--out', default='')
    ap.add_argument('--call', action='store_true', help='造完直打 /call')
    ap.add_argument('--sms', action='store_true', help='再用 sendCaptcha 判据')
    a = ap.parse_args()
    argbuf = open(a.arg, 'rb').read()
    argbuf = patch_field(argbuf, 'sk', a.sk)
    if a.smid:
        for f in ('smid', 'bssm'):
            try:
                argbuf = patch_field(argbuf, f, a.smid)
            except SystemExit:
                pass
    body, pt = gen(argbuf, dump_pt=a.call)
    if pt is not None:
        f = dict(_pairs(pt))
        got = f.get('sk', '')
        print('[*] CT.sk(明文)   = %s%s' % (got[:40], '…' if len(got) > 40 else ''))
        print('[*] CT.smid(明文) = %s' % (f.get('smid', '(none)')[:40]))
    if a.out:
        open(a.out, 'wb').write(body)
        print('[*] body -> %s (%d B)' % (a.out, len(body)))
    print('[*] nonce68 = %s' % body[:68].decode('latin1'))
    if not a.call:
        return
    raise SystemExit('请用 mint.py 直打 /call（本模块不再内置 oracle 回放）')


if __name__ == '__main__':
    main()
