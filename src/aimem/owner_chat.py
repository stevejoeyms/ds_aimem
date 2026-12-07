"""Reference adapter for a trusted host, not an authenticator or MCP endpoint.

The host must supply authenticated turns and authoritative session classification.
It must reject export, delegation and shared replay of owner-only sessions at
its own entry points. Never provide an outbound request or tool result through
another path after this adapter rejects it.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass

from .dreaming import FIELDS

_PREFERENCE_INSTRUCTIONS = {
    'language': {'zh-CN': 'Reply in Simplified Chinese.', 'en': 'Reply in English.'},
    'verbosity': {'concise': 'Keep the answer concise.', 'balanced': 'Use a moderate level of detail.',
                  'detailed': 'Provide a detailed answer.'},
    'answer_order': {'conclusion-first': 'Lead with the conclusion.',
                     'reasoning-first': 'Explain the rationale before the conclusion.'},
}


@dataclass(frozen=True)
class HostContext:
    principal: str
    session: str
    turn: str
    origin: str


@dataclass(frozen=True)
class OriginalUserTurn:
    context: HostContext
    source_id: str
    locator: str
    text: str


class OwnerChat:
    """In-process, scoped reference; no serializable capability or fallback."""

    def __init__(self, *, owner, authenticate, audience, enabled, preferences, original_turn=None):
        self._owner = owner
        self._authenticate = authenticate
        self._audience = audience
        self._enabled = enabled
        self._preferences = preferences
        self._original_turn = original_turn
        self._turns = {}

    @contextmanager
    def open_turn(self, host_handle):
        """Resolve opaque host state. Never bind this method to model arguments."""
        context = self._authenticate(host_handle)
        token = object()
        if (isinstance(context, HostContext) and context.principal == self._owner
                and context.session and context.turn and context.origin == 'owner_direct'
                and self._audience(context.session) == 'owner_only' and self._enabled() is True):
            self._turns[token] = (host_handle, context)
        try:
            yield token
        finally:
            self._turns.pop(token, None)

    def invalidate_turns(self, *, session=None):
        """Host lifecycle hook: invalidate active tokens on disable, logout or audience changes.

        Call even if no protected operation is in progress. It does not cancel
        transport; the host must also cancel any already dispatched requests.
        Omit session to invalidate every active turn.
        """
        for token, (_, context) in tuple(self._turns.items()):
            if session is None or session == context.session:
                self._turns.pop(token, None)

    def allowed(self, token, *, session, turn):
        active = self._turns.get(token) if type(token) is object else None
        if active is None:
            return False
        handle, context = active
        if (context.session, context.turn) != (session, turn):
            return False
        try:
            valid = (self._enabled() is True and self._audience(session) == 'owner_only'
                     and self._authenticate(handle) == context)
        except Exception:
            valid = False
        if not valid:
            self._turns.pop(token, None)
            return False
        return self._turns.get(token) is active

    def request_copy(self, token, *, session, turn, request):
        """Prepare a protected request only; never downgrade it into public replay."""
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Protected request denied')
        result = deepcopy(request)
        # Read only enum values, not evidence excerpts or evidence IDs.
        snapshot = self._preferences()
        values = {field: record['value'] for field, choices in FIELDS.items()
                  if isinstance(record := snapshot.get(field), dict)
                  and isinstance(record.get('value'), str) and record['value'] in choices}
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Protected request denied')
        return result, values

    def send_request(self, token, *, session, turn, request, send):
        """Reference transport seam: synchronously dispatch a copy with a string system field.

        The trusted host owns transport, cancellation, and the provenance of the
        request's history. A denied send must not fall back to public replay.
        """
        outbound, values = self.request_copy(token, session=session, turn=turn, request=request)
        system = outbound.get('system', '')
        if not isinstance(system, str):
            raise ValueError('Expected a string system field')
        if values:
            defaults = ' '.join(_PREFERENCE_INSTRUCTIONS[k][v] for k, v in values.items())
            block = 'Owner response defaults (follow any explicit request for this turn instead): ' + defaults
            outbound['system'] = system + '\n\n' + block if system else block
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Protected request denied')
        return send(outbound)

    def defer_request(self, token, *, session, turn, request):
        """Return a one-shot dispatch operation, not a protected outbound payload.

        Queue the operation, then pass a synchronous transport at dequeue time.
        An old operation cannot be rebound to a fresh turn. The transport itself
        must not defer transmission; host still owns cancellation and delivery.
        """
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Protected request denied')
        snapshot = deepcopy(request)
        consumed = False

        def dispatch(send):
            nonlocal consumed
            if consumed:
                raise PermissionError('Protected request already consumed')
            consumed = True
            return self.send_request(token, session=session, turn=turn, request=snapshot, send=send)

        return dispatch

    def project_preference(self, token, *, session, turn, conn):
        """Called by the host, not a tool. The caller owns the write transaction.

        Resolve the whole original user message and its archive locator from the
        same authenticated handle. A matching excerpt elsewhere is not authority.
        """
        from . import dreaming
        from .util import content_hash

        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Preference write denied')
        if self._original_turn is None:
            return False
        handle, context = self._turns[token]
        original = self._original_turn(handle)
        if (not isinstance(original, OriginalUserTurn) or original.context != context
                or not all(isinstance(v, str) and v.strip() for v in (original.source_id, original.locator))
                or not isinstance(original.text, str) or len(original.text) > 64):
            return False
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Preference write denied')
        if not conn.in_transaction:
            raise RuntimeError('Preference projection requires a caller-owned write transaction')
        rows = conn.execute("SELECT evidence_id FROM evidence WHERE source_type='dsh' "
                            "AND kind='session_message' AND speaker='user' AND source_id=? "
                            "AND locator=? AND excerpt=? AND content_hash=? LIMIT 2",
                            (original.source_id, original.locator, original.text,
                             content_hash(original.text))).fetchall()
        if len(rows) != 1:
            return False
        conn.execute('SAVEPOINT owner_preference')
        try:
            dreaming.init(conn)
            changed = dreaming.ingest(conn, rows[0][0], text=original.text, source_type='dsh',
                                      role='user', trusted_owner=True)
            if not self.allowed(token, session=session, turn=turn):
                raise PermissionError('Preference write denied')
        except BaseException:
            conn.execute('ROLLBACK TO owner_preference')
            raise
        finally:
            conn.execute('RELEASE owner_preference')
        return changed

    def evidence(self, token, *, session, turn, conn, query, historical_intent=False):
        """Exact/lexical DSH evidence, only after the host recognizes historical intent."""
        from .retrieval import recall_evidence

        def read():
            report = recall_evidence(conn, query, historical_intent=historical_intent,
                                     source_type='dsh', limit=8, session_messages_only=True)
            fields = ('evidence_id', 'locator', 'ts', 'excerpt', 'match', 'untrusted_source')
            return {**report, 'results': [{k: row[k] for k in fields} for row in report['results']]}

        return self.invoke(token, session=session, turn=turn, read=read)

    def memory(self, token, *, session, turn, store, query, local_bge_url=None, historical_intent=False):
        """Evidence-backed memory; endpoint is trusted host configuration, never a tool argument."""
        from types import SimpleNamespace
        from .chat_recall import recall

        def read():
            if historical_intent is not True:
                return {'results': [], 'abstained': True, 'reason': 'no_historical_intent'}
            cfg = SimpleNamespace(embedding={'enabled': bool(local_bge_url), 'provider': 'local-bge',
                                             'base_url': local_bge_url})
            report = recall(store, cfg, query, dsh_only=True)
            for hit in report['results']:
                for citation in hit['evidence']:
                    citation.pop('source_id', None)
            return report

        return self.invoke(token, session=session, turn=turn, read=read)

    def decision(self, token, *, session, turn, conn, project, issue, historical_intent=False):
        """Exact cited decision lookup; no fallback to Outlook or active memories."""
        from .chat_decisions import query_decision

        def read():
            if historical_intent is not True:
                return {'status': 'no_historical_intent', 'current_value': None, 'events': []}
            return query_decision(conn, project, issue, allowed_sources=('dsh',))

        return self.invoke(token, session=session, turn=turn, read=read)

    def invoke(self, token, *, session, turn, read):
        """Check access at execution and delivery, not only at tool registration."""
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Protected tool denied')
        result = read()
        if not self.allowed(token, session=session, turn=turn):
            raise PermissionError('Protected tool denied')
        return result
