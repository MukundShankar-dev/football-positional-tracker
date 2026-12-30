# Record a Live Pitch session

## Capture and prediction rates

The **Capture** selector above the preview controls how many 720p JPEGs per second the browser sends to the local model. It defaults to 10 fps. Try 7.5 for lighter processing, or 15 or 30 for more detail during fast movement. The choice applies during playback and persists in the browser. Preview playback stays independent. Automatic crop detection checks the shared picture about four times per second when frames are available, including frames skipped for encoding.

Under the preview, the live readout shows the measured send rate, mean JPEG conversion time per frame and mean JPEG size. Timing covers the browser's asynchronous canvas conversion, which can include waiting for pixels. It excludes socket transfer, Python decoding and inference.

The model still uses a 30 fps time grid. At lower capture rates the server repeats the most recent picture between incoming samples. This preserves timing but can change tracking and shirt reads. The tracker normally samples motion every fourth grid frame. Capture below 7.5 fps would regularly reuse a picture for adjacent motion samples.

The demo predicts every three seconds by default. On a machine with a CUDA GPU and the project environment installed, try one-second updates from the project root with

    live/run --device cuda --interval 1

Use `live/run` for the default. The interval is the minimum time between prediction starts. A slow prediction can take longer, and the next one uses the newest frame. Hybrid mode can start more remote requests at shorter intervals.

Capture keeps the most recent full-resolution frames for shirt reading and recovery. The server prepares the motion tracker's usual one-in-four frames in advance and resizes other frames only when requested. The original compressed frames stay in a bounded memory buffer. The recorder receives numeric outputs only. Changing the prediction interval does not change capture resolution.

## Numeric recorder

Run this from the project root while the demo is running.

    .venv-tinker/bin/python -Bu live/record.py

The listener uses the local server's output stream. It sends no application messages, starts no inference jobs, and never connects to the capture endpoint. It works with an existing session. It cannot retrieve earlier predictions. Use --port if the server is on a port other than 8777. Stop with Ctrl-C. The listener exits on disconnect, after 600 seconds without new predictions or after 7200 seconds total. Set --idle and --seconds to change these limits. Start a separate recorder per match if possible.

Each run has a new local folder under runs/model-review, timestamped in UTC. Each event is flushed to events.jsonl. The recorder retains positions, team and shirt keys, slots, match evidence, camera polygon, detector points, inference times, home attack direction, device and status flags. It omits video, audio, names, URLs, prompts, responses as text and exception details. Shirt numbers and times may still identify a game. Keep these files private. There is no automatic deletion.

On exit the recorder writes summary.json and flags.csv. For interrupted runs, or to recalculate a summary, use the path printed at startup.

    .venv-tinker/bin/python -B live/review.py runs/model-review/live-20261230/events.jsonl
    .venv-tinker/bin/python -B live/test_record.py

## Reading the results

For each detection, `raw_home` is the original kit score. `home` is the score used for colour learning, anonymous dots and nearby player matching (0 away, 1 home). Older recordings have just the original score in `home`. These scores express kit similarity, not the probability of a correct identity.

The display estimates two kit groups from on-pitch detections and smooths their centres over the last 15 clear views. Scores halfway between the centres stay neutral. Sparse or single-team views keep the previous scale. Before the first clear view the display uses the original scores. Changing kits or resetting capture clears this history. The model and direction estimator still receive their original inputs.

The 'model' coordinates are the tracker output before the final display matcher. 'xy' is the display candidate when matching is enabled. Switch off **Match visible players** to see the tracker output. The recording contains both sets of coordinates regardless of that checkbox. A player with a known roster number may still be assigned to the wrong person. No-detection updates can contain coordinates even when the UI holds the previous view.

| Evidence | Meaning |
| --- | --- |
| read | A current shirt reading linked to this person |
| track | Optical tracking from an earlier shirt reading |
| near | An inferred association using the forecast, kit and recent motion |
| guess | No matched detection. The dot uses the forecast unless 'held' or 'adjusted' is true |

Older recordings combine reads and optical tracks under 'read'. Matching keeps all 22 forecasts and leaves uncertain detections unnumbered. An anonymous dot and a forecast may represent the same person. The detection count can include officials.

## Live inference rules

Only a shirt reading or its optical track can link a detection more than 15 m from the forecast. Recent matches contribute a short velocity projection for up to 1.5 seconds. Association memory expires after a five-second gap. An unsupported outfield estimate that moves more than 4 m plus 12 m/s times the elapsed time keeps its previous display position for one update ('held'). A new shirt reading takes effect immediately. These rules never feed display guesses into the tracker.

For slots with the GK role ('keeper'), matching checks travel from the last displayed point even if it was a guess. An unconfirmed move over 8 m/s is damped ('adjusted'). The dot moves toward the forecast, with faster catch-up if repeated predictions agree. A shirt read or optical track bypasses this rule. There is no restriction to a particular half or penalty area. The unmodified forecast remains in 'model'. The speed threshold is a display heuristic. Fewer speed flags alone cannot show that the keeper is in the right place.

### Attacking direction

In Auto, the first wide view establishes which way the home side attacks. A usable view has at least eight on-pitch detections, with at least two per side using kit probabilities of 0.6 or higher. The engine compares the model's original direction ('direction_guess') with the separation of the two teams along the pitch before placing players. 'home_attacks' records the selected direction. Close-ups cannot change an established side.

The engine considers up to 30 seconds of usable views, discarding votes across gaps longer than 12 seconds. Switching requires at least five views spanning 12 seconds with 60% support from each source. A spatial vote requires at least 2 m between team centres. Strong spatial agreement alone can change the side after nine views spanning 24 seconds with 80% support. On a switch the engine discards previous hybrid replies and clears short-term matching. The pitch shows the selected direction next to its detection count.

At halftime use **Clear history** when play resumes to start fresh. The **Home attacks** arrows take effect immediately if you know the correct side. Return to **Auto** to start collecting evidence again. Incorrect team colours or unusual play can still mislead Auto. Older recordings have no separate direction guess or keeper flag.

The engine compares adjacent small frames for abrupt, widespread changes. A detected cut increments 'shot', drops old Inkling replies, and clears optical and matching history while retaining longer-term CNN context. This heuristic can miss a cut or fire on a fast pan. Use **Clear history** after a seek or a change of match.

Engine time is in seconds, stamp is browser time in milliseconds, recv is local Unix time in seconds. Capture-to-listener delay includes inference and omits browser rendering. Hybrid mode awaiting an Inkling reply is grouped separately. Reply age is measured in stream seconds. 'reply_weight' is the fraction of the usual Inkling contribution at fusion. It stays at 1 through 3 seconds and falls linearly to 0 at 15 seconds, when the engine returns to CNN inference. A six-second-old reply retains 75% of its usual contribution. This is a blending rule, not a measured confidence.

The review compares adjacent predictions with current detections, stable identities, slots and attack direction, and positive time intervals up to five seconds on both clocks. Pause events, mode changes and recorded shot changes break continuity. Speeds above 12 m/s flag movements to review. For older recordings the offline 'capped' comparison keeps the raw forecast for 'near' assignments beyond 15 m. It preserves 'read' associations and does not reassign displaced detections. An improvement in smoothness cannot establish identity or position accuracy.

flags.csv uses one-based event line numbers. Each row flags either a long proximity assignment or a speed exceeding the threshold for at least one rule. Distances and speeds use pitch metres and the engine clock. Do not compare jump rates directly across streams with different prediction intervals.
