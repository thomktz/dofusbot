import logging
import socket
import time

from dofus_brain.zaap_emulator import ZaapEmulator


def test_stop_releases_listener_and_joins_thread_without_logging_loop(caplog):
    emulator = ZaapEmulator(port=0)
    emulator.start()
    thread = emulator._thread
    port = emulator._server.serverTransport.handle.getsockname()[1]
    with caplog.at_level(logging.ERROR):
        emulator.stop()
        time.sleep(0.35)
    assert not thread.is_alive()
    assert not caplog.records
    assert emulator._server is None
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('127.0.0.1', port))
    emulator.stop()
