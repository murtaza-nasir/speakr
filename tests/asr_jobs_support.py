"""Fake async-jobs ASR service and connector builder for the ASR tests.

Moved verbatim out of tests/test_asr_async_jobs.py so importing tests no
longer depend on that test module. The app.config lines mirror the source
module: tests that imported the helpers from there got them set at import
time.
"""
import re

import httpx

from src.app import app
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True
REAL_CLIENT = httpx.Client


BASE = 'http://asr.test:9000'


RESULT = {
    'text': [],
    'language': 'en',
    'segments': [
        {'start': 0.0, 'end': 1.5, 'text': ' Hello there.', 'speaker': 'SPEAKER_00'},
        {'start': 1.5, 'end': 3.0, 'text': ' Good morning.', 'speaker': 'SPEAKER_01'},
    ],
}


SYNC_RESULT = {'language': 'en', 'segments': [{'start': 0.0, 'end': 1.0, 'text': 'sync', 'speaker': 'SPEAKER_00'}]}


CAPABILITIES = {'async_jobs': True, 'jobs_api_version': 1, 'dedupe': True, 'idempotency_key': True,
                'progress': True, 'cancel': True, 'list_jobs': False, 'job_result_ttl_seconds': 86400,
                'max_async_jobs': 16}


RUNNING = [
    ('queued', None, 0.0),
    ('running', 'whisper', 0.2),
    ('running', 'align', 0.7),
    ('done', None, 1.0),
]


class FakeWhisperX:
    """The jobs API of whisperx-asr-service 0.5.0, as far as Speakr uses it."""

    def __init__(self, capabilities=CAPABILITIES, script=RUNNING, poll_after=7):
        self.capabilities = capabilities
        self.script = list(script)
        self.poll_after = poll_after
        self.requests = []
        self.jobs = {}
        self.by_key = {}
        self.deleted = []
        self.submit_answers = []   # (status, headers, body) answered before a job is accepted
        self.poll_answers = []     # (status, headers, body) answered before the job state
        self.drop_submit_response = False
        # None: a fraction is an estimate until the job is done, as the service
        # reports it. False: every fraction is measured.
        self.estimated = None
        self.result = RESULT
        self._ids = 0

    @property
    def transport(self):
        return httpx.MockTransport(self.handle)

    def calls(self, method=None, path=None):
        return [r for r in self.requests
                if (method is None or r.method == method) and (path is None or r.url.path == path)]

    def add_job(self, script=None, job_id=None):
        self._ids += 1
        job_id = job_id or f"job{self._ids:04d}"
        self.jobs[job_id] = {'script': list(script if script is not None else self.script), 'state': None,
                             'error': None}
        return job_id

    def _state(self, job_id):
        job = self.jobs[job_id]
        if job['state'] is None or (job['state'][0] not in ('done', 'error', 'cancelled', 'interrupted')
                                    and job['script']):
            step = job['script'].pop(0) if job['script'] else job['state']
            job['state'] = step
        status, stage, fraction = job['state'][:3]
        error = job['state'][3] if len(job['state']) > 3 else None
        return {'job_id': job_id, 'status': status,
                'progress': {'stage': stage, 'fraction': fraction,
                             'fraction_estimated': (status != 'done') if self.estimated is None else self.estimated,
                             'elapsed_seconds': 1.0, 'eta_seconds': None},
                'error': error, 'deduplicated': False, 'submissions': 1,
                'poll_after_seconds': self.poll_after,
                'status_url': f"/jobs/{job_id}", 'result_url': f"/jobs/{job_id}/result"}

    def handle(self, request):
        self.requests.append(request)
        path, method = request.url.path, request.method
        if method == 'GET' and path in ('/health', '/'):
            body = {'status': 'healthy'}
            if self.capabilities is not None:
                body['capabilities'] = self.capabilities
            return httpx.Response(200, json=body)
        if method == 'POST' and path == '/asr':
            return httpx.Response(200, json=SYNC_RESULT)
        if method == 'POST' and path == '/jobs':
            if not self.capabilities:
                return httpx.Response(404, json={'error': 'not_found'})
            if self.submit_answers:
                status, headers, body = self.submit_answers.pop(0)
                return httpx.Response(status, headers=headers, json=body)
            params = tuple(sorted(request.url.params.multi_items()))
            key = (request.headers.get('Idempotency-Key'), params)
            if key[0] and key in self.by_key and self.by_key[key] in self.jobs:
                job_id = self.by_key[key]
                body = self._state(job_id)
                body['deduplicated'] = True
                return httpx.Response(200, json=body)
            job_id = self.add_job()
            if key[0]:
                self.by_key[key] = job_id
            if self.drop_submit_response:
                self.drop_submit_response = False
                raise httpx.ReadError("connection dropped", request=request)
            body = {'job_id': job_id, 'status': 'queued', 'deduplicated': False,
                    'poll_after_seconds': self.poll_after}
            return httpx.Response(202, json=body, headers={'Location': f"/jobs/{job_id}"})
        match = re.match(r'^/jobs/([^/]+)(/result)?$', path)
        if match:
            job_id, result = match.group(1), match.group(2)
            if method == 'DELETE':
                self.deleted.append(job_id)
                if job_id not in self.jobs:
                    return httpx.Response(404, json={'error': 'not_found'})
                self.jobs.pop(job_id)
                return httpx.Response(200, json={'job_id': job_id, 'status': 'cancelled'})
            if job_id not in self.jobs:
                return httpx.Response(404, json={'error': 'not_found'})
            if not result:
                if self.poll_answers:
                    status, headers, body = self.poll_answers.pop(0)
                    return httpx.Response(status, headers=headers, json=body)
                body = self._state(job_id)
                headers = {'Retry-After': str(self.poll_after)} if body['status'] in ('queued', 'running') else {}
                return httpx.Response(200, json=body, headers=headers)
            state = self.jobs[job_id]['state']
            if state is None or state[0] in ('queued', 'running'):
                return httpx.Response(202, json={'job_id': job_id})
            if state[0] != 'done':
                return httpx.Response(409, json={'job_id': job_id, 'status': state[0]})
            return httpx.Response(200, json=self.result, headers={'X-Diarization-Status': 'ok'})
        return httpx.Response(404, json={'detail': 'Not Found'})


def _connector(fake):
    connector = ASREndpointConnector({'base_url': BASE, 'timeout': 600})

    def client(**kwargs):
        kwargs.pop('transport', None)
        return REAL_CLIENT(transport=fake.transport, **kwargs)

    connector._http_client = client
    return connector
