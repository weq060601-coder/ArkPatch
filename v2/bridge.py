"""Desktop front end contract. All commands except 'apply', 'repair', 'continue' and 'rollback'
are read-only for Steam. One process owns the lock through final verification."""
from pathlib import Path
from datetime import datetime
import struct
import os,sys,re,json,ctypes,shutil,hashlib,time,msvcrt,subprocess,traceback
import settings as cfg
from preflight import check,audit,load,unique,check_cache
from project import preview,parts,open_project,jobid,prepare
from offline_engine import state,statefile,quiet
from steam_blocks import proc,main as fetch,transfer,steam_elevated_mismatch,ELEVATED_STEAM_MSG
from verify_build import verify,statinfo,VerificationError
from apply_start import start
import repair
import same_build
from events import emit,progress,Paused,checkpoint
from version_index import versions, CacheError, sources
from steam_manifest import acf_fields, idle_update_flags, no_staging, read_steady_acf, require_public

HERE=Path(__file__).resolve().parent
GIB=2**30
CLEANABLE_MODES=('current','available','pending','mismatch','manifest','unknown')
def hashfile(f):
    with f.open('rb') as h:return hashlib.file_digest(h,'sha256').hexdigest()
def raw_status():
    raw=read_steady_acf(cfg.acf)
    text=raw.decode('utf-8-sig')
    try:fields=acf_fields(raw)['appstate']
    except (RuntimeError,UnicodeError,ValueError):fields=None
    def get(k):
        if fields is not None:
            v=fields.get(k.casefold())
            return v if isinstance(v,str) and v.isascii() and v.isdecimal() else '0'
        m=re.search(r'"'+k+r'"\s+"(\d+)"',text)
        return m[1] if m else '0'
    check(get('appid')==cfg.APP_ID,'没有找到游戏的 Steam 安装记录。')
    installed=get('buildid');target=get('TargetBuildID')
    latest='';error='';kind='unknown';count=0
    try:
        kind,paths=sources();count=len(paths)
        latest,public=versions()
    except CacheError as e:error=e.code
    except OSError:error='busy'
    except (ValueError,KeyError,IndexError,struct.error):error='invalid'
    branch=cfg.branch_state(text)
    staged=int(get('BytesStaged'))
    downloaded=int(get('BytesDownloaded'))
    r=dict(appid=cfg.APP_ID,cacheKind=kind,cacheCount=count,cacheError=error,branch=branch,beta=branch in ('custom','invalid'),build=installed,target=target,latest=latest,flags=int(get('StateFlags')),result=get('UpdateResult'),
           stageBytes=int(get('BytesToStage')),download=int(get('BytesToDownload')),stagingSize=int(get('StagingSize')),
           downloaded=downloaded,staged=staged,touched=bool(staged or downloaded))
    if installed==target==latest and not r['beta'] and not idle(r):
        r.update(same_build.inspect_queue(text,public,cfg.acf.parent/'downloading'/cfg.APP_ID))
    return r

def idle(r):
    # Completed byte counters sometimes remain populated in an idle record.
    return (r['flags']==4 and r['result']=='0' and not r.get('stagingSize')
            and r.get('download',0)==r.get('downloaded',0)
            and r.get('stageBytes',0)==r.get('staged',0))

def valid_complete(v,expected):
    done=v/'write'/'complete.json'
    if not done.is_file():return None
    m=state(done,{})
    check(m.get('index')==expected and not m.get('active'),'版本报告和恢复记录不匹配')
    check(hashfile(v/'index.json')==expected,'版本报告摘要不一致')
    index=state(v/'index.json',{})
    check(len(index['files'])==len(m['files']) and all(row['name'] in m['files'] for row in index['files']),'文件数量不符')
    return index,m
def pending_rollback():
    undo=cfg.vault/'undo'
    return (undo/'transaction.json').exists() and not (undo/'complete.json').exists()

def latest_report():
    if (cfg.vault/'undo'/'transaction.json').exists():return None
    if cfg.settings.exists() and (cfg.vault/'write'/'complete.json').is_file():
        return cfg.vault,cfg.index_hash,cfg.workspace/'amounts.json'
    return None
