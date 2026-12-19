"""Generate an ARK job only from an unstarted, Steam-cached update."""
import os,sys,time,json,re,hashlib,shutil
from pathlib import Path
from settings import home,backups,settings,acf,root
from steam_manifest import parts,read_manifest,compare
from steam_blocks import steam
from preflight import check,unique
from offline_engine import durable,statefile,saved,state,digest
from layout import layout
import events
def snap_saves(directory):
    base=root/'ShooterGame'/'Saved'
    directory.mkdir(parents=True,exist_ok=True)
    hashes={}
    for sub in ('Config','SavedArksLocal','SaveGames','LocalProfiles'):
        for file in (base/sub).rglob('*'):
            if not file.is_file():continue
            check(file.resolve()==file and not file.is_symlink(),'Linked save file')
            rel=file.relative_to(root)
            dest=directory/rel;dest.parent.mkdir(parents=True,exist_ok=True)
            check(dest.resolve()==dest and not dest.exists(),'存档备份路径重复或包含链接')
            events.progress('备份存档',file.name)
            shutil.copyfile(file,dest)
            def hashfile(path):
                with path.open('rb') as h:return hashlib.file_digest(h,'sha256').hexdigest()
            hashes[str(rel)]=hashfile(file)
            check(hashfile(dest)==hashes[str(rel)],'Save backup verification failed')
    statefile(directory/'saves-sha256.json',hashes)
    print('已备份并校验存档和配置',len(hashes),'个文件。')
def generate(meta):
    owners={}
    for j,d in enumerate(meta['depots']):
        events.progress('比对清单',f"内容包 {d['depot']}   ·   {j+1} / {len(meta['depots'])}",j,len(meta['depots']),force=True)
        dep=d['depot']
        get=lambda k:read_manifest(steam/'depotcache',dep,d[k])
        old=get('oldId');new=get('newId')
        check(sum(x['size'] for x in old.values())==d['oldSize'],'Installed size mismatch')
        d['newSize']=sum(x['size'] for x in new.values())
        for name in old.keys() | new.keys():
            key=name.casefold()
            changed=old.get(name)!=new.get(name)
            check(key not in owners or not (changed or owners[key]),'多个内容包或文件指向同一路径 '+name)
            owners[key]=changed
        yield from compare(old,new,dep)
def jobid(meta):
    return meta['build']+'-'+meta['target']
def open_project(meta):
    key=jobid(meta)
    ws=home/key
    dest=backups/('Patch-'+key)/'recovery'
    for x in (ws,dest):
        check(x.resolve()==x,'Linked jobs folder')
    return ws,dest
def required_volumes(locations):
    # Multiple roles may share a drive. Sum the data and keep the largest margin.
    needs={}
    for path,size,margin in locations:
        volume=path.anchor.upper()
        total,spare=needs.get(volume,(0,0))
        needs[volume]=(total+size,max(spare,margin))
    return needs

