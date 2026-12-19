"""No real Steam or games. Exercise the desktop contract down to durable writes."""
import hashlib
import os
import unittest
from unittest.mock import Mock, patch

import apply_start
import bridge as ui
import events
import offline_engine as eng
import preflight
import project
import repair
import steam_blocks as dl
import steam_manifest
import test_offline
import test_v2
import verify_build


class RepairTests(unittest.TestCase):
    fixture=test_v2.Tests.fixture

    def setup_job(self,m,arr):
        self.meta=m
        self.names=list(arr)
        self.arr=arr
        self.requests=[]
        self.payload={eng.digest(b):b for versions in arr.values() for blocks in versions for b in blocks}
        self.marker=eng.vault/'write'/'transaction.json'
        (eng.workspace/'old-verified.json').unlink()
        def send(args,**kw):
            for i in range(5,len(args),4):
                cmd,game,dep,h=args[i:i+4]
                self.assertEqual((cmd,game),('+download_chunk','2399830'))
                self.requests.append((int(dep),h))
                (dl.out/f'{game}_{dep}_{h}.chunk').write_bytes(self.payload[h])
        for obj,name,value in [(ui,'open_project',Mock(return_value=(eng.workspace,eng.vault))),
                               (ui,'parts',Mock(return_value=m)),(steam_manifest,'parts',Mock(return_value=m)),
                               (ui,'require_safe',Mock()),(ui,'quiet',Mock()),(ui,'emit',Mock()),
                               (ui.cfg,'validate_paths',Mock()),(apply_start,'safe_exit',Mock()),(apply_start,'quiet',Mock()),
                               (dl.subprocess,'run',send),(dl.subprocess,'Popen',Mock())]:
            self.stack.enter_context(patch.object(obj,name,value))
        clock=Mock()
        clock.monotonic.side_effect=iter(range(0,1000000,25))
        self.stack.enter_context(patch.object(dl,'time',clock))

    def corrupt(self,file,index):
        name=self.names[file]
        blocks=self.arr[name][0]
        offset=sum(map(len,blocks[:index]))
        data=b'!'*len(blocks[index])
        with (eng.root/name).open('r+b') as f:
            f.seek(offset)
            f.write(data)
        return blocks[index]

    def offer(self,*,retry=False):
        if retry:ui.execute('scan','111-222')
        else:ui.worker('111-222')
        self.assertEqual(ui.emit.call_args.args[0],'repairPlan')
        self.assertFalse(self.marker.exists())
        self.assertEqual(ui.status()['mode'],'repair')
        self.quote=ui.emit.call_args.kwargs
        return self.quote['approval']

    def check_files(self,new):
        for name,versions in self.arr.items():
            self.assertEqual((eng.root/name).read_bytes(),b''.join(versions[new]))

    def test_multiple_files_unchanged_block_missing_reverse_and_rollback(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            a=self.corrupt(0,3)
            b=self.corrupt(0,9)
            old=self.corrupt(2,0)
            same=self.corrupt(2,30)  # target keeps the same bytes at this offset
            saved=eng.vault/'old-2399833'/(eng.digest(old)+'.bin')
            saved.unlink()
            cache=eng.cache/('2399831-'+eng.digest(b)+'.bin')
            cache.write_bytes(b)
            approval=self.offer()
            self.assertFalse(self.requests)
            self.assertFalse((eng.workspace/'old-verified.json').exists())
            self.assertEqual((self.quote['files'],self.quote['blocks'],self.quote['missing']),(2,4,3))
            self.assertEqual(self.quote['unpacked'],len(a)+len(old)+len(same))
            with patch.object(repair,'write_block',wraps=repair.write_block) as write:
                ui.execute('repair','111-222',approval)
                self.assertEqual(write.call_count,4)
            self.assertEqual(ui.emit.call_args.args[0],'completed')
            self.assertCountEqual(self.requests,[(2399831,eng.digest(a)),(2399833,eng.digest(old)),(2399833,eng.digest(same))])
            self.assertEqual(saved.read_bytes(),old)
            self.check_files(1)
            mapping=eng.state(next(repair.originals().glob('map-*.json')),{})
            self.assertEqual(len(mapping['blocks']),4)
            for name,off,n,key in mapping['blocks']:
                self.assertEqual(repair.original(key,n),b'!'*n)
            ui.execute('clean','222')
            self.assertFalse(list(eng.cache.glob('*.bin')))
            self.assertTrue(list(repair.originals().glob('*.bin')))
            eng.run(True)
            self.check_files(0)
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_torn_block_then_interruption_in_patch_then_offline_resume(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            self.corrupt(0,2)
            self.corrupt(0,7)
            approval=self.offer()
            write=repair.write_block
            count=0
            def interrupt(f,offset,data):
                nonlocal count
                count+=1
                if count==2:
                    write(f,offset,data[:120])
                    raise InterruptedError()
                write(f,offset,data)
            with patch.object(repair,'write_block',interrupt),self.assertRaises(InterruptedError):
                ui.execute('repair','111-222',approval)
            self.assertEqual(eng.acf.read_bytes(),acf)
            self.assertEqual(ui.status()['mode'],'resume')
            self.assertEqual(eng.state(self.marker,{})['repairing'],[self.names[0],7])
            with (patch.object(repair,'write_block',wraps=write) as resumed,
                  patch.object(eng,'patch_one',side_effect=InterruptedError),self.assertRaises(InterruptedError)):
                ui.worker('111-222')
            self.assertEqual(resumed.call_count,1)
            self.assertEqual(eng.acf.read_bytes(),acf)
            self.check_files(0)
            with patch.object(repair,'write_block',side_effect=AssertionError('already repaired')):
                ui.worker('111-222')
            self.check_files(1)
            self.assertEqual(len(self.requests),2)
        self.fixture(run)

    def test_reuse_saved_reverse_while_offline(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            self.corrupt(2,0)
            with patch.object(ui,'proc',return_value=False):
                approval=self.offer()
                self.assertEqual(self.quote['missing'],0)
                ui.execute('repair','111-222',approval)
            self.assertFalse(self.requests)
            self.check_files(1)
        self.fixture(run)

    def test_wrong_steam_bytes_no_game_changes_and_retry(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            a=self.corrupt(0,0)
            b=self.corrupt(0,1)
            path=eng.root/self.names[0]
            bad=path.read_bytes()
            approval=self.offer()
            self.payload[eng.digest(b)]=b'?'*len(b)
            with self.assertRaisesRegex(RuntimeError,'Steam 未能提供'):
                ui.execute('repair','111-222',approval)
            self.assertFalse(self.marker.exists())
            self.assertEqual(eng.acf.read_bytes(),acf)
            self.assertEqual(path.read_bytes(),bad)
            self.assertEqual(self.requests.count((2399831,eng.digest(a))),1)
            self.assertEqual(self.requests.count((2399831,eng.digest(b))),4)
            # The Steam-owned invalid output must not be silently deleted.
            for f in dl.out.glob('*.chunk'):f.unlink()
            self.payload[eng.digest(b)]=b
            approval=self.offer(retry=True)
            self.assertEqual(self.quote['missing'],1)
            ui.execute('repair','111-222',approval)
            self.check_files(1)
        self.fixture(run)

    def test_reject_unapproved_and_stale_or_redirected_inputs(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            data=self.corrupt(0,0)
            approval=self.offer()
            with self.assertRaisesRegex(RuntimeError,'重新扫描'):
                ui.execute('repair','111-222','0'*64)
            with patch.object(ui,'parts',return_value=dict(m,target='333')),self.assertRaises(RuntimeError):
                ui.execute('repair','111-222',approval)
            with patch.object(repair.shutil,'disk_usage',return_value=Mock(free=100)),self.assertRaisesRegex(RuntimeError,'空间不足'):
                ui.execute('repair','111-222',approval)
            cache=eng.cache/('2399831-'+eng.digest(data)+'.bin')
            other=self.path/'unrelated'
            other.write_bytes(data)
            os.link(other,cache)
            with self.assertRaisesRegex(RuntimeError,'路径异常'):ui.execute('repair','111-222',approval)
            cache.unlink()
            self.corrupt(0,1)
            with self.assertRaisesRegex(RuntimeError,'文件有变化'):ui.execute('repair','111-222',approval)
            self.assertFalse(self.requests)
            self.assertEqual(other.read_bytes(),data)
            self.assertFalse(self.marker.exists())
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_hidden_change_and_simulated_pause_never_write(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            self.corrupt(0,0)
            approval=self.offer()
            with patch.object(ui,'checkpoint',side_effect=events.Paused()),self.assertRaises(events.Paused):
                ui.execute('repair','111-222',approval)
            self.assertFalse(self.requests)
            path=eng.root/self.names[0]
            info=path.stat()
            self.corrupt(0,1)
            os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns))
            before=path.read_bytes()
            with self.assertRaisesRegex(RuntimeError,'整文件摘要'):
                ui.execute('repair','111-222',approval)
            self.assertFalse(self.marker.exists())
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_interrupted_plan_and_original_backup_are_verified(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            self.corrupt(0,0)
            approval=self.offer()
            with patch.object(repair,'write_block',side_effect=InterruptedError),self.assertRaises(InterruptedError):
                ui.execute('repair','111-222',approval)
            cert=eng.workspace/'old-verified.json'
            data=eng.state(cert,{})
            eng.statefile(cert,dict(data,bad={}))
            with self.assertRaisesRegex(RuntimeError,'修复记录'):ui.worker('111-222')
            eng.statefile(cert,data)
            next(repair.originals().glob('*.bin')).write_bytes(b'tampered')
            with self.assertRaisesRegex(RuntimeError,'原始数据'):ui.worker('111-222')
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_prepare_skips_modified_reverse_and_restores_it_before_commit(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            data=self.corrupt(2,0)
            path=eng.vault/'old-2399833'/(eng.digest(data)+'.bin')
            path.unlink()
            plans=[preflight.load(r) for r in m['files']]
            job=dict(m,files=[])
            client=self.path/'client'
            depot=client/'depotcache'
            depot.mkdir(parents=True)
            for record in job['depots']:
                for k in ('oldId','newId'):
                    (depot/f"{record['depot']}_{record[k]}.manifest").write_bytes(b'test')
            store=self.path/'new-vault'
            with (patch.object(project,'open_project',return_value=(eng.workspace,store)),
                  patch.object(project,'steam',client),patch.object(project,'settings',ui.cfg.settings),
                  patch.object(project,'generate',return_value=plans)):
                project.prepare(job)
            self.assertTrue(job['pendingRecovery'])
            self.assertFalse((store/path.relative_to(eng.vault)).exists())
            version=hashlib.sha256((store/'index.json').read_bytes()).hexdigest()
            for mod in (eng,ui.cfg,apply_start,preflight,verify_build):
                self.stack.enter_context(patch.object(mod,'vault',store))
                self.stack.enter_context(patch.object(mod,'index_hash',version))
            approval=self.offer()
            self.assertEqual(self.quote['missing'],1)
            ui.execute('repair','111-222',approval)
            self.check_files(1)
            eng.run(True)
            self.check_files(0)
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_approval_is_bound_to_on_disk_certificate(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            self.corrupt(0,0)
            approval=self.offer()
            cert=eng.workspace/'old-verified.json'
            def tamper():
                scan=eng.state(cert,{})
                scan.pop('bad')
                eng.statefile(cert,scan)
            with patch.object(ui,'fetch',side_effect=tamper),self.assertRaisesRegex(RuntimeError,'修复记录'):
                ui.execute('repair','111-222',approval)
            self.assertFalse(self.marker.exists())
            self.assertEqual(eng.acf.read_bytes(),acf)
        self.fixture(run)

    def test_duplicate_hash_and_invalid_record(self):
        def run(m,arr,acf):
            self.setup_job(m,arr)
            self.corrupt(0,0)
            plan=preflight.load(m['files'][0])
            scan=verify_build.verify(scan=True)
            p=plan['old']['chunks']
            p[1][1:]=p[0][1:]
            p[2][0]=p[1][0]+p[1][1]
            p[2][1]=p[3][0]-p[2][0]
            scan['bad'][self.names[0]].append([1,'a'*64])
            with patch.object(repair,'load',return_value=plan):
                quote,needed=repair.estimate(m,scan)
                self.assertEqual((quote['blocks'],len(needed)),(2,1))
                p[0][0]=-1
                with self.assertRaisesRegex(RuntimeError,'清单无效'):repair.estimate(m,scan)
            self.assertFalse(self.requests)
        self.fixture(run)


if __name__=='__main__':unittest.main(verbosity=2)
