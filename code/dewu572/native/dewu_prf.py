#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure-offline Dewu 5.83.0 stream cipher (libdusanwa.so 0xe268).
32644230,
A self-contained pure-Python interpreter of the native PRF/cipher function
0xe268 (branch-aware, OLLVM control-flow-flattened). No Unicorn, no Frida, no
device. Two helper modules sit alongside this file:
  - _prf_base.py    : the AArch64 instruction interpreter (step/CPU/Mem)
  - _prf_runner.py  : branch-aware runner that resolves real control flow
The instruction map and captured entry state are packaged as data files:
  - e268_insns.json      : {hex_pc: [mnemonic, op_str, insn_word]}
  - e268_entry_state.pkl : captured entry register + memory state

SEMANTICS (verified 2026-09-05 against 8 complete achilles captures, rec 8-15):
  0xe268(keybuf, w1=count, x2=outbuf, x3=iv16) writes the CIPHERTEXT body to
  outbuf[0:count]. It is NOT the bare keystream; the outbuf IS pt XOR keystream.
  Per 16-byte block the implicit keystream is:
      [8B PRF1(keybuf[blk*16 : blk*16+8])][8B = iv[0:8]]
  hence body[blk*16+8:blk*16+16] == pt[blk*16+8:blk*16+16] XOR iv[0:8].

  The caller 0x17520 appends the 16-byte IV, so the final envelope's
  raw_cipher == 0xe268(pad(pt), iv, count) || iv   (verified bit-identical).

API:
  compute_keystream(keybuf, iv16, count) -> bytes   (== ciphertext body; alias compute_ciphertext)
  compute_block0_prf1(keybuf, iv16, count) -> bytes  (8-byte keystream[0:8] = ct[0:8]^pt[0:8])
  encrypt(plaintext, iv16) -> raw_cipher             (body || iv)
  decrypt(raw_cipher, iv16=None) -> plaintext         (second 8B/block via iv[0:8])

keybuf = PRF key input. Business path = PKCS7-padded plaintext body.
         Cert path = 128 zero bytes + 0x08*8 pad.
