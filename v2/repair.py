"""Repair equal-length sources using the pinned Steam plan. Only write offline,
inside the same durable transaction as the subsequent update.
"""
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

import events
import offline_engine as eng
import settings as cfg
import steam_blocks
from preflight import check, load, safe_block as safe
from project import required_volume_details
from verify_build import chunks, statinfo


def fingerprint(scan):
    raw=json.dumps(scan,sort_keys=True,separators=(',',':')).encode()
    return hashlib.sha256(raw).hexdigest()


def locations(depot,h):
    return (safe(cfg.vault/f'old-{depot}'/f'{h}.bin'),
            safe(cfg.cache/f'{depot}-{h}.bin'))


def replacement(depot,n,h):
    for path in locations(depot,h):
        if path.is_file() and path.stat().st_size==n:
            data=path.read_bytes()
            if len(data)==n and eng.digest(data)==h:return data
    raise RuntimeError('旧版修复块缺失或校验失败，请保留缓存和恢复目录。')


def originals():
    folder=cfg.vault/'pre-repair'
    check(folder.resolve()==folder and not folder.is_symlink() and not folder.is_junction(),
          '原始数据备份目录异常。')
    return folder


def original(key,n):
    path=safe(originals()/(key+'.bin'))
    check(path.is_file() and path.stat().st_size==n,'缺少修复前的原始数据。')
    data=path.read_bytes()
    check(len(data)==n and hashlib.sha256(data).hexdigest()==key,'修复前的原始数据备份损坏。')
    return data


def affected(meta,scan):
    check(scan['index']==cfg.index_hash and scan['bad'] and
          set(scan['bad'])<=set(scan['files'])=={r['name'] for r in meta['files']},
          '修复任务已变化，请重新扫描。')
    for row in meta['files']:
        name=row['name']
        if name not in scan['bad']:continue
        p=load(row)
        check(p['depot'] in {d['depot'] for d in meta['depots']} and
              re.fullmatch('[0-9]+',str(p['depot'])) and not p['old'].get('absent'),
              '修复文件与内容包不匹配。')
        items=scan['bad'][name]
        # Verify the whole address space. The scan only ever specifies indices.
        for _ in chunks(p['old']):pass
        last=-1
        for i,key in items:
            check(type(i)==int and last<i<len(p['old']['chunks']) and
                  re.fullmatch('[0-9a-f]{64}',key),'修复块记录无效。')
            last=i
        check(items,'修复块记录为空。')
        yield p,items


def unchanged(meta,scan):
    for row in meta['files']:
        name=row['name']
        check(statinfo(cfg.root/name)==scan['files'][name],'扫描后文件有变化，请重新扫描。')


def estimate(meta,scan):
    unchanged(meta,scan)
    needed={}
    backup={}
    restore={}
    count=0
    for p,items in affected(meta,scan):
        dep=p['depot']
        reverse={i for i,src,_ in p['reverse'] if src<0}
        for i,key in items:
            count+=1
            if count%16==0:events.progress('核对修复缓存',f'已检查 {count:,} 个异常块')
            _,n,h=p['old']['chunks'][i]
            path=safe(originals()/(key+'.bin'))
            if path.exists():original(key,n)
            else:backup[key]=n
            old,cache=locations(dep,h)
            if steam_blocks.valid(old,n,h):continue
            if i in reverse:restore[old]=n
            if not steam_blocks.valid(cache,n,h):needed[cache]=(n,h)
    size=sum(n for n,h in needed.values())
    keep=sum(backup.values())+sum(restore.values())
    other=0 if steam_blocks.same_volume(steam_blocks.out,cfg.cache) else steam_blocks.steam_stage_bytes(size)
    volumes=required_volume_details([(cfg.cache,size,2,'修复缓存'),(cfg.vault,keep,3,'原始数据与恢复'),(steam_blocks.out,other,2,'Steam 盘临时暂存')])
    for volume,(amount,margin,items) in volumes.items():
        free=shutil.disk_usage(volume).free
        required=amount+margin*2**30
        if free<=required:
            detail=' + '.join(f'{label} {sz/2**30:.2f} GiB' for label,sz in items if sz>0) or '基础安全检查'
            check(False,
                  f'{volume} 修复空间不足。\n'
                  f'用途：{detail}，另需安全余量 {margin} GiB，共需 {required/2**30:.2f} GiB。\n'
                  f'当前可用：{free/2**30:.2f} GiB，还差约 {(required-free)/2**30:.2f} GiB。\n'
                  f'建议：先「清理下载缓存」，或完成当前处理后将缓存和备份切换到空间更大的磁盘。')
    names=list(scan['bad'])
    quote=dict(files=len(names),blocks=count,missing=len(needed),unpacked=size,backup=keep,
               requests=fingerprint(sorted(path.name for path in needed)),
               extra=other,examples='\n'.join(names[:3]),scan=fingerprint(scan))
    return quote,needed


