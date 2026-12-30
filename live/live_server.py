"""Local live view: captures the match from any browser and draws all 22 players beside it."""
import argparse
import asyncio
from contextlib import suppress
import json
from pathlib import Path
import struct
import sys
import webbrowser

from aiohttp import ClientError, WSMsgType, web
import cv2
import numpy as np

from espn import LEAGUES, Espn

STATIC = Path(__file__).resolve().parent/'static'
HEADER = struct.Struct('<dd')          # media seconds, wall-clock milliseconds
MAX_FRAME = 8*2**20


def local_only(request):
    """Other websites can reach localhost. Only our own page may use the sockets."""
    port = request.app['port']
    allowed = {f'http://{h}:{port}' for h in ('localhost', '127.0.0.1')}
    if request.headers.get('Origin') not in allowed:
        raise web.HTTPForbidden(text='Open the page from this server')


def ingest(engine, data):
    ts, stamp = HEADER.unpack_from(data)
    encoded = np.frombuffer(data, np.uint8, offset=HEADER.size)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is not None:
        engine.frame(ts, image, stamp, encoded=encoded)


async def frames(request):
    local_only(request)
    ws = web.WebSocketResponse(max_msg_size=MAX_FRAME)
    await ws.prepare(request)
    engine = request.app['engine']
    state = request.app['state']
    previous, state['capture'] = state.get('capture'), ws
    if previous is not None:
        await previous.close()
    engine.reset()
    loop = asyncio.get_running_loop()
    async for msg in ws:
        if msg.type == WSMsgType.BINARY and len(msg.data) > HEADER.size and state.get('capture') is ws:
            await loop.run_in_executor(None, ingest, engine, msg.data)
            with suppress(ConnectionError):
                await ws.send_str('')       # room for another picture
    return ws


async def control(request):
    local_only(request)
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    app, engine = request.app, request.app['engine']
    app['clients'].add(ws)
    try:
        await ws.send_json(engine.status())
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                body = json.loads(msg.data)
                kind = body['type']
                if kind == 'configure':
                    engine.configure(enabled=body.get('enabled'), mode=body.get('mode'),
                                     attacks=body.get('attacks'))
                elif kind == 'lineup':
                    engine.lineup(body['players'], body.get('teams') or {}, body.get('kits'))
                elif kind == 'reset':
                    engine.reset()
                else:
                    raise ValueError('Unknown message')
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                await ws.send_json(dict(type='error', detail=str(exc)))
    finally:
        app['clients'].discard(ws)
    return ws


async def fixtures(request):
    """Matches of one league, or the lineups of one match."""
    league, match = request.match_info['league'], request.match_info.get('match')
    if league not in LEAGUES:
        raise web.HTTPNotFound()
    espn = request.app['espn']
    try:
        return web.json_response(await (espn.lineup(league, match) if match else espn.matches(league)))
    except (ClientError, TimeoutError, KeyError, ValueError, TypeError) as exc:
        print('ESPN:', repr(exc), file=sys.stderr)
        return web.json_response(dict(error='ESPN did not answer. Trying again.'), status=502)


async def uncached(_, response):
    """Always serve the current page after an update."""
    response.headers['Cache-Control'] = 'no-cache'


def build(port, factory):
    app = web.Application()
    app['espn'] = Espn()
    app.on_response_prepare.append(uncached)
    app['port'], app['clients'], app['state'] = port, set(), {}

    async def lifetime(app):
        loop = asyncio.get_running_loop()

        async def send(message):
            for ws in list(app['clients']):
                with suppress(ConnectionError, RuntimeError):
                    await ws.send_json(message)

        def publish(message):
            with suppress(RuntimeError):      # loop closed during shutdown
                loop.call_soon_threadsafe(lambda: loop.create_task(send(message)))
        app['engine'] = factory(publish)
        app['engine'].start()
        yield
        app['engine'].stop()
        await app['espn'].close()

    async def close(app):
        for ws in [*app['clients'], *filter(None, [app['state'].get('capture')])]:
            await ws.close()

    async def index(_):
        return web.FileResponse(STATIC/'index.html')
    app.cleanup_ctx.append(lifetime)
    app.on_shutdown.append(close)
    app.router.add_get('/', index)
    app.router.add_get('/frames', frames)
    app.router.add_get('/control', control)
    app.router.add_get('/espn/{league}', fixtures)
    app.router.add_get(r'/espn/{league}/{match:\d+}', fixtures)
    app.router.add_static('/static', STATIC)
    return app


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', type=int, default=8777)
    p.add_argument('--device', choices=('auto', 'cpu', 'cpu-fast', 'mps', 'cuda', 'cuda-fp16'), default='auto')
    p.add_argument('--interval', type=float, default=3., help='minimum seconds between predictions')
    p.add_argument('--no-browser', action='store_true')
    args = p.parse_args()
    from live_engine import Engine
    app = build(args.port, lambda publish: Engine(publish, args.device, args.interval))
    url = f'http://localhost:{args.port}'
    if not args.no_browser:
        async def show(_):
            asyncio.get_running_loop().call_later(.5, webbrowser.open, url)
        app.on_startup.append(show)
    print('Live view at', url, file=sys.stderr)
    web.run_app(app, host='127.0.0.1', port=args.port, print=None)


if __name__ == '__main__':
    main()
