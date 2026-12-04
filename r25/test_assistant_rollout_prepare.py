"""Verify the finite planner against actual package emitters and retained files."""
from __future__ import annotations

import importlib.util
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import ai_runtime
import assistant_rollout_prepare as prepare
import core_release_guard as guard
from publisher_transaction import Release
from r25_storage import R25Storage


ROOT = Path(__file__).resolve().parents[1]
IDENTITY = {'repository': 'bailangguihun/auralink-deploy', 'ref': 'refs/heads/release',
            'commit': 'ab'*20, 'run_id': '1234567', 'run_attempt': '2'}


def emitter(name):
    path = ROOT/'scripts'/name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FormalInputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.owner = self.folder.stat().st_uid, self.folder.stat().st_gid

    def run_verify(self, path, archive, manifest, expected):
        archive_path = path/archive
        manifest_name = 'r25-controller-manifest.json' if archive=='r25-controller.zip' else 'manifest.json'
        manifest_path = path/manifest_name
        archive_path.chmod(0o600)
        manifest_path.chmod(0o600)
        reader = guard.read_file

        def read(path, *, expected=None, limit=1024*1024):
            return reader(path, owner=self.owner, expected=expected, limit=limit)

        class Runtime:
            def read(self, target, digest):
                return guard.strict_json(read(target, expected=digest))

        identity = dict(IDENTITY, archive_sha256=prepare.sha(archive_path.read_bytes()),
                        manifest_sha256=prepare.sha(manifest))
        with patch.object(guard, 'read_file', side_effect=read):
            result = prepare.approval_input(Runtime(), path, identity, archive, expected,
                                            controller_manifest=archive=='r25-controller.zip')
            with self.assertRaisesRegex(guard.Refused, 'illustration_formal_manifest'):
                prepare.approval_input(Runtime(), path, dict(identity, run_attempt='1'), archive, expected,
                                       controller_manifest=archive=='r25-controller.zip')
        return result

    def test_controller_inventory_and_source_match_the_formal_emitter(self):
        pack = emitter('package-r25-release.py')
        path = self.folder/'controller'
        pack.create(ROOT/'r25', path, *(IDENTITY[key] for key in prepare.REF_FIELDS))
        manifest = (path/pack.MANIFEST_NAME).read_bytes()
        result = self.run_verify(path, pack.ARCHIVE_NAME, manifest, sorted(prepare.CONTROLLER_FILES))
        self.assertEqual(result['assistant_rollout_prepare.py'], Path(prepare.__file__).read_bytes())

    def test_vmm_and_community_inventory_match_formal_emitter(self):
        for filename, archive, expected in (
                ('package-vmm-extension.py', 'vmm-extension.zip', prepare.VMM_FILES),
                ('package-community-extension.py', 'community-controller.zip', prepare.COMMUNITY_FILES)):
            with self.subTest(archive=archive):
                path = self.folder/filename
                path.mkdir()
                raw, manifest = emitter(filename).materialize(ROOT, IDENTITY)
                (path/archive).write_bytes(raw)
                (path/'manifest.json').write_bytes(manifest)
                files = self.run_verify(path, archive, manifest, expected)
                self.assertEqual(tuple(files), expected)


class RetainedWebRequest(unittest.TestCase):
    def test_scope_refuses_other_component_changes_before_reading_review(self):
        for extra in ({'migration_target': 'V019'}, {'retrieval_profile': 'tavily-v1'},
                      {'critic_preflight_request_sha256': '1'*64}, {'retain_web': 1}):
            with self.subTest(extra=extra):
                request = dict(schema=prepare.SUCCESSOR_REQUEST, deploy={}, vmm={}, community={}, core={},
                               web={}, review_evidence_sha256='2'*64, retain_web=True)
                request.update(extra)
                runtime = Mock()
                runtime.read.return_value = request
                with self.assertRaisesRegex(guard.Refused, 'illustration_retained_web_scope'):
                    prepare.prepare_successor(runtime, '3'*64)
                runtime.identity.assert_not_called()
                runtime.storage.assert_not_called()

    def test_explicit_retained_mode_requires_an_installed_successor_predecessor(self):
        runtime = Mock()
        request = dict(schema=prepare.SUCCESSOR_REQUEST, deploy={}, vmm={}, community={}, core={},
                       web={}, review_evidence_sha256='2'*64, retain_web=True)
        old = {'upgrade': {'core_followup': {'schema': guard.ASSISTANT_ILLUSTRATION_CORE_SCHEMA}}}
        runtime.read.side_effect = [request, old]
        runtime.identity.return_value = {'sha256': '4'*64}
        with patch.object(prepare, 'upgrade_lease', return_value=nullcontext()), \
             patch.object(prepare.assistant_backup, 'require_terminal'), \
             patch.object(guard, 'read_file', return_value=b'{}'), \
             patch.object(guard, 'load_assistant_rollout_approval') as approval:
            with self.assertRaisesRegex(guard.Refused, 'illustration_retained_web_predecessor'):
                prepare.prepare_successor(runtime, '3'*64)
        approval.assert_not_called()
        runtime.storage.assert_not_called()


