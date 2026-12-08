from __future__ import annotations

import argparse

from .client import AliceClient, AliceProvider
from .config import AliceConfig
from .openai_compat import create_app
from .runtime import RuntimeConfig


def build_app(runtime_config: RuntimeConfig | None = None):
    runtime = runtime_config or RuntimeConfig.from_env()
    return create_app(
        AliceProvider(
            AliceClient(
                AliceConfig.from_env(),
                max_sessions=runtime.upstream_sessions,
            )
        ),
        model_id="alice",
        runtime_config=runtime,
    )


def main(argv: list[str] | None = None) -> int:
    defaults = RuntimeConfig.from_env()
    parser = argparse.ArgumentParser(prog="alice-provider-server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--conversation-ttl", type=float, default=defaults.conversation_ttl_s)
    parser.add_argument("--max-conversations", type=int, default=defaults.max_conversations)
    parser.add_argument("--cleanup-interval", type=float, default=defaults.cleanup_interval_s)
    parser.add_argument(
        "--upstream-sessions",
        type=int,
        default=defaults.upstream_sessions,
        help="Maximum persistent uniproxy websocket sessions shared by all conversations.",
    )
    args = parser.parse_args(argv)
    runtime = RuntimeConfig(
        conversation_ttl_s=args.conversation_ttl,
        max_conversations=args.max_conversations,
        cleanup_interval_s=args.cleanup_interval,
        upstream_sessions=args.upstream_sessions,
    )
    try:
        import uvicorn
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("Install server extras: pip install -e '.[server]'") from exc
    uvicorn.run(build_app(runtime), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
