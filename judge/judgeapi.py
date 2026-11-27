import json
import logging
import socket
import struct
import threading
import zlib

from django.conf import settings
from django.utils import timezone

from judge import event_poster as event
from judge.bridge.base_handler import MAX_ALLOWED_PACKET_SIZE
from judge.judge_priority import BATCH_REJUDGE_PRIORITY, CONTEST_SUBMISSION_PRIORITY, DEFAULT_PRIORITY, REJUDGE_PRIORITY

logger = logging.getLogger('judge.judgeapi')
size_pack = struct.Struct('!I')
COMPRESSION_LEVEL = 1

# The site keeps one warm connection per worker thread to the bridged daemon.
# This avoids a TCP handshake and a listener thread per submission.
_local = threading.local()


def _close_connection():
    sock = getattr(_local, 'sock', None)
    _local.sock = None
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


def _connect():
    timeout = getattr(settings, 'BRIDGED_CONNECT_TIMEOUT', 5)
    sock = socket.create_connection(
        settings.BRIDGED_DJANGO_CONNECT or settings.BRIDGED_DJANGO_ADDRESS[0],
        timeout=timeout,
    )
    sock.settimeout(getattr(settings, 'BRIDGED_REQUEST_TIMEOUT', 30))
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    _local.sock = sock
    return sock


def _get_connection():
    sock = getattr(_local, 'sock', None)
    if sock is None:
        sock = _connect()
    return sock


def _read_exact(sock, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError('bridged closed the connection')
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


def _read_packet(sock):
    (length,) = size_pack.unpack(_read_exact(sock, size_pack.size))
    if length > MAX_ALLOWED_PACKET_SIZE:
        raise ValueError('bridged response is too large: %d bytes' % length)
    payload = _read_exact(sock, length)
    return json.loads(zlib.decompress(payload).decode('utf-8'))


def _post_update_submission(submission, done=False):
    if submission.problem.is_public:
        event.post('submissions', {'type': 'done-submission' if done else 'update-submission',
                                   'id': submission.id,
                                   'contest': submission.contest_key,
                                   'user': submission.user_id, 'problem': submission.problem_id,
                                   'status': submission.status, 'language': submission.language.key})


def judge_request(packet, reply=True):
    """Send a request to the bridged daemon and return its response.

    Connections are reused per thread.  A failed/expired connection is closed
    and the request is retried once on a fresh connection; every bridged
    handler is idempotent (dispatch checks submission state), so retrying is
    safe.  ``reply`` is kept for backwards compatibility; the response is
    always consumed so the stream stays in sync.
    """
    output = json.dumps(packet, separators=(',', ':')).encode('utf-8')
    output = zlib.compress(output, COMPRESSION_LEVEL)
    frame = size_pack.pack(len(output)) + output

    last_error = None
    for attempt in range(2):
        try:
            sock = _get_connection()
            sock.sendall(frame)
            response = _read_packet(sock)
            return response if reply else None
        except (OSError, ValueError, zlib.error) as exc:
            last_error = exc
            _close_connection()
            if attempt == 0:
                logger.warning('Retrying bridged request after error: %s', exc)
    raise last_error


def judge_submission(submission, rejudge=False, batch_rejudge=False, judge_id=None):
    from .models import ContestSubmission, Submission, SubmissionTestCase

    updates = {'time': None, 'memory': None, 'points': None, 'result': None, 'case_points': 0, 'case_total': 0,
               'error': None, 'rejudged_date': timezone.now() if rejudge or batch_rejudge else None, 'status': 'QU'}
    try:
        # This is set proactively; it might get unset in judgecallback's on_grading_begin if the problem doesn't
        # actually have pretests stored on the judge.
        updates['is_pretested'] = all(ContestSubmission.objects.filter(submission=submission)
                                      .values_list('problem__contest__run_pretests_only', 'problem__is_pretested')[0])
    except IndexError:
        priority = DEFAULT_PRIORITY
    else:
        priority = CONTEST_SUBMISSION_PRIORITY

    # This should prevent double rejudge issues by permitting only the judging of
    # QU (which is the initial state) and D (which is the final state).
    # Even though the bridge will not queue a submission already being judged,
    # we will destroy the current state by deleting all SubmissionTestCase objects.
    # However, we can't drop the old state immediately before a submission is set for judging,
    # as that would prevent people from knowing a submission is being scheduled for rejudging.
    # It is worth noting that this mechanism does not prevent a new rejudge from being scheduled
    # while already queued, but that does not lead to data corruption.
    if not Submission.objects.filter(id=submission.id).exclude(status__in=('P', 'G')).update(**updates):
        return False

    SubmissionTestCase.objects.filter(submission_id=submission.id).delete()

    try:
        response = judge_request({
            'name': 'submission-request',
            'submission-id': submission.id,
            'problem-id': submission.problem.code,
            'language': submission.language.key,
            'source': submission.source.source,
            'judge-id': judge_id,
            'priority': BATCH_REJUDGE_PRIORITY if batch_rejudge else (REJUDGE_PRIORITY if rejudge else priority),
        })
    except BaseException:
        logger.exception('Failed to send request to judge')
        Submission.objects.filter(id=submission.id).update(status='IE', result='IE')
        success = False
    else:
        if response['name'] != 'submission-received' or response['submission-id'] != submission.id:
            Submission.objects.filter(id=submission.id).update(status='IE', result='IE')
        _post_update_submission(submission)
        success = True
    return success


def disconnect_judge(judge, force=False):
    judge_request({'name': 'disconnect-judge', 'judge-id': judge.name, 'force': force})


def update_disable_judge(judge):
    judge_request({'name': 'disable-judge', 'judge-id': judge.name, 'is-disabled': judge.is_disabled})


def abort_submission(submission):
    from .models import Submission
    # We only want to try to abort a submission if it's still grading, otherwise this can lead to fully graded
    # submissions marked as aborted.
    if submission.status == 'D':
        return
    response = judge_request({'name': 'terminate-submission', 'submission-id': submission.id})
    # This defaults to true, so that in the case the JudgeList fails to remove the submission from the queue,
    # and returns a bad-request, the submission is not falsely shown as "Aborted" when it will still be judged.
    if not response.get('judge-aborted', True):
        Submission.objects.filter(id=submission.id).update(status='AB', result='AB', points=0)
        event.post('sub_%s' % Submission.get_id_secret(submission.id), {'type': 'aborted'})
        _post_update_submission(submission, done=True)