def summary():
    loc=latest_report()
    if not loc:return {}
    v,expected,stats=loc
    data=valid_complete(v,expected)
    if not data:return {}
    m,c=data
    stamp=(v/'write'/'complete.json').stat().st_mtime
    amounts=state(stats,{})
    dates=list(v.parent.glob('saves-*/saves-sha256.json'))
    saves=amounts.get('savecount',0)
    if dates:saves=len(state(max(dates,key=lambda f:f.stat().st_mtime),{}))
    def unchanged(name):
        try:
            p=cfg.root/name
            return p.resolve()==p and p.is_relative_to(cfg.root) and statinfo(p)==c['files'][name]
        except OSError:return False
    matches=all(unchanged(row['name']) for row in m['files'])
    return dict(matching=matches,before=m['build'],after=m['target'],count=len(m['files']),stamp=datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M'),
        blocks=amounts.get('blocks',0),write=amounts.get('write',0),unpacked=amounts.get('unpacked',0),
        saves=saves,backup=str(v.parent),depots=len(m['depots']),network=amounts.get('network',0))
def classify(r,armed=False,mid=False,failure=None):
    if armed and mid:return 'resume','上次写入尚未完成','请保持 Steam 和游戏关闭，继续完成已校验的任务。'
    if r.get('branch')=='invalid':return 'branch','无法确认 Steam 分支','安装记录不完整，请等 Steam 同步后重新检查。'
    if r.get('beta'):return 'branch','检测到非公开分支','请在 Steam 游戏属性中将测试版参与设为「无」，同步后重新检查。'
    same=r.get('build') not in (None,'0') and r.get('target')==r['build']
    if r['flags'] & 8388608:return 'waiting','Steam 正在停止更新','请等待 Steam 完成暂停后重新检查。'
    if r['flags'] & 2 and r['touched']:
        if same:return same_build.describe(r)
        return 'waiting','Steam 已开始处理更新','已有下载或暂存数据，请在 Steam 中继续，勿同时写入。'
    if not r['latest']:
        issue=r.get('cacheError') or 'absent'
        title={'missing':'缺少 Steam 版本缓存','absent':'等待游戏公开版信息','format':'无法识别 Steam 缓存',
               'busy':'暂时无法读取版本缓存','invalid':'版本缓存校验失败'}[issue]
        return 'unknown',title,str(CacheError(issue))
    if r['target'] in ('0',r['build']) and idle(r) and r['latest']==r['build']:
        return 'current','已是最新版本','已与 Steam 本地版本记录核对，可以启动游戏。'
    if same:return same_build.describe(r)
    if r['flags'] & 2 and r['target'] not in ('0',r['build']):
        if r['latest']!=r['target']:
            return 'mismatch','Steam 目标与公开版不同','请保持 Steam 更新暂停。更新队列和公开版的版本号一致后，程序会自动复查。'
        if armed and failure:
            name=Path(failure['name']).name
            if failure.get('code') in ('hash','chunk'):
                return 'repair','旧版文件有差异',name+'  ·  可按块修复，确认后才会替换。'
            return 'repair','旧版校验未通过',name+'  ·  请先核对原文件，再单独复查。'
        if armed:return 'continue','上次任务可以继续','将重新核对已缓存的数据块，保留校验通过的内容。'
        return 'available','发现可用更新','先计算缺少的数据块和各盘空间，确认后才开始下载。'
    if r['target']=='0':
        return 'pending','Steam 尚未指定更新目标','请在 Steam 下载页检查游戏更新，获取清单后保持暂停。'
    return 'pending','等待 Steam 更新状态','请检查 Steam 下载队列，待状态同步后再试。'

