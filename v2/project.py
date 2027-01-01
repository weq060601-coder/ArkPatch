"""Generate a game update job only from an unstarted, Steam-cached update."""
import os,sys,time,json,re,hashlib,shutil
from pathlib import Path
import settings as cfg
from settings import home,backups,settings,acf,root
from steam_manifest import parts,read_manifest,compare
import steam_blocks
from steam_blocks import steam,valid,same_volume
from preflight import check,unique,safe_block,check_path_hierarchy
from offline_engine import durable,statefile,saved,state,digest
from layout import layout
import events
def hashfile(path):
    with path.open('rb') as h:return hashlib.file_digest(h,'sha256').hexdigest()
def current_save_files():
    base=root/'ShooterGame'/'Saved'
    result={}
    for sub in ('Config','SavedArksLocal','SaveGames','LocalProfiles'):
        for file in (base/sub).rglob('*'):
            if not file.is_file():continue
            check(file.resolve()==file and not file.is_symlink(),'Linked save file')
            result[str(file.relative_to(root))]=file
    return result
def has_matching_saves(parent):
    try:
        candidates=list(parent.glob('saves-*/saves-sha256.json'))
        if not candidates:return False
        manifest=max(candidates,key=lambda f:f.stat().st_mtime)
        folder=manifest.parent
        if folder.is_symlink() or folder.is_junction() or folder.resolve()!=folder:return False
        if manifest.is_symlink() or manifest.resolve()!=manifest or manifest.stat().st_nlink!=1:return False
        recorded=state(manifest,{})
        if not isinstance(recorded,dict):return False
        live=current_save_files()
        if set(recorded)!=set(live):return False
        for rel,src in live.items():
            dest=folder/rel
            if not dest.is_file() or dest.is_symlink() or dest.resolve()!=dest or dest.stat().st_nlink!=1:return False
            expected=recorded[rel]
            if not isinstance(expected,str) or hashfile(src)!=expected or hashfile(dest)!=expected:return False
        return True
    except (OSError,ValueError,RuntimeError):
        return False
def resumable_save_dir(parent):
    try:
        candidates=[f for f in parent.glob('saves-*/saves-partial.json') if not (f.parent/'saves-sha256.json').exists()]
        if not candidates:return None,{}
        manifest=max(candidates,key=lambda f:f.stat().st_mtime)
        folder=manifest.parent
        if folder.is_symlink() or folder.is_junction() or folder.resolve()!=folder:return None,{}
        if manifest.is_symlink() or manifest.resolve()!=manifest or manifest.stat().st_nlink!=1:return None,{}
        recorded=state(manifest,{})
        if not isinstance(recorded,dict):return None,{}
        live=current_save_files()
        verified={}
        for existing in folder.rglob('*'):
            if not existing.is_file() or existing==manifest:continue
            if existing.is_symlink() or existing.resolve()!=existing or existing.stat().st_nlink!=1:return None,{}
            rel=str(existing.relative_to(folder))
            if rel not in recorded or rel not in live:return None,{}
            expected=recorded[rel]
            if not isinstance(expected,str) or hashfile(existing)!=expected or hashfile(live[rel])!=expected:return None,{}
            verified[rel]=expected
        if not verified:return None,{}
        return folder,verified
    except (OSError,ValueError,RuntimeError):
        return None,{}
def snap_saves(directory,*,max_copy=None):
    directory.mkdir(parents=True,exist_ok=True)
    check(directory.resolve()==directory and not directory.is_symlink() and not directory.is_junction(),'存档备份路径重复或包含链接')
    partial=directory/'saves-partial.json'
    recorded={}
    if partial.is_file():
        check(not partial.is_symlink() and partial.resolve()==partial and partial.stat().st_nlink==1,'存档备份路径重复或包含链接')
        data=state(partial,{})
        if isinstance(data,dict):recorded=data
    live=current_save_files()
    reused={}
    to_copy=[]
    for rel,file in live.items():
        dest=directory/rel
        check(dest.resolve()==dest,'存档备份路径重复或包含链接')
        if rel in recorded and dest.is_file() and not dest.is_symlink() and dest.stat().st_nlink==1:
            expected=recorded[rel]
            if isinstance(expected,str) and hashfile(file)==expected and hashfile(dest)==expected:
                reused[rel]=expected
                continue
        to_copy.append((rel,file))
    copy_bytes=sum(file.stat().st_size for _,file in to_copy)
    free_backup=shutil.disk_usage(directory.anchor).free
    check(free_backup>copy_bytes+3*2**30,
          space_error(directory.anchor.upper(),[('存档备份',copy_bytes)],copy_bytes,3,free_backup))
    check(max_copy is None or copy_bytes<=max_copy,'存档已变化，请重新计算并确认。')
    hashes=dict(reused)
    for rel,file in to_copy:
        dest=directory/rel;dest.parent.mkdir(parents=True,exist_ok=True)
        check(dest.resolve()==dest and not dest.exists(),'存档备份路径重复或包含链接')
        events.progress('备份存档',file.name)
        shutil.copyfile(file,dest)
        hashes[rel]=hashfile(file)
        check(hashfile(dest)==hashes[rel],'Save backup verification failed')
        statefile(partial,hashes)
    statefile(directory/'saves-sha256.json',hashes)
    if partial.is_file():partial.unlink()
    print('已备份并校验存档和配置',len(hashes),'个文件。')
