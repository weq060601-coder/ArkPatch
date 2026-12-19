"""Resolve the local Steam installation. No account or login data is needed."""
import json
import os
import re
import winreg
import shutil
from pathlib import Path

ARK = "2399830"
APP_ID = os.environ.get("ARKPATCH_APPID", ARK)
if not re.fullmatch('[1-9][0-9]{0,9}', APP_ID) or int(APP_ID)>4294967295:
    raise ValueError('无效的 Steam App ID')
base = Path(os.environ["LOCALAPPDATA"]) / "ArkPatch" / "UniversalPreview"
home = base / APP_ID
backup_base = Path(os.environ["ARKPATCH_BACKUPS"]) / "UniversalPreview" if os.environ.get("ARKPATCH_BACKUPS") else base / "Backups"
backups = backup_base / APP_ID
settings = home / "active.json"


def client_path():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value = winreg.QueryValueEx(key, "SteamPath")[0]
        if Path(value).is_absolute():
            return Path(value)
    except OSError:
        pass
    return Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"


def libraries_for(client):
    libraries = {client}
    folders = client / "steamapps" / "libraryfolders.vdf"
    if folders.is_file():
        for value in re.findall(r'(?im)^\s*"path"\s+"([^"]+)"', folders.read_text(encoding="utf-8-sig")):
            path = Path(value.replace("\\\\", "\\"))
            if re.fullmatch(r"[a-zA-Z]:", path.drive) and path.is_absolute():
                libraries.add(path)
    return sorted(libraries)


def entry(file):
    match = re.fullmatch(r'appmanifest_([1-9][0-9]{0,9})\.acf', file.name, re.I)
    if not match or int(match[1])>4294967295 or file.is_symlink() or file.stat().st_nlink!=1:
        return None
    text = file.read_text(encoding='utf-8-sig')
    def field(name):
        values = re.findall(r'"'+name+r'"\s+"([^"\r\n]*)"', text, re.I)
        return values[0] if len(values)==1 else ''
    app, folder = field('appid'), field('installdir')
    if (app!=match[1] or not folder or folder in ('.','..') or folder!=folder.rstrip(' .')
            or os.path.isreserved(folder) or any(x in folder for x in '/\\:')):
        return None
    path = file.parent/'common'/folder
    if path.resolve()!=path or file.resolve()!=file:
        return None
    title = ''.join(c for c in (field('name') or folder) if c.isprintable())[:120]
    def number(name):
        value=field(name)
        return int(value) if value.isascii() and value.isdecimal() and len(value)<=19 else 0
    stage=number('BytesToStage')
    if not number('StateFlags') & 2:state=''
    elif number('BytesDownloaded') or number('BytesStaged'):state='active'
    elif field('BetaKey'):state='branch'
    else:state='pending'
    return app, path, title, state, stage


def installations(client):
    for lib in libraries_for(client):
        for file in (lib/'steamapps').glob('appmanifest_*.acf'):
            try:
                row=entry(file)
                if row:yield row
            except (OSError, ValueError):
                continue


def scan(client):
    rows=list(installations(client))
    from collections import Counter
    ids=Counter(row[0] for row in rows)
    roots=Counter(row[1] for row in rows)
    ranked=[];states={};space={}
    priority={'large':0,'pending':1,'active':2,'branch':3,'':4}
    for app,path,title,state,stage in rows:
        if app=='228980' or ids[app]!=1 or roots[path]!=1 or not path.is_dir():continue
        if state=='pending' and stage:
            if path.anchor not in space:
                try:space[path.anchor]=shutil.disk_usage(path.anchor).free
                except OSError:space[path.anchor]=None
            free=space[path.anchor]
            # BytesToStage is a workload indicator, not an exact free-space requirement.
            if free is not None and stage>free:state='large'
        if state:states[app]=state
        ranked.append((priority[state],title.casefold(),app,title))
    games={app:title for _,_,app,title in sorted(ranked)}
    return games,states


def catalog(client):
    return scan(client)[0]


def find_game(client):
    rows=list(installations(client))
    paths=[p for app,p,*_ in rows if app==APP_ID and app!='228980']
    if len(paths)!=1 or sum(p==paths[0] for _,p,*_ in rows)!=1:return None
    return paths[0]


def interrupted():
    # A paused write must finish before Steam can run for another title.
    for file in base.glob('[0-9]*/active.json'):
        app=file.parent.name
        if not app.isdecimal():continue
        info=json.loads(file.read_bytes())
        if not re.fullmatch('[0-9]+-[0-9]+',info['job']):raise RuntimeError('任务记录异常')
        folder=Path(info['backups'])/('Patch-'+info['job'])/'recovery'/'write'
        if not (folder.parent/'index.json').is_file():raise RuntimeError('请检查恢复目录，App ID '+app)
        if (folder/'transaction.json').exists() and not (folder/'complete.json').exists():return app
    return ''


def validate_paths():
    if installation is None:
        raise RuntimeError("游戏未安装、重复安装或与其他应用共用目录。")
    for folder in (root, home, backups, steam):
        if not re.fullmatch(r"[A-Za-z]:", folder.drive) or not folder.is_absolute() or folder.resolve() != folder:
            raise RuntimeError("仅支持无链接的本地绝对路径。")
    if not (steam / "steam.exe").is_file() or not root.is_dir() or not acf.is_file():
        raise RuntimeError("Steam 或游戏安装目录不完整。")
    if any(p.is_relative_to(acf.parent) for p in (backups, home)):
        raise RuntimeError("备份和缓存必须位于 Steam 游戏库之外。")
    if find_game(steam)!=root or not root.is_dir():
        raise RuntimeError("Steam 安装路径不匹配，请核对游戏库。")
    if config_error:raise RuntimeError(config_error)


def configured():
    if not settings.exists():
        return home / "no-project", backups / "no-project", ""
    s = json.loads(settings.read_bytes())
    if not re.fullmatch(r"[0-9]+-[0-9]+", s["job"]) or not re.fullmatch("[0-9a-f]{64}", s["hash"]):
        raise RuntimeError("Invalid project")
    if s.get("appid")!=APP_ID or s.get("game") != str(root) or s.get("backups") != str(backups):
        raise RuntimeError("游戏或备份路径已变化，请核对上次的任务记录。")
    return home / s["job"], backups / ("Patch-" + s["job"]) / "recovery", s["hash"]


steam = client_path()
installation = find_game(steam)
root = installation or steam / "steamapps" / "common" / ("missing-"+APP_ID)
acf = root.parents[1] / f"appmanifest_{APP_ID}.acf"
config_error=''
try:
    workspace, vault, index_hash = configured()
except (ValueError,RuntimeError,KeyError,TypeError,OSError):
    config_error='无法核对当前游戏的任务记录，请检查恢复盘和游戏路径。'
    workspace, vault, index_hash = home/'invalid',backups/'invalid',''
cache = workspace / "patch-cache"