def fill_recovery(meta,scan=None):
    # Check every rollback source before the first transaction, including
    # blocks that were intact at preparation but were subsequently damaged.
    seen=set()
    for row in meta['files']:
        p=load(row)
        bad=dict(scan['bad'].get(p['name'],[])) if scan else {}
        if p['old'].get('absent'):continue
        with (cfg.root/p['name']).open('rb') as f:
            for i,src,_ in p['reverse']:
                if src>=0:continue
                offset,n,h=p['old']['chunks'][i]
                dest=safe(cfg.vault/f"old-{p['depot']}"/f'{h}.bin')
                if dest in seen:continue
                seen.add(dest)
                if len(seen)%32==1:events.progress('验证旧版恢复块',f'已检查 {len(seen)-1:,} 块')
                if steam_blocks.valid(dest,n,h):continue
                events.progress('补齐旧版恢复块',Path(p['name']).name)
                data=replacement(p['depot'],n,h) if i in bad else eng.get_at(f,offset,n)
                check(len(data)==n and eng.digest(data)==h,'旧版恢复块校验失败。')
                dest.parent.mkdir(exist_ok=True)
                eng.durable(safe(dest),data)
                check(steam_blocks.valid(safe(dest),n,h),'旧版恢复块回读失败。')


def stage(meta,scan):
    """Verify an exact virtual old file and retain original bytes before mutation."""
    unchanged(meta,scan)
    folder=originals()
    folder.mkdir(exist_ok=True)
    mapping=[]
    for p,items in affected(meta,scan):
        path=cfg.root/p['name']
        bad=dict(items)
        digest=hashlib.sha1()
        start=time.monotonic()
        with path.open('rb',buffering=0) as f:
            for i,offset,n,h in chunks(p['old']):
                data=f.read(n)
                check(len(data)==n,'读取旧文件失败，请重新扫描。')
                if i in bad:
                    key=bad[i]
                    check(hashlib.sha256(data).hexdigest()==key,'原始数据已改变，请重新扫描。')
                    eng.saved(safe(folder/(key+'.bin')),data)
                    original(key,n)
                    mapping.append([p['name'],offset,n,key])
                    data=replacement(p['depot'],n,h)
                digest.update(data)
                done=offset+n
                events.progress('验证修复方案',path.name,done,p['old']['size'],done/max(.1,time.monotonic()-start))
        check(digest.hexdigest()==p['old']['sha'],'替换后的旧版整文件摘要仍不匹配，未写入游戏。请重新扫描。')
    unchanged(meta,scan)
    eng.statefile(folder/('map-'+fingerprint(scan)+'.json'),
                  dict(index=cfg.index_hash,fields=['file','offset','length','sha256'],blocks=mapping))
    fill_recovery(meta,scan)
    eng.statefile(cfg.workspace/'old-verified.json',scan)


def protect_transaction(meta,scan,ready,resuming,approved):
    """Check repair inputs before the first write. Bind recovery to this scan."""
    if not scan.get('bad'):
        check(not approved and 'repairId' not in ready,'修复记录丢失，不能继续写入。')
        return
    token=fingerprint(scan)
    check(token==(ready.get('repairId') if resuming else approved),'修复记录已变化，请保留恢复材料。')
    ready['repairId']=token
    ready.setdefault('repaired',{})
    for p,items in affected(meta,scan):
        if p['name'] in ready['repaired']:continue
        for i,key in items:
            events.progress('写入前复核','核对修复块和原始数据备份')
            _,n,h=p['old']['chunks'][i]
            original(key,n)
            replacement(p['depot'],n,h)


def write_block(f,offset,data):
    f.seek(offset)
    check(f.write(data)==len(data),'修复块写入不完整，请保持 Steam 关闭并恢复写入。')
    os.fsync(f.fileno())


def apply(meta,scan,ready,marker,guard):
    """Replaying a torn block is safe only for the logged file and block.
    Do not revisit a file once ordinary patching could have started.
    """
    if not scan.get('bad'):return
    for p,items in affected(meta,scan):
        name=p['name']
        if name in ready['repaired']:continue
        guard()
        check(not ready['files'] and not ready['active'],'修复与更新写入进度冲突。')
        path=cfg.root/name
        before=scan['files'][name]
        current=statinfo(path)
        cursor=ready.get('repairing')
        # A torn write may change the timestamp, but never the length or file ID.
        check(current and (current==before if not cursor else
              current[0]==before[0] and current[2]==before[2] and cursor[0]==name and cursor[1] in dict(items)),
              '修复文件已变化，请保留恢复材料。')
        last=time.monotonic()
        with eng.ordered_handle(path) as f:
            check(statinfo(path)==current,'修复文件已改变。')
            for j,(i,key) in enumerate(items):
                events.progress('原地修复旧版',path.name,j,len(items),force=j==0)
                offset,n,h=p['old']['chunks'][i]
                data=eng.get_at(f,offset,n)
                check(len(data)==n,'旧版长度改变。')
                if eng.digest(data)==h:continue
                prior=original(key,n)
                good=replacement(p['depot'],n,h)
                if data!=prior:
                    check(cursor==[name,i] and all(x in (a,b) for x,a,b in zip(data,prior,good)),
                          '原始数据发生额外变化，已停止修复。')
                if time.monotonic()-last>=5:
                    guard()
                    last=time.monotonic()
                ready['repairing']=[name,i]
                eng.statefile(marker,ready)
                write_block(f,offset,good)
                check(eng.get_at(f,offset,n)==good,'修复块回读失败。')
            guard()
            eng.check_build(path,p['old'])
        ready['repaired'][name]=statinfo(path)
        ready.pop('repairing',None)
        eng.statefile(marker,ready)
    check(set(ready['repaired'])==set(scan['bad']) and not ready.get('repairing'),'修复未完成。')
    scan['files'].update(ready['repaired'])
