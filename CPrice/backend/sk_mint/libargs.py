def pairs(buf):
    out=[]
    for ent in buf.split(b'\x1d'):
        if not ent: continue
        n,_,v=ent.partition(b'\x1c')
        out.append((n.decode('latin1'), v.decode('latin1')))
    return out

def setf(buf, name, val):
    ps=pairs(buf); found=False
    for i,(n,v) in enumerate(ps):
        if n==name: ps[i]=(n,val); found=True
    if not found: ps.append((name,val))
    return b'\x1d'.join((n.encode('latin1')+b'\x1c'+v.encode('latin1')) for n,v in ps)

def getf(buf, name):
    return dict(pairs(buf)).get(name)
