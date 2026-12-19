"""Windows junctions and the v2.1.1 branch reports, all in disposable fixtures."""
import _winapi
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import bridge as ui
import offline_engine as eng
import preflight as pf
import settings as cfg
import steam_manifest as sm
import version_index as vi


class Compatibility(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='ArkPatch 测试 ')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.steam = self.base/'Steam'
        self.apps = self.steam/'steamapps'
        self.common = self.apps/'common'
        self.common.mkdir(parents=True)
        (self.steam/'steam.exe').touch()
        self.game = self.common/cfg.GAME
        self.data = self.base/'User'/'ArkPatch'
        self.backup = self.data/'Backups'
        self.acf = self.apps/'appmanifest_2399830.acf'
        self.base_record = '''"appid" "2399830" "installdir" "ARK Survival Ascended"
        "StateFlags" "518" "buildid" "27411781" "TargetBuildID" "27485696"
        "BytesStaged" "0" "BytesDownloaded" "0" "SizeOnDisk" "80"
        "InstalledDepots" { "2399831" { "manifest" "101" "size" "80" } }'''
        self.acf.write_text(self.base_record)

    def link(self, source, target):
        target.mkdir(parents=True, exist_ok=True)
        _winapi.CreateJunction(str(target), str(source))
        self.assertTrue(source.is_junction())

    def resolve(self):
        return cfg.resolve_paths(self.steam, self.data, self.backup)

    def test_redirected_game_keeps_library_record(self):
        moved = self.base/'移动后的游戏'
        self.link(self.game, moved)
        (moved/'ShooterGame').mkdir()
        paths = self.resolve()
        self.assertEqual(paths[2:4], (moved, self.acf))
        self.assertFalse(self.data.exists())
        with (patch.multiple(cfg, paths=paths, path_error=None, steam=self.steam, acf=self.acf,
                             data_dir=self.data, backup_dir=self.backup),
              patch.object(cfg, 'client_path', return_value=self.steam)):
            cfg.validate_paths()
            self.game.rmdir()  # unlink this test junction only
            (self.game/'ShooterGame').mkdir(parents=True)
            with self.assertRaises(cfg.PathIssue) as err:cfg.validate_paths()
            self.assertEqual((err.exception.role, err.exception.reason),('game','changed'))

    def test_redirected_client_data_and_backups(self):
        self.game.mkdir()
        self.link(self.base/'client', self.steam)
        self.link(self.data.parent, self.base/'缓存位置')
        self.link(self.base/'saves', self.base/'备份位置')
        paths = cfg.resolve_paths(self.base/'client',self.data,self.base/'saves'/'new')
        self.assertEqual(paths[0],self.steam)
        self.assertEqual(paths[4:6],(self.base/'缓存位置'/'ArkPatch',self.base/'备份位置'/'new'))
        self.assertFalse(paths[4].exists())
        self.assertFalse(paths[5].exists())

    def test_same_library_alias_deduplicated(self):
        self.game.mkdir()
        alias = self.base/'alias'
        self.link(alias,self.steam)
        (self.apps/'libraryfolders.vdf').write_text('"path" "'+str(alias).replace('\\','\\\\')+'"',encoding='utf8')
        self.assertEqual(self.resolve()[2],self.game)

    def test_broken_and_overlapping_backups_blocked(self):
        self.game.mkdir()
        target = self.base/'gone'
        self.link(self.base/'redir',target)
        target.rmdir()
        self.backup = self.base/'redir'/'new'
        with self.assertRaises(cfg.PathIssue) as err:self.resolve()
        self.assertEqual(err.exception.role,'backup')
        self.link(self.base/'unsafe',self.game)
        self.backup = self.base/'unsafe'/'new'
        with self.assertRaises(cfg.PathIssue) as err:self.resolve()
        self.assertEqual((err.exception.role,err.exception.reason),('backup','overlap'))
        self.assertFalse((self.game/'new').exists())

    def test_game_file_redirection_still_refused(self):
        self.game.mkdir()
        self.link(self.game/'Engine',self.base/'private')
        with patch.object(pf,'root',self.game),self.assertRaises(RuntimeError):
            pf.game_file(r'Engine\test.bin')

    def test_existing_job_accepts_legacy_records_and_pins_new_acf(self):
        self.data.mkdir(parents=True)
        record = self.data/'active.json'
        job = dict(job='111-222',hash='a'*64,game=str(self.game),backups=str(self.backup))
        with patch.multiple(cfg,settings=record,root=self.game,acf=self.acf,home=self.data,backups=self.backup):
            record.write_text(json.dumps(job))
            self.assertEqual(cfg.configured()[0],self.data/'111-222')
            record.write_text(json.dumps(dict(job,record=str(self.base/'other.acf'))))
            with self.assertRaises(cfg.PathIssue) as err:cfg.configured()
            self.assertEqual(err.exception.role,'record')
            record.write_text(json.dumps(dict(job,record=str(self.acf))))
            self.link(self.data/'111-222',self.base/'wrong')
            with self.assertRaises(cfg.PathIssue) as err:cfg.configured()
            self.assertEqual(err.exception.role,'cache')

    def test_invalid_base_never_includes_private_path_in_message(self):
        for path,issue in [(Path('PRIVATE'),'relative'),(Path(r'\\PRIVATE\server\folder'),'remote'),
                           (self.base/'PRIVATE'/'CON','unsafe')]:
            with self.assertRaises(cfg.PathIssue) as err:cfg.local_folder(path,'backup',create_later=True)
            self.assertEqual(err.exception.reason,issue)
            self.assertNotIn('PRIVATE',str(err.exception))

    def test_public_branch_consistent_across_status_plan_and_write(self):
        versions = ('27485696',{2399831:'201'})
        with (patch.object(ui.cfg,'acf',self.acf),patch.object(sm,'acf',self.acf),
              patch.object(ui,'sources',return_value=('sharded',[])),
              patch.object(ui,'versions',return_value=versions),patch.object(vi,'versions',return_value=versions)):
            for extra,branch in [('', 'default'),('"BetaKey" ""','empty'),
                                 ('"BetaKey" "public"','public'),('"betakey" "PUBLIC"','public'),
                                 ('"BetaKey" "" "MountedConfig" { "BetaKey" "public" }','public'),
                                 ('"comment" "BetaKey" // "BetaKey" "test"\n','default')]:
                with self.subTest(extra=extra):
                    self.acf.write_text('"AppState" {'+self.base_record+' "UserConfig" { '+extra+' } }')
                    r = ui.raw_status()
                    self.assertEqual(r['branch'],branch)
                    self.assertEqual(ui.classify(r)[0],'available')
                    meta = sm.parts()
                    eng.inspect_old(meta,self.acf.read_bytes())
            for extra in ['"BetaKey" "test"','"BetaKey" "public" "MountedConfig" { "betakey" "test" }',
                          '"BETAkEY" "test" "BetaKey" ""','"BetaKey"','"BetaKey" "public',
                          '"BetaKey" { }','"BetaKey" " "','"BetaKey" "public" "bad" {']:
                with self.subTest(extra=extra):
                    self.acf.write_text(self.base_record+' '+extra)
                    self.assertEqual(ui.classify(ui.raw_status())[0],'branch')
                    with self.assertRaises(RuntimeError):sm.parts()
                    with self.assertRaises(RuntimeError):eng.inspect_old(meta,self.acf.read_bytes())
            self.acf.write_text(self.base_record.replace('27485696','27485697')+' "BetaKey" "public"')
            self.assertEqual(ui.classify(ui.raw_status())[0],'mismatch')
            with self.assertRaises(RuntimeError):sm.parts()

    def test_newacf_matches_fields_case_insensitively(self):
        meta = dict(
            build='27411781',
            target='27485696',
            depots=[dict(depot=2399831, oldId='101', newId='201', oldSize=80, newSize=90)],
        )
        raw = '''"AppState"
{
\t"appid"\t\t"2399830"
\t"StateFlags"\t\t"6"
\t"lastupdated"\t\t"1797440746"
\t"SizeOnDisk"\t\t"80"
\t"StagingSize"\t\t"0"
\t"buildid"\t\t"27411781"
\t"UpdateResult"\t\t"4"
\t"BytesToDownload"\t\t"100"
\t"BytesDownloaded"\t\t"0"
\t"BytesToStage"\t\t"200"
\t"BytesStaged"\t\t"0"
\t"TargetBuildID"\t\t"27485696"
\t"ScheduledAutoUpdate"\t\t"0"
\t"InstalledDepots"
\t{
\t\t"2399831"
\t\t{
\t\t\t"manifest"\t\t"101"
\t\t\t"size"\t\t"80"
\t\t}
\t}
}
'''.encode('utf-8')
        updated = eng.newacf(meta, raw).decode('utf-8')
        self.assertRegex(updated, r'"lastupdated"\t\t"(?!1797440746")\d+"')
        self.assertIn('"StateFlags"\t\t"4"', updated)
        self.assertIn('"buildid"\t\t"27485696"', updated)
        self.assertIn('"SizeOnDisk"\t\t"90"', updated)


if __name__=='__main__':unittest.main(verbosity=2)
