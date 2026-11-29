import argparse
from pathlib import Path

import uvicorn

from moumou.sandbox.workspace import workspace_sandbox_available
from moumou.web.server import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch the local Moumou Agent web interface")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs-dir", type=Path, default=Path("runs/web"))
    parser.add_argument("--history-root", type=Path, default=Path("runs"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--approval-mode", choices=("auto", "workspace", "manual"), default="auto")
    args = parser.parse_args()
    if args.approval_mode == "workspace" and not workspace_sandbox_available():
        parser.error("工作区沙箱无法启动。请从本机 Terminal 运行。")
    args.history_root.mkdir(parents=True, exist_ok=True)
    app = create_app(args.runs_dir, args.history_root, args.env_file,
                     approval_mode=args.approval_mode)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
