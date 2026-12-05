#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""得物 PRF — Unicorn C 引擎版 (替代纯 Python 解释器)。

Unicorn 是 C 写的 CPU 模拟器，执行 ARM64 机器码比纯 Python 解释器快 100-500x。

用法: 替代 dewu_prf.py 的 encrypt/decrypt/compute_keystream/compute_plaintext。
通过 dewu/native/prf.py 的薄封装自动加载。

原理:
  1. 把 libdusanwa_runtime.so 的 .text 段映射到 Unicorn 内存
  2. 设置入口寄存器/内存状态 (从 e268_entry_state.pkl)
  3. 写入 keybuf/iv 到 Unicorn 内存
  4. emu_start(0xe268) / emu_start(0xe908)
  5. 读 outbuf → ciphertext / plaintext

性能:
  - 纯 Python 解释器: ~260K instr/s → 搜索加密 3.4s, 详情解密 60s+
  - Unicorn C 引擎:  ~50-100M instr/s → 搜索加密 <0.1s, 详情解封 <0.5s
"""
import os
import sys
import struct
import pickle

import unicorn
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import (
    UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2,
    UC_ARM64_REG_X3, UC_ARM64_REG_X30, UC_ARM64_REG_SP, UC_ARM64_REG_PC,
)

_HERE = (os.environ.get("SZ_PRF_DATA_DIR")
         or os.path.dirname(os.path.abspath(__file__)))
_SO_PATH = os.path.join(_HERE, 'libdusanwa_runtime.so')
_STATE_PATH = os.path.join(_HERE, 'e268_entry_state.pkl')

STACK_BASE = 0x7f000000
TLS_BASE   = 0x70000000
STOP_ADDR  = 0xdead0000

# PLT stub -> libc 函数 (与 _prf_runner.PLT_FUNCS 一致)
_PLT_FUNCS = {
    0xb80: 'memcpy', 0xb90: 'memset', 0xb10: '__stack_chk_fail',
    0xba0: 'malloc', 0xb70: 'free', 0xb00: 'strlen', 0xb20: 'free',
    0xb40: 'memcpy', 0xb50: 'memcpy', 0xb60: 'memset', 0xbb0: 'strcpy',
}


def _load_so_text():
    """读取运行时 dump 的 .so, 提取可执行段。"""
    with open(_SO_PATH, 'rb') as f:
        so_data = f.read()
    if so_data[:4] != b'\x7fELF':
        raise ValueError("not an ELF file")
    e_phoff = struct.unpack_from('<Q', so_data, 0x20)[0]
    e_phentsize = struct.unpack_from('<H', so_data, 0x36)[0]
    e_phnum = struct.unpack_from('<H', so_data, 0x38)[0]
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type = struct.unpack_from('<I', so_data, off)[0]
        if p_type != 1:
            continue
        p_flags = struct.unpack_from('<I', so_data, off + 4)[0]
        p_offset = struct.unpack_from('<Q', so_data, off + 8)[0]
        p_vaddr = struct.unpack_from('<Q', so_data, off + 16)[0]
        p_filesz = struct.unpack_from('<Q', so_data, off + 32)[0]
        if p_flags & 1:  # PF_X
            return p_vaddr, so_data[p_offset:p_offset + p_filesz]
    return 0, so_data


def _load_entry_state():
    with open(_STATE_PATH, 'rb') as f:
        return pickle.load(f)


_so_base = None
_so_text = None
_entry_state = None


def _ensure_loaded():
    global _so_base, _so_text, _entry_state
    if _so_base is None:
        _so_base, _so_text = _load_so_text()
    if _entry_state is None:
        _entry_state = _load_entry_state()


def _prf_call(entry_pc, keybuf, iv16, count):
    """在 Unicorn 里跑 0xe268 或 0xe908, 返回 outbuf。"""
    _ensure_loaded()
    st = _entry_state
    mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)

    # --- 映射内存 ---
    # .text 段
    text_size = (len(_so_text) + 0xFFF) & ~0xFFF
    mu.mem_map(_so_base, text_size)
    mu.mem_write(_so_base, _so_text)

    # STOP 区域
    mu.mem_map(STOP_ADDR & ~0xFFF, 0x1000)

    # 栈
    sp = st['sp']
    sp_base = (sp & ~0xFFF) - 0x80000
    mu.mem_map(sp_base, 0x100000)
    mu.mem_write(sp & ~0xFFF, st['sp_mem'])

    # TLS
    mu.mem_map(TLS_BASE, 0x2000)
    mu.mem_write(TLS_BASE + 0x28, struct.pack('<Q', 0xdeadbeefcafebabe))

    # keybuf / outbuf / iv — 足够大容纳 count
    buf_size = max(count + 0x1000, 0x10000)
    buf_size = (buf_size + 0xFFF) & ~0xFFF
    for addr in [st['x0'], st['x2'], st['x3']]:
        page = addr & ~0xFFF
        try:
            mu.mem_read(page, 1)
        except unicorn.UcError:
            mu.mem_map(page, buf_size)

    # 写初始内存
    mu.mem_write(st['x0'] & ~0xFFF, st['x0_mem'])
    mu.mem_write(st['x0'], keybuf.ljust(count, b'\x00'))
    mu.mem_write(st['x2'] & ~0xFFF, st['x2_mem'])
    mu.mem_write(st['x3'] & ~0xFFF, st['x3_mem'])
    mu.mem_write(st['x3'], iv16.ljust(32, b'\x00'))

    # 寄存器
    mu.reg_write(UC_ARM64_REG_SP, sp)
    mu.reg_write(UC_ARM64_REG_X0, st['x0'])
    mu.reg_write(UC_ARM64_REG_X1, count)
    mu.reg_write(UC_ARM64_REG_X2, st['x2'])
    mu.reg_write(UC_ARM64_REG_X3, st['x3'])
    mu.reg_write(UC_ARM64_REG_X30, STOP_ADDR)

    # Heap
    heap_base = 0x50000000
    _heap_next = [heap_base]
    try:
        mu.mem_read(heap_base, 1)
    except unicorn.UcError:
        mu.mem_map(heap_base, 0x200000)

    # 按需内存映射
    _mapped_pages = set()

    def _ensure_page(addr):
        page = addr & ~0xFFF
        if page not in _mapped_pages:
            _mapped_pages.add(page)
            try:
                mu.mem_map(page, 0x1000)
            except unicorn.UcError:
                pass

    def _hook_mem_unmapped(mu, access, address, size, value, user_data):
        _ensure_page(address)
        return True

    mu.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, _hook_mem_unmapped)

    # --- PLT stub hooks (libc 函数原生实现) ---
    def _hook_plt(mu, address, size, user_data):
        fn = _PLT_FUNCS.get(address)
        if fn is None:
            return
        lr = mu.reg_read(UC_ARM64_REG_X30)
        x0 = mu.reg_read(UC_ARM64_REG_X0)
        x1 = mu.reg_read(UC_ARM64_REG_X1)
        x2 = mu.reg_read(UC_ARM64_REG_X2)
        if fn == 'memcpy':
            data = bytes(mu.mem_read(x1, x2))
            for a in range(x0, x0 + x2, 0x1000):
                _ensure_page(a)
            mu.mem_write(x0, data)
            mu.reg_write(UC_ARM64_REG_X0, x0)
        elif fn == 'memset':
            val = x1 & 0xFF
            for a in range(x0, x0 + x2, 0x1000):
                _ensure_page(a)
            mu.mem_write(x0, bytes([val]) * x2)
            mu.reg_write(UC_ARM64_REG_X0, x0)
        elif fn == 'malloc':
            addr = _heap_next[0]
            _heap_next[0] += (x0 + 0xF) & ~0xF
            for a in range(addr & ~0xFFF, (_heap_next[0] & ~0xFFF) + 0x1000, 0x1000):
                _ensure_page(a)
            mu.reg_write(UC_ARM64_REG_X0, addr)
        elif fn == 'free':
            pass
        elif fn == 'strlen':
            n = 0
            while True:
                _ensure_page(x0 + n)
                if mu.mem_read(x0 + n, 1)[0] == 0:
                    break
                n += 1
            mu.reg_write(UC_ARM64_REG_X0, n)
        elif fn == 'strcpy':
            n = 0
            while True:
                _ensure_page(x1 + n)
                if mu.mem_read(x1 + n, 1)[0] == 0:
                    break
                n += 1
            data = bytes(mu.mem_read(x1, n + 1))
            for a in range(x0, x0 + n + 1, 0x1000):
                _ensure_page(a)
            mu.mem_write(x0, data)
            mu.reg_write(UC_ARM64_REG_X0, x0)
        elif fn == '__stack_chk_fail':
            pass
        mu.reg_write(UC_ARM64_REG_PC, lr)

    for plt_addr in _PLT_FUNCS:
        mu.hook_add(unicorn.UC_HOOK_CODE, _hook_plt, begin=plt_addr, end=plt_addr)

    # --- 运行 ---
    try:
        mu.emu_start(entry_pc, STOP_ADDR, timeout=10_000_000)
    except unicorn.UcError as e:
        pc = mu.reg_read(UC_ARM64_REG_PC)
        raise RuntimeError(f"Unicorn error at PC=0x{pc:x}: {e}") from e

    return bytes(mu.mem_read(st['x2'], count))


def compute_keystream(keybuf, iv16, count):
    """0xe268 加密: keybuf → ciphertext body。"""
    return _prf_call(0xe268, keybuf, iv16, count)

compute_ciphertext = compute_keystream


def compute_plaintext(cipher_body, iv16, count):
    """0xe908 解密: cipher_body → pad8(plaintext)。"""
    return _prf_call(0xe908, cipher_body, iv16, count)


def pad8(data):
    n = 8 - len(data) % 8
    return data + bytes([n]) * n


def strip_pad(padded):
    if padded:
        n = padded[-1]
        if 1 <= n <= 8 and padded.endswith(bytes([n]) * n):
            return padded[:-n]
    return padded


def encrypt(plaintext, iv16):
    padlen = 8 - (len(plaintext) % 8) if len(plaintext) % 8 else 8
    count = len(plaintext) + padlen
    keybuf = plaintext + bytes([padlen]) * padlen
    body = compute_keystream(keybuf, iv16, count)
    return body + iv16


def decrypt(raw_cipher, iv16=None):
    if iv16 is None:
        iv16 = raw_cipher[-16:]
        body = raw_cipher[:-16]
    else:
        body = raw_cipher
    return compute_plaintext(body, iv16, len(body))


def achilles_cipher(cipher, iv16):
    return compute_plaintext(cipher, iv16, len(cipher))
