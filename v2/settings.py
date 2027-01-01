"""Resolve the local Steam installation. No account or login data is needed."""
import ctypes
import hashlib
from acf_state import _tokens, branch_state, acf_fields, no_staging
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
storage_file = base / "storage.json"
storage_root = base
storage_source = "default"
data_dir = base / APP_ID
backup_base = Path(os.environ["ARKPATCH_BACKUPS"]) / "UniversalPreview" if os.environ.get("ARKPATCH_BACKUPS") else base / "Backups"
backup_dir = backup_base / APP_ID
job_cache_root = data_dir


LABELS = {'game': '游戏安装目录', 'library': 'Steam 游戏库', 'steam': 'Steam 客户端目录',
          'cache': '补丁缓存目录', 'backup': '恢复目录', 'record': 'Steam 安装记录'}
REASONS = {'relative': '请使用带盘符的绝对路径。', 'remote': '不支持网络路径，请使用本地磁盘。',
           'unavailable': '无法访问，请检查磁盘、权限或目录链接。', 'changed': '指向已变化，请保留恢复数据并重新检查。',
           'overlap': '不能位于游戏库或游戏目录内，请核对目录。', 'unsafe': '检测到无效路径或不安全的链接。',
           'missing': '未找到，请检查 Steam 库和安装位置。', 'ambiguous': '发现多份安装记录，请检查游戏库。'}

class PathIssue(RuntimeError):
    def __init__(self, role, reason):
        self.role, self.reason = role, reason
        super().__init__(LABELS[role] + ' · ' + REASONS[reason])

def check_drive(folder, role):
    if not folder.is_absolute():
        raise PathIssue(role, 'relative')
    if not re.fullmatch(r'[A-Za-z]:', folder.drive):
        raise PathIssue(role, 'remote')
    kind = ctypes.windll.kernel32.GetDriveTypeW(folder.anchor)
    if kind not in (2, 3, 6):  # removable, fixed, RAM disk
        raise PathIssue(role, 'remote' if kind == 4 else 'unavailable')

def local_folder(folder, role, *, create_later=False):
    """Resolve only the configured base directory. Never follow individual game files."""
    check_drive(folder, role)
    if any(os.path.isreserved(part) for part in folder.parts[1:] if part != '..'):
        raise PathIssue(role, 'unsafe')
    folder = Path(os.path.normpath(folder))
    try:
        existing = folder
        if create_later:
            while existing != existing.parent:
                try:
                    existing.lstat()  # broken junctions must not count as missing directories
                    break
                except FileNotFoundError:
                    existing = existing.parent
        target = existing.resolve(strict=True)
        check_drive(target, role)
        if not target.is_dir() or not target.samefile(existing) or target.resolve(strict=True) != target:
            raise PathIssue(role, 'unsafe')
        return target / folder.relative_to(existing)
    except (OSError, ValueError) as exc:
        raise PathIssue(role, 'unavailable') from exc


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
    if file.resolve()!=file:
        return None
    title = ''.join(c for c in (field('name') or folder) if c.isprintable())[:120]
    def number(name):
        value=field(name)
        return int(value) if value.isascii() and value.isdecimal() and len(value)<=19 else 0
    stage=number('BytesToStage')
    if not number('StateFlags') & 2:state=''
    elif number('BytesDownloaded') or number('BytesStaged'):state='active'
    elif branch_state(text) in ('custom','invalid'):state='branch'
    elif number('buildid') and number('TargetBuildID')==number('buildid'):state='same'
    else:state='pending'
    return app, path, title, state, stage


def installations(client):
    seen=set()
    for lib in libraries_for(client):
        try:apps=local_folder(lib/'steamapps','library')
        except PathIssue:continue
        if apps in seen:continue
        seen.add(apps)
        for file in apps.glob('appmanifest_*.acf'):
            try:
                row=entry(file)
                if row:yield row
            except (OSError, ValueError):
                continue


def physical_game(path):
    try:return local_folder(path,'game')
    except PathIssue:return None


def overlapping_roots(rows):
    # A junction must not grant two different games access to the same files.
    from collections import Counter
    resolved={path:physical_game(path) for _,path,*_ in rows}
    counts=Counter(resolved[path] for _,path,*_ in rows if resolved[path])
    shared={p for p,count in counts.items() if count>1}
    for p in counts:
        for parent in p.parents:
            if parent in counts:shared.update((parent,p))
    return resolved,shared


