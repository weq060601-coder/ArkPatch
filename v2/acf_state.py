"""Parsing and readiness checks independent of settings and the selected game."""
import re
import time


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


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

ACTIVE_STEAM_FLAGS = (
    64 |        # AppRunning
    256 |       # UpdateRunning
    2048 |      # Uninstalling
    4096 |      # BackupRunning
    65536 |     # Reconfiguring
    131072 |    # Validating
    262144 |    # AddingFiles
    524288 |    # Preallocating
    1048576 |   # Downloading
    2097152 |   # Staging
    4194304 |   # Committing
    8388608     # UpdateStopping
)

def idle_update_flags(flags):
    return isinstance(flags, str) and flags.isdigit() and (int(flags) & 2 == 2) and not (int(flags) & ACTIVE_STEAM_FLAGS)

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


def read_steady_acf(path):
    # Steam briefly sets UpdateStopping after the player presses pause.
    for attempt in range(4):
        raw = path.read_bytes()
        try:
            flags = acf_fields(raw)['appstate'].get('stateflags', '')
        except (RuntimeError, ValueError):
            break
        if not (isinstance(flags, str) and flags.isdecimal() and int(flags) & 8388608) or attempt == 3:
            break
        time.sleep(.5)
    return raw


def no_staging(tree, *, completed=False):
    app = tree['appstate']
    installed = app.get('installeddepots', {})
    for group in (app, tree):
        staged = group.get('stageddepots', {})
        mounted = group.get('mounteddepots', {})
        if staged != {} or not isinstance(mounted, dict) or not isinstance(installed, dict):
            return False
        for depot, manifest in mounted.items():
            row = installed.get(depot)
            if not isinstance(row, dict) or not isinstance(manifest, str) or row.get('manifest') != manifest:
                return False
    if app.get('stagingsize', '0') != '0':
        return False
    for counter, total in [('bytesdownloaded', 'bytestodownload'), ('bytesstaged', 'bytestostage')]:
        expected = app.get(total, '0') if completed else '0'
        if not isinstance(expected, str) or not expected.isdecimal() or app.get(counter) != expected:
            return False
    return True
