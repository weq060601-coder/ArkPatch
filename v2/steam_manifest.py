"""Read the unencrypted Steam depot manifests cached locally by Steam.
No network login, account access, downloaded code, or third-party modules."""
import json,re,struct,hashlib,os
from pathlib import Path
from preflight import check,root,acf,game_file

# Read every occurrence, including both UserConfig and MountedConfig. A
# public target build alone never authorizes a switch from another branch.
_tokens = re.compile(r'//[^\r\n]*|"(?:\\.|[^"\\])*"|[{}]|[^\s"{}]+|"')

def branch_state(text):
    tokens = (m[0] for m in _tokens.finditer(text) if not m[0].startswith('//'))
    state = 'default'
    depth = 0
    for key in tokens:
        if key == '}':
            depth -= 1
            if depth < 0:return 'invalid'
            continue
        if key == '{':return 'invalid'
        value = next(tokens, None)
        if key.strip('"').casefold() != 'betakey':
            if value in (None, '}', '"') or key == '"':
                return 'invalid'
            if value == '{':depth += 1
            continue
        if not value or len(value) < 2 or value[0] != '"' or value[-1] != '"':
            return 'invalid'
        branch = value[1:-1].casefold()
        if branch not in ('', 'public'):
            return 'custom'
        if branch or state == 'default':
            state = branch or 'empty'
    return 'invalid' if depth else state

def require_public(text):
    check(branch_state(text) in ('default','empty','public'),
          '无法确认公开分支，请检查 Steam 游戏属性中的测试版设置。')

def acf_fields(raw):
    # Compare the actual AppState tree, including unknown fields. Do not
    # strip matching words out of paths, nested config or duplicate keys.
    tokens=iter(m[0] for m in _tokens.finditer(raw.decode('utf-8-sig')) if not m[0].startswith('//'))
    def read_group(depth):
        check(depth<32,'Steam state changed: depth')
        result={}
        for key in tokens:
            if key=='}':
                check(depth,'Steam state changed: group')
                return result
            check(len(key)>=2 and key.startswith('"') and key.endswith('"'),'Steam state changed: key')
            key=key[1:-1].casefold()
            value=next(tokens,None)
            check(key not in result and value is not None,'Steam state changed: duplicate or missing field')
            if value=='{':result[key]=read_group(depth+1)
            else:
                check(len(value)>=2 and value.startswith('"') and value.endswith('"'),'Steam state changed: value')
                result[key]=value[1:-1]
        check(depth==0,'Steam state changed: truncated group')
        return result
    tree=read_group(0)
    check(isinstance(tree.get('appstate'),dict),'Steam state changed: AppState')
    return tree


def same_commit(raw,expected):
    def stable(data):
        tree=acf_fields(data)
        fields=tree['appstate']
        for key in ('lastupdated','lastplayed','scheduledautoupdate'):
            if key in fields:
                value=fields.pop(key)
                check(isinstance(value,str) and re.fullmatch('[0-9]+',value),'Steam state changed: '+key)
        return tree
    return stable(raw)==stable(expected)


def number(data,i):
    n=0
    for shift in range(0,70,7):
        b=data[i];i+=1;n|=(b&127)<<shift
        if b<128:return n,i
    raise ValueError('Bad protobuf number')
def fields(data):
    i=0
    while i<len(data):
        tag,i=number(data,i);key=tag>>3;typ=tag&7
        if typ==0:v,i=number(data,i)
        elif typ==2:
            s,i=number(data,i);v=data[i:i+s];i+=s
        elif typ in (1,5):
            s=8 if typ==1 else 4;v=int.from_bytes(data[i:i+s],'little');i+=s
        else:raise ValueError('Bad wire type')
        check(i<=len(data),'manifest truncated')
        yield key,v