def generate(meta):
    owners={}
    loaded=[]
    all_paths=[]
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
            all_paths.append(name)
        loaded.append((dep,old,new))
    check_path_hierarchy(all_paths)
    for dep,old,new in loaded:
        yield from compare(old,new,dep)
def jobid(meta):
    return meta['build']+'-'+meta['target']
def folder_id(meta):
    cycle=meta.get('cycle',0)
    check(type(cycle) is int and 0<=cycle<1000000,'任务编号异常')
    return jobid(meta)+(f'-r{cycle}' if cycle else '')

def open_project(meta):
    key=folder_id(meta)
    ws=home/key
    dest=backups/('Patch-'+key)/'recovery'
    for x in (ws,dest):
        check(x.resolve()==x,'Linked jobs folder')
    return ws,dest

def preparation_inputs(meta):
    # Preserve depot order, which determines plan-N.json numbering. Bind
    # partial preparations to the manifest bytes as well as their IDs.
    rows=[]
    for d in meta['depots']:
        for k in ('oldId','newId'):
            name=str(d['depot'])+'_'+d[k]+'.manifest'
            with (steam/'depotcache'/name).open('rb') as source:
                rows.append([name,hashlib.file_digest(source,'sha256').hexdigest()])
    return dict(format=1,job=folder_id(meta),game=str(root),manifests=rows)


def reusable_preparation(v,meta):
    if not v.exists() or not any(v.iterdir()):return True
    marker=safe_block(v/'preparing.json')
    if not marker.is_file():return False
    try:previous=state(marker,{})
    except ValueError:return False
    return previous==preparation_inputs(meta)


def choose_cycle(meta):
    # Never move, truncate or reuse a completed transaction. Its workspace
    # and vault remain a pair, even if the next preparation is interrupted.
    visited=set()
    while True:
        _,v=open_project(meta)
        check(v not in visited,'恢复目录重复。')
        visited.add(v)
        done=v/'write'/'complete.json'
        undo=v/'undo'/'complete.json'
        if not done.exists() and not undo.exists():
            check(not any((v/phase/'transaction.json').exists() for phase in ('write','undo')),
                  '已有写入进度，不能重建此任务')
            # An interrupted preparation may already have saved plans.
            # Never mix those files with another manifest, even on the same build.
            if not (v/'index.json').exists() and reusable_preparation(v,meta):return
            meta['cycle']=meta.get('cycle',0)+1
            continue
        check(done.is_file() and undo.is_file(),'该版本已有完成记录，请检查 Steam 安装状态。')
        content=(v/'index.json').read_bytes()
        previous=json.loads(content)
        expected=hashlib.sha256(content).hexdigest()
        check(folder_id(previous)==folder_id(meta) and previous.get('game')==meta.get('game')
              and previous.get('appid')==meta.get('appid'),'旧任务与当前游戏不符。')
        for record in (done,undo):
            final=state(record,{})
            check(final.get('index')==expected and not final.get('active') and not final.get('repairing')
                  and set(final.get('files',{}))=={r['name'] for r in previous['files']}
                  and state(record.parent/'transaction.json',{})==final,'旧任务尚未完整结束，请保留恢复目录。')
        meta['cycle']=meta.get('cycle',0)+1

def space_error(volume,items,need,margin,free):
    required=need+margin*2**30
    shortfall=max(0,required-free)
    detail=' + '.join(f'{label} {size/2**30:.2f} GiB' for label,size in items if size>0)
    if not detail:
        detail='基础安全检查'
    movable=any(label in ('补丁缓存','存档与恢复','存档备份') for label,size in items if size>0)
    advice=('可在「更改目录」中选择空间更充足的盘，供后续任务使用。' if movable else
            f'请在 {volume} 释放空间后重试。')
    return (f'{volume} 没有足够的临时空间和安全余量。\n'
            f'用途：{detail}，另需安全余量 {margin} GiB，共需 {required/2**30:.2f} GiB。\n'
            f'当前可用：{free/2**30:.2f} GiB，还差约 {shortfall/2**30:.2f} GiB。\n'
            +advice)


def required_volumes(locations):
    # Multiple roles may share a drive. Sum the data and keep the largest margin.
    needs={}
    for item in locations:
        path,size,margin=item[:3]
        volume=path.anchor.upper()
        total,spare=needs.get(volume,(0,0))
        needs[volume]=(total+size,max(spare,margin))
    return needs

