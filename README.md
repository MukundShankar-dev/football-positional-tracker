# Football positional tracker

Watch a match in your browser and see where all 22 players are on a live 2D pitch beside it, including the ones the camera isn't showing.

Share the tab or window with the match, or open a video file. The app finds the video on the page, locates the players it can see, and estimates the rest. Everything runs on your own computer, except in hybrid mode.

## What you need

- Python 3.13
- A trained model. **It is not included in this repository**, and the app will not start without it. Put the exported folder at `runs/cnn-inference-v2`, or set `POSITION_BUNDLE` to its location.
- A browser that can share a tab or window. Chromium-based browsers also keep the floating pitch on top of other windows.

It has been used on an Apple silicon Mac. NVIDIA GPUs and Windows are supported in the code but not yet tested with the live app.

## Set up

```sh
python3.13 -m venv .venv-tinker
.venv-tinker/bin/pip install -r requirements.txt
```

## Run

```sh
live/run
```

This opens `http://localhost:8777`. Click **Share the match** and pick the tab.

On Windows, run `python live\live_server.py` from your environment.

| Option | Meaning |
| --- | --- |
| `--interval 2` | Seconds between updates. The default is 3. Lower is smoother but works the computer harder. |
| `--device cuda` | Choose the processor: `auto`, `cpu`, `cpu-fast`, `mps`, `cuda` or `cuda-fp16`. |
| `--port 9000` | Use another port. |
| `--no-browser` | Don't open the page automatically. |

## Lineups

Lineups are optional. Click **Pick a match** to fill them in for the Premier League, La Liga, Bundesliga, Serie A, Ligue 1, Champions League, Europa League or Conference League. They come from ESPN's public scoreboard, which is unofficial and could change. You can also type them in.

## Hybrid mode

Hybrid mode adds a fine-tuned language model hosted on [Tinker](https://thinkingmachines.ai/tinker/). It needs a Tinker API key and access to the trained checkpoint, which is also not included.

```sh
.venv-tinker/bin/pip install -r requirements-hybrid.txt
cp .env.example .env    # then paste your key into .env
```

While hybrid is on, sampled video frames and the lineup are sent to Tinker, which may charge for them.

## How far to trust it

These are estimates. On held-out validation matches the average error over all 22 players was about 6 metres, and it can be much worse on unfamiliar footage. On the pitch, the lit grass is what the camera can see. A ringed dot is a shirt number that was read, a solid dot is a player who was seen but whose name may be wrong, and a hollow dashed dot is an estimate.

## Code

| Path | Purpose |
| --- | --- |
| `live/live_server.py` | Local web server |
| `live/live_engine.py` | Turns captured frames into positions |
| `live/espn.py` | Matches and lineups |
| `live/static/` | The page. Its typeface, [Saira](https://github.com/Omnibus-Type/Saira), is under the SIL Open Font License |
| `live/record.py`, `live/review.py` | Record positions for later review. See [RECORDING.md](live/RECORDING.md) |

```sh
cd live
../.venv-tinker/bin/python -B test_live.py
../.venv-tinker/bin/python -B test_record.py
```
