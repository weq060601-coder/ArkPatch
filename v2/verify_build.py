"""Verify installed content before the first write, or diagnose one reported file."""
from preflight import *
import time,sys
from events import progress

class VerificationError(RuntimeError):
    def __init__(self,code,name,expected=None,actual=None,offset=None):
        self.code,self.name,self.offset=code,name,offset
        self.expected,self.actual=expected,actual
        reason={'hash':'整文件与旧版清单不符','size':'文件大小与旧版不符',
                'changed':'校验期间文件被改动','unexpected':'新增位置已有同名文件',
                'missing':'缺少旧版文件','target':'文件已是目标版本，安装记录仍为旧版',
                'chunk':f'数据块与旧版不符，起始字节 {offset}'}[code]
        advice={'hash':'请点「扫描修复」按旧清单核对数据块。',
                'chunk':'请点「扫描修复」核对并补齐异常数据块。',
                'changed':'请关闭占用文件的程序，再复查该文件。',
                'unexpected':'请先独立备份并核对同名文件，勿直接删除。',
                'target':'请在 Steam 中核对安装状态，不要手动改版本号。'}.get(
                code,'文件缺失或长度已改变，无法安全按块替换。请核对安装位置，或还原同一版本的原文件。')
        super().__init__(f'{reason}\n{name}\n\n尚未写入游戏。{advice}\n补丁缓存已保留，开关 Steam 无法修复文件内容。')

def statinfo(f):
    if not os.path.lexists(f):return None
    check(f.is_file() and not f.is_symlink() and f.resolve()==f,'path '+str(f))
    s=f.stat()
    check(s.st_nlink==1,'linked file '+str(f))
    return [s.st_size,s.st_mtime_ns,s.st_ino]

def _blocks(stream,record,name,diagnose):
    # On a targeted recheck, stop at the first failing chunk. A full hash
    # remains mandatory even if every individual chunk matched.
    if diagnose:
        for offset,size,expected in record['chunks']:
            if stream.tell()!=offset:break
            check(0<size<=64*1024**2,'无效的数据块长度')
            block=stream.read(size)
            actual=hashlib.sha1(block).hexdigest()
            if len(block)!=size or actual!=expected:
                raise VerificationError('chunk',name,expected,actual,offset)
            yield block
    while block:=stream.read(4*1024**2):
        yield block

def chunks(record):
    end=0
    for i,(offset,n,h) in enumerate(record['chunks']):
        check(type(offset)==type(n)==int and offset==end and 0<n<=64*1024**2
              and re.fullmatch('[a-f0-9]{40}',h),'旧版数据块清单无效，不能修复。')
        end+=n
        yield i,offset,n,h
    check(end==record['size'],'旧版数据块范围不完整，不能修复。')

def scan_blocks(stream,record,name,bad):
    for i,offset,n,h in chunks(record):
        b=stream.read(n)
        if len(b)!=n:raise VerificationError('changed',name)
        if hashlib.sha1(b).hexdigest()!=h:
            bad.append([i,hashlib.sha256(b).hexdigest()])
        yield b

def _reusable_old(meta):
    cert=workspace/'old-verified.json'
    if not cert.is_file():return None,None
    try:
        safe_block(cert)
        from offline_engine import state
        old=state(cert,{})
        if (isinstance(old,dict) and old.get('index')==index_hash
                and old.get('complete') is True and not old.get('bad')
                and isinstance(old.get('verified_ns'),int)
                and isinstance(old.get('files'),dict)):
            return old['files'],old['verified_ns']
    except (OSError,ValueError,RuntimeError):
        pass
    return None,None

def verify(which='old', *, only=None, scan=False, reuse=True):
    check(not scan or (only is None and which=='old'),'需要完整的旧版扫描。')
    meta=audit()
    check_path_hierarchy(r['name'] for r in meta['files'])
    damaged={}
    result={'index':index_hash,'files':{}}
    prior_files,verified_ns=_reusable_old(meta) if (which=='old' and only is None and reuse) else (None,None)
    started=last=time.monotonic()
    done=0
    rows=meta['files'] if only is None else [r for r in meta['files'] if r['name']==only]
    check(rows and (only is None or len(rows)==1),'校验文件不属于当前方案。')
    def length(row):return (statinfo(root/row['name']) or [0])[0]
    total=sum(map(length,rows))
    stage='校验旧版' if only is None else '复查问题文件'
    for row in sorted(rows,key=length,reverse=True):
        name=row['name']
        p=load(row,allow_missing=True);r=p[which];file=root/name;before=statinfo(file)
        if r.get('absent'):
            if before is not None:raise VerificationError('unexpected',name)
            result['files'][name]=None
            continue
        if before is None:raise VerificationError('missing',name)
        if before[0]!=r['size']:raise VerificationError('size',name,r['size'],before[0])
        if (prior_files is not None and name in prior_files and before==prior_files[name]
                and verified_ns-before[1]>=2_000_000_000):
            done+=before[0]
            progress('复用旧版校验',file.name,done,total,force=True)
            result['files'][name]=before
            continue
        digest=hashlib.sha1()
        progress(stage,file.name,done,total,force=True)
        with open(file,'rb',buffering=0) as h:
            bad=[]
            source=scan_blocks(h,r,name,bad) if scan else _blocks(h,r,name,only is not None)
            for block in source:
                digest.update(block)
                done+=len(block)
                now=time.monotonic()
                progress(stage,file.name,done,total,done/max(.1,now-started))
                if now-last>25:
                    print('read',round(done/1024**3,2),'GiB',round(done/1024**2/(now-started),1),'MiB/s',flush=True)
                    last=now
        if statinfo(file)!=before:raise VerificationError('changed',name)
        actual=digest.hexdigest()
        if actual!=r['sha']:
            code='target' if which=='old' and actual==p['target']['sha'] else 'hash'
            if not scan or code=='target':
                raise VerificationError(code,name,r['sha'],actual)
            check(bad,'整文件摘要与分块清单不一致，无法安全修复 '+name)
            damaged[name]=bad
        else:
            check(not bad,'分块清单与整文件摘要冲突，无法安全修复 '+name)
            print('verified',which,file.name,flush=True)
        result['files'][name]=before
    if damaged:
        # A scan is not a verification certificate. Never pass it to start().
        return dict(result,bad=damaged)
    if only is not None:return
    result['complete']=True
    result['verified_ns']=time.time_ns()
    from offline_engine import statefile
    statefile(workspace/f'{which}-verified.json',result)
    print('all files verified, elapsed',round(time.monotonic()-started,1),flush=True)
if __name__=='__main__':verify(*sys.argv[1:])
