#!/usr/bin/env python3

import struct, sys, os, math, time
from unicorn import *
from unicorn.arm64_const import *

def _find_sk_mint_dir(here=None, meipass=None):
    env_dir = (os.environ.get('SZ_MINT_DIR') or '').strip()
    base = os.path.dirname(os.path.abspath(__file__)) if here is None else here
    root = getattr(sys, '_MEIPASS', '') if meipass is None else meipass
    candidates = [c for c in (env_dir, base) if c]
    if root:
        candidates.append(os.path.join(root, 'backend', 'sk_mint'))
    for c in candidates:
        if os.path.isfile(os.path.join(c, 'assets', 'libszstone.so')):
            return c
    return base


HERE = _find_sk_mint_dir()
SO_DEFAULT = os.environ.get('SZ_SO', os.path.join(HERE, 'assets', 'libszstone.so'))

STACK_BASE = 0x7f000000
STACK_SIZE = 0x200000
TLS_BASE   = 0x70000000
HEAP_BASE  = 0x60000000
HEAP_SIZE  = 0x2000000
STUB_BASE  = 0xA0000000
STUB_SIZE  = 0x20000
JNI_BASE   = 0xB0000000
JNI_SIZE   = 0x2000
OBJ_BASE   = 0x50000000
OBJ_SIZE   = 0x1000000
BUFS_BASE  = 0x51000000
NEST_STACK_TOP = 0x7e000000 + 0x100000
LD_IMAGE_BASE_DEFAULT = 0x20000000
FAKE_BASE  = 0x52000000

R_AARCH64_ABS64=257; R_AARCH64_GLOB_DAT=1025; R_AARCH64_JUMP_SLOT=1026; R_AARCH64_RELATIVE=1027


class Exit(Exception):
    pass


