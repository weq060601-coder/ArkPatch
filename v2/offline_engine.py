"""Offline patch engine. Read each original chunk before overwriting it.
A separate, hash-checked scratch copy protects cyclic and self-overlapping
reads. Windows write-through preserves the scheduler's write order. Durable
checkpoints allow an interrupted batch to be replayed without logging in."""
import ctypes,msvcrt,hashlib,time,os,json,sys,re,shutil,subprocess
from ctypes import wintypes
from pathlib import Path
from contextlib import contextmanager
from preflight import audit,load,check,cache,root,acf,vault,workspace,index_hash
from layout import layout
from verify_build import statinfo
import events
from steam_manifest import acf_fields,same_commit
from settings import APP_ID
from functools import lru_cache

def digest(b):return hashlib.sha1(b).hexdigest()
def durable(path,b):
    temp=path.with_name(path.name+'.part')
    check(temp.resolve()==temp and path.resolve()==path and not path.is_symlink() and not temp.is_symlink() and (not temp.exists() or temp.stat().st_nlink==1),'bad temporary path')
    with open(temp,'wb') as f:
        f.write(b);f.flush();os.fsync(f.fileno())
    os.replace(temp,path)
def saved(path,b):
    if path.exists():check(path.read_bytes()==b,'existing backup differs: '+path.name)
    else:durable(path,b)
def statefile(path,obj):
    durable(path,json.dumps(obj,ensure_ascii=False).encode('utf-8'))
def state(path,default):
    return json.loads(path.read_bytes()) if path.is_file() else default
@lru_cache(maxsize=1)
def game_processes():
    names=set()
    for folder,dirs,files in os.walk(root):
        dirs[:]=[d for d in dirs if d.lower() not in ('saved','mods','workshop') and not (Path(folder)/d).is_junction()]
        names.update(name.casefold() for name in files if name.lower().endswith('.exe'))
    return names

def ensure_closed(include_steam=True):
    import csv
    exe=str(Path(os.environ['SystemRoot'])/'System32'/'tasklist.exe')
    result=subprocess.check_output([exe,'/FO','CSV','/NH'],creationflags=subprocess.CREATE_NO_WINDOW)
    running={row[0].casefold() for row in csv.reader(result.decode('oem',errors='replace').splitlines()) if row}
    check(not (include_steam and 'steam.exe' in running),'Exit Steam before patching')
    check(not running.intersection(game_processes()),'A Steam game is running')

def quiet():
    ensure_closed()
@contextmanager
def ordered_handle(path):
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    cf=k.CreateFileW
    cf.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    cf.restype=wintypes.HANDLE
    h=cf(str(path),0xc0000000,1,None,3,0x80000000,None)
    if h==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    fd=msvcrt.open_osfhandle(h,os.O_RDWR|os.O_BINARY)
    with os.fdopen(fd,'r+b',buffering=0) as f:yield f
def get_at(file,off,n):
    file.seek(off)
    return file.read(n)
def check_build(path,record):
    check(path.stat().st_size==record['size'],'length '+path.name)
    with open(path,'rb',buffering=0) as f:
        h=hashlib.sha1()
        start=last=time.monotonic()
        while b:=f.read(4*1024*1024):
            h.update(b)
            events.progress('整文件回读',path.name,f.tell(),record['size'],f.tell()/max(.1,time.monotonic()-start))
            if time.monotonic()-last>30:
                print('readback',path.name,round(f.tell()/1024**3,2),'GiB',flush=True)
                last=time.monotonic()
        check(h.hexdigest()==record['sha'],'readback '+path.name)
def scratch_name(directory,h):return directory/(h+'.bin')
def protect(f,blocks,byindex,save,directory,replay):
    directory.mkdir(parents=True,exist_ok=True)
    check(directory.resolve()==directory,'恢复路径异常')
    for ix,i in enumerate(save):
        events.progress('保护重叠数据',f'{ix} / {len(save)} 块',ix,len(save))
        off,n,h=blocks[i]
        q=scratch_name(directory,h)
        if not q.is_file():
            check(not replay,'missing protected chunk '+h)
            buf=get_at(f,byindex[i],n)
            check(digest(buf)==h,'overlap source '+h)
            durable(q,buf)
        check(digest(q.read_bytes())==h,'bad protection data '+h)

