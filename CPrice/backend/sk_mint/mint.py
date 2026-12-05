#!/usr/bin/env python3

import os, sys, json, time, base64, random, hashlib, ssl, argparse, subprocess, urllib.request, urllib.error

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
ASSETS = os.path.join(HERE, 'assets')
for k, v in [('SZ_VFS', os.path.join(ASSETS, 'vfs.json')),
             ('SZ_POPEN', os.path.join(ASSETS, 'popen.json')),
             ('SZ_PROPS', os.path.join(ASSETS, 'props.json'))]:
    os.environ.setdefault(k, v)

import lfgen

CALL_URL = os.environ.get('SZ_CALL_URL', 'https://dav.dewu.com/call')
DSN_V = os.environ.get('SZ_DSN_V', '2.2.2.251218')
DSN_BCN = os.environ.get('SZ_DSN_BCN', 'dewu')
UA = os.environ.get('SZ_UA', 'Dalvik/2.1.0 (Linux; U; Android 10)')
CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
BUCKET = os.environ.get('SZ_BUCKET_SK', '')


def call_call(raw, sk_hdr=''):
    body = base64.urlsafe_b64encode(raw).rstrip(b'=').decode()
    dsn = ('p=a&d=kg&z=dg&c=dk&v=%s&bcn=%s&terr=&nerr=&nec=0&sk=%s&cst=%d&hk=%s'
           % (DSN_V, DSN_BCN, sk_hdr, int(time.time() * 1000),
              hashlib.sha256(body.encode()).hexdigest()))
    r = urllib.request.Request(CALL_URL, data=body.encode(), method='POST')
    r.add_header('dsn', dsn)
    r.add_header('Content-Type', 'text/plain;charset=UTF-8')
    r.add_header('User-Agent', UA)
    try:
        resp = urllib.request.urlopen(r, timeout=25, context=CTX)
        txt = resp.read().decode('utf-8', 'replace'); st = resp.status
    except urllib.error.HTTPError as e:
        txt = e.read().decode('utf-8', 'replace'); st = e.code
    except Exception as e:
        return {'http': None, 'err': repr(e)}
    try:
        j = json.loads(txt)
    except Exception:
        j = {}
    k = j.get('k')
    sk = base64.urlsafe_b64decode(k + '=' * (-len(k) % 4)).decode('latin1') if k else None
    return {'http': st, 'c': j.get('c'), 'sm': (j.get('sm') or ''), 'sk': sk}


def classify(r):
    if not r.get('sk'):
        return 'NONE'
    if BUCKET and r['sk'] == BUCKET:
        return 'BUCKET'
    return 'MINT' if not r.get('sm') else 'ROW'


def external_verify(cmd_tmpl, sk):
    if not cmd_tmpl:
        return {}
    try:
        p = subprocess.run(cmd_tmpl.replace('{sk}', sk), shell=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=60)
        out = (p.stdout or '').strip().splitlines()
        return {'verify_cmd_rc': p.returncode, 'verify_cmd_out': out[-1] if out else ''}
    except Exception as e:
        return {'verify_cmd_rc': None, 'verify_cmd_out': 'EXC:%r' % e}


def do_mint(a):
    arg = open(a.arg, 'rb').read() if a.arg else b''
    rows = []
    for i in range(a.n):
        raw, _ = lfgen.gen(arg)
        r = call_call(raw)
        r['body_len'] = len(raw)
        r['kind'] = classify(r)
        line = '#%-3d %-6s body=%4d http=%s c=%s sm=%r sk=%s' % (
            i + 1, r['kind'], len(raw), r.get('http'), r.get('c'), r.get('sm'), (r.get('sk') or '-'))
        if r.get('sk'):
            r.update(external_verify(a.verify_cmd, r['sk']))
            if r.get('verify_cmd_out'):
                line += '  verify[%s]=%s' % (r.get('verify_cmd_rc'), r['verify_cmd_out'][:60])
        if r.get('err'):
            line += '  ERR=%s' % r['err'][:80]
        print(line, flush=True)
        rows.append(r)
        if i + 1 < a.n:
            time.sleep(a.gap)
    if a.ledger:
        with open(a.ledger, 'a') as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        print('-> %s' % a.ledger)
    ok = sum(1 for r in rows if r['kind'] == 'MINT')
    print('=== mint 汇总: %d/%d MINT ===' % (ok, len(rows)))


def do_recheck(a):
    recs = [json.loads(l) for l in open(a.recheck, encoding='utf-8') if l.strip() and not l.startswith('#')]
    if a.limit:
        recs = recs[:a.limit]
    for i, r in enumerate(recs):
        sk = r.get('sk')
        if not sk:
            continue
        r.update(external_verify(a.verify_cmd, sk))
        print('#%-3d %s  verify[%s]=%s' % (i + 1, sk[:34], r.get('verify_cmd_rc'), (r.get('verify_cmd_out') or '')[:60]))
        if i + 1 < len(recs):
            time.sleep(a.gap)
    print('=== recheck 完成（判定口径由你的 --verify-cmd 决定）===')


def main():
    ap = argparse.ArgumentParser(description='skforge：纯离线铸造 /call 令牌')
    ap.add_argument('--n', type=int, default=1, help='产出条数（默认 1）')
    ap.add_argument('--arg', default='', help='records ARG 文件；缺省=空 records ⇒ mint 全新 sk')
    ap.add_argument('--ledger', default='', help='结果落盘（JSONL，追加）')
    ap.add_argument('--gap', type=float, default=2.0, help='每条间隔秒数')
    ap.add_argument('--verify-cmd', default='', help="外部校验器模板，如 'python3 my_verify.py {sk}'（凭据放你自己的模块）")
    ap.add_argument('--recheck', default='', help='对已有 ledger 里的 sk 逐条重跑校验器')
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args()
    return do_recheck(a) if a.recheck else do_mint(a)


if __name__ == '__main__':
    main()
