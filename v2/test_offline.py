"""Offline integration test using an isolated library, fabricated data, and no Steam."""
import tempfile,random,sys,os,json,hashlib,struct
from pathlib import Path
import preflight as pf, offline_engine as eng, verify_build as vb, steam_manifest as sm, project as pj, steam_blocks as sb
from layout import layout
def create(chunks):
    record={'size':0,'sha':hashlib.sha1(b''.join(chunks)).hexdigest(),'chunks':[]}
    for c in chunks:
        record['chunks'].append([record['size'],len(c),hashlib.sha1(c).hexdigest()])
        record['size']+=len(c)
    return record
def isolate(path,exercise=None):
    game=path/'store'/'steamapps'/'common'/'ARK Survival Ascended'
    workspace=path/'working'
    vault=path/'recovery'
    cache=workspace/'patch-cache'
    manifest=game.parents[1]/'appmanifest_2399830.acf'
    for mod in [eng,vb,pf,sm,sb]:
        mod.root=game;mod.workspace=workspace;mod.vault=vault;mod.cache=cache;mod.acf=manifest
    for d in (game,cache,vault,manifest.parent/'downloading'/'2399830'):d.mkdir(exist_ok=True,parents=True)
    # Only stub the process check. All reads and writes are confined to the test directory.
    eng.quiet=lambda:None
    r=random.Random(141)
    files={};allf={}
    for num in range(4):
        d=2399831+num
        name='ShooterGame\\Content\\Paks\\test-'+str(num)+'.ucas'
        old=[r.randbytes(r.randint(2500,8000)) for _ in range(42)]
        new=[*old[2:],*old[:2],r.randbytes(4000)]
        if num==1:new=new[3:]+[new[9],new[1]]
        if num==2:new=[r.randbytes(6000)]+old[1:]
        if num==3:new=[r.randbytes(2000)]+old[2:39]
        allf[name]=(old,new)
        file=game/name
        file.parent.mkdir(exist_ok=True,parents=True)
        file.write_bytes(b''.join(old))
        files[name]=(d,dict(old=create(old),target=create(new)))
    meta={'appid':'2399830','game':str(game),'build':'111','target':'222','files':[],'depots':[]}
    size=0
    for i,(name,(d,p)) in enumerate(files.items()):
        a,b=p['old'],p['target']
        size+=a['size']
        meta['depots'].append(dict(depot=d,oldId=str(101+i),newId=str(201+i),oldSize=a['size'],newSize=b['size']))
        (manifest.parent/'downloading'/f'depot_{d}_{101+i}_{201+i}.delta').write_bytes(b'sample')
        p.update(name=name,depot=d,forward=sm.operations(a,b),reverse=sm.operations(b,a))
        oldstore=vault/f'old-{d}';oldstore.mkdir()
        for key,arr,back in [('reverse',allf[name][0],True),('forward',allf[name][1],False)]:
            for j,x,fl in p[key]:
                if x<0:
                    data=arr[j];sha=eng.digest(data)
                    (oldstore/f'{sha}.bin' if back else cache/f'{d}-{sha}.bin').write_bytes(data)
        f=vault/f'plan-{i}.json'
        f.write_text(json.dumps(p))
        meta['files'].append(dict(filename=f.name,digest=hashlib.sha256(f.read_bytes()).hexdigest(),name=name,depot=d))
    hdr=dict(appid=2399830,buildid=111,TargetBuildID=222,StateFlags=550,UpdateResult=12,SizeOnDisk=size,LastUpdated=0,BytesToStage=342,BytesStaged=0,BytesToDownload=33,BytesDownloaded=0,StagingSize=0,ScheduledAutoUpdate=0,SingleFileUpdateMode=1)
    acf='"AppState"\n{\n'+''.join(f'\t"{k}"\t"{v}"\n' for k,v in hdr.items())+' "InstalledDepots" {\n'+''.join('"{}" {{ "manifest" "{}" "size" "{}" }}\n'.format(t['depot'],t['oldId'],t['oldSize']) for t in meta['depots'])+' }\n}\n'
    manifest.write_bytes(acf.encode())
    buf=json.dumps(meta).encode()
    (vault/'index.json').write_bytes(buf)
    for m in [eng,pf,vb]:m.index_hash=hashlib.sha256(buf).hexdigest()
    vb.verify()
    if exercise is not None:
        return exercise(meta,allf,acf.encode())
    # Fail in the middle of the second file after checkpointing the first.
    original=eng.patch_one
    def cut(*args,**kw):
        def fail(n):
            if n==4:raise InterruptedError()
        if 'test-1' in str(args[0]):kw['hook']=fail
        original(*args,**kw)
    eng.patch_one=cut
    try:eng.run()
    except InterruptedError:pass
    else:raise RuntimeError('expected a test interruption')
    eng.patch_one=original
    assert manifest.read_bytes()==acf.encode()
    eng.run()
    assert '"buildid"\t"222"' in manifest.read_text()
    assert all((game/f).read_bytes()==b''.join(arr[1]) for f,arr in allf.items())
    eng.run(True)
    assert manifest.read_bytes()==acf.encode()
    assert len(list((manifest.parent/'downloading').glob('*.delta')))==4
    assert all((game/f).read_bytes()==b''.join(arr[0]) for f,arr in allf.items())
    print('OK: offline interrupted-update test, resume, commit, rollback, identical bytes')
if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='ark-sim-') as folder:isolate(Path(folder))