def manifest_status(r,mode,title,detail,*,planned=None):
    # Read only metadata. The full planner will still recheck every manifest.
    try:
        meta=parts()
        if (meta['build'],meta['target'])!=(r['build'],r['target']):
            r['manifestIssue']='changed'
            return 'pending','Steam 版本刚刚发生变化','正在等待 Steam 同步，请保持更新暂停。'
        if planned is not None and content_ids(planned)!=content_ids(meta):
            r['manifestIssue']='superseded'
            mode,title,detail='available','Steam 内容清单已更换','尚未写入游戏。保留原任务，请重新计算空间并确认新方案。'
        if mode=='repair':return mode,title,detail
        for d in meta['depots']:
            for field in ('oldId','newId'):
                name=str(d['depot'])+'_'+d[field]+'.manifest'
                if not (cfg.steam/'depotcache'/name).is_file():
                    which='旧版' if field=='oldId' else '新版'
                    r['manifestIssue']='missing_old' if field=='oldId' else 'missing_new'
                    r['depot']=d['depot']
                    return 'manifest','缺少'+which+'内容清单',f"内容包 {d['depot']} 缺少{which}清单。请让 Steam 同步，保留下载缓存。"
    except CacheError as e:
        if mode=='repair':return mode,title,detail
        r['manifestIssue']='cache_'+e.code
        return 'manifest','内容包版本信息不可用',str(e)
    except (RuntimeError,OSError,ValueError,TypeError,IndexError,KeyError,struct.error) as e:
        if mode=='repair':return mode,title,detail
        r['manifestIssue']='metadata'
        if str(e).startswith(('Data in Steam','Steam has staged')):
            r['manifestIssue']='staged'
            return 'waiting','Steam 已开始处理更新','检测到暂存数据或安装记录变化，请先检查 Steam 下载页。'
        message=friendly(str(e)) if isinstance(e,RuntimeError) else 'Steam 安装记录正在变化或不完整。'
        if message=='unexpected depot set':message='内容包或安装大小与记录不符，请核对 Steam 中的 DLC 设置。'
        return 'manifest','请检查 Steam 更新清单',message
    return mode,title,detail

def verification_failure(m):
    try:
        item=state(cfg.workspace/'verify-error.json',{})
        if (isinstance(item,dict) and item.get('job')==jobid(m)
                and item.get('index',cfg.index_hash)==cfg.index_hash
                and any(row['name']==item.get('name') for row in m['files'])):
            return item
    except (OSError,ValueError,TypeError):
        pass
    return None

def verify_source(m,only=None,*,scan=False):
    marker=cfg.workspace/'verify-error.json'
    try:
        damaged=verify(only=only,scan=scan)
    except VerificationError as exc:
        statefile(marker,dict(job=jobid(m),index=cfg.index_hash,code=exc.code,name=exc.name,
                              offset=exc.offset,time=int(time.time())))
        raise
    if damaged:
        name=next(iter(damaged['bad']))
        row=next(r for r in m['files'] if r['name']==name)
        offset=load(row)['old']['chunks'][damaged['bad'][name][0][0]][0]
        statefile(marker,dict(job=jobid(m),index=cfg.index_hash,code='chunk',name=name,
                              offset=offset,time=int(time.time())))
        statefile(cfg.workspace/'repair-scan.json',damaged)
        quote,_=repair.estimate(m,damaged)
        emit('repairPlan',approval=plan_id(m,quote),**quote)
        return damaged
    if marker.is_file():marker.unlink()

def peer_block_message(peer):
    if peer.get('phase') in ('missing','invalid'):
        label='恢复目录不可用（请检查备份盘是否已连接）' if peer.get('phase')=='missing' else '异常的任务记录'
        return f'检测到方舟专版存在{label}。请保持 Steam 和游戏关闭，先检查并恢复方舟专版备份盘或核对任务记录，恢复连接后才能继续。'
    label='未完成的回滚' if peer.get('phase')=='undo' else '未完成的写入'
    return f'检测到方舟专版有{label}。请保持 Steam 和游戏关闭，切回原来的方舟专版继续恢复，勿在此版本开始新任务或清理缓存。'