class Sz:
    def __init__(self, so_path=SO_DEFAULT, trace=False):
        self.d = open(so_path, 'rb').read()
        self.trace = trace
        self.zlib_streams = {}
        self.zin = {}
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.heap_ptr = HEAP_BASE
        self.stub_names = {}
        self.stub_addrs = {}
        self.log = []
        self.jni_calls = []
        self.objs = {}
        self.obj_next = OBJ_BASE
        self.buf_next = BUFS_BASE
        self.calls = 0
        self.jni_methods = {}
        self.jni_class = {}
        self.fake_seq = 0
        self.fake_by_key = {}
        self.fake_is_class = set()
        self.strs = {}
        self.str_native = {}
        self.ojarr = {}
        self.jni_undef = {}
        self.pkg_name = 'com.shizhuang.duapp'
        self.src_dir = '/data/app/com.shizhuang.duapp/base.apk'
        self.native_lib_dir = '/data/app/com.shizhuang.duapp/lib/arm64'
        self._load_elf()
        self._setup_mem()
        self._setup_tls()
        self._setup_jni_table()
        self._hooks()


    def _rd(self, off, n): return self.d[off:off+n]
    def _load_elf(self):
        uc = self.uc; d = self.d
        e_phoff = struct.unpack_from('<Q', d, 0x20)[0]
        e_phentsize = struct.unpack_from('<H', d, 0x36)[0]
        e_phnum = struct.unpack_from('<H', d, 0x38)[0]
        self.segs = []
        for i in range(e_phnum):
            o = e_phoff + i*e_phentsize
            t, fl, off, va, pa, fsz, msz, al = struct.unpack_from('<IIQQQQQQ', d, o)
            if t != 1: continue
            self.segs.append((va, off, fsz, msz))
            lo = va & ~0xfff; hi = (va+msz+0xfff) & ~0xfff
            uc.mem_map(lo, hi-lo, UC_PROT_ALL)
            uc.mem_write(va, d[off:off+fsz])

        e_shoff = struct.unpack_from('<Q', d, 0x28)[0]
        e_shentsize = struct.unpack_from('<H', d, 0x3a)[0]
        e_shnum = struct.unpack_from('<H', d, 0x3c)[0]
        e_shstrndx = struct.unpack_from('<H', d, 0x3e)[0]
        shstr = struct.unpack_from('<Q', d, e_shoff+e_shstrndx*e_shentsize+0x18)[0]
        def sn(o):
            e = d.index(b'\0', shstr+o); return d[shstr+o:e].decode()
        self.sec = {}
        for i in range(e_shnum):
            o = e_shoff+i*e_shentsize
            nm, ty, fl, addr, off, sz, lnk, inf, al, es = struct.unpack_from('<IIQQQQIIQQ', d, o)
            self.sec[sn(nm)] = dict(addr=addr, off=off, sz=sz, ent=es, link=lnk, info=inf)
        self._relocate()

    def _sym(self, i):
        ds = self.sec['.dynsym']; stro = self.sec['.dynstr']['off']
        o = ds['off']+i*24
        nm, info, other, shndx, val, sz = struct.unpack_from('<IBBHQQ', self.d, o)
        e = self.d.index(b'\0', stro+nm)
        return self.d[stro+nm:e].decode(), shndx, val

    def _relocate(self):
        uc = self.uc; d = self.d

        idx = 0
        r = self.sec['.rela.plt']
        for j in range(r['sz']//24):
            off, info, add = struct.unpack_from('<QQq', d, r['off']+j*24)
            symi = info >> 32
            nm, _, _ = self._sym(symi)
            if nm not in self.stub_addrs:
                a = STUB_BASE + len(self.stub_addrs)*4
                self.stub_addrs[nm] = a; self.stub_names[a] = nm
        for key in ('.rela.dyn',):
            rr = self.sec[key]
            for j in range(rr['sz']//24):
                off, info, add = struct.unpack_from('<QQq', d, rr['off']+j*24)
                rtype = info & 0xffffffff; symi = info >> 32
                if rtype in (R_AARCH64_GLOB_DAT, R_AARCH64_JUMP_SLOT):
                    nm, shndx, val = self._sym(symi)
                    if nm not in self.stub_addrs:
                        a = STUB_BASE + len(self.stub_addrs)*4
                        self.stub_addrs[nm] = a; self.stub_names[a] = nm

        for key in ('.rela.dyn', '.rela.plt'):
            rr = self.sec[key]
            for j in range(rr['sz']//24):
                off, info, add = struct.unpack_from('<QQq', d, rr['off']+j*24)
                rtype = info & 0xffffffff; symi = info >> 32
                if rtype == R_AARCH64_RELATIVE:
                    uc.mem_write(off, struct.pack('<Q', add & 0xffffffffffffffff))
                elif rtype == R_AARCH64_ABS64:
                    nm, shndx, val = self._sym(symi)
                    uc.mem_write(off, struct.pack('<Q', ((val if shndx else 0) + add) & 0xffffffffffffffff))
                elif rtype in (R_AARCH64_GLOB_DAT, R_AARCH64_JUMP_SLOT):
                    nm, shndx, val = self._sym(symi)






                    if shndx:
                        uc.mem_write(off, struct.pack('<Q', (val + add) & 0xffffffffffffffff))
                    else:
                        uc.mem_write(off, struct.pack('<Q', self.stub_addrs[nm]))

    def _setup_mem(self):
        uc = self.uc
        for base, size in ((STACK_BASE, STACK_SIZE), (HEAP_BASE, HEAP_SIZE), (STUB_BASE, STUB_SIZE),
                           (JNI_BASE, JNI_SIZE), (OBJ_BASE, OBJ_SIZE)):
            uc.mem_map(base, size, UC_PROT_ALL)
        uc.mem_map(TLS_BASE, 0x1000, UC_PROT_ALL)
        uc.mem_map(BUFS_BASE, 0x400000, UC_PROT_ALL)
        uc.mem_map(NEST_STACK_TOP - 0x200000, 0x200000, UC_PROT_ALL)

        img = os.environ.get('SZ_LD_IMAGE')
        self.ld_base = 0
        if img and os.path.exists(img):
            blob = open(img, 'rb').read()
            base = int(os.environ.get('SZ_LD_BASE', hex(LD_IMAGE_BASE_DEFAULT)), 0)
            self.ld_base = base
            sz_ = (len(blob) + 0xfff) & ~0xfff
            uc.mem_map(base, sz_, UC_PROT_ALL)
            uc.mem_write(base, blob)
            self.ld_size = sz_

    def _setup_tls(self):
        uc = self.uc
        canary = 0x1122334455667788
        uc.mem_write(TLS_BASE+0x28, struct.pack('<Q', canary))
        self.canary = canary


    JNI_CANON = {
        'GetVersion':4,'FindClass':6,'FromReflectedMethod':7,'GetSuperclass':10,'IsAssignableFrom':11,
        'Throw':13,'ThrowNew':14,'ExceptionOccurred':15,'ExceptionDescribe':16,'ExceptionClear':17,
        'PushLocalFrame':19,'PopLocalFrame':20,'NewGlobalRef':21,'DeleteGlobalRef':22,'DeleteLocalRef':23,
        'IsSameObject':24,'NewLocalRef':25,'AllocObject':27,'NewObject':28,'NewObjectV':29,'NewObjectA':30,
        'GetObjectClass':31,'IsInstanceOf':32,'GetMethodID':33,
        'CallObjectMethod':34,'CallObjectMethodV':35,'CallObjectMethodA':36,
        'CallBooleanMethod':37,'CallByteMethod':40,'CallCharMethod':43,'CallShortMethod':46,
        'CallIntMethod':49,'CallLongMethod':52,'CallFloatMethod':55,'CallDoubleMethod':58,
        'CallVoidMethod':61,'CallVoidMethodV':62,'CallVoidMethodA':63,
        'GetFieldID':94,'GetObjectField':95,'GetBooleanField':96,'GetByteField':97,'GetCharField':98,
        'GetShortField':99,'GetIntField':100,'GetLongField':101,'GetFloatField':102,'GetDoubleField':103,
        'SetObjectField':104,'SetBooleanField':105,'SetIntField':109,'SetLongField':110,
        'GetStaticMethodID':113,'CallStaticObjectMethod':114,'CallStaticObjectMethodV':115,
        'CallStaticObjectMethodA':116,'CallStaticBooleanMethod':117,'CallStaticIntMethod':129,
        'CallStaticLongMethod':132,'CallStaticVoidMethod':141,'CallStaticVoidMethodV':142,
        'CallStaticVoidMethodA':143,
        'GetStaticFieldID':144,'GetStaticObjectField':145,'GetStaticBooleanField':146,
        'GetStaticIntField':150,'GetStaticLongField':151,'SetStaticObjectField':154,'SetStaticIntField':159,
        'NewString':163,'GetStringLength':164,'GetStringChars':165,'ReleaseStringChars':166,
        'NewStringUTF':167,'GetStringUTFLength':168,'GetStringUTFChars':169,'ReleaseStringUTFChars':170,
        'GetArrayLength':171,'NewObjectArray':172,'GetObjectArrayElement':173,'SetObjectArrayElement':174,
        'NewBooleanArray':175,'NewByteArray':176,'NewIntArray':179,
        'GetBooleanArrayElements':183,'GetByteArrayElements':184,'GetIntArrayElements':187,
        'ReleaseBooleanArrayElements':191,'ReleaseByteArrayElements':192,'ReleaseIntArrayElements':195,
        'GetBooleanArrayRegion':199,'GetByteArrayRegion':200,'GetIntArrayRegion':203,
        'SetBooleanArrayRegion':207,'SetByteArrayRegion':208,'SetIntArrayRegion':211,
        'RegisterNatives':215,'UnregisterNatives':216,'MonitorEnter':217,'MonitorExit':218,'GetJavaVM':219,
        'GetStringRegion':220,'GetStringUTFRegion':221,'GetPrimitiveArrayCritical':222,
        'ReleasePrimitiveArrayCritical':223,'GetStringCritical':224,'ReleaseStringCritical':225,
        'NewWeakGlobalRef':226,'DeleteWeakGlobalRef':227,'ExceptionCheck':228,
        'NewDirectByteBuffer':229,'GetDirectBufferAddress':230,'GetDirectBufferCapacity':231,
        'GetObjectRefType':232,
    }

    def _setup_jni_table(self):
        byidx = {v: k for k, v in self.JNI_CANON.items()}
        table = bytearray(0x820)
        self.jni_stub = {}
        self.jni_index = dict(self.JNI_CANON)
        for i in range(0, 0x100):
            a = STUB_BASE + (0x8000 + i*4)
            self.jni_stub[a] = (byidx.get(i, 'JNI#%d' % i), i)
            table[i*8:(i+1)*8] = struct.pack('<Q', a)
        self.uc.mem_write(JNI_BASE, bytes(table))
        self.env = JNI_BASE + 0x800
        self.uc.mem_write(self.env, struct.pack('<Q', JNI_BASE))

        self.obj_class = {}
        self.fake_int = {}
        self.fake_bytes = {}
        self.str_ret = {}
        self.cert_der = None
        self.cert_hex_cache = None

        self.android_id = os.environ.get('SZ_ANDROID_ID', '')



        self.PROPS_PATH = os.environ.get('SZ_PROPS', os.path.join(HERE, 'assets', 'props.json'))
        self.POPEN_PATH = os.environ.get('SZ_POPEN', os.path.join(HERE, 'assets', 'popen.json'))
        self.VFS_PATH = os.environ.get('SZ_VFS', os.path.join(HERE, 'assets', 'vfs.json'))
        self.props = self._load_props()
        self.popen_tbl = self._load_popen()
        self.popen_cmds = []
        self.stub_trace = None
        self._now = int(os.environ.get('SZ_TIME', '1791800000'), 0)
        self._pid = int(os.environ.get('SZ_PID', '12345'), 0)
        self._rng_seq_used = 0
        self._rng = self._mk_rng()
        self._rng_log = [] if os.environ.get('SZ_RAND_LOG') else None
        self._stub_filter = None
        self.fds = {}
        self.fps = {}
        self.vfs = {}
        self.mtimes = {}
        self.stat_extra = {}
        self.inos = {}

        self.vfs_log = None
        _vlp = os.environ.get('SZ_VFSLOG')
        if _vlp:
            try:
                self.vfs_log = open(_vlp, 'a')
            except Exception:
                self.vfs_log = None
        self._load_vfs()
        self.vfs_alias = dict(getattr(self, 'vfs_alias', {}))
        self.cert_subject = 'CN=Jerry Ching,OU=R&D,O=Hupu,L=HongKou,ST=ShangHai,C=CN'
        self.cert_serial = '4FB9D5A8'

        self.apk_path = os.environ.get(
            'SZ_APK_PATH',
            '/data/app/com.shizhuang.duapp/base.apk')

        if 'SZ_PID' not in os.environ and os.environ.get('SZ_PID_AUTO', '1') == '1':
            _pids = set()
            for _k in self.vfs:
                if _k.startswith('/proc/') and _k.endswith('/status'):
                    _seg = _k[6:].split('/')[0]
                    if _seg.isdigit():
                        _pids.add(_seg)
            if len(_pids) == 1:
                self._pid = int(_pids.pop())
        self.calls_seen = {}
        self.strtok_state = 0


    def _hooks(self):
        uc = self.uc
        uc.hook_add(UC_HOOK_CODE, self._on_code, begin=STUB_BASE, end=STUB_BASE+STUB_SIZE-1)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        uc.hook_add(UC_HOOK_MEM_INVALID, self._on_unmapped)
        self.stop_at = None

        self._acc_log = [] if os.environ.get('SZ_DL_ACC_LOG') else None

    def _on_unmapped(self, uc, access, address, size, value, ud):


        _log = getattr(self, '_acc_log', None)
        if _log is not None:
            hit = None
            for sp in getattr(self, '_mod_spans', []):
                if sp[0] <= (address & ~0xfff) < sp[1]:
                    hit = sp[2]; break
            try:
                _log.append((hit or '', address, address & 0xfff, size, access,
                             uc.reg_read(UC_ARM64_REG_PC)))
            except Exception:
                pass
        if os.environ.get('SZ_DL_AUTOMAP', '0') == '1':
            for sp in getattr(self, '_mod_spans', []):
                lo, hi = sp[0], sp[1]
                if lo <= (address & ~0xfff) < hi:
                    try:
                        uc.mem_map(address & ~0xfff, 0x1000, UC_PROT_ALL)
                        return True
                    except Exception:
                        break

        pc = uc.reg_read(UC_ARM64_REG_PC)
        print('[!] unmapped %s addr=0x%x size=%d pc=0x%x lr=0x%x x0=0x%x x8=0x%x' % (
            access, address, size, pc, uc.reg_read(UC_ARM64_REG_LR),
            uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_X8)))
        raise Exit('unmapped')


    def acc_dump(self, path=None):
        log = getattr(self, '_acc_log', None)
        if not log:
            return 0
        path = path or os.environ.get('SZ_DL_ACC_LOG')
        if not path:
            return 0
        import collections as _c, json as _j
        amap = {16: 'R', 17: 'W', 18: 'X', 19: 'R!', 20: 'W!', 21: 'X!'}
        agg = _c.Counter()
        byname = _c.defaultdict(set)
        for nm, off, pageoff, size, access, pc in log:
            k = (nm or '<无模块>', off >> 12 << 12, size, amap.get(access, str(access)))
            agg[k] += 1
            byname[nm or '<无模块>'].add(off >> 12 << 12)
        rows = [{'name': k[0], 'page': '0x%x' % k[1], 'size': k[2], 'acc': k[3], 'n': v}
                for k, v in agg.most_common()]
        mods = [{'name': n, 'pages': ['0x%x' % p for p in sorted(ps)], 'npages': len(ps)}
                for n, ps in sorted(byname.items(), key=lambda kv: -len(kv[1]))]
        _j.dump({'n_access': len(log), 'n_uniq': len(agg),
                 'n_spans': len(getattr(self, '_mod_spans', [])),
                 'rows': rows, 'mods': mods}, open(path, 'w'), indent=1)
        return len(log)


    def r(self, reg): return self.uc.reg_read(reg)
    def w(self, reg, v): self.uc.reg_write(reg, v & 0xffffffffffffffff)
    def rd(self, addr, n): return self.uc.mem_read(addr, n)
    def wr(self, addr, b): self.uc.mem_write(addr, bytes(b))
    def u64(self, a): return struct.unpack('<Q', self.rd(a, 8))[0]
    def u32(self, a): return struct.unpack('<I', self.rd(a, 4))[0]
    def cstr(self, a, lim=4096):
        if a == 0: return None
        out = b''
        while len(out) < lim:
            c = self.rd(a+len(out), 1)
            if c == b'\0': break
            out += c
        return out
    def alloc(self, n, align=16):
        a = (self.heap_ptr + align-1) & ~(align-1)
        self.heap_ptr = a + n + 16
        return a
    def put(self, b):
        a = self.alloc(len(b)+1)
        self.wr(a, b + b'\0')
        return a


    def new_array(self, data: bytes):
        oid = self.obj_next; self.obj_next += 0x100
        ptr = self.alloc(max(len(data), 8)+16)
        if data: self.wr(ptr, data)
        self.objs[oid] = dict(kind='bytearray', len=len(data), ptr=ptr)
        return oid


    def _new_string(self, b):
        if isinstance(b, str): b = b.encode('utf-8', 'replace')
        self.fake_seq += 1
        h = FAKE_BASE + self.fake_seq * 0x10
        self.strs[h] = bytes(b)
        return h

    def _fake(self, kind, key):
        k = (kind, key)
        if k not in self.fake_by_key:
            self.fake_seq += 1
            self.fake_by_key[k] = FAKE_BASE + self.fake_seq * 0x10
        return self.fake_by_key[k]

    PROPS_DEFAULT = {}
    PROPS_PATH = os.environ.get('SZ_PROPS', os.path.join(HERE, 'assets', 'props.json'))

    def _mk_rng(self):
        seed = os.environ.get('SZ_RAND_SEED', '')
        st = [int(seed, 0) & 0xffffffffffffffff or 1] if seed else None

        def _seeded():
            v = st[0]
            v ^= (v << 13) & 0xffffffffffffffff
            v ^= (v >> 7)
            v ^= (v << 17) & 0xffffffffffffffff
            st[0] = v & 0xffffffffffffffff
            return (v * 0x2545F4914F6CDD1D) & 0xffffffffffffffff

        def _base():
            return _seeded() if st is not None else 0x12345678

        seq_path = os.environ.get('SZ_RAND_SEQ', '')
        if not seq_path:
            return _base
        vals = []
        with open(seq_path) as _fh:
            for _ln in _fh:
                _ln = _ln.split('#')[0].strip()
                if _ln:
                    vals.append(int(_ln, 0) & 0xffffffffffffffff)

        def _fromseq():
            i = self._rng_seq_used
            if i < len(vals):
                self._rng_seq_used = i + 1
                return vals[i]
            return _base()
        return _fromseq

    def _load_props(self):
        import json as _json
        d = dict(self.PROPS_DEFAULT)
        try:
            d.update({k: v for k, v in _json.load(open(self.PROPS_PATH)).items()})
        except Exception:
            pass
        return d

    POPEN_PATH = os.environ.get('SZ_POPEN', os.path.join(HERE, 'assets', 'popen.json'))

    def _load_popen(self):
        import json as _json
        try:
            return dict(_json.load(open(self.POPEN_PATH)))
        except Exception:
            return {}

    VFS_PATH = os.environ.get('SZ_VFS', os.path.join(HERE, 'assets', 'vfs.json'))
    STAT_EXTRA_PATH = os.path.join(HERE, 'assets', 'vfs_stat_extra.json')
    APK_PATH_DEV = '/data/app/com.shizhuang.duapp/base.apk'
    APK_PATH_LOCAL = os.environ.get('SZ_APK', os.path.join(HERE, 'assets', 'base.apk'))

    def _load_vfs(self):
        import json as _json
        try:
            spec = _json.load(open(self.VFS_PATH))
        except Exception:
            spec = {}

        self.vfs_alias = {}
        try:
            self.vfs[spec.get(self.APK_PATH_DEV, self.APK_PATH_DEV)] = None
        except Exception:
            pass
        self.vfs = {}

        _apk_dev = os.environ.get('SZ_APK_PATH', self.APK_PATH_DEV)
        alias_default = {_apk_dev: self.APK_PATH_LOCAL}
        alias_default.update(spec.get('alias', {}))
        for dev, local in alias_default.items():
            try:
                self.vfs[dev] = open(local, 'rb').read()
            except Exception:
                pass
        spec_dir = os.path.dirname(os.path.abspath(self.VFS_PATH))
        for p, content in spec.get('files', {}).items():


            if isinstance(content, dict) and content.get('file'):
                fp = content['file']
                if not os.path.isabs(fp):
                    fp = os.path.join(spec_dir, fp)
                try:
                    content = open(fp, 'rb').read()
                except Exception:
                    continue
            self.vfs[p] = content.encode('latin1') if isinstance(content, str) else bytes(content)
        self.mtimes = spec.get('mtimes', {})
        self.inos = spec.get('inos', {})



        self.stat_extra = {}
        try:
            self.stat_extra.update(_json.load(open(self.STAT_EXTRA_PATH)))
        except Exception:
            pass
        self.stat_extra.update(spec.get('stat', {}))
    def _cert_hex(self):




        if getattr(self, 'cert_hex_cache', None) is None:
            self.cert_hex_cache = ''
            for c in (os.environ.get('SZ_APK_CERT_HEX', ''),
                      os.path.join(HERE, 'assets', 'apk_cert.hex')):
                try:
                    self.cert_hex_cache = open(c).read().strip()
                    if self.cert_hex_cache: break
                except Exception:
                    pass
            if not self.cert_hex_cache:
                d = self._cert()
                if d: self.cert_hex_cache = d.hex()
            self.cert_hex_cache = self.cert_hex_cache.lower()
        return self.cert_hex_cache

    def _cert(self):
        if self.cert_der is None:
            self.cert_der = b''
            for c in (os.environ.get('SZ_APK_CERT_DER', ''),
                      os.path.join(HERE, 'assets', 'apk_cert.der')):
                try:
                    self.cert_der = open(c, 'rb').read()
                    if self.cert_der: break
                except Exception:
                    pass
        return self.cert_der

    def _dispatch(self, cls, m, sig, obj=0):
        if m == 'getPackageName':
            return self._new_string(self.pkg_name)
        if m == 'getBytes':
            raw = self.strs.get(obj, b'')
            if isinstance(raw, str): raw = raw.encode('utf-8', 'replace')
            return self.new_array(raw)
        if m == 'toCharsString':
            return self._new_string(self.str_ret.get('toCharsString') or self._cert_hex())
        if m == 'getString' and 'Settings' in (cls or ''):
            return self._new_string(self.str_ret.get('android_id', self.android_id))
        if m == 'getContentResolver':
            return self._fake('obj', ('ContentResolver',))
        if m == 'generateCertificate':
            o = self._fake('obj', ('Certificate',))
            self.obj_class[o] = 'java/security/cert/Certificate'
            return o
        if m == 'getInstance':
            o = self._fake('obj', ('CertificateFactory',))
            self.obj_class[o] = 'java/security/cert/CertificateFactory'
            return o
        if m == 'getName' and ('Principal' in (cls or '') or (sig or '').find('X500') >= 0):
            return self._new_string(self.str_ret.get('getName', self.cert_subject))
        if m == 'getPackageCodePath':
            return self._new_string(self.str_ret.get('getPackageCodePath', self.apk_path))
        if m == 'getSubjectX500Principal':
            o = self._fake('obj', ('X500Principal',))
            self.obj_class[o] = 'javax/security/auth/x500/X500Principal'
            return o
        if m == 'getSerialNumber':
            o = self._fake('obj', ('BigInteger',))
            self.obj_class[o] = 'java/math/BigInteger'
            return o
        if m == 'toByteArray' and 'Signature' in (self.obj_class.get(obj, '') + str(cls)):
            c = self._cert()
            return self.new_array(c if c else bytes(600))
        if m == 'toString':
            return self._new_string(self.str_ret.get('toString', self.cert_serial))
        if m in ('getSourceDir', 'getNativeLibraryDir', 'getDataDir', 'getFilesDir', 'getCacheDir',
                 'getAbsolutePath', 'getPath', 'getCanonicalPath', 'getBaseCodePath'):
            return self._new_string(self.src_dir)
        if m == 'toByteArray':
            c = self._cert()
            return self.new_array(c if c else bytes(600))
        if m == 'toString':
            return self._new_string('dewu')
        if sig.startswith('()V'):
            return 0
        if sig.startswith('()Z'):
            return 1
        if sig.startswith('()I') or sig.startswith('()B') or sig.startswith('()S'):
            return self.fake_int.get(m, 0)
        if sig.startswith('()J'):
            return 0
        if sig.endswith('Ljava/lang/String;'):
            return self._new_string(self.str_ret.get(m, 'dewu'))
        if sig.endswith('[B'):
            n = self.fake_int.get(m, 64)
            return self.new_array(bytes(self.fake_bytes.get(m, b'\x00' * n)))
        if sig.endswith('[Landroid/content/pm/Signature;'):
            h = self._fake('ojarr', 'signatures')
            self.ojarr[h] = [self._fake('obj', ('android/content/pm/Signature', 'sig0'))]
            self.obj_class[self.ojarr[h][0]] = 'android/content/pm/Signature'
            return h
        return self._fake('obj', (cls, m, sig))

    def _by_mid(self, mid, default_obj=0):
        cn, m, sg = self.jni_methods.get(mid, (None, None, None))
        if cn is None:
            return self._fake('obj', ('unknown-mid', hex(mid)))
        r = self._dispatch(cn, m, sg, default_obj)
        key = (cn, m, sg)
        if key not in self.calls_seen:
            self.calls_seen[key] = 0
        self.calls_seen[key] += 1
        if self.calls_seen[key] == 1:
            print('   [JNI] CALL %s.%s%s -> %s' % (cn, m, sg, hex(r) if isinstance(r, int) else r))
        return r

    def _jni(self, name, idx=0):
        x = [self.r(UC_ARM64_REG_X0+i) for i in range(8)]
        ret = 0
        def S(a):
            try: return self.cstr(a)
            except Exception: return None
        if name.startswith('JNI#'):
            print('   [JNI] !! unknown idx=%d  x=%s' % (idx, [hex(v) for v in x[1:5]]))
            self.jni_undef[idx] = self.jni_undef.get(idx, 0) + 1
        if name == 'FindClass':
            nm = (S(x[1]) or b'?').decode('latin1')
            ret = self._fake('class', nm)
            self.jni_class[ret] = nm
            print('   [JNI] FindClass(%s) -> %s' % (nm, hex(ret)))
        elif name == 'GetObjectClass':
            nm = self.obj_class.get(x[1])
            ret = self._fake('class', nm or ('obj#%x' % x[1]))
            self.jni_class[ret] = nm or 'obj'
        elif name in ('GetMethodID', 'GetStaticMethodID', 'GetFieldID', 'GetStaticFieldID'):
            cn = self.jni_class.get(x[1], 'cls#%x' % x[1])
            nm = (S(x[2]) or b'?').decode('latin1'); sg = (S(x[3]) or b'').decode('latin1')
            ret = self._fake('mid', (cn, nm, sg))
            self.jni_methods[ret] = (cn, nm, sg)
            print('   [JNI] %s %s.%s%s -> %s' % (name, cn, nm, sg, hex(ret)))
        elif name in ('CallObjectMethod', 'CallObjectMethodV', 'CallObjectMethodA',
                      'CallStaticObjectMethod', 'CallStaticObjectMethodV', 'CallStaticObjectMethodA',
                      'NewObject', 'NewObjectV', 'NewObjectA'):
            ret = self._by_mid(x[2], x[1])
        elif name in ('CallIntMethod', 'CallIntMethodA'):
            cn, m, sg = self.jni_methods.get(x[2], (None, None, None))
            ret = self.fake_int.get(m, 0)
        elif name in ('CallStaticIntMethod', 'CallStaticIntMethodA'):
            cn, m, sg = self.jni_methods.get(x[2], (None, None, None))
            ret = self.fake_int.get(m, 0)
        elif name in ('CallBooleanMethod', 'CallStaticBooleanMethod', 'CallLongMethod', 'CallStaticLongMethod'):
            ret = 0
        elif name in ('CallVoidMethod', 'CallVoidMethodA', 'CallVoidMethodV',
                      'CallStaticVoidMethod', 'CallStaticVoidMethodA', 'CallStaticVoidMethodV',
                      'MonitorEnter', 'MonitorExit', 'SetObjectField', 'SetBooleanField', 'SetIntField',
                      'SetLongField', 'SetStaticObjectField', 'SetStaticIntField',
                      'RegisterNatives', 'UnregisterNatives', 'DeleteLocalRef', 'DeleteGlobalRef',
                      'DeleteWeakGlobalRef', 'ReleaseStringChars', 'ReleaseStringUTFChars',
                      'ReleaseStringCritical', 'ReleasePrimitiveArrayCritical',
                      'ReleaseByteArrayElements', 'ReleaseBooleanArrayElements', 'ReleaseIntArrayElements'):
            ret = 0
        elif name == 'GetArrayLength':
            if x[1] in self.objs: ret = self.objs[x[1]]['len']
            elif x[1] in self.ojarr: ret = len(self.ojarr[x[1]])
            else: ret = 0
        elif name in ('GetByteArrayElements', 'GetIntArrayElements', 'GetBooleanArrayElements',
                      'GetPrimitiveArrayCritical', 'GetStringCritical'):
            o = self.objs.get(x[1]); ret = o['ptr'] if o else 0
        elif name == 'NewByteArray' or name == 'NewBooleanArray' or name == 'NewIntArray':
            ret = self.new_array(bytes(x[1]))
        elif name in ('GetByteArrayRegion', 'GetIntArrayRegion', 'GetBooleanArrayRegion'):
            o = self.objs.get(x[1])
            if o: self.wr(x[4], self.rd(o['ptr'] + x[2], x[3]))
            ret = 0
        elif name in ('SetByteArrayRegion', 'SetIntArrayRegion', 'SetBooleanArrayRegion'):
            o = self.objs.get(x[1])
            if o: self.wr(o['ptr'] + x[2], self.rd(x[4], x[3]))
            ret = 0
        elif name == 'NewObjectArray':
            h = self._fake('ojarr', ('arr', self.fake_seq))
            self.ojarr[h] = [self._fake('obj', ('elem', h, i)) for i in range(x[1])]
            ret = h
        elif name == 'GetObjectArrayElement':
            lst = self.ojarr.get(x[1])
            if lst is None:
                lst = [self._fake('obj', ('phylist', hex(x[1]), 0))]
                self.ojarr[x[1]] = lst
            i = x[2]
            ret = lst[i] if 0 <= i < len(lst) else lst[0]
            self.obj_class[ret] = 'android/content/pm/Signature'
        elif name == 'SetObjectArrayElement':
            lst = self.ojarr.setdefault(x[1], [])
            while len(lst) <= x[2]: lst.append(0)
            lst[x[2]] = x[3]
            ret = 0
        elif name == 'GetObjectField':
            cn, m, sg = self.jni_methods.get(x[2], ('?', 'field', '?'))
            ret = self._dispatch(cn, m, sg)
            print('   [JNI] GetObjectField %s.%s -> %s' % (cn, m, hex(ret) if isinstance(ret, int) else ret))
        elif name == 'GetStaticObjectField':
            cn, m, sg = self.jni_methods.get(x[2], ('?', 'sfield', '?'))
            ret = self._dispatch(cn, m, sg)
        elif name in ('GetIntField', 'GetStaticIntField', 'GetByteField', 'GetStaticByteField'):
            cn, m, sg = self.jni_methods.get(x[2], ('?', 'ifield', '?'))
            ret = self.fake_int.get(m, 0)
        elif name in ('GetBooleanField', 'GetStaticBooleanField'):
            ret = 1
        elif name in ('GetLongField', 'GetStaticLongField'):
            ret = 0
        elif name == 'NewStringUTF':
            ret = self._new_string(S(x[1]) or b'')
        elif name == 'NewString':
            raw = self.rd(x[1], x[2]*2)
            ret = self._new_string(bytes(raw[i] for i in range(0, len(raw), 2)))
        elif name == 'GetStringUTFLength':
            ret = len(self.strs.get(x[1], b''))
        elif name == 'GetStringLength':
            ret = len(self.strs.get(x[1], b''))
        elif name == 'GetStringUTFChars':
            h = x[1]
            if h not in self.str_native:
                self.str_native[h] = self.put(self.strs.get(h, b'dewu'))
            ret = self.str_native[h]
        elif name == 'GetStringChars':
            h = x[1]
            if ('w', h) not in self.str_native:
                b = self.strs.get(h, b'dewu')
                self.str_native[('w', h)] = self.put(b'\0'.join(chr(c) for c in b) + b'\0\0')
            ret = self.str_native[('w', h)]
        elif name in ('GetStringUTFRegion', 'GetStringRegion'):
            h = x[1]; st = x[2]; n = x[3]
            b = self.strs.get(h, b'')[st:st+n]
            if name == 'GetStringRegion':
                self.wr(x[4], b'\0'.join(chr(c) for c in b))
            else:
                self.wr(x[4], b)
            ret = 0
        elif name == 'GetVersion':
            ret = 0x00010006
        elif name == 'GetJavaVM':
            self.wr(x[1], struct.pack('<Q', FAKE_BASE + 0x7000))
            ret = 0
        elif name in ('ExceptionOccurred', 'ExceptionCheck'):
            ret = 0
        elif name in ('ExceptionClear', 'ExceptionDescribe', 'Throw', 'ThrowNew', 'FatalError',
                      'PushLocalFrame', 'PopLocalFrame', 'EnsureLocalCapacity'):
            ret = 0
        elif name in ('NewGlobalRef', 'NewLocalRef', 'NewWeakGlobalRef'):
            ret = x[1] if x[1] else self._fake('obj', ('gref', self.fake_seq))
        elif name == 'IsSameObject':
            ret = 1 if x[1] == x[2] else 0
        elif name == 'IsInstanceOf':
            ret = 1
        elif name == 'NewDirectByteBuffer':
            ret = self._fake('obj', ('dbb', x[1]))
        elif name == 'GetDirectBufferAddress':
            ret = 0
        elif name == 'GetDirectBufferCapacity':
            ret = 0
        else:
            ret = 0
        self.jni_calls.append((name, tuple(x[1:5]), ret))
        self.w(UC_ARM64_REG_X0, ret)
        return True


    def _on_code(self, uc, address, size, ud):
        if address in self.jni_stub:
            nm_, ix_ = self.jni_stub[address]
            self._jni(nm_, ix_); self.w(UC_ARM64_REG_PC, self.r(UC_ARM64_REG_LR)); return
        nm = self.stub_names.get(address)
        if nm is None:
            print('[!] unknown stub 0x%x' % address); raise Exit('unknown stub')
        self._libc(nm, address)
        self.w(UC_ARM64_REG_PC, self.r(UC_ARM64_REG_LR))

    def _libc(self, nm, addr):
        uc = self.uc
        x = [self.r(UC_ARM64_REG_X0+i) for i in range(8)]
        self.calls += 1
        if getattr(self, 'stub_trace', None) is not None:

            if self._stub_filter is None or nm in self._stub_filter:
                def _cs(v):
                    try:
                        b = self.cstr(v, 256) if v else None
                        return b.decode('latin1', 'replace') if b else ('' if v == 0 else '?')
                    except Exception:
                        return '?'

                self.stub_trace.append((nm, x[:4], _cs(x[0]), _cs(x[1]),
                                        self.r(UC_ARM64_REG_LR)))
        if self.trace and self.calls < 400:
            print('   %s(%s)' % (nm, [hex(v) for v in x[:4]]))
        ret = 0
        def W(reg, v): self.w(reg, v)
        if nm == 'malloc':
            ret = self.alloc(x[0] or 1)
        elif nm == 'calloc':
            n = (x[0] or 1)*(x[1] or 1); ret = self.alloc(n)
        elif nm == 'realloc':
            ret = self.alloc(x[1] or 1)
        elif nm == 'free':
            ret = 0
        elif nm == 'deflateInit_':

            lvl = int(x[1])
            if lvl < 0 or lvl > 9: lvl = 6
            self.zlib_streams[x[0]] = {'co': __import__('zlib').compressobj(lvl, __import__('zlib').DEFLATED, 15),
                                       'pending': bytearray(), 'done': False, 'total_out': 0}
            self.zin[x[0]] = 0
            ret = 0
        elif nm == 'deflateEnd':
            self.zlib_streams.pop(x[0], None)
            ret = 0
        elif nm == 'deflate':
            ret = self._deflate(x[0], int(x[1]))
        elif nm in ('memcpy','memmove'):
            self.wr(x[0], self.rd(x[1], x[2])); ret = x[0]
        elif nm == 'memset':
            self.wr(x[0], bytes([x[1] & 0xff])*x[2]); ret = x[0]
        elif nm == 'memcmp':
            a = self.rd(x[0], x[2]); b = self.rd(x[1], x[2]); ret = 0 if a == b else (-1 if a < b else 1)
        elif nm == 'strlen':
            ret = len(self.cstr(x[0]))
        elif nm == 'strcpy':
            s = self.cstr(x[1]); self.wr(x[0], s+b'\0'); ret = x[0]
        elif nm == 'strncpy':
            s = self.cstr(x[1])[:x[2]]; self.wr(x[0], s+b'\0'*(x[2]-len(s))); ret = x[0]
        elif nm == 'strlcpy':
            s = self.cstr(x[1]); n = min(len(s), x[2]-1) if x[2] else 0
            self.wr(x[0], s[:n]+b'\0'); ret = len(s)
        elif nm in ('strcat','strncat'):
            d = self.cstr(x[0]); s = self.cstr(x[1])
            if nm == 'strncat': s = s[:x[2]]
            self.wr(x[0], d+s+b'\0'); ret = x[0]
        elif nm == 'strcmp':
            a = self.cstr(x[0]); b = self.cstr(x[1]); ret = 0 if a == b else (-1 if a < b else 1)
        elif nm == 'strcasecmp':
            a = (self.cstr(x[0]) or b'').lower(); b = (self.cstr(x[1]) or b'').lower()
            ret = 0 if a == b else (-1 if a < b else 1)
        elif nm == 'strncmp':
            a = self.cstr(x[0])[:x[2]]; b = self.cstr(x[1])[:x[2]]; ret = 0 if a == b else (-1 if a < b else 1)
        elif nm in ('strchr','strrchr'):
            s = self.cstr(x[0]) or b''; c = bytes([x[1] & 0xff])
            i = s.find(c) if nm == 'strchr' else s.rfind(c)
            ret = (x[0]+i) if i >= 0 else 0
        elif nm in ('strstr',):
            s = self.cstr(x[0]) or b''; t = self.cstr(x[1]) or b''
            i = s.find(t) if t else 0; ret = (x[0]+i) if (t and i >= 0) else 0

            if os.environ.get('SZ_STRSTR_NULL') == '1':
                ret = 0
        elif nm in ('strspn','strcspn'):
            s = self.cstr(x[0]) or b''; t = self.cstr(x[1]) or b''
            n = 0
            if nm == 'strspn':
                while n < len(s) and s[n] in t: n += 1
            else:
                while n < len(s) and s[n] not in t: n += 1
            ret = n
        elif nm == 'strpbrk':
            s = self.cstr(x[0]) or b''; t = self.cstr(x[1]) or b''
            for i, ch in enumerate(s):
                if ch in t: ret = x[0]+i; break
        elif nm in ('strdup','strndup'):
            s = self.cstr(x[0]) or b''
            if nm == 'strndup': s = s[:x[1]]
            p = self.put(s); ret = p
        elif nm in ('strtok', 'strtok_r'):
            delim = self.cstr(x[1]) or b''
            if nm == 'strtok':
                cur = self.strtok_state if x[0] == 0 else x[0]
            else:
                save = x[2]
                cur = (self.u64(save) if save else 0) if x[0] == 0 else x[0]
            if not cur:
                ret = 0
            else:
                while True:
                    c = self.rd(cur, 1)
                    if c == b'\0':
                        ret = 0; cur = 0; break
                    if c[0] not in delim:
                        break
                    cur += 1
                if cur:
                    q = cur
                    while True:
                        c = self.rd(q, 1)
                        if c == b'\0' or c[0] in delim:
                            break
                        q += 1
                    if c != b'\0':
                        self.wr(q, b'\0')
                        nxt = q + 1
                    else:
                        nxt = 0
                    ret = cur
                    if nm == 'strtok':
                        self.strtok_state = nxt
                    elif x[2]:
                        self.w64(x[2], nxt)
        elif nm in ('strtol','atoi','atol','atof','abs','labs'):
            s = self.cstr(x[0]) or b''
            try:
                v = float(s.strip() or b'0') if nm == 'atof' else int(float(s.strip() or b'0'))
            except Exception:
                v = 0
            if nm in ('abs','labs'): v = abs(x[0] if nm == 'abs' else x[0])
            ret = int(v) & 0xffffffffffffffff
        elif nm in ('snprintf','sprintf','vsnprintf'):







            if nm == 'sprintf':
                dst, fmt_p, first_slot = x[0], x[1], 2
            elif nm == 'snprintf':
                dst, fmt_p, first_slot = x[0], x[2], 3
            else:
                dst, fmt_p, first_slot = x[0], x[2], 8
            fmt = self.cstr(fmt_p)
            nargs = self._fmt_nargs(fmt)
            sp_cur = self.r(UC_ARM64_REG_SP)
            args = []
            for kk in range(nargs):
                slot = first_slot + kk
                if slot < 8:
                    args.append(self.r(UC_ARM64_REG_X0 + slot))
                else:
                    args.append(self.u64(sp_cur + 8*(slot-8)))
            out = self._fmt(fmt, args)
            if nm == 'snprintf':
                n = x[1]; out = out[:max(n-1, 0)] if n else b''
            self.wr(dst, out+b'\0'); ret = len(out)
        elif nm == 'sscanf':



            _src = self.cstr(x[0]) if x[0] else b''
            _fmt = self.cstr(x[1]) if x[1] else b''
            _na = self._sscanf_nargs(_fmt)
            _sp = self.r(UC_ARM64_REG_SP)
            _a = []
            for _kk in range(_na):
                _slot = 2 + _kk
                _a.append(self.r(UC_ARM64_REG_X0 + _slot) if _slot < 8
                          else self.u64(_sp + 8 * (_slot - 8)))
            ret = self._sscanf(_src, _fmt, _a)
        elif nm in ('time','clock'):
            ret = self._now
        elif nm == 'clock_gettime':
            self.wr(x[1], struct.pack('<qq', self._now, 0)); ret = 0
        elif nm == 'localtime':
            p = self.alloc(64); self.wr(p, bytes(64)); ret = p
        elif nm == 'strftime':
            self.wr(x[0], b'\0'); ret = 0
        elif nm in ('getpid','gettid'):
            ret = self._pid
        elif nm == 'rand':


            ret = self._rng() & 0x7fffffff
            if self._rng_log is not None:
                self._rng_log.append((nm, self.r(UC_ARM64_REG_LR), ret))
        elif nm == 'arc4random':
            ret = self._rng() & 0xffffffff
            if self._rng_log is not None:
                self._rng_log.append((nm, self.r(UC_ARM64_REG_LR), ret))
        elif nm == 'srand': ret = None
        elif nm in ('ceil','floor','sqrt','exp','log','pow','llrint','llrintf','sqrtf'):
            import math as m
            if nm in ('ceil','floor'): v = getattr(m, nm)(float(x[0]))
            elif nm in ('llrint','llrintf'): v = int(round(float(x[0])))
            elif nm == 'pow': v = m.pow(float(x[0]), float(x[1]))
            else: v = getattr(m, {'sqrtf':'sqrt'}.get(nm, nm))(float(x[0]) or 1.0)
            ret = int(v) if nm not in ('ceil','floor','sqrt','exp','log','pow','sqrtf') else struct.unpack('<d', struct.pack('<d', v))[0]
            if nm in ('ceil','floor','sqrt','exp','log','pow','sqrtf'):
                self.wr(0, b'')
                self.uc.reg_write(UC_ARM64_REG_X0, struct.unpack('<Q', struct.pack('<d', v))[0])
                return
        elif nm in ('__android_log_print',):
            ret = 0
        elif nm == '__system_property_get':
            name = self.cstr(x[0]).decode('latin1', 'replace') if x[0] else ''
            val = self.props.get(name, '')
            if isinstance(val, str): val = val.encode('latin1', 'replace')
            self.wr(x[1], val + b'\0'); ret = len(val)
        elif nm == '__errno':
            ret = self.alloc(8)
        elif nm in ('abort','exit','_exit','__stack_chk_fail'):
            print('[!] %s called (x0=0x%x)' % (nm, x[0])); raise Exit(nm)
        elif nm.startswith('pthread_'):
            if nm == 'pthread_create':
                ret = 0
            else:
                ret = 0
        elif nm in ('setjmp','sigsetjmp'):
            ret = 0
        elif nm in ('siglongjmp','longjmp'):
            raise Exit('longjmp')
        elif nm in ('sigemptyset','sigfillset','sigaddset','sigismember'):
            ret = 0
        elif nm in ('dlopen','dlsym','dlclose'):
            ret = 0
        elif nm == 'dl_iterate_phdr':

            ret = self._dl_iterate_phdr(x[0], x[1])
        elif nm.startswith('xdl_') or nm.startswith('ffi_'):
            ret = 0
        elif nm == 'getauxval':

            ret = self._getauxval(x[0])
        elif nm in ('getenv','sysconf','mincore','inet_ntoa'):
            ret = 0
        elif nm in ('open','__open_2'):
            ret = self._fs_open(self.cstr(x[0]) if x[0] else b'')
        elif nm in ('read','__read_chk'):
            ret = self._fs_read(x[0], x[1], x[2])
        elif nm == 'pread64':
            ret = self._fs_pread(x[0], x[1], x[2], x[3])
        elif nm == 'close':
            ret = 0 if x[0] in self.fds else -1
        elif nm in ('lseek','lseek64'):
            ret = self._fs_lseek(x[0], x[1], x[2])
        elif nm in ('stat','lstat'):
            ret = self._fs_stat(self.cstr(x[0]) if x[0] else b'', x[1])
        elif nm == 'fstat':
            ret = self._fs_stat_fd(x[0], x[1])
        elif nm == 'access':
            ret = 0 if self._fs_lookup(self.cstr(x[0]) if x[0] else b'') is not None else -1
        elif nm == 'fopen':
            ret = self._fs_fopen(self.cstr(x[0]) if x[0] else b'')
        elif nm == 'fclose':
            ret = 0
        elif nm == 'fread':
            ret = self._fs_fread(x[0], x[1], x[2], x[3])
        elif nm == 'fgets':
            ret = self._fs_fgets(x[0], x[1], x[2])
        elif nm == 'fseek':
            ret = self._fs_fseek(x[0], x[1], x[2])
        elif nm == 'ftell':
            ret = self._fs_ftell(x[0])
        elif nm == 'feof':
            ret = self._fs_feof(x[0])
        elif nm == 'rewind':
            self._fs_fseek(x[0], 0, 0); ret = 0
        elif nm == 'ftruncate':
            ret = -1
        elif nm in ('opendir',):
            ret = 0 if self._fs_lookup(self.cstr(x[0]) if x[0] else b'') is not None else 0
        elif nm in ('readdir','closedir'):
            ret = 0
        elif nm == 'popen':
            cmd = self.cstr(x[0]).decode('latin1', 'replace') if x[0] else ''
            ret = self._fs_popen(cmd)
        elif nm == 'pclose':
            ret = 0
        elif nm in ('ioctl','socket','system','mkstemp','unlink','fwrite'):
            ret = -1 if nm in ('ioctl','socket','system','mkstemp','unlink') else 0
        elif nm in ('mmap','mprotect','munmap','mremap'):
            ret = -1
        elif nm == 'syscall':
            ret = -1
        elif nm == 'strerror':
            ret = self.put(b'err')
        elif nm == 'tolower':
            ret = (x[0] & 0xff) | 0x20 if 65 <= (x[0] & 0xff) <= 90 else (x[0] & 0xff)
        elif nm == '__cxa_atexit' or nm == '__cxa_finalize':
            ret = 0
        elif nm == 'usleep' or nm == 'uname':
            if nm == 'uname': self.wr(x[0], bytes(390))
            ret = 0
        elif nm == 'write':
            ret = x[2]
        else:
            print('[?] unimplemented libc: %s' % nm)
            ret = 0
        self.w(UC_ARM64_REG_X0, ret)



    def _getauxval(self, t):
        m = getattr(self, '_auxv', None)
        if m is None:
            m = {}
            for kv in (os.environ.get('SZ_AUXV') or '').split(','):
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    m[int(k, 0)] = int(v, 0)
            self._auxv = m
        t = int(t)
        if t == 7 and getattr(self, 'ld_base', 0):
            return self.ld_base
        if t not in m and t == 7 and os.environ.get('SZ_AUX_FAKE_ELF') == '1':

            if not getattr(self, '_fake_at_base', None):
                p = self.alloc(0x1000)
                self.wr(p, self.d[:64] + b'\0' * (0x1000 - 64))
                self._fake_at_base = p
            return self._fake_at_base
        return m.get(int(t), 0)


    def _maps_rows(self):
        r = getattr(self, '_maps_cache_txt', None)
        if r is not None:
            return r
        rows = []
        txt = None
        try:
            txt = self._fs_lookup('/proc/self/maps')
        except Exception:
            txt = None
        if txt:
            for ln in txt.decode('latin1', 'replace').splitlines():
                parts = ln.split()
                if len(parts) < 6 or '-' not in parts[0]:
                    continue
                try:
                    a, b = parts[0].split('-')
                    start = int(a, 16); end = int(b, 16)
                except Exception:
                    continue
                rows.append((start, end, parts[1], int(parts[2], 16), parts[5]))
        self._maps_cache_txt = rows
        return rows

    def _maps_base_for(self, addr):
        for start, end, perms, off, path in self._maps_rows():
            if start <= addr < end:
                return start, path
        return None, None

    def _maps_module_bases(self, only_so=True, skip=()):
        out = []
        seen = set()
        for start, end, perms, off, path in self._maps_rows():
            if not path.startswith('/'):
                continue
            if only_so and not (path.endswith('.so') or path.endswith('.apk') or
                                path.endswith('linker64') or path.endswith('.oat') or
                                path.endswith('.vdex') or path.endswith('.art')):
                continue
            if path in seen or path in skip:
                continue
            seen.add(path)

            base = min(s for s, e, pm, o, p in self._maps_rows() if p == path)
            out.append((base, path))
        return out


    def _ensure_module_image(self, base, raw_phdr=None, phnum=None, name=None):
        if os.environ.get('SZ_DL_MAPMODS', '1') != '1':
            return
        base = int(base)
        if not base:
            return
        if 'libszstone' in (name or '') and os.environ.get('SZ_DL_SELF_ALIAS', '1') == '1':
            if not hasattr(self, '_modimg'):
                self._modimg = set()
            if not hasattr(self, '_mod_spans'):
                self._mod_spans = []
            if base not in self._modimg:
                self._modimg.add(base)
                try:
                    self._alias_self_image(base)
                    self._mod_spans.append((base, base + 0x210000, name or 'libszstone.so'))
                except Exception:
                    pass
            return
        seen = getattr(self, '_modimg', None)
        if seen is None:
            seen = self._modimg = set()
        if not hasattr(self, '_mod_spans'):
            self._mod_spans = []
        if base in seen:
            return

        if raw_phdr:
            raw = raw_phdr
        elif phnum:
            raw = struct.pack('<IIQQQQQQ', 1, 5, 0, 0, 0, 0x1000, 0x1000, 0x1000) * 1
        else:
            raw = b''
        n = phnum or (len(raw) // 56)
        if not raw:
            return
        start = base & ~0xfff
        need = (base - start) + 0x40 + len(raw)
        env_sz = (os.environ.get('SZ_DL_MAPMODS_SIZE') or '').strip()
        sz_ = int(env_sz, 0) if env_sz else max(0x1000, (need + 0xfff) & ~0xfff)

        a = start
        end = start + sz_
        while a < end:
            try:
                self.uc.mem_map(a, 0x1000, UC_PROT_ALL)
            except Exception:
                pass
            if self._mod_spans and self._mod_spans[-1][1] == a:
                self._mod_spans[-1] = (self._mod_spans[-1][0], a + 0x1000,
                                       self._mod_spans[-1][2])
            else:
                self._mod_spans.append((a, a + 0x1000, name or ''))
            a += 0x1000
        seen.add(base)
        ehdr = bytearray(0x40)
        ehdr[0:4] = b'\x7fELF'
        ehdr[4] = 2; ehdr[5] = 1; ehdr[6] = 1
        struct.pack_into('<HHI', ehdr, 0x10, 3, 0xB7, 1)
        struct.pack_into('<Q', ehdr, 0x20, 0x40)
        struct.pack_into('<Q', ehdr, 0x28, 0)
        struct.pack_into('<H', ehdr, 0x34, 0x40)
        struct.pack_into('<HHHH', ehdr, 0x36, 0x38, n, 0x40, 0)
        self.wr(base, bytes(ehdr) + raw)

    def _alias_self_image(self, base):
        base = int(base)
        n = 0
        for va, off, fsz, msz in getattr(self, 'segs', []):
            lo = (base + va) & ~0xfff
            hi = (base + va + msz + 0xfff) & ~0xfff
            try:
                self.uc.mem_map(lo, hi - lo, UC_PROT_ALL)
                n += 1
            except Exception:
                continue
            try:
                self.wr(base + va, self.rd(va, fsz))
            except Exception:
                pass
        return n

    def _real_phdrs(self, name):
        if os.environ.get('SZ_DL_REALPHDR') != '1' or not getattr(self, 'ld_base', 0):
            return None
        if 'linker64' not in (name or ''):
            return None
        b = self.ld_base
        try:
            e_phoff = struct.unpack('<Q', self.rd(b + 0x20, 8))[0]
            e_phnum = struct.unpack('<H', self.rd(b + 0x38, 2))[0]
        except Exception:
            return None
        return b + e_phoff, e_phnum

    def _synth_phdrs(self, base, n_extra=0):
        p = self.alloc(0x38 * 2 + 0x40)

        ph = struct.pack('<IIQQQQQQ', 1, 5, 0, 0, 0, 0x1000, 0x1000, 0x1000)
        ph += struct.pack('<IIQQQQQQ', 0x6474e552, 4, 0, 0, 0, 0x100, 0x100, 0x100)
        self.wr(p, ph + b'\0' * 0x40)
        return p, 2

    def _dl_info(self, addr, name, phdr, phnum, info_ptr=None, adds=None, subs=None):
        info = info_ptr or self.alloc(0x80)
        np = self.put(name.encode('latin1') + b'\0')



        if adds is None:
            adds = int(os.environ.get('SZ_DL_ADDS', '1'), 0)
        if subs is None:
            subs = int(os.environ.get('SZ_DL_SUBS', '0'), 0)
        self.wr(info, struct.pack('<QQQH', addr, np, phdr, phnum) + b'\0' * 6 +
                     struct.pack('<QQ', adds, subs) + b'\0' * 0x10)
        return info

    def _ldso_info(self):
        b = getattr(self, 'ld_base', 0)
        if not b:
            return None
        try:
            e_phoff = self.u64(b + 0x20) if False else struct.unpack('<Q', self.rd(b + 0x20, 8))[0]
            e_phnum = struct.unpack('<H', self.rd(b + 0x38, 2))[0]
        except Exception:
            return None
        return b, '/system/bin/linker64', b + e_phoff, e_phnum

    def call_nested(self, addr, args, count=200000000, lr=0xdeadb00b, stack_top=None):
        uc = self.uc
        top = stack_top or getattr(self, '_nest_top', None) or NEST_STACK_TOP
        sp = top - 0x2000 * (getattr(self, '_nest_depth', 0) + 1)
        self._nest_depth = getattr(self, '_nest_depth', 0) + 1


        saved = [uc.reg_read(UC_ARM64_REG_SP), uc.reg_read(UC_ARM64_REG_LR)]
        saved += [uc.reg_read(UC_ARM64_REG_X0 + i) for i in range(8)]
        uc.reg_write(UC_ARM64_REG_SP, sp & ~0xf)
        uc.reg_write(UC_ARM64_REG_LR, lr)
        for i, a in enumerate(args):
            uc.reg_write(UC_ARM64_REG_X0 + i, a)
        def hook_stop(u, address, size, ud):
            if address == lr:
                raise Exit('ret')
        h = uc.hook_add(UC_HOOK_CODE, hook_stop, begin=lr, end=lr)
        rv = 0
        try:
            uc.emu_start(addr, lr, timeout=0, count=count)
        except Exit as e:
            if str(e) != 'ret':
                raise
        finally:




            rv = uc.reg_read(UC_ARM64_REG_X0)
            uc.hook_del(h)
            self._nest_depth -= 1
            uc.reg_write(UC_ARM64_REG_SP, saved[0])
            uc.reg_write(UC_ARM64_REG_LR, saved[1])
            for i in range(8):
                uc.reg_write(UC_ARM64_REG_X0 + i, saved[2 + i])
        return rv

    def _dl_iterate_phdr(self, cb, data):
        if os.environ.get('SZ_DLITER') != '1' or not cb:
            return 0
        n = 0
        if os.environ.get('SZ_DL_LDSO', '1') == '1':
            ld = self._ldso_info()
            if ld:
                info = self._dl_info(ld[0], ld[1], ld[2], ld[3])
                try:
                    r = self.call_nested(cb, [info, 64, data])
                except Exception as e:
                    print('[!] dl_iterate_phdr(ldso) 回调异常: %r' % (e,))
                    return n
                n += 1
                if r:
                    return n


        mods = []
        fmods = (os.environ.get('SZ_DLMODS_FILE') or '').strip()
        if fmods and os.path.exists(fmods):
            for ln in open(fmods, encoding='utf-8'):
                ln = ln.rstrip('\n')
                if not ln or ln.startswith('#'):
                    continue
                if '\t' in ln:

                    f = ln.split('\t')
                    try:
                        base = int(f[0], 0)
                    except Exception:
                        continue
                    name = f[1] if len(f) > 1 else ''
                    phx = (f[2].strip() or None) if len(f) > 2 else None
                    try:
                        adds = int(f[3], 0) if len(f) > 3 and f[3].strip() else None
                    except Exception:
                        adds = None
                    try:
                        subs = int(f[4], 0) if len(f) > 4 and f[4].strip() else None
                    except Exception:
                        subs = None
                    try:
                        phn = int(f[5]) if len(f) > 5 and f[5].strip() else None
                    except Exception:
                        phn = None
                    mods.append((base, name, phx, adds, subs, phn))
                else:
                    parts = ln.split(None, 1)
                    if len(parts) == 2:
                        try:
                            mods.append((int(parts[0], 0), parts[1], None, None, None, None))
                        except Exception:
                            pass
                    else:
                        mods.append((0, ln, None, None, None, None))
        else:
            env_mods = (os.environ.get('SZ_DLMODS') or '').strip()
            if env_mods:
                for m in env_mods.split(','):
                    m = m.strip()
                    if not m:
                        continue
                    if '=' in m:
                        a, pth = m.split('=', 1)
                        mods.append((int(a, 0), pth, None, None, None, None))
                    else:
                        b, pth = self._maps_base_for_path(m)
                        mods.append((b or 0, m, None, None, None, None))
            else:
                mods = [(b, p, None, None, None, None) for b, p in self._maps_module_bases()]
        limit = int(os.environ.get('SZ_DLITER_MAX', '0') or 0)
        n0 = n
        ignore_ret = os.environ.get('SZ_DL_IGNORE_RET') == '1'
        for ent in mods:
            base, name = ent[0], ent[1]
            if base is None:
                continue
            phx, adds, subs, phn = ent[2], ent[3], ent[4], ent[5]
            if phx:

                try:
                    raw = bytes.fromhex(phx)
                except Exception:
                    raw = b''
                if raw:
                    if not phn:
                        phn = len(raw) // 56
                    self._ensure_module_image(base, raw, phn, name)

                    if os.environ.get('SZ_DL_PHDR_INIMAGE', '1') == '1':
                        ph = base + 0x40
                    else:
                        buf = self.alloc(max(len(raw), 8) + 0x100)
                        self.wr(buf, raw)
                        ph = buf
                else:
                    rp = self._real_phdrs(name)
                    ph, phn = rp if rp else self._synth_phdrs(base)
            else:
                rp = self._real_phdrs(name)
                ph, phn = rp if rp else self._synth_phdrs(base)
                if not rp:
                    self._ensure_module_image(base, None, phn, name)
            info = self._dl_info(base, name, ph, phn, adds=adds, subs=subs)
            try:
                r = self.call_nested(cb, [info, 64, data])
            except Exception as e:
                print('[!] dl_iterate_phdr(%s) 回调异常: %r' % (name, e))
                return n
            n += 1
            if r and not ignore_ret:
                break
            if limit and (n - n0) >= limit:
                break
        return n

    def _maps_base_for_path(self, path):
        try:
            ss = [s for s, e, pm, o, p in self._maps_rows() if p == path]
            return min(ss) if ss else None
        except Exception:
            return None

    def _deflate(self, zs, flush):
        import zlib
        st = self.zlib_streams.get(zs)
        if st is None:
            return -2
        next_in = self.r64(zs + 0); avail_in = self.r32(zs + 8)
        next_out = self.r64(zs + 24); avail_out = self.r32(zs + 32)

        took = 0
        if avail_in and not st['done']:
            data = self.rd(next_in, avail_in)
            st['pending'] += st['co'].compress(data)
            took = avail_in
        if flush == 4 and not st['done']:
            st['pending'] += st['co'].flush()
            st['done'] = True

        pend = bytes(st['pending'])
        n = min(len(pend), avail_out)
        if n:
            self.wr(next_out, pend[:n])
            del st['pending'][:n]
        st['total_out'] += n

        self.w64(zs + 0, next_in + took)
        self.w32(zs + 8, avail_in - took)
        self.w64(zs + 16, self.r64(zs + 16) + took)
        self.w64(zs + 24, next_out + n)
        self.w32(zs + 32, avail_out - n)
        self.w64(zs + 40, st['total_out'])
        self.w64(zs + 48, 0)
        if st['done'] and not st['pending']:
            return 1
        return 0

    def r64(self, a): return struct.unpack('<Q', self.rd(a, 8))[0]
    def r32(self, a): return struct.unpack('<I', self.rd(a, 4))[0]
    def w64(self, a, v): self.wr(a, struct.pack('<Q', v & 0xffffffffffffffff))
    def w32(self, a, v): self.wr(a, struct.pack('<I', v & 0xffffffff))


    def _fs_lookup(self, path):
        if isinstance(path, str): path = path.encode('latin1', 'replace')
        p = path.decode('latin1', 'replace') if isinstance(path, bytes) else path
        _lg = getattr(self, 'vfs_log', None)
        if _lg:
            try:
                _lg.write('%s %s\n' % ('HIT ' if p in self.vfs else 'MISS', p))
            except Exception:
                pass
        if p in self.vfs:
            return self.vfs[p]

        if p.startswith('/proc/'):
            _seg = p.split('/')
            if len(_seg) > 3 and _seg[2].isdigit():
                _sfx = '/' + '/'.join(_seg[3:])
                _c = [k for k in self.vfs
                      if k.startswith('/proc/') and k.endswith(_sfx)
                      and len(k.split('/')) == len(_seg) and k.split('/')[2].isdigit()]
                if len(_c) == 1:
                    return self.vfs[_c[0]]
        for k, v in self.vfs_alias.items():
            if p.startswith(k):
                return v
        return None

    def _fs_open(self, path):
        data = self._fs_lookup(path)
        if data is None:
            return -1
        fd = 0x40 + len(self.fds)
        self.fds[fd] = [data, 0]
        return fd

    def _fs_read(self, fd, buf, n):
        e = self.fds.get(fd)
        if not e or not buf:
            return 0 if e else -1
        d, off = e
        chunk = d[off:off + (n & 0xffffffff)]
        self.wr(buf, chunk)
        e[1] = off + len(chunk)
        return len(chunk)

    def _fs_pread(self, fd, buf, n, off):
        e = self.fds.get(fd)
        if not e:
            return -1
        d = e[0]
        chunk = d[off:off + (n & 0xffffffff)]
        self.wr(buf, chunk)
        return len(chunk)

    def _fs_lseek(self, fd, off, whence):
        if off >= 1 << 63: off -= 1 << 64
        e = self.fds.get(fd)
        if not e:
            return -1
        d = e[0]
        if whence == 0: newoff = off
        elif whence == 1: newoff = e[1] + off
        else: newoff = len(d) + off
        e[1] = max(newoff, 0)
        return e[1]

    def _fs_stat_fill(self, st, size, mtime, ino=1, mode=0o100644, dev=0):
        self.wr(st, bytes(128))
        self.wr(st + 0x00, struct.pack('<Q', dev))
        self.wr(st + 0x08, struct.pack('<Q', ino))
        self.wr(st + 0x10, struct.pack('<I', mode))
        self.wr(st + 0x14, struct.pack('<I', 1))
        self.wr(st + 0x30, struct.pack('<Q', size))
        self.wr(st + 0x58, struct.pack('<q', int(mtime)))
        self.wr(st + 0x60, struct.pack('<q', int((mtime % 1) * 1e9)))

    def _fs_stat_extra(self, path, st):
        p = path.decode('latin1', 'replace') if isinstance(path, bytes) else path
        e = self.stat_extra.get(p)
        if e is None:
            return False
        self._fs_stat_fill(st, e.get('size', 0), e.get('mtime', 1791965000),
                           e.get('ino', 1), e.get('mode', 0o100644), e.get('dev', 0))
        return True

    def _fs_stat(self, path, st):
        data = self._fs_lookup(path)
        if data is None:
            return 0 if self._fs_stat_extra(path, st) else -1
        p = path.decode('latin1', 'replace') if isinstance(path, bytes) else path
        self._fs_stat_fill(st, len(data), self.mtimes.get(p, 1791965000), self.inos.get(p, 1))
        return 0

    def _fs_stat_fd(self, fd, st):
        e = self.fds.get(fd)
        if not e:
            return -1
        self._fs_stat_fill(st, len(e[0]), 1791965000)
        return 0

    def _fs_popen(self, cmd):
        self.popen_cmds.append(cmd)
        data = self.popen_tbl.get(cmd)
        if data is None:
            return 0
        if isinstance(data, str):
            data = data.encode('latin1', 'replace')
        fp = 0x600000000 + len(self.fps) * 0x100
        self.fps[fp] = [data, 0]
        return fp

    def _fs_fopen(self, path):
        data = self._fs_lookup(path)
        key = (path.decode('latin1', 'replace') if isinstance(path, bytes) else path)
        if data is None:
            return 0
        fp = 0x600000000 + len(self.fps) * 0x100
        self.fps[fp] = [data, 0]
        return fp

    def _fs_fread(self, ptr, size, nmemb, fp):
        e = self.fps.get(fp)
        if not e:
            return 0
        total = (size & 0xffffffff) * (nmemb & 0xffffffff)
        if total == 0:
            return 0
        d, off = e
        chunk = d[off:off + total]
        if chunk:
            self.wr(ptr, chunk)
        e[1] = off + len(chunk)
        return len(chunk) // (size & 0xffffffff) if size else 0

    def _fs_fgets(self, buf, n, fp):
        e = self.fps.get(fp)
        if not e or n <= 0:
            return 0
        d, off = e
        j = d.find(b'\n', off)
        j = len(d) if j < 0 else j + 1
        line = d[off:min(j, off + (n & 0xffffffff) - 1 or j)]
        if not line:
            return 0
        self.wr(buf, line + b'\0')
        e[1] = off + len(line)
        return buf

    def _fs_fseek(self, fp, off, whence):
        if off >= 1 << 63: off -= 1 << 64
        e = self.fps.get(fp)
        if not e:
            return -1
        d = e[0]
        if whence == 0: newoff = off
        elif whence == 1: newoff = e[1] + off
        else: newoff = len(d) + off
        e[1] = max(newoff, 0)
        return 0

    def _fs_ftell(self, fp):
        e = self.fps.get(fp)
        return e[1] if e else -1

    def _fs_feof(self, fp):
        e = self.fps.get(fp)
        return 0 if (e and e[1] < len(e[0])) else 1

    @staticmethod
    def _fmt_scan(fmt):
        if not fmt: return [(b'', None, None, b'', None, None, b'')], 0
        ops = []; nargs = 0; i = 0; lit = bytearray(); n = len(fmt)
        while i < n:
            c = fmt[i:i+1]
            if c != b'%':
                lit += c; i += 1; continue
            j = i + 1; flags = b''
            while j < n and fmt[j:j+1] in b'-+ #0':
                flags += fmt[j:j+1]; j += 1
            width = None
            if j < n and fmt[j:j+1] == b'*':
                width = '*'; nargs += 1; j += 1
            else:
                k = j
                while j < n and 0x30 <= fmt[j] <= 0x39: j += 1
                if j > k: width = int(fmt[k:j])
            prec = None
            if j < n and fmt[j:j+1] == b'.':
                j += 1
                if j < n and fmt[j:j+1] == b'*':
                    prec = '*'; nargs += 1; j += 1
                else:
                    k = j
                    while j < n and 0x30 <= fmt[j] <= 0x39: j += 1
                    prec = int(fmt[k:j]) if j > k else 0
            length = b''
            while j < n and fmt[j:j+1] in b'hljztLq':
                length += fmt[j:j+1]; j += 1
            conv = fmt[j:j+1] if j < n else b''
            if conv == b'%':
                lit += b'%'; i = j + 1; continue
            spec = fmt[i:j+1]
            if conv in (b'd', b'i', b'u', b'x', b'X', b'o', b'c', b's', b'p', b'n'):
                nargs += 1
            ops.append((bytes(lit), spec, conv, flags, width, prec, length))
            lit = bytearray(); i = j + 1
        ops.append((bytes(lit), None, None, b'', None, None, b''))
        return ops, nargs

    def _fmt_nargs(self, fmt):
        try:
            return self._fmt_scan(fmt)[1]
        except Exception:
            return 0


    @staticmethod
    def _sscanf_nargs(fmt):
        if not fmt: return 0
        f = fmt.decode('latin1') if isinstance(fmt, bytes) else fmt
        nargs = 0; i = 0; n = len(f)
        while i < n:
            if f[i] != '%':
                i += 1; continue
            i += 1
            if i < n and f[i] == '%':
                i += 1; continue
            if i < n and f[i] == '*':
                i += 1; suppress = True
            else:
                suppress = False
            while i < n and f[i].isdigit(): i += 1
            while i < n and f[i] in 'hljztLq': i += 1
            if i >= n: break
            conv = f[i]; i += 1
            if conv in 'diuoxXpcsfegEGn' and not suppress:
                nargs += 1
        return nargs

    def _sscanf_put(self, p, v, length):
        if any(c in length for c in 'ljztLq'):
            self.wr(p, struct.pack('<Q', v & 0xffffffffffffffff))
        else:
            self.wr(p, struct.pack('<I', v & 0xffffffff))

    def _sscanf(self, src, fmt, args):
        import re as _re
        if src is None: src = b''
        if fmt is None: fmt = b''
        f = fmt.decode('latin1') if isinstance(fmt, bytes) else fmt
        WS = b' \t\n\r\x0b\x0c'
        i = 0; fi = 0; n = len(f); assigned = 0; ai = 0

        def take():
            nonlocal ai
            v = args[ai] if ai < len(args) else 0
            ai += 1
            return v

        def skipws():
            nonlocal i
            while i < len(src) and src[i:i+1] in WS: i += 1

        while fi < n:
            c = f[fi]
            if c.isspace():
                skipws(); fi += 1; continue
            if c != '%':
                if i < len(src) and src[i:i+1] == c.encode('latin1'):
                    i += 1; fi += 1; continue
                break
            fi += 1
            if fi < n and f[fi] == '%':
                if i < len(src) and src[i:i+1] == b'%': i += 1; fi += 1; continue
                break
            suppress = False
            if fi < n and f[fi] == '*':
                suppress = True; fi += 1
            width = 0
            while fi < n and f[fi].isdigit():
                width = width * 10 + int(f[fi]); fi += 1
            length = ''
            while fi < n and f[fi] in 'hljztLq':
                length += f[fi]; fi += 1
            conv = f[fi] if fi < n else ''
            fi += 1
            if conv not in ('c', 'n', '['):
                skipws()
            if conv == 's':
                j = i
                while j < len(src) and src[j:j+1] not in WS: j += 1
                if width: j = min(j, i + width)
                if j == i: break
                tok = src[i:j]; i = j
                if not suppress:
                    self.wr(take(), tok + b'\0'); assigned += 1
            elif conv in ('d', 'i', 'u'):
                m = _re.match(rb'[+-]?\d+', src[i:])
                if not m: break
                i += m.end()
                if not suppress:
                    self._sscanf_put(take(), int(m.group()), length); assigned += 1
            elif conv in ('x', 'X', 'p'):
                m = _re.match(rb'[+-]?(?:0[xX])?[0-9a-fA-F]+', src[i:])
                if not m: break
                t = m.group(); i += m.end()
                neg = t[:1] == b'-'
                t2 = t.lstrip(b'+-')
                if t2[:2].lower() == b'0x': t2 = t2[2:]
                v = int(t2 or b'0', 16)
                if neg: v = -v
                if not suppress:
                    self._sscanf_put(take(), v, length); assigned += 1
            elif conv == 'c':
                w = width or 1
                chunk = src[i:i+w]
                if len(chunk) < w: break
                i += w
                if not suppress:
                    self.wr(take(), chunk); assigned += 1
            elif conv == 'n':
                if not suppress:
                    self._sscanf_put(take(), i, length)
            elif conv in ('f', 'e', 'g', 'E', 'G'):
                m = _re.match(rb'[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?', src[i:])
                if not m: break
                i += m.end()
                if not suppress:
                    self.wr(take(), struct.pack('<d', float(m.group()))); assigned += 1
            else:
                break
        return assigned

    def _fmt(self, fmt, args):
        if not fmt: return b''
        ops, _ = self._fmt_scan(fmt)
        out = bytearray(); ai = 0

        def take():
            nonlocal ai
            v = args[ai] if ai < len(args) else 0
            ai += 1
            return v

        for lit, spec, conv, flags, width, prec, length in ops:
            out += lit
            if conv is None: continue
            w = width
            if w == '*': w = int(take())
            p = prec
            if p == '*': p = int(take())
            if conv not in (b'd', b'i', b'u', b'x', b'X', b'o', b'c', b's', b'p'):
                out += spec
                continue
            left = b'-' in flags
            zero = b'0' in flags and not left and w is not None and p is None
            if conv == b's':
                s = self.cstr(take()) or b''
                if p is not None: s = s[:p]
                if w is not None and len(s) < w:
                    s = (s + b' '*(w-len(s))) if left else (b' '*(w-len(s)) + s)
                out += s; continue
            if conv == b'p':
                out += b'0x%x' % (take() & 0xffffffffffffffff); continue
            if conv == b'c':
                out += bytes([take() & 0xff]); continue
            v = take()
            bits64 = (b'l' in length) or (b'j' in length) or (b'z' in length) or (b't' in length) or (b'q' in length)
            if not bits64: v &= 0xffffffff
            sign = b''
            if conv in (b'd', b'i'):
                lim = 1 << (63 if bits64 else 31)
                if v >= lim: v -= lim << 1
                if v < 0:
                    sign = b'-'; v = -v
                elif b'+' in flags: sign = b'+'
                elif b' ' in flags: sign = b' '
                body = str(v).encode()
            elif conv in (b'x', b'X', b'o'):
                body = (b'%x' % v) if conv == b'x' else ((b'%X' % v) if conv == b'X' else (b'%o' % v))
                if b'#' in flags and v:
                    if conv == b'o': body = b'0' + body
                    else: body = (b'0x' if conv == b'x' else b'0X') + body
            else:
                body = str(v & ((1 << (64 if bits64 else 32)) - 1)).encode()
            if p is not None and len(body) < p: body = b'0'*(p-len(body)) + body
            pad = (w - len(sign) - len(body)) if (w is not None) else 0
            if pad > 0:
                if left: out += sign + body + b' '*pad
                elif zero: out += sign + b'0'*pad + body
                else: out += b' '*pad + sign + body
            else:
                out += sign + body
        return bytes(out)


    def call(self, addr, args, timeout=0, count=20000000, lr=None):
        uc = self.uc
        sp = STACK_BASE + STACK_SIZE - 0x1000
        self.w(UC_ARM64_REG_SP, sp)
        self.w(UC_ARM64_REG_X29, 0)
        self.w(UC_ARM64_REG_TPIDR_EL0, TLS_BASE)
        self.w(UC_ARM64_REG_LR, lr if lr is not None else 0xdeadbeef)
        for i, a in enumerate(args):
            self.w(UC_ARM64_REG_X0+i, a)
        self.last_exc = None

        def hook_stop(uc_, address, size, ud):
            if address == 0xdeadbeef:
                raise Exit('ret')
        h = uc.hook_add(UC_HOOK_CODE, hook_stop, begin=0xdeadbeef, end=0xdeadbeef)
        try:
            uc.emu_start(addr, 0xdeadbeef, timeout=timeout, count=count)
        except Exit as e:
            if str(e) != 'ret': raise
        except UcError as e:
            pc = uc.reg_read(UC_ARM64_REG_PC)
            print('[!] UcError %r at pc=0x%x' % (e, pc))
            raise
        finally:
            uc.hook_del(h)
        return self.r(UC_ARM64_REG_X0)

    def run_init_array(self):
        ia = self.sec['.init_array']
        res = []
        for k in range(ia['sz']//8):
            fn = struct.unpack_from('<Q', self.rd(ia['addr']+k*8, 8), 0)[0]
            if not fn: continue
            try:
                self.call(fn, [0, 0])
                res.append((hex(fn), 'ok'))
            except Exception as e:
                res.append((hex(fn), repr(e)[:80]))
                if isinstance(e, Exit): break
        return res


if __name__ == '__main__':
    sz = Sz(trace=('-v' in sys.argv))
    print('segments ok; stubs=%d' % len(self_stubs := sz.stub_addrs))
    print('init_array:', sz.run_init_array())
