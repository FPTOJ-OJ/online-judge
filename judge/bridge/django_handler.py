import json
import logging

from django import db

from judge.bridge.base_handler import ZlibPacketHandler

logger = logging.getLogger('judge.bridge')


class DjangoHandler(ZlibPacketHandler):
    def __init__(self, request, client_address, server, judges):
        super().__init__(request, client_address, server)

        self.handlers = {
            'submission-request': self.on_submission,
            'terminate-submission': self.on_termination,
            'disconnect-judge': self.on_disconnect_request,
            'disable-judge': self.on_disable_judge,
        }
        self.judges = judges

    def on_connect(self):
        # The site reuses this connection per worker thread; keep it alive
        # between submissions but still reap abandoned connections.
        self.timeout = 60

    def send(self, data):
        super().send(json.dumps(data, separators=(',', ':')))

    def on_packet(self, packet):
        try:
            packet = json.loads(packet)
            result = self.handlers.get(packet.get('name', None), self.on_malformed)(packet)
        except Exception:
            logger.exception('Error in packet handling (Django-facing)')
            result = {'name': 'bad-request'}
        # One response per request: the caller always reads it, which keeps
        # the connection in sync for the next submission.
        self.send(result)

    def on_submission(self, data):
        id = data['submission-id']
        problem = data['problem-id']
        language = data['language']
        source = data['source']
        judge_id = data['judge-id']
        priority = data['priority']
        if not self.judges.check_priority(priority):
            return {'name': 'bad-request'}
        self.judges.judge(id, problem, language, source, judge_id, priority)
        return {'name': 'submission-received', 'submission-id': id}

    def on_termination(self, data):
        return {'name': 'submission-received', 'judge-aborted': self.judges.abort(data['submission-id'])}

    def on_disconnect_request(self, data):
        judge_id = data['judge-id']
        force = data['force']
        self.judges.disconnect(judge_id, force=force)

    def on_disable_judge(self, data):
        judge_id = data['judge-id']
        is_disabled = data['is-disabled']
        self.judges.update_disable_judge(judge_id, is_disabled)

    def on_malformed(self, packet):
        logger.error('Malformed packet: %s', packet)

    def on_cleanup(self):
        db.connection.close()
