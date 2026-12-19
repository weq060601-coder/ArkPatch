from offline_engine import *
import winreg
from steam_blocks import steam,proc,steam_io
def safe_exit():
    if not proc():return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Valve\Steam') as key:
        check(int(winreg.QueryValueEx(key,'RunningAppID')[0])==0,'A Steam game is running')
    ensure_closed(False)
    print('Requesting normal Steam shutdown',flush=True)
    command=subprocess.Popen([str(steam/'steam.exe'),'-shutdown'],cwd=steam,**steam_io())
    for i in range(55):
        time.sleep(1)
        if not proc():
            time.sleep(2)
            quiet();return
    raise RuntimeError('Steam did not exit. No force closing.')
def start():
    meta=audit()
    if (vault/'write'/'transaction.json').exists() and finish_interrupted_commit(meta):
        print('已恢复完整的版本记录。可手动启动 Steam。')
        return
    inspect_old(meta,acf.read_bytes())
    old=state(workspace/'old-verified.json',{})
    check(old.get('index')==index_hash and len(old['files'])==len(meta['files']),'precheck is incomplete')
    if not (vault/'write'/'transaction.json').exists():
        for row in meta['files']:
            name=row['name']
            check(statinfo(root/name)==old['files'][name],'file changed since verification: '+name)
    check(not list((acf.parent/'downloading'/APP_ID).glob('**/*')),'another download in progress')
    if not (vault/'write'/'transaction.json').exists():
        from steam_manifest import parts
        current=parts()
        def identity(m):
            return (m['appid'],m['game'],m['build'],m['target'],[(d['depot'],d['oldId'],d['newId'],d['oldSize']) for d in m['depots']])
        check(identity(meta)==identity(current),'Steam 的目标版本已变化，请重新检查')
    if (vault/'write'/'transaction.json').exists():quiet()
    else:
        events.progress('退出 Steam','不强制结束进程，请等待 Steam 退出',force=True)
        safe_exit()
    print('Steam closed. Checking local files and cached blocks.',flush=True)
    run()
    print('Starting Steam to check new build',flush=True)
    try:
        subprocess.Popen([str(steam/'steam.exe'),'-silent'],cwd=steam,**steam_io())
    except OSError:
        print('写入已完成，请手动打开 Steam。')
if __name__=='__main__':start()
