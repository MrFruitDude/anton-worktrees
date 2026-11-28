"""Compatibility checks for the user-level Git adapter and repository registry."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import installation
import strata

HERE=Path(__file__).resolve().parent

class DispatchTest(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup);self.base=Path(td.name)
        self.bin=self.base/'bin';self.bin.mkdir()
        subprocess.run(['cc','-O2',HERE/'git-dispatch.c','-o',self.bin/'git'],check=True)
        (self.bin/'strata.py').symlink_to(HERE/'strata.py')
        self.git=shutil.which('git')
        self.env=dict(os.environ,PATH=str(self.bin)+':'+os.environ['PATH'],STRATA_HOME=str(self.base/'state'))
        self.repo=self.base/'repo'
        self.call('init','-q',self.repo)
        (self.repo/'a').write_text('sample')
        self.call('-C',self.repo,'add','a')
        self.call('-C',self.repo,'-c','user.name=Test','-c','user.email=t@example.invalid','commit','-qm','first')
    def call(self,*args,check=True):
        return subprocess.run(['git',*args],capture_output=True,env=self.env,check=check)
    def test_stock_argv_and_errors(self):
        subprocess.run([HERE/'strata.py','register',self.repo],env=self.env,stdout=subprocess.DEVNULL,check=True)
        for args in [('-C',self.base/'missing','-C',self.repo,'worktree','add','--detach',self.base/'x','HEAD'),
                     ('-C',self.repo,'-c','checkout.workers=bogus','worktree','add','--detach',self.base/'x','HEAD'),
                     ('-C',self.repo,'worktree','add','-h'),('-C',self.repo,'worktree','list','--porcelain')]:
            got=self.call(*args,check=False)
            expected=subprocess.run([self.git,*args],env=self.env,capture_output=True)
            self.assertEqual((got.returncode,got.stdout,got.stderr),(expected.returncode,expected.stdout,expected.stderr))
        self.assertFalse((self.base/'x').exists())
    def test_unrecognized_worktree_lifecycle(self):
        target=self.base/'branch tree';other=self.base/'moved'
        self.call('-C',self.repo,'worktree','add','-b','new','--',target)
        self.call('-C',self.repo,'worktree','lock','--reason','keep',target)
        self.call('-C',self.repo,'worktree','unlock',target)
        self.call('-C',self.repo,'worktree','move',target,other)
        self.assertEqual(self.call('-C',other,'status','--porcelain').stdout,b'')
        self.call('-C',self.repo,'worktree','remove',other)
        self.call('-C',self.repo,'worktree','prune')
    def test_two_installations_resolve_native_git(self):
        second=self.base/'b';second.mkdir();shutil.copy2(self.bin/'git',second/'git')
        alias=self.base/'alias';alias.symlink_to(self.bin,target_is_directory=True)
        env=dict(self.env,PATH=os.pathsep.join(map(str,(self.bin,second,alias,os.environ['PATH']))))
        out=subprocess.check_output(['git','--version'],env=env,timeout=3)
        self.assertEqual(out,subprocess.check_output([self.git,'--version']))
    def test_translated_output_routes_to_native_git(self):
        self.env.update(LC_ALL='en_US.UTF-8',LANGUAGE='en_US:fr')
        subprocess.run([HERE/'strata.py','register',self.repo],env=self.env,check=True,capture_output=True)
        target=self.base/'localized'
        args=('-C',self.repo,'worktree','add','--detach',target,'HEAD')
        expected=subprocess.run([self.git,*args],env=self.env,capture_output=True,check=True)
        self.call('-C',self.repo,'worktree','remove',target)
        got=self.call(*args)
        self.assertEqual((got.stdout,got.stderr),(expected.stdout,expected.stderr))
        # Locale fallback runs before the adapter can queue any seed request.
        self.assertFalse(list((self.base/'state').rglob('requested.json')))
    def test_shell_setup_is_reversible(self):
        home=self.base/'home';home.mkdir();p=home/'.bashrc';p.write_text('# existing\n')
        with patch.object(Path,'home',return_value=home),patch.dict(os.environ,SHELL='/bin/bash'):
            for _ in range(2):installation.shell_setup(self.base,True)
            self.assertEqual(p.read_text().count('# strata-worktrees user PATH'),1)
            installation.shell_setup(self.base,False)
            self.assertEqual(p.read_text(),'# existing\n')
