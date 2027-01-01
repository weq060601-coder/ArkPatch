"""Resolve the local Steam installation. No account or login data is needed."""
import ctypes
import hashlib
from acf_state import _tokens, branch_state, acf_fields, no_staging
import json
import os
import re
import winreg
from pathlib import Path

APP_ID = "2399830"
GAME = "ARK Survival Ascended"
LABELS = {'game': '方舟安装目录', 'library': 'Steam 游戏库', 'steam': 'Steam 客户端目录',
          'cache': '补丁缓存目录', 'backup': '存档备份目录', 'record': 'Steam 安装记录'}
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


def find_game(client, *, diagnose=False):
    """Return the unique local library containing ARK. Refuse ambiguous installs."""
    libraries = {client}
    folders = client / "steamapps" / "libraryfolders.vdf"
    if folders.is_file():
        for value in re.findall(r'(?im)^\s*"path"\s+"([^"]+)"', folders.read_text(encoding="utf-8-sig")):
            path = Path(value.replace("\\\\", "\\"))
            if re.fullmatch(r"[a-zA-Z]:", path.drive) and path.is_absolute():
                libraries.add(path)
    candidates = set()
    for directory in libraries:
        apps = directory / 'steamapps'
        if (apps / f'appmanifest_{APP_ID}.acf').is_file():
            candidates.add(local_folder(apps, 'library'))
    # Keep imports usable for the isolated tests on machines without Steam.
    if len(candidates) != 1:
        if diagnose:
            raise PathIssue('library', 'ambiguous' if candidates else 'missing')
        return None
    return candidates.pop() / "common" / GAME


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
    if root != installation and not (root / 'ShooterGame').is_dir():
        raise PathIssue('game', 'missing')
    for role, folder in [('cache', home), ('backup', backups)]:
        if any(folder.is_relative_to(base) or base.is_relative_to(folder) for base in (acf.parent, root, client_apps, steam)):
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
        if (acf.resolve(strict=True) != acf or acf.stat().st_nlink != 1 or
                not re.search(r'(?i)"installdir"\s+"ARK Survival Ascended"', acf.read_text(encoding='utf-8-sig'))):
            raise PathIssue('record', 'unsafe')
    except (OSError, UnicodeError) as exc:
        raise PathIssue('record', 'unavailable') from exc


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
    peer_root = control_dir / 'UniversalPreview'
    try:
        if (not os.path.lexists(peer_root) or peer_root.is_symlink()
                or peer_root.is_junction() or not peer_root.is_dir()):
            return None
        for file in sorted(peer_root.glob('[0-9]*/active.json')):
            app = file.parent.name
            if not app.isdecimal():
                continue
            found = inspect_active_file(file, 'universal', app)
            if found:
                return found
    except OSError:
        return dict(edition='universal', app='', job='', phase='invalid', backups='')
    return None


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
        return record_status(json.loads(record_bytes(active_file)), APP_ID)
    except (OSError, ValueError, RuntimeError):
        return 'blocked'


def has_unfinished_active(active_file):
    return active_status(active_file) == 'blocked'


def archive_superseded():
    # Called under both locks. Keep the original pointer, backup and cache.
    for active_file in (settings,):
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


def validate_storage_choice(chosen, steam_folder, game_root, acf_file, apps_dir):
    target = normalize_storage_target(chosen)
    resolved = local_folder(target, 'cache', create_later=True)
    cache_sub = local_folder(resolved / 'Cache', 'cache', create_later=True)
    backup_sub = local_folder(resolved / 'Backups', 'backup', create_later=True)
    forbidden = (acf_file.parent, game_root, apps_dir, steam_folder)
    for role, folder in (('cache', resolved), ('cache', cache_sub), ('backup', backup_sub)):
        if _overlaps_any(folder, forbidden):
            raise PathIssue(role, 'overlap')
    return resolved


def default_storage_paths(steam_folder, game_root, acf_file, apps_dir):
    env_storage = os.environ.get('ARKPATCH_STORAGE', '').strip()
    if env_storage:
        chosen = validate_storage_choice(env_storage, steam_folder, game_root, acf_file, apps_dir)
        source = 'env'
        d_dir, b_dir = chosen / 'Cache', chosen / 'Backups'
    elif os.path.lexists(storage_file):
        chosen = validate_storage_choice(read_storage_root(storage_file), steam_folder, game_root, acf_file, apps_dir)
        source = 'config'
        d_dir, b_dir = chosen / 'Cache', chosen / 'Backups'
    elif has_unfinished_active(control_dir / 'active.json'):
        source = 'legacy'
        d_dir, b_dir = control_dir, control_dir / 'Backups'
        try:
            active = json.loads((control_dir / 'active.json').read_bytes())
            if isinstance(active, dict):
                if isinstance(active.get('cache'), str) and active['cache']:
                    d_dir = Path(active['cache'])
                if isinstance(active.get('backups'), str) and active['backups']:
                    b_dir = Path(active['backups'])
        except (OSError, ValueError):
            pass
        chosen = d_dir
    else:
        chosen = control_dir
        source = 'default'
        d_dir, b_dir = control_dir, control_dir / 'Backups'
        if (game_root is not None
                and game_root.anchor.upper() != control_dir.anchor.upper()
                and ctypes.windll.kernel32.GetDriveTypeW(game_root.anchor) == 3):
            candidate = Path(game_root.anchor) / 'ArkPatchData'
            try:
                resolved = validate_storage_choice(candidate, steam_folder, game_root, acf_file, apps_dir)
                chosen = resolved
                source = 'auto'
                d_dir, b_dir = resolved / 'Cache', resolved / 'Backups'
            except PathIssue:
                pass
    if os.environ.get('ARKPATCH_BACKUPS'):
        b_dir = Path(os.environ['ARKPATCH_BACKUPS'])
    return chosen, source, d_dir, b_dir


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
        recorded_cache = home if recorded_backups == backups else control_dir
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


control_dir = Path(os.environ['LOCALAPPDATA']) / 'ArkPatch'
storage_file = control_dir / 'storage.json'
settings = control_dir / 'active.json'
storage_root = control_dir
storage_source = 'default'
data_dir = control_dir
backup_dir = Path(os.environ.get('ARKPATCH_BACKUPS') or control_dir / 'Backups')
job_cache_root = data_dir
path_error = None
try:
    _steam_init = local_folder(client_path(), 'steam')
    _apps_init = local_folder(_steam_init / 'steamapps', 'library', create_later=True)
    try:
        _inst_init = find_game(_steam_init, diagnose=True)
    except (OSError, UnicodeError) as exc:
        raise PathIssue('library', 'unavailable') from exc
    _acf_init = _inst_init.parents[1] / f'appmanifest_{APP_ID}.acf'
    _root_init = local_folder(_inst_init, 'game')
    storage_root, storage_source, data_dir, backup_dir = default_storage_paths(_steam_init, _root_init, _acf_init, _apps_init)
    paths = resolve_paths(client_path(), data_dir, backup_dir)
    steam, installation, root, acf, home, backups, client_apps = paths
    job_cache_root = home
    workspace, vault, index_hash = configured()
except PathIssue as exc:
    # Keep imports usable without Steam. The bridge reports the failure before any command.
    path_error = exc
    installation = None
    steam = home = root = backups = workspace = vault = client_apps = Path(os.devnull)
    acf = Path(os.devnull)
    index_hash = ''
cache = workspace / "patch-cache"