def required_volume_details(locations):
    needs={}
    for path,size,margin,label in locations:
        volume=path.anchor.upper()
        total,spare,items=needs.get(volume,(0,0,[]))
        if size>0:
            items=items+[(label,size)]
        needs[volume]=(total+size,max(spare,margin),items)
    return needs

def preview(meta):
    choose_cycle(meta)
    added={};removed={};extra=total=protect=0;seen=set()
    created=deleted=0
    live=current_save_files() if cfg.APP_ID==cfg.ARK else {}
    savebytes=sum(f.stat().st_size for f in live.values())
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
    needed_saves=savebytes
    if cfg.APP_ID==cfg.ARK and (v/'preparing.json').is_file():
        if has_matching_saves(v.parent):
            needed_saves=0
        else:
            partial_dir,verified=resumable_save_dir(v.parent)
            if partial_dir is not None:
                needed_saves=sum(f.stat().st_size for rel,f in live.items() if rel not in verified)
    c=pending(work/'patch-cache',added)
    g=pending(v,removed,True)+protect+needed_saves
    staging=steam_blocks.out
    steam_space=0 if same_volume(staging,work) else steam_blocks.steam_stage_bytes(c)
    sizes={'cache':c,'backup':g,'game':extra,'steam':steam_space}
    needs=required_volume_details([(work,c,2,'补丁缓存'),(v,g,3,'存档与恢复'),(root,extra,2,'游戏增长'),(staging,steam_space,2,'Steam 盘临时暂存')])
    for volume,(need,margin,items) in needs.items():
        free=shutil.disk_usage(volume).free
        check(free>need+margin*2**30,space_error(volume,items,need,margin,free))
    return dict(files=len(seen),created=created,deleted=deleted,modified=len(seen)-created-deleted,blocks=len(added),unpacked=new,write=total,old=old,protect=protect,saves=needed_saves,space=sizes)
def prepare(meta,*,expected_saves=None):
    selected=folder_id(meta)
    choose_cycle(meta)
    check(selected==folder_id(meta),'任务目录已变化，请重新计算并确认。')
    work,v=open_project(meta)
    check(not any((v/phase/name).exists() for phase in ('write','undo') for name in ('transaction.json','complete.json')),
          '已有写入进度，不能重建此任务')
    check(settings.parent.resolve()==settings.parent,'任务记录目录异常')
    settings.parent.mkdir(exist_ok=True,parents=True)
    for folder in (work,v):folder.mkdir(exist_ok=True,parents=True)
    inputs=preparation_inputs(meta)
    marker=safe_block(v/'preparing.json')
    resuming=marker.exists()
    if resuming:check(state(marker,{})==inputs,'准备期间清单已更换，请重新计算。')
    else:statefile(marker,inputs)
    if cfg.APP_ID==cfg.ARK and not (resuming and has_matching_saves(v.parent)):
        partial_dir,verified=resumable_save_dir(v.parent) if resuming else (None,{})
        need_save_bytes=sum(f.stat().st_size for rel,f in current_save_files().items() if rel not in verified)
        free_backup=shutil.disk_usage(v.anchor).free
        check(free_backup>need_save_bytes+3*2**30,
              space_error(v.anchor.upper(),[('存档备份',need_save_bytes)],need_save_bytes,3,free_backup))
        check(expected_saves is None or need_save_bytes<=expected_saves,'存档已变化，请重新计算并确认。')
        snap_saves(partial_dir or (v.parent/('saves-'+time.strftime('%Y%m%d-%H%M%S')+'-'+str(time.time_ns()%10000000))),max_copy=expected_saves)
    for name,expected in inputs['manifests']:
        raw=(steam/'depotcache'/name).read_bytes()
        check(hashlib.sha256(raw).hexdigest()==expected,'准备期间清单已更换，请重新计算。')
        saved(safe_block(v/name),raw)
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
                check(len(b)==n,'旧版读取不完整 '+p['name'])
                if digest(b)!=h:
                    # Never file a modified block under the official digest.
                    # Full verification will propose repair before any game write.
                    meta['pendingRecovery']=True
                    continue
                dest=folder/(h+'.bin')
                if not valid(safe_block(dest),n,h):
                    durable(dest,b)
                    check(valid(safe_block(dest),n,h),'旧版恢复块回读失败。')
        print('已保护',p['name'])
    check(meta['files'],'Empty')
    check(preparation_inputs(meta)==inputs,'准备期间清单已更换，请重新计算。')
    content=json.dumps(meta,ensure_ascii=False).encode('utf-8')
    saved(v/'index.json',content)
    check(not (v/'write'/'transaction.json').exists(),'任务状态变更')
    statefile(settings,{'appid':cfg.APP_ID,'job':folder_id(meta),'hash':hashlib.sha256(content).hexdigest(),
                        'game':str(root),'cache':str(home),'backups':str(backups),'record':str(acf)})
    print('恢复数据保存在',v)