def scan(client):
    rows=list(installations(client))
    from collections import Counter
    ids=Counter(row[0] for row in rows)
    resolved,shared=overlapping_roots(rows)
    ranked=[];states={};space={}
    priority={'large':0,'pending':1,'same':2,'active':2,'branch':3,'':4,'path':5}
    for app,path,title,state,stage in rows:
        if app=='228980' or ids[app]!=1 or resolved[path] in shared:continue
        path=resolved[path]
        if path is None:state='path'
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


def find_game(client, *, diagnose=False):
    rows=list(installations(client))
    paths=[p for app,p,*_ in rows if app==APP_ID and app!='228980']
    resolved,shared=overlapping_roots(rows)
    if len(paths)!=1 or resolved[paths[0]] in shared:
        if diagnose:raise PathIssue('library','ambiguous' if paths else 'missing')
        return None
    return paths[0]


def inspect_active_file(active_file, edition, app):
    if not os.path.lexists(active_file):
        return None
    try:
        if active_file.is_symlink() or active_file.resolve(strict=True) != active_file or active_file.stat().st_nlink != 1:
            return dict(edition=edition, app=app, job='', phase='invalid', backups='')
        info = json.loads(active_file.read_bytes())
    except (OSError, ValueError):
        return dict(edition=edition, app=app, job='', phase='invalid', backups='')
    if (not isinstance(info, dict) or not isinstance(info.get('job'), str)
            or not re.fullmatch(r'[0-9]+-[0-9]+(?:-r[1-9][0-9]{0,5})?', info['job'])
            or not isinstance(info.get('backups'), str) or not info['backups']):
        return dict(edition=edition, app=app, job='', phase='invalid', backups='')
    recovery = Path(info['backups']) / ('Patch-' + info['job']) / 'recovery'
    undo = recovery / 'undo'
    write = recovery / 'write'
    try:
        if (undo / 'transaction.json').exists() and not (undo / 'complete.json').exists():
            return dict(edition=edition, app=app, job=info['job'], phase='undo', backups=info['backups'])
        if (write / 'transaction.json').exists() and not (write / 'complete.json').exists():
            return dict(edition=edition, app=app, job=info['job'], phase='write', backups=info['backups'])
        if not (recovery / 'index.json').is_file():
            return dict(edition=edition, app=app, job=info['job'], phase='missing', backups=info['backups'])
    except OSError:
        return dict(edition=edition, app=app, job=info['job'], phase='missing', backups=info['backups'])
    return None


def peer_interrupted():
    if base.name != 'UniversalPreview':
        return None
    return inspect_active_file(base.parent / 'active.json', 'ark', ARK)


def interrupted():
    # A paused write must finish before Steam can run for another title.
    for file in sorted(base.glob('[0-9]*/active.json')):
        app=file.parent.name
        if not app.isdecimal():continue
        found=inspect_active_file(file, 'universal', app)
        if found:
            if found['phase']=='invalid':raise RuntimeError('任务记录异常')
            return app
    peer=peer_interrupted()
    if peer:return peer['app']
    return ''


def read_storage_root(file=None):
    target = storage_file if file is None else file
    if not os.path.lexists(target):
        return None
    try:
        if target.is_symlink() or target.resolve(strict=True) != target or target.stat().st_nlink != 1:
            raise PathIssue('cache', 'unsafe')
        info = json.loads(target.read_bytes())
    except PathIssue:
        raise
    except (OSError, ValueError) as exc:
        raise PathIssue('cache', 'unavailable') from exc
    if not isinstance(info, dict) or not isinstance(info.get('root'), str) or not info['root'].strip():
        raise PathIssue('cache', 'unsafe')
    return Path(info['root'])


def record_bytes(path):
    if not path.is_absolute() or path.resolve(strict=True) != path or path.stat().st_nlink != 1:
        raise ValueError('任务记录路径异常')
    return path.read_bytes()