def status():
    r=raw_status()
    r['pathIssue']='ok'
    m=None;mid=False
    has_record=cfg.settings.exists()
    missing_recovery=has_record and not (cfg.vault/'index.json').is_file()
    rollback=not missing_recovery and pending_rollback()
    if rollback:
        m=audit()
        check((cfg.vault/'write'/'complete.json').is_file(),'回滚记录异常，请保持 Steam 关闭并保留恢复目录。')
        mid=True
    elif has_record and not missing_recovery and not (cfg.vault/'write'/'complete.json').exists():
        m=audit()
        mid=(cfg.vault/'write'/'transaction.json').exists()
        if not mid and (r['target'],r['build'])!=(m['target'],m['build']):m=None
    failure=verification_failure(m) if m and not mid else None
    mode,title,detail=classify(r,bool(m),mid,failure)
    if rollback:
        mode,title,detail='resume','上次回滚尚未完成','请保持 Steam 和游戏关闭，继续恢复到版本 '+m['build']+'。'
        r['rollback']=True
    if missing_recovery:
        mode,title='recovery','恢复目录不可用'
        detail='找不到上次任务的恢复索引。请保持 Steam 关闭，连接原备份盘后重新检查。'
        r.update(pathRole='backup',pathIssue='missing')
    peer=cfg.peer_interrupted()
    if peer:
        mode='peer'
        failure=None
        r.pop('rollback',None)
        titles={'undo':'方舟专版有未完成的回滚','write':'方舟专版有未完成的写入','missing':'请检查方舟专版的恢复目录'}
        title=titles.get(peer['phase'],'请检查方舟专版的任务记录')
        detail=peer_block_message(peer)
        r.update(peerEdition='ark',peerPhase=peer['phase'],peerApp=peer['app'])
    if mode in ('available','continue','repair'):
        # Only an unstarted task may be superseded. Never reinterpret an
        # in-flight transaction using a fresh public depot manifest.
        options={'planned':m} if m else {}
        mode,title,detail=manifest_status(r,mode,title,detail,**options)
        if mode=='available':failure=None
    disks={}
    for k,folder in [('game',cfg.root),('cache',cfg.home),('backup',cfg.backups)]:
        try:
            u=shutil.disk_usage(folder.anchor)
            disks[k]=dict(free=u.free,total=u.total,drive=folder.drive)
        except (OSError,ValueError):disks[k]=dict(free=-1,total=0,drive=folder.drive)
    try:report=summary()
    except (OSError,ValueError,KeyError,RuntimeError):report={}
    if mode=='current' and report.get('after')==r['build'] and not report.get('matching'):
        mode,title,detail='changed','版本一致，文件有变动','部分文件与更新完成时的大小、时间或标识不同，请先核对文件。'
    ident=jobid(m) if m else r['build']+'-'+r['target']
    if failure:
        r.update(failureCode=failure.get('code','unknown'),failureFile=Path(failure['name']).name,
                 failureOffset=failure.get('offset'))
    online=proc()
    if mode=='continue' and not online:
        detail='Steam 已关闭。缓存齐全时可直接复核，缺少补丁块时再登录。'
    can_clean=False
    if mode in CLEANABLE_MODES and not rollback and report.get('after')==r['build']:
        try:
            base=cfg.cache
            if (base.is_dir() and base.name=='patch-cache' and not base.is_symlink()
                    and not base.is_junction() and base.resolve()==base):
                can_clean=any(base.glob('*.bin'))
        except OSError:
            can_clean=False
    any_unfinished=False
    try:
        if cfg.base.is_dir():
            any_unfinished=any(cfg.has_unfinished_active(f) for f in cfg.base.glob('[0-9]*/active.json'))
    except OSError:
        any_unfinished=True
    can_change_storage=(mode not in ('resume','continue','repair','peer','recovery')
                        and not rollback and not any_unfinished and not cfg.peer_interrupted())
    return dict(**r,mode=mode,title=title,detail=detail,steam=online,backupPath=str(cfg.vault.parent if missing_recovery else cfg.backups),
                cachePath=str(cfg.home),storagePath=str(cfg.storage_root),storageSource=cfg.storage_source,
                canCleanCache=can_clean,canChangeStorage=can_change_storage,
                report=report,disks=disks,job=ident)
