"""Passively record numeric Live Pitch outputs on this computer. No video."""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import aiohttp

ROOT = Path(__file__).resolve().parents[1]/'runs'/'model-review'


def select(row, fields):
    return {k: row[k] for k in fields.split() if k in row}


def event(msg, received):
    # Keep prediction evidence, never frames, names, prompts or error strings.
    kind = msg.get('type')
    if kind == 'status':
        out = select(msg, 'type state enabled mode attacks device paused')
        out['has_detail'] = bool(msg.get('detail'))
    elif kind == 'positions':
        out = select(msg, 'type frame time_s stamp latency_s mode reply_age reply_weight shot visual_evidence '
                          'home_attacks direction_guess direction_usable area')
        out['has_trouble'] = bool(msg.get('trouble'))
        out['players'] = {key: select(p, 'slot xy model seen known keeper held adjusted') for key,p in msg['players'].items()}
        out['people'] = [select(p, 'xy home raw_home shirt') for p in msg['people']]
    else:
        return None
    return dict(out, recv=received)


async def listen(ws, stream, seconds, idle):
    start = last = time.monotonic()
    n = 0
    while True:
        remaining = min(start + seconds, last + idle) - time.monotonic()
        if remaining <= 0:
            break
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=remaining)
        except asyncio.TimeoutError:
            break
        if msg.type == aiohttp.WSMsgType.ERROR:
            raise ConnectionError('Local prediction feed failed') from ws.exception()
        if msg.type != aiohttp.WSMsgType.TEXT:
            break
        received = time.time()
        row = event(msg.json(), received)
        if row is None:
            continue
        stream.write(json.dumps(row, allow_nan=False, separators=(',', ':')) + '\n')
        stream.flush()
        if row['type'] == 'positions':
            last = time.monotonic()
            n += 1
            if n == 1 or n % 60 == 0:
                print('Saved', n, 'updates', flush=True)
        else:
            print(row['state'], row['mode'], 'paused' if row.get('paused') else 'listening', flush=True)
    return n


async def record(port, seconds, idle):
    base = f'http://127.0.0.1:{port}'
    async with aiohttp.ClientSession() as session:
        # /frames would replace the user's capture. Never send a control message.
        async with session.ws_connect(base+'/control', origin=base) as ws:
            folder = ROOT/datetime.now(timezone.utc).strftime('live-%Y%m%dT%H%M%S%fZ')
            folder.mkdir(mode=0o700, parents=True)
            path = folder/'events.jsonl'
            print(path, flush=True)
            with path.open('x', encoding='utf-8') as stream:
                try:
                    n = await listen(ws, stream, seconds, idle)
                finally:
                    if stream.tell():
                        if __package__:
                            from .review import review
                        else:
                            from review import review
                        review(path)
            print('Finished recording', n, 'updates')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8777)
    parser.add_argument('--seconds', type=int, default=7200, help='Maximum recording duration (default 7200)')
    parser.add_argument('--idle', type=int, default=600, help='Stop after this many seconds without positions')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or min(args.seconds, args.idle) < 1:
        parser.error('Provide a valid port and positive time limits')
    try:
        asyncio.run(record(args.port, args.seconds, args.idle))
    except KeyboardInterrupt:
        print('Stopped. Completed updates are saved.')
    except (aiohttp.ClientError, OSError) as exc:
        raise SystemExit(f'Could not record the local prediction feed: {exc}')
