from dataclasses import replace
import unittest

from aimem.owner_chat import HostContext, OriginalUserTurn, OwnerChat


class OwnerChatTest(unittest.TestCase):
    def setUp(self):
        self.handle = object()
        self.context = HostContext('owner', 'private', 'turn', 'owner_direct')
        self.tokens = {self.handle: self.context}
        self.enabled = True
        self.private = True
        self.args = dict(session='private', turn='turn')
        self.source = {'messages': [{'role': 'assistant', 'text': 'protected marker'}]}
        self.chat = OwnerChat(owner='owner', authenticate=self.tokens.get,
                              audience=lambda s: 'owner_only' if s == 'private' and self.private else None,
                              enabled=lambda: self.enabled, preferences=lambda: {
                                  'verbosity': {'value': 'concise', 'evidence_ids': ['private-id']},
                                  'language': {'value': 'invalid'}, 'injected': {'value': 'text'}})

    def deny(self, token):
        with self.assertRaises(PermissionError):
            self.chat.request_copy(token, request=self.source, **self.args)
        with self.assertRaises(PermissionError):
            self.chat.invoke(token, read=lambda: self.fail('read must not run'), **self.args)

    def test_authorized_copy_and_closed_turn(self):
        with self.chat.open_turn(self.handle) as token:
            copied, prefs = self.chat.request_copy(token, request=self.source, **self.args)
            self.assertEqual(copied, self.source)
            copied['messages'].clear()
            self.assertTrue(self.source['messages'])
            self.assertEqual(prefs, {'verbosity': 'concise'})
            self.assertEqual(self.chat.invoke(token, read=lambda: {'evidence': 'protected marker'}, **self.args),
                             {'evidence': 'protected marker'})
            self.assertFalse(self.chat.allowed(token, session='private', turn='another'))
        self.deny(token)

    def test_preferences_exist_only_in_authenticated_outbound_copy(self):
        import json
        sent = []
        request = {**self.source, 'system': 'Host policy.'}
        original = json.dumps(request)
        args = dict(request=request, send=sent.append, **self.args)
        with self.chat.open_turn(self.handle) as token:
            self.chat.send_request(token, **args)
            self.assertEqual(json.dumps(request), original)
            payload, = sent
            self.assertTrue(payload['system'].startswith('Host policy.'))
            self.assertIn('Keep the answer concise.', payload['system'])
            self.assertIn('explicit request for this turn', payload['system'])
            self.assertNotIn('private-id', json.dumps(payload))
            self.enabled = False
            with self.assertRaises(PermissionError):
                self.chat.send_request(token, **args)
            self.enabled = True
        for origin in ('schedule', 'shared', 'subagent', 'restore'):
            self.tokens[self.handle] = replace(self.context, origin=origin)
            with self.chat.open_turn(self.handle) as token, self.assertRaises(PermissionError):
                self.chat.send_request(token, **args)
        self.assertEqual(len(sent), 1)

    def test_deferred_dispatch_rechecks_and_cannot_survive_revocation(self):
        sent = []
        with self.chat.open_turn(self.handle) as token:
            first = self.chat.defer_request(token, request=self.source, **self.args)
            first(sent.append)
            with self.assertRaises(PermissionError):
                first(sent.append)
            queued = self.chat.defer_request(token, request=self.source, **self.args)
            self.enabled = False
            self.chat.invalidate_turns(session=self.context.session)
            self.enabled = True
            with self.chat.open_turn(self.handle) as fresh:
                with self.assertRaises(PermissionError):
                    queued(sent.append)
                self.chat.defer_request(fresh, request=self.source, **self.args)(sent.append)
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(p['messages'] == self.source['messages'] for p in sent))

    def test_same_session_external_origins_and_missing_identity(self):
        for origin in ('schedule', 'shared', 'subagent', 'restore', ''):
            self.tokens[self.handle] = replace(self.context, origin=origin)
            with self.subTest(origin=origin), self.chat.open_turn(self.handle) as token:
                self.deny(token)
        self.tokens.clear()
        with self.chat.open_turn(self.handle) as token:
            self.deny(token)
        self.deny({'principal': 'owner', **self.args})

    def test_sqlite_recall_and_decision_respect_owner_and_intent(self):
        import sqlite3
        from aimem import decisions
        from aimem.db import init_db
        from aimem.ledger import MemoryStore

        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        decisions.init(conn)
        store = MemoryStore(conn)
        ts = '2026-04-01T10:00:00+08:00'
        text = 'Decision [CAC/UAT] propose: April 12'
        eid = store.add_evidence(kind='session_message', source_type='dsh', source_id='fixture',
                                 locator='turn-1', ts=ts, speaker='user', excerpt=text)
        for kind, source in (('email_paragraph', 'email_outlook'), ('tool_output', 'dsh'),
                             ('session_message', 'kiro')):
            store.add_evidence(kind=kind, source_type=source, source_id='hidden',
                               locator=kind, excerpt=text + ' private marker')
        decisions.ingest(conn, [decisions.DecisionEvent(eid, 'CAC', 'UAT', ts, 'propose', 'April 12')])
        evidence_args = dict(conn=conn, query='April 12', **self.args)
        decision_args = dict(conn=conn, project='CAC', issue='UAT', **self.args)
        with self.chat.open_turn(self.handle) as token:
            self.assertEqual(self.chat.evidence(token, **evidence_args)['reason'], 'no_historical_intent')
            self.assertEqual(self.chat.decision(token, **decision_args)['status'], 'no_historical_intent')
            hit, = self.chat.evidence(token, historical_intent=True, **evidence_args)['results']
            self.assertEqual((hit['evidence_id'], hit['locator'], hit['excerpt']), (eid, 'turn-1', text))
            self.assertTrue(hit['untrusted_source'])
            self.assertNotIn('source_id', hit)
            answer = self.chat.decision(token, historical_intent=True, **decision_args)
            self.assertEqual(answer['status'], 'proposed')
            self.assertIsNone(answer['current_value'])
            self.assertEqual(answer['relationship']['evidence_ids'], [eid])
            self.enabled = False
            with self.assertRaises(PermissionError):
                self.chat.evidence(token, historical_intent=True, **evidence_args)
            with self.assertRaises(PermissionError):
                self.chat.decision(token, historical_intent=True, **decision_args)

    def test_local_vector_recall_requires_exclusive_dsh_support(self):
        import sqlite3
        import struct
        from unittest.mock import patch
        from aimem import embed
        from aimem.db import init_db
        from aimem.ledger import MemoryStore

        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        init_db(conn)
        store = MemoryStore(conn)
        vector = [1.0] + [0.0] * 511
        allowed_eid = None
        for i, (source, kind, mixed) in enumerate((('dsh', 'session_message', False),
                  ('dsh', 'session_message', True), ('kiro', 'session_message', False),
                  ('dsh', 'tool_output', False))):
            text = ['自由泳练习', '禁止混合', '禁止归档', '禁止工具'][i]
            mid = store.add_memory(predicate='偏好', value=text, status='active', source_type=source)[0]
            eid = store.add_evidence(kind=kind, source_type=source, source_id='fixture',
                                     locator=f'turn-{i}', excerpt=text)
            conn.execute('INSERT INTO memory_evidence VALUES (?,?)', (mid, eid))
            if i == 0:
                allowed_eid = eid
            if mixed:
                other = store.add_evidence(kind='session_message', source_type='kiro',
                                           source_id='fixture', excerpt='other support')
                conn.execute('INSERT INTO memory_evidence VALUES (?,?)', (mid, other))
            conn.execute('INSERT INTO memory_embedding(memory_id,model,dim,vec) VALUES (?,?,?,?)',
                         (mid, embed.LOCAL_BGE_SPACE + embed.LOCAL_BGE_MODEL, 512, struct.pack('<512f', *vector)))
        args = dict(store=store, query='水上运动', **self.args)
        with self.chat.open_turn(self.handle) as token, patch.object(embed, '_embed_texts', return_value=[vector]) as call:
            self.assertTrue(self.chat.memory(token, **args)['abstained'])
            self.assertTrue(self.chat.memory(token, historical_intent=True, local_bge_url='https://example.org/v1', **args)['abstained'])
            call.assert_not_called()
            hit, = self.chat.memory(token, historical_intent=True, local_bge_url='http://127.0.0.1:8951/v1', **args)['results']
            self.assertEqual(hit['match'], 'semantic')
            self.assertEqual([e['evidence_id'] for e in hit['evidence']], [allowed_eid])
            self.assertNotIn('source_id', hit['evidence'][0])
            call.assert_called_once()
            self.enabled = False
            with self.assertRaises(PermissionError):
                self.chat.memory(token, historical_intent=True, **args)
            call.assert_called_once()

    def test_preference_write_binds_whole_original_and_rolls_back_if_disabled(self):
        import sqlite3
        from unittest.mock import patch
        from aimem import dreaming
        from aimem.db import init_db
        from aimem.ledger import MemoryStore
        from aimem.util import content_hash

        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        init_db(conn)
        store = MemoryStore(conn)
        text = 'Preference [verbosity]: concise'
        for source in ('the-session', 'another-session'):
            eid = store.add_evidence(kind='session_message', source_type='dsh', source_id=source,
                locator='archive-turn', speaker='user', ts='2026-04-01T00:00:00Z',
                excerpt=text, content_hash=content_hash(text))
            if source == 'the-session':
                expected = eid
        original = OriginalUserTurn(self.context, 'the-session', 'archive-turn', text)
        payload = {'original': original}
        chat = OwnerChat(owner='owner', authenticate=self.tokens.get, audience=lambda _: 'owner_only',
                         enabled=lambda: self.enabled, preferences=lambda: dreaming.snapshot(conn),
                         original_turn=lambda _: payload['original'])
        conn.commit()
        with chat.open_turn(self.handle) as token:
            args = dict(conn=conn, **self.args)
            with self.assertRaises(RuntimeError):
                chat.project_preference(token, **args)
            conn.execute('BEGIN IMMEDIATE')
            for bad in (replace(original, context=replace(self.context, turn='other')),
                        replace(original, locator='unknown'), replace(original, text='Quoted: ' + text)):
                payload['original'] = bad
                self.assertFalse(chat.project_preference(token, **args))
            payload['original'] = original
            ingest = dreaming.ingest

            def disable(*a, **kw):
                changed = ingest(*a, **kw)
                self.enabled = False
                return changed

            with patch.object(dreaming, 'ingest', side_effect=disable), self.assertRaises(PermissionError):
                chat.project_preference(token, **args)
            self.assertEqual(dreaming.snapshot(conn), {})
            self.assertTrue(conn.in_transaction)
            self.enabled = True
            with self.assertRaises(PermissionError):
                chat.project_preference(token, **args)
            with chat.open_turn(self.handle) as fresh:
                self.assertTrue(chat.project_preference(fresh, **args))
                self.assertFalse(chat.project_preference(fresh, **args))
                self.assertEqual(dreaming.snapshot(conn)['verbosity']['evidence_ids'], [expected])
                conn.commit()
                _, values = chat.request_copy(fresh, request=self.source, **self.args)
                self.assertEqual(values, {'verbosity': 'concise'})
        with self.assertRaises(PermissionError):
            chat.project_preference(token, **args)

    def test_live_disable_audience_change_and_lost_authentication(self):
        with self.chat.open_turn(self.handle) as token:
            def disable_mid_read():
                self.enabled = False
                return 'protected marker'
            with self.assertRaises(PermissionError):
                self.chat.invoke(token, read=disable_mid_read, **self.args)
            self.deny(token)
            self.enabled = True
            self.deny(token)
        with self.chat.open_turn(self.handle) as token:
            self.private = False
            self.deny(token)
            self.private = True
            self.deny(token)
        with self.chat.open_turn(self.handle) as token:
            self.tokens[self.handle] = replace(self.context, principal='other')
            self.deny(token)
            self.tokens[self.handle] = self.context
            self.deny(token)

    def test_host_invalidation_covers_disable_between_checks(self):
        with self.chat.open_turn(self.handle) as token:
            self.chat.invalidate_turns(session='other')
            self.assertTrue(self.chat.allowed(token, **self.args))
            self.enabled = False
            self.chat.invalidate_turns()
            self.enabled = True
            self.deny(token)
            with self.chat.open_turn(self.handle) as fresh:
                self.assertTrue(self.chat.allowed(fresh, **self.args))
                self.chat.invalidate_turns(session='private')
                self.deny(fresh)