def cache_files():
    rec=latest_report()
    check(rec,'没有完成记录')
    v,expected,stats=rec
    data=valid_complete(v,expected)
    check(data,"找不到已完成的更新记录")
    m,c=data
    check(m['target']==raw_status()['build'],'仅能清理当前已安装版本的下载缓存')
    base=cfg.cache
    if not base.exists():return []
    check(base.name=='patch-cache' and not base.is_symlink() and not base.is_junction()
          and base.resolve()==base and base.parent==cfg.workspace
          and base.is_relative_to(cfg.job_cache_root),'缓存位置异常')
    files={}
    for row in m['files']:
        check(re.fullmatch(r'plan-\d+\.json',row['filename']),'计划名称异常')
        f=v/row['filename']
        check(hashfile(f)==row['digest'],'计划摘要不符')
        plan=state(f,{})
        blocks=list(unique(plan))
        if c.get('repairId') and row['name'] in c.get('repaired',{}):
            scan=state(cfg.workspace/'old-verified.json',{})
            check(repair.fingerprint(scan)==c['repairId'],'修复记录已变化，保留缓存。')
            for i,_ in scan['bad'][row['name']]:
                _,size,h=plan['old']['chunks'][i]
                blocks.append((base/f"{plan['depot']}-{h}.bin",(size,h)))
        for loc,(size,h) in blocks:
            check(re.fullmatch(r'\d+-[a-f0-9]{40}\.bin',loc.name),'缓存文件名称无效')
            file=base/loc.name
            if file.is_file() and not file.is_symlink() and file.stat().st_nlink==1 and file.stat().st_size==size:files[file]=h
    return list(files.items())
def clean(commit):
    files=cache_files()
    n=sum(p.stat().st_size for p,h in files)
    if commit:
        for i,(p,h) in enumerate(files):
            if i%16==0:progress('核对缓存',f'{i} / {len(files)}',i,len(files))
            check(hashlib.sha1(p.read_bytes()).hexdigest()==h,'缓存内容变化，停止清理')
        checkpoint()
        progress('清理缓存','仅删除已核对的补丁块',force=True,can_pause=False)
        for p,h in files:
            check(p.resolve()==p and p.stat().st_nlink==1 and not p.is_symlink(),'缓存路径变化')
            p.unlink()
    emit('cleaned' if commit else 'cache',size=n,count=len(files),build=raw_status()['build'])
def launch_worker(key):
    child=subprocess.run([sys.executable,'-E','-s','-B','-X','utf8','-u',str(HERE/'bridge.py'),'worker',key])
    if child.returncode:raise SystemExit(child.returncode)
def content_ids(meta):
    return sorted((d['depot'],d['oldId'],d['newId'],d['oldSize']) for d in meta['depots'])
def offline_cache(m):
    quiet()
    check(check_cache(m['files'],probe=True),'补丁缓存不全。请登录 Steam 并暂停游戏更新，再继续下载。')

def same_update(m):
    current=parts()
    check(jobid(current)==jobid(m) and content_ids(current)==content_ids(m),'检测到另一版本或内容包，请重新检查')

def require_steam_paused():
    raw=read_steady_acf(cfg.acf)
    require_public(raw.decode('utf-8-sig'))
    tree=acf_fields(raw)
    fields=tree['appstate']
    flags=fields.get('stateflags','')
    check(fields.get('appid')==cfg.APP_ID and idle_update_flags(flags) and no_staging(tree),
          f'请先在 Steam 下载页暂停本游戏的更新，再继续。（Steam 当前仍有活动任务或暂存记录，状态码 {flags or "未知"}）')
def missing_patch_cache(m):
    for row in m['files']:
        p=load(row,allow_missing=True)
        for file,(size,_) in unique(p):
            if not file.is_file() or file.stat().st_size!=size:return True
    return False