def steam_finished_plan(info, meta, app):
    # Only a never-started plan for the exact installed target may be retired.
    path = Path(info['record'])
    if path.name.lower() != f'appmanifest_{app}.acf':
        return False
    raw = record_bytes(path)
    tree = acf_fields(raw)
    fields = tree['appstate']
    if (fields.get('appid') != app or fields.get('stateflags') != '4'
            or fields.get('updateresult') != '0' or fields.get('buildid') != meta['target']
            or fields.get('targetbuildid') not in ('0', meta['target'])
            or branch_state(raw.decode('utf-8-sig')) not in ('default','empty','public')
            or not no_staging(tree, completed=True)):
        return False
    folder = fields['installdir']
    if (not folder or Path(folder).name != folder or folder in ('.', '..')
            or (path.parent / 'common' / folder).resolve(strict=True) != Path(info['game'])):
        return False
    installed = fields['installeddepots']
    depots = meta['depots']
    pending = path.parent / 'downloading' / app
    if pending.exists() and (not pending.is_dir() or any(pending.iterdir())):
        return False
    return (bool(depots) and len(installed) == len(depots)
            and fields.get('sizeondisk') == str(sum(d['newSize'] for d in depots))
            and all(installed[str(d['depot'])]['manifest'] == d['newId'] and
                    installed[str(d['depot'])]['size'] == str(d['newSize']) for d in depots))


def record_status(info, app):
    try:
        if (not isinstance(info, dict) or not isinstance(info.get('job'), str)
                or not re.fullmatch(r'[0-9]+-[0-9]+(?:-r[1-9][0-9]{0,5})?', info['job'])
                or not info.get('backups') or not app.isdecimal() or info.get('appid', app) != app):
            return 'blocked'
        recovery = Path(info['backups']) / ('Patch-' + info['job']) / 'recovery'
        data = record_bytes(recovery / 'index.json')
        if hashlib.sha256(data).hexdigest() != info['hash']:
            return 'blocked'
        meta = json.loads(data)
        cycle = meta.get('cycle', 0)
        job = meta['build'] + '-' + meta['target'] + (f'-r{cycle}' if cycle else '')
        names = {f['name'] for f in meta['files']}
        if (job != info['job'] or not names or len(names) != len(meta['files'])
                or meta.get('appid', app) != app or meta.get('game', info['game']) != info['game']):
            return 'blocked'
        phase = None
        for step in ('write', 'undo'):
            marker = recovery / step / 'transaction.json'
            complete = recovery / step / 'complete.json'
            if not os.path.lexists(marker) and not os.path.lexists(complete):
                continue
            final = json.loads(record_bytes(complete))
            if ((step == 'undo' and phase != 'write') or final['index'] != info['hash']
                    or final['active'] is not None or final.get('repairing') or final.get('repairing_block') is not None
                    or not isinstance(final['files'], dict) or set(final['files']) != names
                    or json.loads(record_bytes(marker)) != final):
                return 'blocked'
            phase = step
        if phase:
            return phase
        if steam_finished_plan(info, meta, app):
            return 'superseded'
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, AttributeError):
        pass
    return 'blocked'


def active_status(active_file):
    if not os.path.lexists(active_file):
        return 'none'
    try:
        return record_status(json.loads(record_bytes(active_file)), active_file.parent.name)
    except (OSError, ValueError, RuntimeError):
        return 'blocked'


def has_unfinished_active(active_file):
    return active_status(active_file) == 'blocked'


def archive_superseded():
    # Called under both locks. Keep the original pointer, backup and cache.
    for active_file in sorted(base.glob('[0-9]*/active.json')):
        status = active_status(active_file)
        if status == 'blocked':
            raise RuntimeError('任务状态已改变，请重新检查后再更改目录。')
        if status == 'superseded':
            active_file.rename(active_file.with_name('superseded-' + os.urandom(12).hex() + '.json'))


def normalize_storage_target(chosen):
    if not isinstance(chosen, (str, Path)) or not str(chosen).strip():
        raise PathIssue('cache', 'relative')
    target = Path(str(chosen).strip())
    check_drive(target, 'cache')
    target = Path(os.path.normpath(target))
    if target == target.parent:
        target = target / 'ArkPatchData'
    return target


def _overlaps_any(folder, bases):
    return any(folder.is_relative_to(base) or base.is_relative_to(folder) for base in bases)