def patch_one(path,p,back,progress,spare,fetch,guard=quiet,hook=None,prior=None):
    target=p['old' if back else 'target']
    blocks,byindex,order,save=layout(p,back)
    protectset=set(save)
    fingerprint=hashlib.sha256(str(order).encode()).hexdigest()
    log=state(progress,{})
    if log:
        check(log['id']==fingerprint and log['to']==target['sha'] and log['back']==back,'wrong progress file')
    replay=bool(log)
    start=log.get('cursor',0)
    next_sync=start+2048
    check(0<=start<=len(order),'写入进度无效')
    def note(i):
        statefile(progress,{'id':fingerprint,'to':target['sha'],'back':back,'cursor':i})
    guard()
    with ordered_handle(path) as file:
        if prior is not None:check_active(path,p,prior,progress,back)
        protect(file,blocks,byindex,save,spare,bool(log))
        if not log:note(0)
        last=started=sync=time.monotonic();written=0
        for cursor in range(start,len(order)):
            i=order[cursor];off,n,h=blocks[i];src=byindex[i]
            # A previous attempt may have written beyond its last checkpoint.
            # Even after a new checkpoint, its source may already be gone.
            if replay and digest(get_at(file,off,n))==h:
                if time.monotonic()-sync>=6:
                    os.fsync(file.fileno());note(cursor+1);guard();sync=time.monotonic()
                continue
            if i in protectset:data=scratch_name(spare,h).read_bytes()
            elif src<0:data=fetch(h)
            else:data=get_at(file,src,n)
            check(len(data)==n and digest(data)==h,'bad source for '+path.name+' at '+str(off))
            file.seek(off)
            check(file.write(data)==n,'short write')
            written+=n
            if hook:hook(cursor)
            now=time.monotonic()
            if now-sync>=6 or (replay and cursor+1>=next_sync):
                os.fsync(file.fileno());note(cursor+1)
                guard();sync=time.monotonic();next_sync=cursor+2049
            if cursor%16==0:
                events.progress('原地写入',path.name,cursor+1,len(order),written/max(.1,now-started),can_pause=False)
            if now-last>=25:
                print('writing',path.name,round((cursor+1)*100/len(order),2),'%',round(written/(now-started)/2**20,1),'MiB/s',flush=True)
                last=now
        file.truncate(target['size'])
        os.fsync(file.fileno());note(len(order))
    guard()
    check_build(path,target)
def change_presence(path,p,back,progress,fetch,guard,prior):
    # Keep absent paths distinct from legitimate empty files in both directions.
    source,target=(p['target'],p['old']) if back else (p['old'],p['target'])
    log=state(progress,{})
    tag=dict(name=p['name'],back=back,source=source['sha'],target=target['sha'])
    if log:check(log['op']==tag,'wrong progress file')
    guard()
    if target.get('absent'):
        if log and statinfo(path) is None:return
        check(prior is not None and statinfo(path)==prior,'file changed '+path.name)
        check_build(path,source)
        if not log:statefile(progress,dict(op=tag))
        guard()
        check(statinfo(path)==prior,'file changed '+path.name)
        path.unlink()
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    check(path.parent.resolve()==path.parent,'目录位置发生改变')
    if not log:
        check(not os.path.lexists(path),'新增路径已被占用 '+path.name)
        log=dict(op=tag,token=os.urandom(16).hex())
        statefile(progress,log)
    check(re.fullmatch('[a-f0-9]{32}',log['token']),'暂存记录异常')
    stage=path.parent/('.arkpatch-'+log['token']+'.part')
    if os.path.lexists(path):
        check(not os.path.lexists(stage) and log.get('ready')==statinfo(path),'同名文件已存在 '+path.name)
        check_build(path,target)
        return
    if not os.path.lexists(stage):
        with stage.open('xb'):pass
    if 'inode' not in log:
        item=statinfo(stage)
        check(item[0]==0,'暂存路径被占用')
        log['inode']=item[2];statefile(progress,log)
    check(statinfo(stage)[2]==log.get('inode'),'暂存文件已改变')
    with ordered_handle(stage) as f:
        for j,(offset,n,h) in enumerate(target['chunks']):
            if j%32==0:
                events.progress('写入新增文件',path.name,offset,target['size'])
                events.checkpoint()
            if digest(get_at(f,offset,n))==h:continue
            data=fetch(h)
            check(len(data)==n and digest(data)==h,'invalid block '+h)
            f.seek(offset);check(f.write(data)==n,'short write')
        f.truncate(target['size']);os.fsync(f.fileno())
    check_build(stage,target)
    log['ready']=statinfo(stage);statefile(progress,log)
    guard()
    check(statinfo(stage)==log['ready'] and not os.path.lexists(path),'同名文件已存在或暂存文件改变')
    stage.rename(path)  # Windows rename never overwrites a competing file.
    check_build(path,target)

