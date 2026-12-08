from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .client import AliceClient
from .config import AliceConfig


async def _emit(client: AliceClient, prompt: str, *, stream: bool, dialog=None) -> str:
    if stream:
        parts: list[str] = []
        async for chunk in client.stream(prompt, dialog=dialog):
            parts.append(chunk)
            print(chunk, end="", flush=True)
        print()
        return "".join(parts)
    answer = await client.ask(prompt, dialog=dialog)
    print(answer)
    return answer


async def _run(
    prompt: str,
    stream: bool,
    *,
    follow_up: str | None = None,
    debug: bool = False,
    connect_timeout: float | None = None,
    bootstrap_timeout: float | None = None,
    hard_timeout: float | None = None,
    setup_retries: int | None = None,
) -> int:
    if debug:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        # Avoid dumping raw websocket payloads from the dependency. Our own
        # session logger prints only frame identities and safe metadata.
        logging.getLogger("websockets").setLevel(logging.INFO)

    config = AliceConfig.from_env()
    if connect_timeout is not None:
        config.connect_timeout_s = connect_timeout
    if bootstrap_timeout is not None:
        config.bootstrap_timeout_s = bootstrap_timeout
    if hard_timeout is not None:
        config.hard_timeout_s = hard_timeout
    if setup_retries is not None:
        config.setup_retries = max(0, setup_retries)

    if debug:
        print(
            f"[alice] endpoint={config.endpoint} "
            f"app_id={config.app_id} "
            f"uuid_device_same={config.uuid == config.device_id} "
            f"client_id_len={len(config.uuid)} "
            f"icookie={'yes' if config.icookie else 'no'} "
            f"connect_timeout={config.connect_timeout_s}s "
            f"bootstrap_timeout={config.bootstrap_timeout_s}s "
            f"hard_timeout={config.hard_timeout_s}s "
            f"setup_retries={config.setup_retries}",
            file=sys.stderr,
            flush=True,
        )

    client = AliceClient(config)
    try:
        dialog = client.new_dialog() if follow_up is not None else None
        await _emit(client, prompt, stream=stream, dialog=dialog)

        if follow_up is not None:
            if debug:
                print(
                    f"[alice] follow-up same_dialog={dialog.dialog_id} "
                    f"prev_req_id={dialog.last_request_id}",
                    file=sys.stderr,
                    flush=True,
                )
            await _emit(client, follow_up, stream=stream, dialog=dialog)
        return 0
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="alice-provider-smoke")
    parser.add_argument("prompt", nargs="?", default="Ответь одним словом: работает?")
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--follow-up", default=None, help="send a second prompt in the same Alice dialog")
    parser.add_argument("--debug", action="store_true", help="show safe websocket protocol progress")
    parser.add_argument("--connect-timeout", type=float, default=None)
    parser.add_argument("--bootstrap-timeout", type=float, default=None)
    parser.add_argument("--hard-timeout", type=float, default=None)
    parser.add_argument("--setup-retries", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        return asyncio.run(
            _run(
                args.prompt,
                args.stream,
                follow_up=args.follow_up,
                debug=args.debug,
                connect_timeout=args.connect_timeout,
                bootstrap_timeout=args.bootstrap_timeout,
                hard_timeout=args.hard_timeout,
                setup_retries=args.setup_retries,
            )
        )
    except KeyboardInterrupt:
        if args.debug:
            print("\n[alice] interrupted by user", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"alice-provider-smoke: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