def validate_storage_choice(chosen, steam_folder, apps_dir, extra_bases=()):
    target = normalize_storage_target(chosen)
    resolved = local_folder(target, 'cache', create_later=True)
    uni_sub = local_folder(resolved / 'UniversalPreview', 'cache', create_later=True)
    backup_sub = local_folder(uni_sub / 'Backups', 'backup', create_later=True)
    forbidden = (steam_folder, apps_dir, *extra_bases)
    for role, folder in (('cache', resolved), ('cache', uni_sub), ('backup', backup_sub)):
        if _overlaps_any(folder, forbidden):
            raise PathIssue(role, 'overlap')
    return resolved


def default_storage_paths(steam_folder, game_root, acf_file, apps_dir):
    env_storage = os.environ.get('ARKPATCH_STORAGE', '').strip()
    active_file = base / APP_ID / 'active.json'
    if env_storage:
        chosen = validate_storage_choice(env_storage, steam_folder, apps_dir, (acf_file.parent, game_root))
        source = 'env'
        d_dir = chosen / 'UniversalPreview' / APP_ID
        b_dir = chosen / 'UniversalPreview' / 'Backups' / APP_ID
    elif os.path.lexists(storage_file):
        chosen = validate_storage_choice(read_storage_root(storage_file), steam_folder, apps_dir, (acf_file.parent, game_root))
        source = 'config'
        d_dir = chosen / 'UniversalPreview' / APP_ID
        b_dir = chosen / 'UniversalPreview' / 'Backups' / APP_ID
    elif has_unfinished_active(active_file):
        source = 'legacy'
        d_dir = base / APP_ID
        b_dir = base / 'Backups' / APP_ID
        try:
            active = json.loads(active_file.read_bytes())
            if isinstance(active, dict):
                if isinstance(active.get('cache'), str) and active['cache']:
                    d_dir = Path(active['cache'])
                if isinstance(active.get('backups'), str) and active['backups']:
                    b_dir = Path(active['backups'])
        except (OSError, ValueError):
            pass
        chosen = d_dir
    else:
        chosen = base
        source = 'default'
        d_dir = base / APP_ID
        b_dir = base / 'Backups' / APP_ID
        if (game_root is not None
                and game_root.anchor.upper() != base.anchor.upper()
                and ctypes.windll.kernel32.GetDriveTypeW(game_root.anchor) == 3):
            candidate = Path(game_root.anchor) / 'ArkPatchData'
            try:
                resolved = validate_storage_choice(candidate, steam_folder, apps_dir, (acf_file.parent, game_root))
                chosen = resolved
                source = 'auto'
                d_dir = resolved / 'UniversalPreview' / APP_ID
                b_dir = resolved / 'UniversalPreview' / 'Backups' / APP_ID
            except PathIssue:
                pass
    if os.environ.get('ARKPATCH_BACKUPS'):
        b_dir = Path(os.environ['ARKPATCH_BACKUPS']) / 'UniversalPreview' / APP_ID
    return chosen, source, d_dir, b_dir


def resolve_paths(client, data, backup):
    steam = local_folder(client, 'steam')
    client_apps = local_folder(steam / 'steamapps', 'library', create_later=True)
    try:
        installation = find_game(steam, diagnose=True)
    except (OSError, UnicodeError) as exc:
        raise PathIssue('library', 'unavailable') from exc
    # The game alone may be redirected. The ACF stays in the original library.
    acf = installation.parents[1] / f'appmanifest_{APP_ID}.acf'
    root = local_folder(installation, 'game')
    home = local_folder(data, 'cache', create_later=True)
    backups = local_folder(backup, 'backup', create_later=True)
    if root == root.parent or steam.is_relative_to(root) or acf.is_relative_to(root):
        raise PathIssue('game', 'unsafe')
    if APP_ID==ARK and root != installation and not (root / 'ShooterGame').is_dir():
        raise PathIssue('game', 'missing')
    if root!=installation and (root in (acf.parent/'common',client_apps/'common') or root.is_relative_to(steam/'appcache')):
        raise PathIssue('game','unsafe')
    for role, folder in [('cache', home), ('backup', backups)]:
        if any(folder.is_relative_to(base_dir) or base_dir.is_relative_to(folder) for base_dir in (acf.parent, root, client_apps, steam)):
            raise PathIssue(role, 'overlap')
    return steam, installation, root, acf, home, backups, client_apps

