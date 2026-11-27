import logging
import threading
from socketserver import TCPServer, ThreadingMixIn

logger = logging.getLogger('judge.bridge')


class ThreadingTCPListener(ThreadingMixIn, TCPServer):
    allow_reuse_address = True
    # Judge/site connections are long lived; do not keep the process alive on
    # shutdown waiting for them, and do not accumulate joinable threads.
    daemon_threads = True
    block_on_close = False
    request_queue_size = 128


class Server:
    def __init__(self, addresses, handler):
        logger.info('Binding bridged server on addresses: %s', addresses)
        self.servers = [ThreadingTCPListener(address, handler) for address in addresses]
        self._shutdown = threading.Event()

    def serve_forever(self):
        threads = [threading.Thread(target=server.serve_forever) for server in self.servers]
        for thread in threads:
            thread.daemon = True
            thread.start()
        try:
            self._shutdown.wait()
        except KeyboardInterrupt:
            self.shutdown()
        finally:
            for thread in threads:
                thread.join()

    def shutdown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self._shutdown.set()