def preview(meta):
    added={};removed={};extra=total=protect=0;seen=set()
    created=deleted=0
    savebytes=sum(item.stat().st_size for sub in ('Config','SavedArksLocal','SaveGames','LocalProfiles')
        for item in (root/'ShooterGame'/'Saved'/sub).rglob('*') if item.is_file())
    work,v=open_project(meta)
    for p in generate(meta):
        check(p['name'].lower() not in seen,'Duplicate target')
        seen.add(p['name'].lower())
        created+=int(p['old'].get('absent',False))
        deleted+=int(p['target'].get('absent',False))
        chunks,src,order,save=layout(p)
        layout(p,True)
        total+=sum(chunks[i][1] for i in order)
        extra+=max(0,p['target']['size']-p['old']['size'])
        protect+=sum(chunks[i][1] for i in save)
        for store,ops,arr in [(added,'forward','target'),(removed,'reverse','old')]:
            for i,x,flag in p[ops]:
                if x<0:
                    off,size,h=p[arr]['chunks'][i]
                    store[p['depot'],h]=size
    check(seen,'没有可更新的文件')
    new=sum(added.values());old=sum(removed.values())
    print('Steam 版本',meta['build'],'→',meta['target'])
    print('预计改写 %d 个文件，写入 %.2f GiB。'%(len(seen),total/2**30))
    print('补丁块 %d 个，解压后 %.2f GiB。旧数据和重叠区备份 %.2f GiB。'%(len(added),new/2**30,(old+protect)/2**30))
    def pending(where,required,is_old=False):
        amount=0
        for (dep,h),size in required.items():
            f=where/f'old-{dep}'/(h+'.bin') if is_old else where/f'{dep}-{h}.bin'
            if not f.is_file() or f.stat().st_size!=size:amount+=size
        return amount
    c=pending(work/'patch-cache',added)
    g=pending(v,removed,True)+protect+savebytes
    sizes={'cache':c,'backup':g,'game':extra}
    needs=required_volumes([(work,c,2),(v,g,3),(root,extra,2),(steam,0,2)])
    for volume,(need,margin) in needs.items():
        check(shutil.disk_usage(volume).free>need+margin*2**30,f'{volume} 没有足够的临时空间和安全余量。')
    return dict(files=len(seen),created=created,deleted=deleted,modified=len(seen)-created-deleted,blocks=len(added),unpacked=new,write=total,old=old,protect=protect,saves=savebytes,space=sizes)
def prepare(meta):
    work,v=open_project(meta)
    check(not (v/'write'/'transaction.json').exists(),'已有写入进度，不能重建此任务')
    failed=work/'verify-error.json'
    if failed.is_file():
        quarantine_failed(work,v)
    for folder in (work,v):folder.mkdir(exist_ok=True,parents=True)
    snap_saves(v.parent/('saves-'+time.strftime('%Y%m%d-%H%M%S')+'-'+str(time.time_ns()%10000000)))
    for d in meta['depots']:
        for k in ('oldId','newId'):
            name=str(d['depot'])+'_'+d[k]+'.manifest'
            saved(v/name,(steam/'depotcache'/name).read_bytes())
    for i,p in enumerate(generate(meta)):
        events.progress('保护旧版数据',Path(p['name']).name,force=True)
        raw=json.dumps(p,separators=(',',':')).encode('utf-8')
        filename=f'plan-{i}.json'
        saved(v/filename,raw)
        meta['files'].append(dict(name=p['name'],depot=p['depot'],filename=filename,digest=hashlib.sha256(raw).hexdigest()))
        folder=v/('old-'+str(p['depot']));folder.mkdir(exist_ok=True)
        if p['old'].get('absent'):continue
        with (root/p['name']).open('rb',buffering=0) as file:
            for j,x,_ in p['reverse']:
                if x>=0:continue
                events.progress('保护旧版数据',Path(p['name']).name)
                off,n,h=p['old']['chunks'][j];file.seek(off);b=file.read(n)
                check(len(b)==n and digest(b)==h,'旧版校验失败 '+p['name'])
                saved(folder/(h+'.bin'),b)
        print('已保护',p['name'])
    check(meta['files'],'Empty')
    content=json.dumps(meta,ensure_ascii=False).encode('utf-8')
    saved(v/'index.json',content)
    check(not (v/'write'/'transaction.json').exists(),'任务状态变更')
    statefile(settings,{'job':jobid(meta),'hash':hashlib.sha256(content).hexdigest(),
                        'game':str(root),'backups':str(backups),'record':str(acf)})
    print('恢复数据保存在',v)

def quarantine_failed(work,v):
    stamp=time.strftime('%Y%m%d-%H%M%S')+'-'+str(time.time_ns()%1000000)
    for base in (work,v):
        archive=base/('failed-'+stamp)
        archive.mkdir(exist_ok=True)
        for item in list(base.iterdir()):
            if item == archive or item.name=='patch-cache':continue
            shutil.move(str(item),str(archive/item.name))
