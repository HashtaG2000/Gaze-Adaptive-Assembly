"""Fake GP3 server for tests without hardware. Usage: .venv\\Scripts\\python scripts\\mock_gazepoint.py [--port 4343]"""
import argparse
import time

from gaze_app.devices.mock_gazepoint import MockGazeServer
from gaze_app.memory.config_store import load_config


def main() -> None:
    cfg = load_config()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default=cfg.gaze.mock_server.host)
    ap.add_argument("--port", type=int, default=cfg.gaze.mock_server.port)
    ap.add_argument("--rate", type=int, default=cfg.gaze.mock_server.rate_hz)
    args = ap.parse_args()
    srv = MockGazeServer(args.host, args.port, args.rate, cfg).start()
    print(f"Mock GazePoint server on {srv.host}:{srv.port} at {args.rate} Hz. Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