def read_manifest(folder,depot,mid):
    raw=(folder/f'{depot}_{mid}.manifest').read_bytes()
    magic,n=struct.unpack_from('<II',raw,0)
    check(magic==0x71f617d0,'unsupported Steam manifest')
    code,size=struct.unpack_from('<II',raw,8+n)
    check(code==0x1f4812be,'metadata')
    meta=dict(fields(raw[16+n:16+n+size]))
    check(meta[1]==depot and str(meta[2])==mid and not meta.get(4,0),'Wrong depot or encrypted filenames')
    files={}
    for k,record in fields(raw[8:8+n]):
        if k!=1:continue
        item={};chunks=[]
        for field,value in fields(record):
            if field==6:
                c=dict(fields(value))
                chunks.append([c.get(3,0),c[4],c[1].hex()])
            else:item[field]=value
        if item.get(3,0)&64:continue
        name=item[1].decode('utf8').replace('/','\\')
        check(not item.get(7) and not re.search(r'[:*?"<>|\x00-\x1f]',name) and not Path(name).is_absolute() and not name.startswith('\\'),'unsafe path')
        check(all(x not in {'','.','..'} and x==x.rstrip(' .') for x in name.split('\\')),'path traversal')
        check(name not in files,'duplicate name')
        files[name]={'size':item.get(2,0),'sha':item[5].hex(),'chunks':sorted(chunks)}
    check(sum(f['size'] for f in files.values())==meta[5],'manifest size mismatch')
    return files

def operations(a,b):
    at={};locations={}
    for x,n,h in a['chunks']:
        at[x]=h;locations.setdefault(h,x)
    return [[i,locations.get(h,-1),0] for i,(x,n,h) in enumerate(b['chunks']) if at.get(x)!=h]
def missing():
    # A missing path and an existing zero-byte file have distinct states.
    return dict(absent=True,size=0,sha=None,chunks=[])

def changes(a,b,depot):
    for name in dict.fromkeys((*a,*b)):
        old=a[name] if name in a else missing()
        target=b[name] if name in b else missing()
        if old['sha']==target['sha'] and old['size']==target['size']:continue
        game_file(name)
        yield dict(depot=depot,name=name,old=old,target=target,forward=operations(old,target),reverse=operations(target,old))

def compare(a,b,depot):
    for plan in changes(a,b,depot):
        name=plan['name'];old=plan['old'];f=root/name
        if old.get('absent'):
            check(not os.path.lexists(f),'新增文件已存在，已保留本地文件 '+name)
        else:
            check(f.is_file(),'File missing or linked: '+name)
            check(f.stat().st_size==old['size'],'Local size is different: '+name)
        yield plan
def parts():
    a=acf.read_text(encoding='utf-8-sig')
    field=lambda x:re.search(r'"'+x+r'"\s+"(\d+)"',a)[1]
    check(field('appid')=='2399830' and field('BytesDownloaded')=='0' and field('BytesStaged')=='0','Steam has staged data or app changed')
    check(field('TargetBuildID') not in ['0',field('buildid')] and int(field('StateFlags'))&2,'No pending patch')
    deps=re.findall(r'"(\d+)"\s*\{\s*"manifest"\s*"(\d+)"\s*"size"\s*"(\d+)"',a)
    check(deps and deps[0][0]=='2399831' and sum(int(d[2]) for d in deps)==int(field('SizeOnDisk')),'unexpected depot set')
    from version_index import versions
    build,gids=versions()
    require_public(a)
    check(field('TargetBuildID')==build,'Steam 目标与公开版本不一致')
    depots=[];stage=acf.parent/'downloading'
    for k,old,sz in deps:
        hits=list(stage.glob('depot_'+k+'_'+old+'_*.delta'))
        d=int(k)
        new=gids.get(d)
        if new is None:
            dlc=re.search(r'"'+k+r'"\s*\{[^}]*"dlcappid"\s*"(\d+)"',a)
            check(dlc is not None,'内容包没有对应的 DLC')
            new=versions(int(dlc[1]))[1].get(d)
        check(new and new.isdigit(),'Steam 缺少当前内容清单')
        if hits:check(len(hits)==1 and hits[0].stem.split('_')[-1]==new,'Steam 增量文件与公开版本不一致')
        depots.append(dict(depot=d,oldId=old,newId=new,oldSize=int(sz)))
    check(not list((stage/'2399830').glob('**/*')),'Data in Steam staging, do not continue')
    return dict(game=str(root),build=field('buildid'),target=field('TargetBuildID'),depots=depots,files=[])
