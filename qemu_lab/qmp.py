"""Minimal QEMU Machine Protocol client over loopback TCP."""
import json
import socket


class QMPError(RuntimeError):
    pass


class QMP:
    def __init__(self, port, timeout=5):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.stream = self.sock.makefile("rb")
        try:
            if "QMP" not in self._read():
                raise QMPError(f"Port {port} is not a QEMU control port")
            self.execute("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def _read(self):
        line = self.stream.readline()
        if not line:
            raise QMPError("QEMU closed the control connection")
        try:
            message = json.loads(line)
        except ValueError as exc:
            raise QMPError("Unexpected reply on the QEMU control port") from exc
        if not isinstance(message, dict):
            raise QMPError("Unexpected reply on the QEMU control port")
        return message

    def execute(self, command):
        self.sock.sendall(json.dumps({"execute": command}).encode() + b"\n")
        while True:
            reply = self._read()
            if "error" in reply:
                raise QMPError(reply["error"].get("desc", "QEMU command failed"))
            if "return" in reply:
                return reply["return"]
            # Anything else is an asynchronous event.

    def close(self):
        self.stream.close()
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
