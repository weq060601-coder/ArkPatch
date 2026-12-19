"""Regression tests for the two reported v2.1.2 workflows."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import apply_start as starter
import bridge as ui
import project as pj
from verify_build import VerificationError


class IncidentTests(unittest.TestCase):
    def test_old_hash_failure_requires_a_new_plan(self):
        row={'name':r'ShooterGame\Content\chunk0-Windows.ucas'}
        result=ui.classify(dict(flags=550,build='111',target='222',result='0',latest='222',touched=False),
                           True,False,dict(job='111-222',code='hash',name=row['name']))
        self.assertEqual(result[0],'available')
        self.assertIn('chunk0-Windows.ucas',result[2])
        self.assertIn('重新计算',result[1])

    def test_verification_error_keeps_relative_diagnostic(self):
        error=VerificationError('hash',r'ShooterGame\Content\chunk0-Windows.ucas','a'*40,'b'*40)
        self.assertIn('chunk0-Windows.ucas',str(error))
        self.assertNotIn('H:',str(error))
        self.assertEqual((error.code,error.expected,error.actual),('hash','a'*40,'b'*40))

    def test_failed_plan_is_archived_but_download_cache_remains(self):
        with tempfile.TemporaryDirectory(prefix='ark-failed-') as tmp:
            root=Path(tmp)
            work=root/'work';vault=root/'vault';cache=work/'patch-cache'
            cache.mkdir(parents=True);vault.mkdir()
            (work/'verify-error.json').write_text('{}')
            (work/'old-verified.json').write_text('{}')
            (vault/'index.json').write_text('{}')
            (vault/'plan-0.json').write_text('{}')
            (vault/'old-2399831').mkdir()
            (cache/'block.bin').write_bytes(b'keep')
            pj.quarantine_failed(work,vault)
            self.assertTrue((cache/'block.bin').is_file())
            self.assertFalse((work/'verify-error.json').exists())
            self.assertFalse((vault/'index.json').exists())
            archives=list(work.glob('failed-*'))+list(vault.glob('failed-*'))
            self.assertEqual(len(archives),2)
            self.assertTrue(any((a/'verify-error.json').is_file() for a in archives))
            self.assertTrue(any((a/'index.json').is_file() for a in archives))

    def test_wait_for_steam_exit_continues_after_user_closes_client(self):
        calls=[]
        with patch.object(starter,'proc',side_effect=[True,True,False]), \
             patch.object(starter,'quiet',side_effect=lambda: calls.append('quiet')), \
             patch.object(starter.events,'progress',side_effect=lambda *a,**k:calls.append((a,k))), \
             patch.object(starter.time,'sleep',side_effect=lambda _:None):
            starter.wait_for_steam_exit(timeout=3)
        self.assertEqual(calls[-1],'quiet')
        self.assertTrue(any(isinstance(x,tuple) and x[0][0]=='退出 Steam' for x in calls))

    def test_wait_for_steam_exit_has_a_clear_timeout(self):
        with patch.object(starter,'proc',return_value=True), \
             patch.object(starter.time,'monotonic',side_effect=[0,4]), \
             patch.object(starter.events,'progress'), \
             self.assertRaisesRegex(RuntimeError,'Steam 仍在运行'):
            starter.wait_for_steam_exit(timeout=3)


if __name__=='__main__':unittest.main(verbosity=2)