class CriticSuccessorPreflight(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        owner = folder.stat()
        self.core_store = folder / 'core-publications'
        self.ai_incoming = folder / 'ai-release-incoming'
        for root in (self.core_store, self.ai_incoming):
            root.mkdir(mode=0o700)
        core_storage = R25Storage([str(self.core_store)], owner_uid=owner.st_uid, owner_gid=owner.st_gid)
        with patch.object(ai_runtime, 'CoreRuntime'):
            self.ai_runtime = ai_runtime.AIRuntime()
        self.ai_runtime.storage = R25Storage([str(self.ai_incoming)], owner_uid=owner.st_uid, owner_gid=owner.st_gid)
        self.core = Release('1'*40, '1'*64, '2'*64)
        self.ai = {'commit_sha': '2'*40, 'source_tree_sha256': '3'*64, 'record_sha256': '4'*64}
        self.candidate = {'commit': '3'*40, 'run_id': '123', 'run_attempt': '1',
                          'manifest_sha256': '5'*64, 'archive_sha256': '6'*64}
        self.request = {'schema': prepare.CRITIC_PREFLIGHT_REQUEST, 'candidate': self.candidate}
        self.guide = 'guide_service/main.py'
        self.critic = 'critic-service/app/assistant/execution.py'
        self.old_files = {name: {'path': name, 'bytes': 10, 'sha256': 'a'*64}
                          for name in (self.guide, self.critic)}
        self.manifest = {'schema': prepare.ai_release_candidate.ASSISTANT_SCHEMA, 'dependency_sha256': {},
                         'source_tree_sha256': '7'*64,
                         'files': [self.old_files[self.guide], dict(self.old_files[self.critic], sha256='b'*64)]}
        self.runtime = Mock()
        self.runtime.read.side_effect = core_storage.read_private_record
        self.runtime.current.return_value = self.core
        self.runtime.identity.return_value = {'sha256': 'c'*64}

    def inspect(self):
        manifest = json.dumps(self.manifest).encode()
        self.candidate['manifest_sha256'] = prepare.sha(manifest)
        request = json.dumps(self.request).encode()
        request_sha = prepare.sha(request)
        request_dir = self.core_store / 'assistant-critic-preflight-requests'
        request_dir.mkdir(mode=0o700)
        (request_dir / request_sha).mkdir(mode=0o700)
        request_path = request_dir / request_sha / 'request.json'
        request_path.write_bytes(request)
        request_path.chmod(0o600)
        incoming = self.ai_incoming / '-'.join(self.candidate[key] for key in ('commit', 'run_id', 'run_attempt'))
        incoming.mkdir(mode=0o700)
        manifest_path = incoming / prepare.ai_release_candidate.MANIFEST
        manifest_path.write_bytes(manifest)
        manifest_path.chmod(0o600)

        value = {'upgrade': {'core_followup': {'schema': guard.ASSISTANT_ILLUSTRATION_SUCCESSOR_SCHEMA,
                                                'ai_policy_sha256': 'd'*64, 'ai_configuration_sha256': 'e'*64}}}
        approval = {'operational': {'policy': {'after_sha256': 'f'*64}}}
        with patch.object(prepare, 'upgrade_lease', return_value=nullcontext()), \
                patch.object(guard, 'STORE', self.core_store), \
                patch.object(prepare.ai_publish, 'INCOMING', self.ai_incoming), \
                patch.object(prepare.ai_publish, 'AIRuntime', return_value=self.ai_runtime), \
                patch.object(guard, 'policy', return_value=value), \
                patch.object(guard, 'load_assistant_rollout_approval',
                             return_value=(approval, Path('0'*64), 'INSTALLED')), \
                patch.object(guard, 'verify_assistant_rollout_ai', return_value=self.ai), \
                patch.object(guard, 'private_record', side_effect=[{'dependency_sha256': {}}, {}]), \
                patch.object(guard, '_rollout_ai_inventory', return_value=self.old_files), \
                patch.object(guard, 'read_file', return_value=b'archive'), \
                patch.object(guard, 'frontend_digests', return_value={}), \
                patch.object(prepare.ai_release_candidate, 'verify', return_value=self.manifest):
            return prepare.inspect_critic_successor(self.runtime, request_sha)

    def test_exports_read_only_evidence_for_exact_critic_candidate(self):
        result = self.inspect()
        self.runtime.verify_current.assert_called_once_with(self.core)
        self.assertEqual(result['current_ai'], self.ai)
        self.assertEqual(result['candidate'], {**self.candidate, 'source_tree_sha256': '7'*64})
        self.assertEqual(result['changed_paths'], [self.critic])
        self.assertEqual(result['outcome'], 'CRITIC_SUCCESSOR_PREFLIGHT_VERIFIED_NOT_APPROVED')
        self.runtime.storage.assert_not_called()

    def test_refuses_guide_changes(self):
        self.manifest['files'][0] = dict(self.old_files[self.guide], sha256='c'*64)
        with self.assertRaisesRegex(guard.Refused, 'illustration_critic_preflight_source_only'):
            self.inspect()

    def test_refuses_dependency_changes(self):
        self.manifest['dependency_sha256'] = {'critic-service/requirements.txt': 'c'*64}
        with self.assertRaisesRegex(guard.Refused, 'illustration_critic_preflight_dependencies'):
            self.inspect()


if __name__ == '__main__':
    unittest.main()