def authorize_repair(m,approved):
    check(verification_failure(m),'未检测到旧版差异，请重新检查。')
    scan=state(cfg.workspace/'repair-scan.json',{})
    check(scan and scan.get('bad'),'请先扫描异常块。')
    quote,needed=repair.estimate(m,scan)
    check(approved==plan_id(m,quote),'修复方案、文件或空间估算已变化，请重新扫描并确认。')
    checkpoint()
    if needed:
        check(proc(),'缺少旧版修复块。请登录 Steam 并保持更新暂停，再点「扫描修复」。')
        require_safe()
        require_steam_paused()
        same_update(m)
        transfer(m,needed,repair=True)
    checkpoint()
    repair.stage(m,scan)
    same_update(m)
    return quote['scan']

def worker(key,approved=''):
    peer=cfg.peer_interrupted()
    check(not peer,peer_block_message(peer) if peer else '')
    repair_id=None
    m=audit()
    check(jobid(m)==key and cfg.workspace==open_project(m)[0],'任务版本已改变')
    check(not (cfg.vault/'write'/'complete.json').exists() and not (cfg.vault/'undo'/'transaction.json').exists(),
          '此任务已经完成或已进入回滚。')
    if (cfg.vault/'write'/'transaction.json').exists():
        check(not approved,'写入已开始，请保持 Steam 关闭并恢复写入。')
        quiet()
    else:
        same_update(m)
        if proc():
            require_safe()
            if missing_patch_cache(m):require_steam_paused()
        else:quiet()
        if approved:
            repair_id=authorize_repair(m,approved)
        else:
            check(not verification_failure(m),'请先复查校验未通过的文件。')
            if verify_source(m,scan=True):return
            repair.fill_recovery(m)
        checkpoint()
        if proc():
            require_safe()
            fetch()
        else:
            offline_cache(m)
        checkpoint()
    cfg.validate_paths()
    start(repair_id=repair_id)
    emit('completed',build=m['target'],count=len(m['files']))
def require_safe():
    import winreg
    check(proc(),'请先打开并登录 Steam，然后重试。')
    check(not steam_elevated_mismatch(),ELEVATED_STEAM_MSG)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Valve\Steam') as key:
        check(int(winreg.QueryValueEx(key,'RunningAppID')[0])==0,'检测到正在运行的游戏，请先保存并退出游戏。')
def plan_id(meta,result):
    # A confirmation applies only to the exact versions, depots and storage quote shown.
    data=[cfg.APP_ID,jobid(meta),meta.get('cycle',0),content_ids(meta),result,*map(str,(cfg.steam,cfg.acf,cfg.root,cfg.home,cfg.backups))]
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def probe_writable(folder):
    import tempfile
    try:
        folder.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder,prefix='.arkpatch-write-test-') as probe:
            probe.write(b'1')
            probe.flush()
    except OSError as exc:
        raise RuntimeError(f'目录不可写，请检查权限和可用空间。\n{folder}') from exc

def set_storage(target_text):
    peer=cfg.peer_interrupted()
    check(not peer,peer_block_message(peer) if peer else '')
    with locked('guard.lock'):
        with locked('writer.lock'):
            check(not cfg.interrupted(),'有游戏存在未完成的更新或回滚任务，请先完成恢复后再更改目录。')
            if cfg.base.is_dir():
                for active_file in sorted(cfg.base.glob('[0-9]*/active.json')):
                    check(not cfg.has_unfinished_active(active_file),'有游戏存在未完成的更新或回滚任务，请先完成恢复后再更改目录。')
            text=(target_text or '').strip()
            if text=='reset':
                cfg.archive_superseded()
                if os.path.lexists(cfg.storage_file):
                    check(not cfg.storage_file.is_symlink() and cfg.storage_file.resolve(strict=True)==cfg.storage_file,
                          '存储配置文件异常。')
                    cfg.storage_file.unlink()
                emit('storage',reset=True)
                return
            s_steam=cfg.local_folder(cfg.client_path(),'steam')
            s_apps=cfg.local_folder(s_steam/'steamapps','library',create_later=True)
            extra=[]
            for _,game_path,*_ in cfg.installations(s_steam):
                extra.append(game_path.parents[1])
                phys=cfg.physical_game(game_path)
                if phys is not None:extra.append(phys)
            target=cfg.validate_storage_choice(text,s_steam,s_apps,tuple(extra))
            probe_writable(target)
            cfg.archive_superseded()
            statefile(cfg.storage_file,{'root':str(target)})
            emit('storage',storagePath=str(target))
