"""Read-only evidence for an outstanding Steam task with no build change.
The result never authorizes a patch, an ACF rewrite, or deletion of staging.
"""
import re
import struct

from version_index import CacheError, versions


def compare_depots(text, public):
    # Only compare installed depots. Public entries may be unowned DLC, other
    # platforms or other languages. Never count a missing DLC lookup as a match.
    groups=re.findall(r'"InstalledDepots"\s*\{((?:[^{}]|\{[^{}]*\})*)\}',text)
    if len(groups)!=1:return dict(depotState='unknown')
    group=groups[0]
    entry=re.compile(r'"([1-9][0-9]{0,9})"\s*\{([^{}]*)\}')
    rows=entry.findall(group)
    if not rows or entry.sub('',group).strip() or len({k for k,_ in rows})!=len(rows):
        return dict(depotState='unknown')
    different=unresolved=0
    first=None
    dlcs={}
    for depot,body in rows:
        values=re.findall(r'"manifest"\s*"([1-9][0-9]{0,19})"',body)
        gid=public.get(int(depot))
        if gid is None:
            apps=re.findall(r'"dlcappid"\s*"([1-9][0-9]{0,9})"',body)
            if len(apps)==1:
                app=int(apps[0])
                if app not in dlcs:
                    try:dlcs[app]=versions(app)[1]
                    except (CacheError,OSError,ValueError,KeyError,IndexError,struct.error):
                        dlcs[app]={}
                gid=dlcs[app].get(int(depot))
        if len(values)!=1 or not gid:
            unresolved+=1
        elif gid!=values[0]:
            different+=1
            if first is None:first=depot
    state='different' if different else 'unknown' if unresolved else 'matched'
    result=dict(depotState=state,installedCount=len(rows),differentCount=different,unknownCount=unresolved)
    if first:result['depot']=first
    return result


def inspect_queue(text,public,folder):
    data=compare_depots(text,public)
    # Never follow a redirected staging directory or expose a filename.
    if re.search(r'"StagedDepots"\s*\{\s*"',text):
        staging='record'
    else:
        try:
            if folder.resolve()!=folder or folder.is_symlink() or folder.is_junction():
                staging='unknown'
            else:
                staging='files' if next(folder.iterdir(),None) is not None else 'empty'
        except FileNotFoundError:staging='empty'
        except OSError:staging='unknown'
    data['stagingState']=staging
    return data


def describe(r):
    if r.get('touched') or r.get('stagingState') in ('record','files'):
        return 'waiting','同版本任务已有下载或暂存','保持下载暂停，请勿删除暂存文件。可导出诊断核对进度。'
    if r['latest']!=r['build']:
        return 'pending','Steam 目标仍是已装版本','公开版与目标不同。保持下载暂停，等待 Steam 同步后复查。'
    if r.get('depotState')=='different':
        return 'same','同版本内容包有变化',f"有 {r['differentCount']} 个已装内容包清单号不同。请核对 DLC 和语言设置。"
    if r.get('depotState')!='matched' or r.get('stagingState')=='unknown':
        return 'same','版本相同，内容待核对','无法确认全部内容包或暂存状态。保持下载暂停，导出诊断。'
    return 'same','版本相同，Steam 任务待核对',f"已装的 {r['installedCount']} 个内容包清单号一致。暂停下载，重启 Steam 后复查。"