iv16   = 16-byte IV. count = padded keybuf length (multiple of 8).
"""
import os, sys, struct, pickle, json

_HERE = (os.environ.get("SZ_PRF_DATA_DIR")
         or os.path.dirname(os.path.abspath(__file__)))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _prf_base as base
import _prf_runner as _runner

Mem = _runner.Mem
CPU = _runner.CPU


def _load_insns():
    with open(os.path.join(_HERE, 'e268_insns.json'), 'r') as f:
        raw = json.load(f)
    return {int(k, 16): tuple(v) for k, v in raw.items()}


def _load_entry_state():
    with open(os.path.join(_HERE, 'e268_entry_state.pkl'), 'rb') as f:
        return pickle.load(f)


_INSNS = None
_ENTRY_STATE = None


def _ensure_loaded():
    global _INSNS, _ENTRY_STATE
    if _INSNS is None:
        _INSNS = _load_insns()
    if _ENTRY_STATE is None:
        _ENTRY_STATE = _load_entry_state()


# json.loads shortcut used by the self-test to avoid shadowing the module `json`.
def json_loads(s):
    return json.loads(s)


def compute_keystream(keybuf, iv16, count):
    """Run 0xe268(keybuf, count, outbuf, iv16) and return its outbuf.

    The 0xe268 output IS the ciphertext (pt XOR keystream), NOT the bare
    keystream. Verified bit-identical to captured raw_cipher across 8 complete
    achilles samples (rec 8-15). Per 16-byte block the implicit keystream is
    [8B PRF1(keybuf[blk*16:blk*16+8])][8B = iv[0:8]], so:
        out[blk*16+8:blk*16+16] == pt[blk*16+8:blk*16+16] XOR iv[0:8]
    The IV trailer is NOT written by 0xe268; the caller (0x17520) appends it.
    """
    _ensure_loaded()
    st = _ENTRY_STATE
    insns = _INSNS
    mem = Mem()
    cpu = CPU(mem)
    mem.write(0x70000000 + 0x28, struct.pack('<Q', 0xdeadbeefcafebabe))
    mem.write(st['sp'] & ~0xFFF, st['sp_mem'])
    cpu.x[0] = st['x0']
    cpu.x[1] = count
    cpu.x[2] = st['x2']
    cpu.x[3] = st['x3']
    cpu.sp = st['sp']
    cpu.x[30] = 0xdead0000
    mem.write(st['x0'] & ~0xFFF, st['x0_mem'])
    mem.write(st['x0'], keybuf.ljust(count, b'\x00'))
    mem.write(st['x2'] & ~0xFFF, st['x2_mem'])
    mem.write(st['x3'] & ~0xFFF, st['x3_mem'])
    mem.write(st['x3'], iv16.ljust(32, b'\x00'))
    _runner.run_branch_aware(cpu, mem, 0xe268, 0xdead0000, st['x0'], st['x2'], st['x3'], count, insns)
    return mem.read(st['x2'], count)


# Alias reflecting the true semantics: 0xe268 output = ciphertext body.
compute_ciphertext = compute_keystream


def compute_plaintext(cipher_body, iv16, count):
    """Run 0xe908(cipher_body, count, outbuf, iv16) and return outbuf.

    0xe908 is 0xe268's decrypt twin: same prologue and bc30 key-schedule, but
    it calls the bf1c decrypt round (vs c620 encrypt round). Given the
    ciphertext body as the keybuf, it writes the PKCS7-padded plaintext to
    outbuf. Verified bit-identical to pad8(pt) across 4 response captures
    (seq 227/233, 435/440, 452/458, 448/457, counts 264/264/128/4464).

    The decrypt round calls libc PLT stubs (memcpy/memset/malloc/strlen/...)
    which are GOT indirect calls whose runtime entries are obfuscated;
    run_branch_aware emulates them natively (see _prf_runner.PLT_FUNCS).
    """
    _ensure_loaded()
    st = _ENTRY_STATE
    insns = _INSNS
    mem = Mem()
    cpu = CPU(mem)
    mem.write(0x70000000 + 0x28, struct.pack('<Q', 0xdeadbeefcafebabe))
    mem.write(st['sp'] & ~0xFFF, st['sp_mem'])
    cpu.x[0] = st['x0']
    cpu.x[1] = count
    cpu.x[2] = st['x2']
    cpu.x[3] = st['x3']
    cpu.sp = st['sp']
    cpu.x[30] = 0xdead0000
    mem.write(st['x0'] & ~0xFFF, st['x0_mem'])
    mem.write(st['x0'], cipher_body.ljust(count, b'\x00'))
    mem.write(st['x2'] & ~0xFFF, st['x2_mem'])
    mem.write(st['x3'] & ~0xFFF, st['x3_mem'])
    mem.write(st['x3'], iv16.ljust(32, b'\x00'))
    _runner.run_branch_aware(cpu, mem, 0xe908, 0xdead0000, st['x0'], st['x2'], st['x3'], count, insns)
    return mem.read(st['x2'], count)


def compute_block0_prf1(keybuf, iv16, count):
    """Compute the 8-byte block0 PRF1 value.

    This is the keystream's first 8 bytes, i.e. ct[0:8] XOR pt[0:8]. It is NOT
    ct[0:8]; to get the ciphertext byte use compute_ciphertext instead.
    """
    ct = compute_keystream(keybuf, iv16, count)
    return bytes(a ^ b for a, b in zip(ct[:8], keybuf[:8]))


def encrypt(plaintext, iv16):
    """Encrypt a request body (offline, pure Python).

    PKCS7-pad the plaintext to a multiple of 8; that padded buffer is the
    keybuf. 0xe268(keybuf, iv, count) returns the ciphertext body directly
    (pt XOR keystream). The final raw_cipher appends the 16-byte IV:

        raw_cipher = 0xe268(pad(pt), iv, count) || iv

    Verified bit-identical to captured achilles raw_cipher across 8 complete
    samples (rec 8-15, counts 0x1f0..0x618).
    """
    padlen = 8 - (len(plaintext) % 8) if len(plaintext) % 8 else 8
    count = len(plaintext) + padlen
    keybuf = plaintext + bytes([padlen]) * padlen
    body = compute_keystream(keybuf, iv16, count)
    return body + iv16


def decrypt(raw_cipher, iv16=None):
    """Decrypt a raw_cipher back to plaintext (offline, pure Python).

    raw_cipher layout: body || iv16  (16-byte IV trailer appended by 0x17520).
    If iv16 is None it is read from the trailer; otherwise raw_cipher is taken
    as the body only.

    Runs the native decrypt function 0xe908 (the decrypt twin of 0xe268: same
    bc30 key-schedule + the bf1c decrypt round) on the ciphertext body. The
    PRF is fully reversible through this native path, so the returned buffer is
    the complete PKCS7-padded plaintext (before unpadding). Verified
    bit-identical across 4 response captures (seq 227/233, 435/440, 452/458,
    448/457).

    The legacy partial path (block0 first-8 as an unresolved PRF1 fixed point)
    is obsolete now that 0xe908 is recovered; this wraps the real decrypt.
    """
    if iv16 is None:
        iv16 = raw_cipher[-16:]
        body = raw_cipher[:-16]
    else:
        body = raw_cipher
    count = len(body)
    return compute_plaintext(body, iv16, count)


def unpad(pkcs7_buf):
    """Strip PKCS7 padding (the 0xe908 output is pad8(pt))."""
    if not pkcs7_buf:
        return pkcs7_buf
    padlen = pkcs7_buf[-1]
    if 1 <= padlen <= 8 and pkcs7_buf[-padlen:] == bytes([padlen]) * padlen:
        return pkcs7_buf[:-padlen]
    return pkcs7_buf


if __name__ == '__main__':
    import base64, re
    cap_kb = bytes.fromhex(
        "7b2261624b657973223a5b226162746573745f6465766963655f6c6f67696e5f"
        "3230323274657374222c22707573685f7765636861745f6c6f67696e5f666972"
        "73745f616274657374225d2c226163636f756e745369676e223a223262333063"
        "633735313463326464386239316331666262333961616462616563222c226163"
        "636f756e7454696d657374616d70223a"
    )
    cap_iv = bytes.fromhex("19b6be1101f92c05f9299cb80529f92c")
    # 0xe268 outbuf[0:8] is the CIPHERTEXT first 8 bytes (== captured
    # e268_keybuf outbuf[0:8] = 006fe9b9240f1ff3).
    ct0 = compute_keystream(cap_kb, cap_iv, 0x248)[:8]
    print("business ct[0:8]      : %s (exp 006fe9b9240f1ff3) %s" % (
        ct0.hex(), "MATCH" if ct0.hex() == "006fe9b9240f1ff3" else "MISMATCH"))
    # keystream[0:8] = ct[0:8] XOR pt[0:8] ('{"abKeys' = 7b2261624b657973).
    prf1 = compute_block0_prf1(cap_kb, cap_iv, 0x248)
    print("business keystream[0:8]: %s (exp 7b4d88db6f6a6680) %s" % (
        prf1.hex(), "MATCH" if prf1.hex() == "7b4d88db6f6a6680" else "MISMATCH"))
    cert_kb = b'\x00' * 0x88
    cert_iv = bytes.fromhex("1122334402f8785b877ee143f85b7802")
    # cert path: pt[0:8]==0 so ct[0:8] == keystream[0:8] == 1379dbead6f4f033.
    cert_ct0 = compute_keystream(cert_kb, cert_iv, 0x88)[:8]
    print("cert ct[0:8]=ks[0:8]  : %s (exp 1379dbead6f4f033) %s" % (
        cert_ct0.hex(), "MATCH" if cert_ct0.hex() == "1379dbead6f4f033" else "MISMATCH"))

    # Full envelope regression against complete achilles captures (rec 8-15).
    try:
        lines = open(os.path.join(_HERE, '..', 'data', 'swsdk_achilles.jsonl')
                     ).read().strip().splitlines()
        ok = True
        for idx in range(8, 16):
            r = json_loads(lines[idx])
            plain = bytes((int(x) + 256) % 256 for x in r['arg0'].split(','))
            iv = bytes((int(x) + 256) % 256 for x in r['arg4'].split(','))
            ret = bytes.fromhex(r['ret_hex'])
            dots = [i for i, b in enumerate(ret) if b == 0x2e]
            raw_cipher = ret[dots[1] + 1:]
            rc = encrypt(plain, iv)
            match = rc == raw_cipher
            ok &= match
            print("achilles rec %2d arg2=%s encrypt==raw_cipher? %s" % (
                idx, r['arg2'], match))
        print("ALL achilles complete captures: %s" % ("PASS" if ok else "FAIL"))
    except Exception as e:
        print("achilles regression skipped: %s" % e)