def inspect_old(meta,raw):
    check(meta.get('appid')==APP_ID and meta.get('game')==str(root),'恢复任务与游戏不匹配')
    from steam_manifest import require_public
    text=raw.decode('utf-8-sig')
    require_public(text)
    fields=acf_fields(raw)['appstate']
    for k,v in [('appid',APP_ID),('buildid',meta['build']),('targetbuildid',meta['target']),('bytesdownloaded',0),('bytesstaged',0)]:
        check(fields.get(k)==str(v),'Steam state changed: '+k)
    check(not fields.get('stageddepots'),'Steam has staged data')
    check(int(fields.get('stateflags','0')) & 514 == 514,'Steam state changed: pause or branch')
    rows=fields.get('installeddepots')
    check(isinstance(rows,dict) and len(rows)==len(meta['depots']),'Steam depot set changed')
    for d in meta['depots']:
        row=rows.get(str(d['depot']))
        check(isinstance(row,dict) and row.get('manifest')==d['oldId'] and row.get('size')==str(d['oldSize']),
              'Steam depot set changed')
    check(fields.get('sizeondisk')==str(sum(d['oldSize'] for d in meta['depots'])),'Steam installed size changed')

def newacf(meta,raw):
    inspect_old(meta,raw)
    text=raw.decode('utf-8')
    for d in meta['depots']:
        pat=r'("'+str(d['depot'])+r'"\s*\{\s*"manifest"\s+")'+d['oldId']+r'("\s*"size"\s+")'+str(d['oldSize'])+r'(")'
        text,n=re.subn(pat,lambda m:m[1]+d['newId']+m[2]+str(d['newSize'])+m[3],text)
        check(n==1,'depot record')
    fields={'StateFlags':4,'UpdateResult':0,'buildid':meta['target'],'TargetBuildID':meta['target'],
      'SizeOnDisk':sum(d['newSize'] for d in meta['depots']),'LastUpdated':int(time.time()),
      'BytesToStage':0,'BytesStaged':0,'BytesToDownload':0,'BytesDownloaded':0,'StagingSize':0,'ScheduledAutoUpdate':0}
    for k,v in fields.items():
        text,n=re.subn(r'("'+k+r'"\s+")\d+(")',lambda m:m[1]+str(v)+m[2],text)
        check(n==1,'field '+k)
    return re.sub(r'(?m)^[ \t]*"SingleFileUpdateMode"[ \t]+"\d+"\r?\n','',text).encode('utf-8')
def manifest(meta,direction):
    return vault/(f'appmanifest_{APP_ID}.'+direction+'.acf')
def park(meta,back):
    folder=acf.parent/'downloading'
    store=acf.parent.parent/('ArkPatch-staging-'+APP_ID+'-'+meta['target'])
    check(store.resolve()==store and folder.resolve()==folder,'staging root')
    store.mkdir(exist_ok=True)
    for d in meta['depots']:
        name='depot_{}_{}_{}.delta'.format(d['depot'],d['oldId'],d['newId'])
        f,q=folder/name,store/name
        if back:f,q=q,f
        if f.exists():
            check(not q.exists() and not f.is_symlink(),'staging conflict')
            f.rename(q)
    sub=folder/APP_ID
    if not back and sub.is_dir():
        check(not list(sub.iterdir()),'Steam has staged other data')
        if not (store/APP_ID).exists():sub.rename(store/APP_ID)
    if back and not sub.exists() and (store/APP_ID).exists():(store/APP_ID).rename(sub)
