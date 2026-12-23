"""CLI entry point: `python3 -m backend`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from .config import ConfigStore
from .server import MacControlApp, create_multi_server


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run Mac Control backend core API server.")
    parser.add_argument(
        "--host",
        action="append",
        default=None,
        help="Bind host (localhost or Tailscale IP only; repeatable or comma-separated)",
    )
    parser.add_argument(
        "--bind-tailscale",
        action="store_true",
        default=None,
        help="Auto-detect local Tailscale interface IPs and bind alongside localhost",
    )
    parser.add_argument("--port", type=int, default=None, help="Listen port (default: 8765)")
    parser.add_argument("--config", default=None, help="Path to config.json override")
    parser.add_argument("--web-dir", default=None, help="Path to static web/ directory")
    args = parser.parse_args(argv)

    hosts: Optional[List[str]] = None
    if args.host:
        hosts = []
        for item in args.host:
            for part in item.split(","):
                if part.strip():
                    hosts.append(part.strip())

    config_store = ConfigStore(config_path=args.config)
    web_dir = Path(args.web_dir).expanduser() if args.web_dir else None
    app = MacControlApp(config_store=config_store, web_dir=web_dir)
    multi_server = create_multi_server(
        hosts=hosts,
        port=args.port,
        app=app,
        bind_tailscale=args.bind_tailscale,
    )
    for host, port in multi_server.addresses:
        display_host = f"[{host}]" if ":" in host else host
        print(f"Mac Control backend listening on http://{display_host}:{port}", flush=True)
    try:
        multi_server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Mac Control backend...", flush=True)
    finally:
        multi_server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