def execute(action,key='',approved=''):
    if action=='status':
        emit('status',**status());return
    if action=='storage':
        set_storage(key);return
    peer=cfg.peer_interrupted()
    check(not peer,peer_block_message(peer) if peer else '')
    if action=='worker':
        with locked('writer.lock'):worker(key)
        return
    with locked('guard.lock'):
        # Never prepare a new plan if a worker survived its original launcher.
        with locked('writer.lock'):pass
        if action=='cache' or action=='clean':
            check(status()['mode'] in CLEANABLE_MODES,'有正在进行或未完成的更新，禁止清理。')
            if action=='clean':check(key==raw_status()['build'],'当前版本已变化，请重新核对缓存。')
            clean(action=='clean');return
        now=status()
        check(now['job']==key,'版本已变化，请重新检查。')
        if action=='rollback':
            # This command resumes an existing rollback only. It cannot start one.
            from offline_engine import run
            with locked('writer.lock'):
                m=audit()
                check(now.get('rollback') and pending_rollback() and jobid(m)==key,'没有可继续的回滚。')
                cfg.validate_paths()
                quiet()
                run(True)
                emit('rolledBack',build=m['build'],count=len(m['files']))
            return
        check(not now.get('rollback'),'请先完成回滚。')
        if action in ('scan','repair'):
            check(now['mode']=='repair' and now.get('failureCode') in ('hash','chunk'),
                  '当前没有可按块修复的旧文件。')
            with locked('writer.lock'):
                if action=='repair':
                    check(re.fullmatch('[0-9a-f]{64}',approved),'请确认修复方案。')
                    worker(key,approved)
                else:
                    m=audit()
                    same_update(m)
                    if not verify_source(m,scan=True):emit('rescanned')
            return
        if action=='recheck':
            check(now['mode']=='repair','当前任务没有需要复查的文件。')
            m=audit()
            failure=verification_failure(m)
            check(failure and jobid(m)==key and not (cfg.vault/'write'/'transaction.json').exists(),
                  '恢复状态已变化，请重新检查。')
            verify_source(m,only=failure['name'])
            emit('rechecked')
            return
        if action=='continue':
            check(now['mode'] in ('resume','continue'),'没有可继续的任务。')
            if now['mode']=='continue' and proc() and missing_patch_cache(audit()):
                require_safe()
                require_steam_paused()
            launch_worker(key);return
        check(action in ('plan','apply') and now['mode']=='available','目前没有可处理的更新。')
        if action=='apply':require_safe()
        meta=parts()
        check(jobid(meta)==key,'版本已变化，请重新检查。')
        result=preview(meta)
        result['network']=now['download']
        if action=='plan':
            emit('plan',approval=plan_id(meta,result),**result);return
        check(approved==plan_id(meta,result),'游戏、内容清单或空间估算已改变。请重新计算并确认。')
        checkpoint()
        require_safe()
        current=parts()
        check(jobid(current)==key and content_ids(meta)==content_ids(current),'版本或内容包已变化，请重新检查。')
        if result['space']['cache']>0:require_steam_paused()
        cfg.validate_paths()
        # The per-game control directory may be on another drive than cfg.home.
        parent=cfg.settings.parent
        check(parent.resolve()==parent and not parent.is_junction(),'任务记录目录异常，请检查本机应用数据目录。')
        probe_writable(parent)
        check(parent.resolve(strict=True)==parent,'任务记录目录发生变化。')
        prepare(meta,expected_saves=result['saves'])
        work,_=open_project(meta)
        statefile(work/'amounts.json',result)
        launch_worker(key)
from contextlib import contextmanager
@contextmanager
def locked(name):
    cfg.base.mkdir(exist_ok=True,parents=True)
    with (cfg.base/name).open('a+b') as lock:
        lock.seek(0)
        try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:raise RuntimeError('补丁器已有任务在运行，请不要重复启动。')
        yield