def validate_paths():
    if path_error:
        raise path_error
    current = resolve_paths(client_path(), data_dir, backup_dir)
    for role, before, after in zip(('steam','library','game','record','cache','backup','library'), paths, current, strict=True):
        if before != after:
            raise PathIssue(role, 'changed')
    if not (steam / 'steam.exe').is_file():
        raise PathIssue('steam', 'missing')
    try:
        row=entry(acf)
        if not row or row[0]!=APP_ID or row[1]!=current[1]:
            raise PathIssue('record', 'unsafe')
    except (OSError, UnicodeError) as exc:
        raise PathIssue('record', 'unavailable') from exc


def configured():
    global job_cache_root
    job_cache_root = home
    if not os.path.lexists(settings):
        return home / "no-project", backups / "no-project", ""
    try:
        if settings.resolve(strict=True) != settings or settings.stat().st_nlink != 1:
            raise PathIssue('cache','unsafe')
        s = json.loads(settings.read_bytes())
    except (OSError, ValueError) as exc:
        raise PathIssue('cache','unavailable') from exc
    if (not isinstance(s, dict) or not isinstance(s.get('job'), str) or not isinstance(s.get('hash'), str)
            or not re.fullmatch(r"[0-9]+-[0-9]+(?:-r[1-9][0-9]{0,5})?", s['job']) or not re.fullmatch("[0-9a-f]{64}", s['hash'])):
        raise PathIssue('cache', 'unsafe')
    if s.get('appid')!=APP_ID:raise PathIssue('cache','changed')
    if not isinstance(s.get('game'), str) or Path(s['game']) != root:
        raise PathIssue('game', 'changed')
    if not isinstance(s.get('backups'), str) or not s['backups']:
        raise PathIssue('backup', 'unsafe')
    recorded_backups = Path(s['backups'])
    if 'cache' in s:
        if not isinstance(s.get('cache'), str) or not s['cache']:
            raise PathIssue('cache', 'unsafe')
        recorded_cache = Path(s['cache'])
    else:
        recorded_cache = home if recorded_backups == backups else (base / APP_ID)
    if 'record' in s and (not isinstance(s['record'], str) or Path(s['record']) != acf):
        raise PathIssue('record', 'changed')
    if record_status(s, APP_ID) == 'blocked':
        if recorded_backups != backups:
            raise PathIssue('backup', 'changed')
        if recorded_cache != home:
            raise PathIssue('cache', 'changed')
    work = recorded_cache / s['job']
    recovery = recorded_backups / ('Patch-' + s['job']) / 'recovery'
    for role, folder in [('cache', work), ('backup', recovery)]:
        if local_folder(folder, role, create_later=True) != folder:
            raise PathIssue(role, 'unsafe')
    job_cache_root = recorded_cache
    return work, recovery, s['hash']


# Catalog discovery must also work when the default game is not installed.
steam=client_path()
client_apps=steam/'steamapps'
settings=base/APP_ID/'active.json'
path_error=None
paths=None
try:
    _steam_init=local_folder(steam,'steam')
    _apps_init=local_folder(_steam_init/'steamapps','library',create_later=True)
    try:
        _inst_init=find_game(_steam_init,diagnose=True)
    except (OSError,UnicodeError) as exc:
        raise PathIssue('library','unavailable') from exc
    _acf_init=_inst_init.parents[1]/f'appmanifest_{APP_ID}.acf'
    _root_init=local_folder(_inst_init,'game')
    storage_root,storage_source,data_dir,backup_dir=default_storage_paths(_steam_init,_root_init,_acf_init,_apps_init)
    paths=resolve_paths(steam,data_dir,backup_dir)
    steam,installation,root,acf,home,backups,client_apps=paths
    job_cache_root=home
    workspace,vault,index_hash=configured()
except PathIssue as exc:
    path_error=exc
    installation=None
    home,backups=data_dir,backup_dir
    job_cache_root=home
    root=client_apps/'common'/('missing-'+APP_ID)
    acf=client_apps/f'appmanifest_{APP_ID}.acf'
    workspace,vault,index_hash=home/'invalid',backups/'invalid',''
cache=workspace/'patch-cache'