def finish_interrupted_commit(meta,back=False):
    # Both directions have a gap between replacing the ACF and saving completion.
    # Only attest an already committed result. Never rewrite Steam's live metadata.
    directory=vault/('undo' if back else 'write')
    marker=directory/'transaction.json'
    final=manifest(meta,'original' if back else 'patched')
    if not marker.is_file() or not final.is_file() or not acf.is_file():return False
    raw=acf.read_bytes()
    if not same_commit(raw,final.read_bytes()):return False
    initial=manifest(meta,'original').read_bytes()
    inspect_old(meta,initial)
    check(same_commit(manifest(meta,'patched').read_bytes(),newacf(meta,initial)),'Steam state changed: committed manifest')
    ready=state(marker,{})
    check(ready.get('index')==index_hash and ready.get('active') is None and not ready.get('repairing')
          and set(ready.get('files',{}))=={row['name'] for row in meta['files']},'Incomplete commit')
    for row in meta['files']:
        target=load(row)['old' if back else 'target']
        actual=statinfo(root/row['name'])
        check(actual==ready['files'][row['name']] and (actual is None)==bool(target.get('absent'))
              and (not actual or actual[0]==target['size']),'File changed after verification')
    quiet()
    check(acf.read_bytes()==raw,'Steam state changed')
    statefile(directory/'complete.json',ready)
    return True


def check_active(path,p,previous,log,back):
    # Before the per-file log exists, no bytes may have changed. Once it
    # exists we can have a partially extended file or a completed truncation.
    current=statinfo(path)
    if not log.exists():
        check(current==previous,'file changed: '+p['name'])
    elif not (p['old'].get('absent') or p['target'].get('absent')):
        size=p['old' if back else 'target']['size']
        check(previous and current and current[2]==previous[2] and
              (current[0]==size or previous[0]<=current[0]<=max(previous[0],size)),
              'file changed: '+p['name'])
    # change_presence validates its own operation, staging ID and rename result.