def friendly(msg):
    pairs={'Steam depot set changed':'Steam 安装的内容包已变化，已停止。','Steam installed size changed':'Steam 安装大小已变化，已停止。','Steam has exited':'Steam 已退出，请重新登录客户端后继续。','low cache space':'缓存盘可用空间不足，已保留已下载的内容。','low space':'磁盘空间不足，已停止写入。','invalid block':'补丁块或恢复块校验失败，请保留恢复目录。','bad protection':'重叠区备份校验失败，请保留恢复目录。','file changed':'文件与上次校验时不一致，请保留恢复目录。','Steam has staged':'Steam 已暂存数据或安装记录发生改变。','unsupported Steam manifest':'不支持当前清单格式。','File missing':'旧版文件缺失或有链接，已停止。','Local size':'游戏文件长度与旧版不符，已停止。','Data in Steam':'检测到 Steam 正在暂存更新，请不要同时操作。','Steam state changed':'Steam 的更新状态已变化，已暂停。','Exit Steam':'请先退出 Steam 和游戏，保留恢复目录后再继续。','A Steam game':'请先保存并退出正在运行的游戏。','Steam did not exit':'Steam 未能正常退出，未强制结束。','hash mismatch':'旧版文件与清单不符，未开始写入。','missing content':'缓存不完整，已停止写入。','readback ':'新版文件校验失败，请保留恢复目录。','bad source':'来源数据校验失败，请暂时不要启动游戏。','No pending':'没有待处理更新。'}
    return next((w for prefix,w in pairs.items() if msg.startswith(prefix)),msg)
if __name__=='__main__':
    lock=ctypes.windll.kernel32.SetThreadExecutionState
    action=sys.argv[1] if len(sys.argv)>1 else ''
    try:
        if action=='catalog':
            games,states=cfg.scan(cfg.steam)
            pending=cfg.interrupted()
            check(not pending or pending in games,'有未完成写入，请保持 Steam 关闭并检查游戏目录。App ID '+pending)
            emit('catalog',games=games,states=states,pending=pending,selected=pending or next(iter(games),''))
            sys.exit(0)
        if action=='storage':
            cfg.base.mkdir(exist_ok=True,parents=True)
            lock(0x80000001)
            set_storage(os.environ.get('ARKPATCH_STORAGE_TARGET','') or (sys.argv[2] if len(sys.argv)>2 else ''))
            sys.exit(0)
        cfg.validate_paths()
        check(cfg.interrupted() in ('',cfg.APP_ID),'另一个游戏有未完成写入，请先完成恢复。')
        if action!='status':
            cfg.base.mkdir(exist_ok=True,parents=True)
            cfg.home.mkdir(exist_ok=True,parents=True)
            lock(0x80000001)
        execute(*sys.argv[1:])
    except cfg.PathIssue as e:
        if action=='status':
            any_unfinished=False
            try:
                if cfg.base.is_dir():
                    any_unfinished=any(cfg.has_unfinished_active(f) for f in cfg.base.glob('[0-9]*/active.json'))
            except OSError:
                any_unfinished=True
            emit('status',appid=cfg.APP_ID,mode='path',title=cfg.LABELS[e.role]+'需检查',detail=cfg.REASONS[e.reason],
                 pathRole=e.role,pathIssue=e.reason,storagePath=str(cfg.storage_root),
                 canChangeStorage=e.role in ('cache','backup') and not any_unfinished and not cfg.peer_interrupted())
        else:
            emit('error',message=str(e),pathRole=e.role,pathIssue=e.reason);sys.exit(1)
    except Paused as e:emit('paused',message=str(e));sys.exit(2)
    except Exception as e:
        err=friendly(str(e))
        if isinstance(e,FileNotFoundError) and '.manifest' in str(e):
            err='Steam 本地清单还不齐。请先让 Steam 下载更新信息，暂停后再检查。'
        print(traceback.format_exc(),flush=True)
        emit('error',message=err or type(e).__name__);sys.exit(1)
    finally:
        if action not in ('status','catalog'):lock(0x80000000)
