"""Read-only verification. This script does not change the game or start Steam."""
from pathlib import Path
import hashlib, json, os, re
from collections import defaultdict
from settings import APP_ID,ARK,root,acf,workspace,vault,cache,index_hash

def check(ok,label):
    if not ok: raise RuntimeError(label)
def path_segments(name):
    return tuple(part.casefold() for part in name.replace('/','\\').split('\\') if part)
def check_path_hierarchy(names):
    files={}
    for name in names:
        files.setdefault(path_segments(name),name)
    for segs,name in files.items():
        for i in range(1,len(segs)):
            parent=segs[:i]
            if parent in files:
                check(False,f'暂不支持文件与目录同名切换：{files[parent]} 与 {name}，请交由 Steam 更新。')
def safe_block(path):
    check(path.resolve()==path and not path.is_symlink() and
          (not os.path.lexists(path) or (path.is_file() and path.stat().st_nlink==1)),
          '修复材料路径异常，请检查备份和缓存目录。')
    return path


def audit():
    data=(vault/'index.json').read_bytes()
    check(hashlib.sha256(data).hexdigest()==index_hash,'index mismatch')
    m=json.loads(data)
    check(m.get('appid')==APP_ID and m.get('game')==str(root),'任务与当前游戏不匹配')
    check(m['files'] and len({r['name'].lower() for r in m['files']})==len(m['files']),'无效的更新计划')
    check(all(re.fullmatch(r'plan-\d+\.json',r['filename']) for r in m['files']),'计划路径无效')
    return m
def game_file(name):
    parts=name.split('\\')
    check(APP_ID!=ARK or (parts[0] in ('ShooterGame','Engine') and len(parts)>1) or
          re.fullmatch(r'Manifest_[A-Za-z0-9_]+[.]txt',name),'Unexpected content: '+name)
    check(not Path(name).is_absolute() and '/' not in name and ':' not in name,'安装路径无效')
    check(Path(name).suffix.lower() not in ('.sav','.save','.ark','.arkprofile'),'跳过可能的存档文件 '+name)
    check(all(part and part==part.rstrip(' .') and not os.path.isreserved(part) and
              part.casefold() not in {'saved','save','saves','savegames','save backups','userdata','workshop','mods','localprofiles','savedarkslocal'} for part in parts),
          '不允许写入此目录 '+name)
    f=root/name
    check(f.is_relative_to(root) and f.resolve()==f and not f.is_symlink() and not f.is_junction(),'path '+name)
    if os.path.lexists(f):
        check(f.is_file() and f.stat().st_nlink==1,'File missing or linked: '+name)
    return f

def load(row, *, allow_missing=False):
    raw=(vault/row['filename']).read_bytes()
    check(hashlib.sha256(raw).hexdigest()==row['digest'],'plan mismatch')
    p=json.loads(raw)
    check(p['name']==row['name'] and p['depot']==row['depot'],'mapping')
    f=game_file(p['name'])
    check(allow_missing or f.is_file() or p['old'].get('absent') or p['target'].get('absent'),'File missing: '+p['name'])
    return p
def unique(p,reverse=False):
    owner=p['depot']
    key='old' if reverse else 'target'
    for i,src,flag in p['reverse' if reverse else 'forward']:
        if src<0:
            off,size,sha=p[key]['chunks'][i]
            yield (vault/f'old-{owner}'/f'{sha}.bin' if reverse else cache/f'{owner}-{sha}.bin'), (size,sha)
def check_cache(rows,rollback=False,*,probe=False):
    from events import progress
    needed,old={},{}
    for row in rows:
        p=load(row,allow_missing=probe)
        needed.update(unique(p));old.update(unique(p,True))
    check(bool(rows),'empty plan')
    missing=0
    for group in ([old] if rollback else [old,needed]):
        for ix,(file,(size,sha)) in enumerate(group.items()):
            if ix%16==0:progress('检查离线缓存' if probe else '写入前复核',('旧版恢复块' if group is old else '新版补丁块')+f'   {ix:,} / {len(group):,}',ix,len(group))
            check(file.resolve()==file and not file.is_symlink(),'数据块路径异常')
            if group is needed and not file.is_file():
                missing+=1
                continue
            b=file.read_bytes()
            check(len(b)==size and hashlib.sha1(b).hexdigest()==sha, 'invalid block '+file.name)
        print('recovery' if group is old else 'update',len(group)-missing,'verified,',missing,'missing',flush=True)
    return not missing
if __name__=='__main__':
    import sys
    index=audit()
    sys.exit(0 if check_cache(index['files']) else 2)