def run(back=False,*,repair_id=None):
    meta=audit();quiet()
    if back:
        check((vault/'write'/'complete.json').is_file(),'Resume interrupted forward patch before rolling back')
    else:
        check(not (vault/'undo'/'transaction.json').exists(),'任务已经进入回滚。')
    if finish_interrupted_commit(meta,back):return
    directory=vault/('undo' if back else 'write')
    directory.mkdir(exist_ok=True)
    marker=directory/'transaction.json'
    check(not (directory/'complete.json').exists(),'该任务已完成，安装记录发生变化，请重新检查。')
    raw=acf.read_bytes()
    initial=manifest(meta,'original')
    if not back:
        inspect_old(meta,raw)
        nextacf=newacf(meta,raw)
        validated=state(workspace/'old-verified.json',{})
        check(validated.get('index')==index_hash,'verify current build first')
    else:
        check(same_commit(raw,manifest(meta,'patched').read_bytes()),'Steam state changed since patch')
        validated=state(vault/'write'/'complete.json',{})
        check(validated.get('index')==index_hash and not validated.get('active'),'wrong job')
        nextacf=initial.read_bytes()
        inspect_old(meta,nextacf)
        check(same_commit(raw,newacf(meta,nextacf)),'Steam state changed since patch')
    order=sorted(meta['files'],key=lambda f:0 if f['name'].endswith('.ucas') else 2 if f['name'].endswith('.exe') else 1)
    ready=state(marker,{'index':index_hash,'files':{},'active':None})
    check(ready['index']==index_hash,'wrong job')
    def precheck():
        quiet()
        events.checkpoint()
        check(not (Path(__file__).resolve().parent/'pause').exists(),'已暂停，保留恢复数据，再次运行以继续')
        check(raw==acf.read_bytes(),'Steam state changed')
    for row in order:
        name=row['name']
        p=load(row)
        previous=ready.get('repaired',{}).get(name,validated['files'][name])
        if ready['active']==name:
            check_active(root/name,p,previous,directory/row['filename'],back)
            continue
        if not back and ready.get('repairing') and ready['repairing'][0]==name:continue
        check(statinfo(root/name)==ready['files'].get(name,previous),'file changed: '+name)
    # Recompute free space just before writing, also after a long pause.
    growth=protection=0
    for row in order:
        if row['name'] in ready['files']:continue
        p=load(row)
        target=p['old' if back else 'target']
        existing=statinfo(root/row['name'])
        current=existing[0] if existing else 0
        if not existing and ready['active']==row['name']:
            log=state(directory/row['filename'],{})
            if re.fullmatch('[a-f0-9]{32}',log.get('token','')):
                part=(root/row['name']).parent/('.arkpatch-'+log['token']+'.part')
                item=statinfo(part)
                if item and item[2]==log.get('inode'):current=item[0]
        growth+=max(0,target['size']-current)
        data,_,_,keep=layout(p,back)
        for i in keep:
            if not scratch_name(directory/'overlap',data[i][2]).is_file():protection+=data[i][1]
    if root.drive.lower()==vault.drive.lower():
        check(shutil.disk_usage(root).free>growth+protection+2*1024**3,'low space')
    else:
        check(shutil.disk_usage(vault).free>protection+2*1024**3 and shutil.disk_usage(root).free>growth+2*1024**3,'low space')
    from preflight import check_cache
    check(check_cache(order,back),'missing content')
    if not back:
        import repair
        repair.protect_transaction(meta,validated,ready,marker.exists(),repair_id)
        precheck()
        if marker.exists():check(same_commit(raw,initial.read_bytes()),'Steam state changed since pause')
        else:
            # A retry before the first mutation may have a refreshed ACF.
            durable(initial,raw)
            statefile(marker,ready)
        repair.apply(meta,validated,ready,marker,precheck)
    for row in order:
        name=row['name'];file=root/name
        if name in ready['files']:continue
        check(ready['active'] in [None,name],'restart cursor mismatch')
        if not ready['active']:
            check(statinfo(file)==validated['files'][name],'unverified file: '+name)
        p=load(row)
        precheck()
        events.progress('准备写入',f"第 {len(ready['files'])+1} / {len(order)} 个文件   ·   {file.name}",len(ready['files']),len(order),force=True)
        print('start',len(ready['files'])+1,'/',len(order),name,flush=True)
        check_active(file,p,validated['files'][name],directory/row['filename'],back)
        ready['active']=name;statefile(marker,ready)
        depot=p['depot']
        def fetch(h):
            return (vault/f'old-{depot}'/f'{h}.bin' if back else cache/f'{depot}-{h}.bin').read_bytes()
        if p['old'].get('absent') or p['target'].get('absent'):
            change_presence(file,p,back,directory/row['filename'],fetch,precheck,validated['files'][name])
        else:
            patch_one(file,p,back,directory/row['filename'],directory/'overlap',fetch,guard=precheck,prior=validated['files'][name])
        actual=statinfo(file)
        check((actual is None)==bool(p['old' if back else 'target'].get('absent')),'file changed '+name)
        print('readback OK',name,flush=True)
        ready['active']=None;ready['files'][name]=actual;statefile(marker,ready)
    precheck()
    for name,s in ready['files'].items():check(statinfo(root/name)==s,'file changed '+name)
    check(len(ready['files'])==len(order),'file count')
    events.progress('提交版本记录','所有文件已通过回读校验',len(order),len(order),force=True,can_pause=False)
    if not back:durable(manifest(meta,'patched'),nextacf)
    park(meta,back);precheck()
    durable(acf,nextacf)
    check(acf.read_bytes()==nextacf,'manifest readback')
    statefile(directory/'complete.json',ready)
    print('SUCCESS: verified',len(order),'files, build',meta['build'] if back else meta['target'],flush=True)
if __name__=='__main__':
    check(len(sys.argv)==2 and sys.argv[1] in ['apply','rollback'],'select apply or rollback')
    run(sys.argv[1]=='rollback')
